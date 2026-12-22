#!/usr/bin/env python3
"""SuSnap - a Snap Store GUI for openSUSE (and any distro with snapd).

Ubuntu ships a Snap Store GUI; openSUSE does not. SuSnap fills that gap:
search the Snap Store, see what is installed, and install / remove / refresh
snaps, talking to snapd's REST API over its Unix socket
(/run/snapd.socket) with a `snap` CLI fallback.

Privileged actions: snapd only lets root (or a polkit-authorised user)
install/remove. SuSnap sends `X-Allow-Interaction: true` on action
requests so snapd itself raises the polkit administrator prompt (without
that header snapd is forbidden to prompt and simply refuses with
"login required" — the 0.2.0 remove/reinstall bug). If snapd still
refuses for lack of authorisation, SuSnap retries through
`pkexec snap ...`. No password is ever handled by SuSnap itself, and a
prompt the user cancels is never retried behind their back.

Standard library only (tkinter for the GUI). Python 3.9+.
Copyright (c) 2026 A. Simoes (SimoesCTT). Source-Available Licence 1.0.
"""
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import urllib.request
from urllib.parse import urlparse

__version__ = "0.2.1"
APP_NAME = "SuSnap"
SNAPD_SOCKET = os.environ.get("SUSNAP_SNAPD_SOCKET", "/run/snapd.socket")
FEATURED = ["ferrilint", "unic", "tesseract-ctt", "vega-calc"]


class SnapdError(Exception):
    def __init__(self, message, status=None, kind=None):
        super().__init__(message)
        self.status = status
        self.kind = kind


# ---------------------------------------------------------------- snapd API
class SnapdClient:
    """Minimal snapd REST client over the Unix socket."""

    def __init__(self, socket_path=SNAPD_SOCKET, timeout=30):
        self.socket_path = socket_path
        self.timeout = timeout

    def available(self):
        return os.path.exists(self.socket_path)

    def request(self, method, path, body=None, allow_interaction=False,
                timeout=None):
        payload = b""
        headers = [f"{method} {path} HTTP/1.1", "Host: localhost",
                   "Accept: application/json", "Connection: close"]
        if allow_interaction:
            # Without this snapd may not show the polkit prompt and just
            # refuses privileged actions with 401 login-required.
            headers.append("X-Allow-Interaction: true")
        if body is not None:
            payload = json.dumps(body).encode()
            headers += ["Content-Type: application/json",
                        f"Content-Length: {len(payload)}"]
        raw = ("\r\n".join(headers) + "\r\n\r\n").encode() + payload
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout if timeout is None else timeout)
        try:
            sock.connect(self.socket_path)
            sock.sendall(raw)
            chunks = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        finally:
            sock.close()
        data = b"".join(chunks)
        head, _, resp_body = data.partition(b"\r\n\r\n")
        status = int(head.split(b" ", 2)[1])
        # snapd may use chunked encoding on some versions; dechunk if needed
        if b"transfer-encoding: chunked" in head.lower():
            resp_body = _dechunk(resp_body)
        try:
            doc = json.loads(resp_body.decode("utf-8", "replace") or "{}")
        except json.JSONDecodeError:
            raise SnapdError(f"snapd returned non-JSON (HTTP {status})", status)
        if status >= 400 or doc.get("type") == "error":
            result = doc.get("result") or {}
            raise SnapdError(result.get("message", f"HTTP {status}"),
                             status, result.get("kind"))
        return doc

    def find(self, query):
        from urllib.parse import quote
        doc = self.request("GET", f"/v2/find?q={quote(query)}")
        return [normalise_snap(s) for s in doc.get("result") or []]

    def installed(self):
        doc = self.request("GET", "/v2/snaps")
        return [normalise_snap(s, installed=True)
                for s in doc.get("result") or []]

    def info(self, name):
        from urllib.parse import quote
        doc = self.request("GET", f"/v2/snaps/{quote(name, safe='')}")
        return normalise_snap(doc.get("result") or {}, installed=True)

    def action(self, name, action, classic=False):
        """install/remove/refresh. Returns the change id to poll.

        allow_interaction lets snapd raise the polkit administrator
        prompt; the long timeout gives the user time to answer it
        (the default 30s socket timeout would kill the request while
        the prompt was still on screen).
        """
        from urllib.parse import quote
        body = {"action": action}
        if classic and action == "install":
            body["classic"] = True
        doc = self.request("POST", f"/v2/snaps/{quote(name, safe='')}",
                           body, allow_interaction=True, timeout=300)
        return doc.get("change")

    def change(self, change_id):
        doc = self.request("GET", f"/v2/changes/{change_id}")
        return doc.get("result") or {}

    def wait_change(self, change_id, progress=None, poll=0.5, timeout=900):
        import time
        deadline = time.time() + timeout
        while time.time() < deadline:
            ch = self.change(change_id)
            if progress:
                progress(ch)
            if ch.get("ready"):
                if ch.get("status") == "Done":
                    return ch
                err = ch.get("err") or ch.get("status") or "failed"
                raise SnapdError(f"snapd change {err}")
            time.sleep(poll)
        raise SnapdError("timed out waiting for snapd")


def _dechunk(data):
    out, rest = b"", data
    while rest:
        line, _, rest = rest.partition(b"\r\n")
        try:
            size = int(line.strip() or b"0", 16)
        except ValueError:
            return data
        if size == 0:
            break
        out += rest[:size]
        rest = rest[size + 2:]
    return out


def _snap_media(s):
    """(icon_url, [screenshot_url, ...]) from a snapd/store snap document.

    snapd's find/info results carry a ``media`` list
    ([{"type": "icon"|"screenshot", "url": ..., "width":, "height":}])
    and sometimes a bare ``icon`` URL. Only https URLs are kept: icons are
    fetched over the network and handed to Tk, so no other scheme.
    """
    icon, screenshots = "", []
    for item in s.get("media") or []:
        if not isinstance(item, dict):
            continue
        url = item.get("url") or ""
        if not url.startswith("https://"):
            continue
        if item.get("type") == "icon" and not icon:
            icon = url
        elif item.get("type") == "screenshot":
            screenshots.append(url)
    raw = s.get("icon") or ""
    if not icon and raw.startswith("https://"):
        icon = raw
    return icon, screenshots


def normalise_snap(s, installed=False):
    channels = s.get("channels") or {}
    stable = (channels.get("latest/stable") or {})
    icon_url, screenshots = _snap_media(s)
    return {
        "name": s.get("name", ""),
        "title": s.get("title") or s.get("name", ""),
        "version": s.get("version") or stable.get("version", ""),
        "summary": s.get("summary", ""),
        "description": s.get("description", ""),
        "publisher": (s.get("publisher") or {}).get("display-name")
                     or (s.get("publisher") or {}).get("username", ""),
        "license": s.get("license", ""),
        "confinement": s.get("confinement", ""),
        "channel": s.get("channel") or s.get("tracking-channel", ""),
        "revision": str(s.get("revision", "")),
        "installed": installed or bool(s.get("install-date")),
        "icon": icon_url,
        "icon_url": icon_url,
        "screenshots": screenshots,
        "website": s.get("website", ""),
        "store_url": s.get("store-url", ""),
        "download_size": s.get("download-size") or stable.get("download-size"),
        "installed_size": s.get("installed-size"),
    }


# ------------------------------------------------------------------ CLI fallback
def parse_snap_find(text):
    """Parse `snap find` table output into snap dicts."""
    rows = []
    for line in text.splitlines()[1:]:
        parts = line.split(None, 4)
        if len(parts) < 4:
            continue
        rows.append({"name": parts[0], "version": parts[1],
                     "publisher": parts[2], "summary": parts[4] if len(parts) > 4 else "",
                     "title": parts[0], "description": "", "installed": False,
                     "license": "", "confinement": "", "channel": "",
                     "revision": "", "icon": "", "icon_url": "", "screenshots": [],
                     "website": "",
                     "store_url": "", "download_size": None,
                     "installed_size": None})
    return rows


def parse_snap_list(text):
    rows = []
    for line in text.splitlines()[1:]:
        parts = line.split(None, 5)
        if len(parts) < 5:
            continue
        rows.append({"name": parts[0], "version": parts[1],
                     "revision": parts[2], "channel": parts[3],
                     "publisher": parts[4], "title": parts[0],
                     "summary": "", "description": "", "installed": True,
                     "license": "", "confinement": "", "icon": "",
                     "icon_url": "", "screenshots": [],
                     "website": "", "store_url": "", "download_size": None,
                     "installed_size": None})
    return rows


def _run_cli(args, timeout=120):
    proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise SnapdError((proc.stderr or proc.stdout).strip()
                         or f"{args[0]} exited {proc.returncode}")
    return proc.stdout


# ------------------------------------------------------------------- backend
class Backend:
    """API first, CLI fallback; pkexec for privileged actions snapd refuses."""

    def __init__(self, client=None):
        self.client = client or SnapdClient()

    def _api_or_cli(self, api_fn, cli_args, parser):
        if self.client.available():
            try:
                return api_fn()
            except SnapdError:
                raise
            except OSError:
                pass  # socket vanished; fall through to CLI
        if shutil.which("snap"):
            return parser(_run_cli(cli_args))
        raise SnapdError("snapd is not reachable: no /run/snapd.socket and "
                         "no `snap` command. Install snapd and enable it: "
                         "sudo systemctl enable --now snapd snapd.apparmor")

    def find(self, query):
        return self._api_or_cli(lambda: self.client.find(query),
                                ["snap", "find", query], parse_snap_find)

    def installed(self):
        return self._api_or_cli(self.client.installed,
                                ["snap", "list"], parse_snap_list)

    def installed_names(self):
        try:
            return {s["name"] for s in self.installed()}
        except SnapdError:
            return set()

    def do_action(self, name, action, progress=None, classic=False):
        """install/remove/refresh/reinstall, progress(text) callbacks."""
        import re
        if action not in ("install", "remove", "refresh", "reinstall"):
            raise SnapdError(f"unknown action {action!r}")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name or ""):
            raise SnapdError(f"invalid snap name {name!r}")
        if action == "reinstall":
            # snapd has no reinstall action: remove, then install again.
            # Each step authorises separately; polkit's auth_admin_keep
            # normally covers the second prompt.
            self.do_action(name, "remove", progress=progress)
            return self.do_action(name, "install", progress=progress,
                                  classic=classic)
        if self.client.available():
            try:
                change_id = self.client.action(name, action, classic=classic)
                if change_id:
                    self.client.wait_change(
                        change_id,
                        progress=lambda ch: progress and progress(
                            _change_summary(ch)))
                return f"{name}: {action} done"
            except SnapdError as exc:
                if exc.kind == "auth-cancelled":
                    # The user dismissed the prompt: respect that, do
                    # not immediately throw a second pkexec prompt.
                    raise SnapdError(
                        f"{action} {name}: authorisation cancelled")
                if exc.status not in (401, 403) and \
                        exc.kind != "login-required":
                    raise
                # fall through to pkexec: snapd wants root/polkit and
                # could not prompt itself (e.g. no polkit agent)
            except OSError:
                pass  # socket vanished/refused; pkexec route below
        return self._pkexec_action(name, action, progress, classic=classic)

    def _pkexec_action(self, name, action, progress=None, classic=False):
        verb = action  # install/remove/refresh map 1:1 onto snap verbs
        # Absolute paths: pkexec sanitises PATH, and `snap` may not be
        # on the sanitised path even when the user's shell finds it.
        snap = shutil.which("snap") or "/usr/bin/snap"
        pkexec = shutil.which("pkexec") or "/usr/bin/pkexec"
        if os.path.exists(pkexec) and os.geteuid() != 0:
            cmd = [pkexec, snap, verb]
        elif os.geteuid() == 0:
            cmd = [snap, verb]
        else:
            raise SnapdError("this needs administrator rights and pkexec "
                             "was not found (install polkit); or run: "
                             f"sudo snap {verb} {name}")
        if classic and verb == "install":
            cmd.append("--classic")
        cmd.append(name)
        if progress:
            progress(f"Waiting for administrator authorisation ({verb} {name})…")
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT)
        last = ""
        buf = b""
        while True:
            chunk = os.read(proc.stdout.fileno(), 4096)
            if not chunk:
                break
            buf += chunk
            # snap progress updates end with \r, not \n, when piped
            parts = buf.replace(b"\r", b"\n").split(b"\n")
            buf = parts.pop()
            for part in parts:
                text = part.decode("utf-8", "replace").strip()
                if text:
                    last = text
                    if progress:
                        progress(text)
        tail = buf.decode("utf-8", "replace").strip()
        if tail:
            last = tail
        proc.wait()
        if proc.returncode == 126:
            raise SnapdError(f"{verb} {name}: authorisation dismissed "
                             "or not granted (pkexec)")
        if proc.returncode == 127:
            raise SnapdError(f"{verb} {name}: authentication failed or "
                             f"{snap} not found (pkexec)")
        if proc.returncode != 0:
            raise SnapdError(last or f"snap {verb} {name} failed "
                                     f"(exit {proc.returncode})")
        return last or f"{name}: {action} done"


def _change_summary(ch):
    tasks = ch.get("tasks") or []
    done = sum(1 for t in tasks if t.get("status") == "Done")
    doing = [t.get("summary", "") for t in tasks if t.get("status") == "Doing"]
    base = f"{done}/{len(tasks)} tasks done" if tasks else ch.get("status", "")
    return base + (f" — {doing[0]}" if doing else "")


def human_size(n):
    if not n:
        return ""
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024.0


# ------------------------------------------------------------------ thumbnails
def is_supported_image(data):
    """Tk's PhotoImage decodes PNG and GIF with no extra dependencies."""
    return bool(data) and (data.startswith(b"\x89PNG\r\n\x1a\n")
                           or data.startswith((b"GIF87a", b"GIF89a")))


def subsample_factor(width, height, target):
    """Integer Tk subsample factor bringing the larger side near target px."""
    biggest = max(width or 0, height or 0)
    if biggest <= target:
        return 1
    return max(1, -(-biggest // target))  # ceil


class IconCache:
    """Fetch and disk-cache snap icons/screenshots (https, PNG/GIF only).

    Icons come from URLs snapd returns for the store listing. They are
    cached under ~/.cache/susnap/icons keyed by URL hash so repeat
    searches are instant and offline-friendly. Anything that is not a
    small https PNG/GIF is refused, never handed to Tk.
    """

    def __init__(self, cache_dir=None, opener=None, max_bytes=2_000_000,
                 timeout=10):
        self.cache_dir = cache_dir or os.environ.get(
            "SUSNAP_CACHE_DIR",
            os.path.join(os.path.expanduser("~/.cache"), "susnap", "icons"))
        self.opener = opener or urllib.request.urlopen
        self.max_bytes = max_bytes
        self.timeout = timeout

    def path_for(self, url):
        digest = hashlib.sha256(url.encode()).hexdigest()
        return os.path.join(self.cache_dir, digest)

    def cached(self, url):
        if not url:
            return None
        try:
            with open(self.path_for(url), "rb") as fh:
                data = fh.read(self.max_bytes + 1)
        except OSError:
            return None
        return data if is_supported_image(data) else None

    def fetch(self, url):
        """Image bytes for url, or None. Never raises for a bad icon."""
        if not url or urlparse(url).scheme != "https":
            return None
        data = self.cached(url)
        if data:
            return data
        try:
            request = urllib.request.Request(
                url, headers={"User-Agent": f"SuSnap/{__version__}"})
            with self.opener(request, timeout=self.timeout) as resp:
                data = resp.read(self.max_bytes + 1)
        except Exception:
            return None
        if len(data) > self.max_bytes or not is_supported_image(data):
            return None
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
            tmp = self.path_for(url) + f".tmp{os.getpid()}"
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, self.path_for(url))
        except OSError:
            pass  # cache is an optimisation; the icon still shows
        return data


STORE_API = "https://api.snapcraft.io/v2/snaps/info/"


def fetch_store_media(name, opener=None, timeout=10):
    """(icon_url, screenshots) straight from the Snap Store API.

    snapd's find results do not always carry media, so SuSnap asks the
    store directly (the same public API snapcraft.io uses). Returns
    ("", []) on any failure: thumbnails must never break search.
    """
    import re
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name or ""):
        return "", []
    opener = opener or urllib.request.urlopen
    request = urllib.request.Request(
        STORE_API + name + "?fields=media",
        headers={"Snap-Device-Series": "16",
                 "User-Agent": f"SuSnap/{__version__}"})
    try:
        with opener(request, timeout=timeout) as resp:
            doc = json.loads(resp.read(1_000_000).decode("utf-8", "replace"))
    except Exception:
        return "", []
    return _snap_media(doc.get("snap") or {})


# ----------------------------------------------------------------------- GUI
def run_gui():
    import tkinter as tk
    from tkinter import messagebox, ttk

    backend = Backend()
    root = tk.Tk()
    root.title(f"{APP_NAME} — Snap Store for openSUSE")
    root.geometry("980x640")
    root.minsize(760, 480)

    style = ttk.Style(root)
    if "clam" in style.theme_names():
        style.theme_use("clam")

    state = {"results": [], "selected": None, "installed": set(),
             "busy": False, "images": {}, "icon_data": {},
             "detail_image": None, "shot_images": [], "icon_gen": 0}
    icons = IconCache()

    header = ttk.Frame(root, padding=(12, 10, 12, 4))
    header.pack(fill="x")
    ttk.Label(header, text="🦁 SuSnap",
              font=("Sans", 18, "bold")).pack(side="left")
    ttk.Label(header, text="  Snap Store for openSUSE",
              font=("Sans", 11)).pack(side="left", pady=(6, 0))

    bar = ttk.Frame(root, padding=(12, 4))
    bar.pack(fill="x")
    query = tk.StringVar()
    entry = ttk.Entry(bar, textvariable=query, font=("Sans", 12))
    entry.pack(side="left", fill="x", expand=True)
    entry.focus_set()

    status = tk.StringVar(value="Search the Snap Store, or pick a featured snap.")
    body = ttk.PanedWindow(root, orient="horizontal")
    body.pack(fill="both", expand=True, padx=12, pady=6)

    left = ttk.Frame(body)
    style.configure("Treeview", rowheight=38)
    cols = ("name", "version", "publisher", "state")
    tree = ttk.Treeview(left, columns=cols, show="tree headings", height=18)
    tree.heading("#0", text="")
    tree.column("#0", width=44, minwidth=44, stretch=False, anchor="center")
    for col, text, width in (("name", "Snap", 170), ("version", "Version", 110),
                             ("publisher", "Publisher", 130),
                             ("state", "", 90)):
        tree.heading(col, text=text)
        tree.column(col, width=width, anchor="w")
    scroll = ttk.Scrollbar(left, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    tree.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")
    body.add(left, weight=3)

    right = ttk.Frame(body, padding=(10, 0, 0, 0))
    head = ttk.Frame(right)
    head.pack(fill="x", anchor="w")
    icon_label = ttk.Label(head, text="")
    icon_label.pack(side="left", padx=(0, 10))
    title = ttk.Label(head, text="Select a snap", font=("Sans", 15, "bold"),
                      wraplength=300)
    title.pack(side="left", anchor="w")
    meta = ttk.Label(right, text="", wraplength=360, justify="left")
    meta.pack(anchor="w", pady=(4, 6))
    desc = tk.Text(right, height=12, width=46, wrap="word",
                   font=("Sans", 10), relief="flat")
    desc.pack(fill="both", expand=True)
    desc.configure(state="disabled")
    shots = ttk.Frame(right)
    shots.pack(fill="x", pady=(4, 0))

    buttons = ttk.Frame(right)
    buttons.pack(fill="x", pady=8)
    btn_install = ttk.Button(buttons, text="Install")
    btn_remove = ttk.Button(buttons, text="Remove")
    btn_reinstall = ttk.Button(buttons, text="Reinstall")
    btn_refresh = ttk.Button(buttons, text="Refresh")
    for b in (btn_install, btn_remove, btn_reinstall, btn_refresh):
        b.pack(side="left", padx=(0, 6))
    body.add(right, weight=2)

    foot = ttk.Frame(root, padding=(12, 2, 12, 10))
    foot.pack(fill="x")
    progress = ttk.Progressbar(foot, mode="indeterminate", length=180)
    progress.pack(side="right")
    ttk.Label(foot, textvariable=status, wraplength=720).pack(side="left")

    def set_busy(busy, text=None):
        state["busy"] = busy
        if text:
            status.set(text)
        (progress.start if busy else progress.stop)()
        update_buttons()

    def update_buttons():
        snap = state["selected"]
        busy = state["busy"] or snap is None
        installed = bool(snap) and snap["name"] in state["installed"]
        btn_install.configure(state="disabled" if busy or installed else "normal")
        btn_remove.configure(state="disabled" if busy or not installed else "normal")
        btn_reinstall.configure(state="disabled" if busy or not installed else "normal")
        btn_refresh.configure(state="disabled" if busy or not installed else "normal")

    def photo(data, target):
        """Tk PhotoImage from PNG/GIF bytes, shrunk to ~target px, or None."""
        try:
            img = tk.PhotoImage(data=data)
        except tk.TclError:
            return None
        factor = subsample_factor(img.width(), img.height(), target)
        return img.subsample(factor, factor) if factor > 1 else img

    def apply_icon(name, data, gen):
        if gen != state["icon_gen"] or not data:
            return
        state["icon_data"][name] = data
        img = photo(data, 32)
        if img is not None:
            state["images"][name] = img  # keep a ref or Tk drops it
            if tree.exists(name):
                tree.item(name, image=img)
        if state["selected"] and state["selected"]["name"] == name:
            show_detail_icon(data)

    def show_detail_icon(data):
        img = photo(data, 64) if data else None
        state["detail_image"] = img
        icon_label.configure(image=img or "", text="" if img else "")

    def load_icons(snaps):
        """Fetch list icons off-thread; rows fill in as icons arrive."""
        state["icon_gen"] += 1
        gen = state["icon_gen"]
        state["images"] = {}
        for snap in snaps:
            url = snap.get("icon_url") or ""
            cached = icons.cached(url) if url else None
            if cached:
                apply_icon(snap["name"], cached, gen)
                continue
            def job(snap=snap):
                url = snap.get("icon_url") or ""
                if not url:
                    # snapd find does not always carry media; ask the store
                    url, shots = fetch_store_media(snap["name"])
                    snap["icon_url"] = snap["icon"] = url
                    if shots and not snap.get("screenshots"):
                        snap["screenshots"] = shots
                        root.after(0, lambda: state["selected"] is snap
                                   and load_screenshots(snap))
                data = icons.fetch(url) if url else None
                if data:
                    root.after(0, apply_icon, snap["name"], data, gen)
            threading.Thread(target=job, daemon=True).start()

    def load_screenshots(snap):
        for child in shots.winfo_children():
            child.destroy()
        state["shot_images"] = []
        urls = (snap.get("screenshots") or [])[:3]
        if not urls:
            return
        ttk.Label(shots, text="Screenshots:").pack(anchor="w")
        row = ttk.Frame(shots)
        row.pack(anchor="w")
        name = snap["name"]
        for url in urls:
            label = ttk.Label(row, text="")
            label.pack(side="left", padx=(0, 6))
            def job(url=url, label=label):
                data = icons.fetch(url)
                if data:
                    root.after(0, apply_screenshot, name, label, data)
            threading.Thread(target=job, daemon=True).start()

    def apply_screenshot(name, label, data):
        if not label.winfo_exists():
            return  # selection changed while the screenshot was loading
        if not state["selected"] or state["selected"]["name"] != name:
            return
        img = photo(data, 120)
        if img is None:  # e.g. a JPEG screenshot: Tk cannot decode it
            label.destroy()
            return
        state["shot_images"].append(img)
        label.configure(image=img)


    def show_results(snaps, label):
        state["results"] = snaps
        tree.delete(*tree.get_children())
        for s in snaps:
            mark = "Installed" if s["name"] in state["installed"] else ""
            tree.insert("", "end", iid=s["name"],
                        values=(s["name"], s["version"], s["publisher"], mark))
        status.set(f"{label}: {len(snaps)} snap(s).")
        load_icons(snaps)
        if snaps:
            tree.selection_set(snaps[0]["name"])
            on_select()
        else:
            state["selected"] = None
            update_buttons()

    def worker(fn, done, show_error=False):
        def run():
            try:
                result = fn()
            except Exception as exc:  # surfaced, never hidden
                def report(e=exc):
                    set_busy(False)
                    status.set(f"Error: {e}")
                    if show_error:
                        messagebox.showerror(APP_NAME, str(e))
                root.after(0, report)
                return
            root.after(0, lambda: done(result))
        threading.Thread(target=run, daemon=True).start()

    def refresh_installed_then(fn):
        def job():
            state["installed"] = backend.installed_names()
            return fn()
        return job

    def do_search(_event=None):
        q = query.get().strip()
        if not q or state["busy"]:
            return
        set_busy(True, f"Searching for “{q}”…")
        worker(refresh_installed_then(lambda: backend.find(q)),
               lambda snaps: (set_busy(False),
                              show_results(snaps, f"Results for “{q}”")))

    def do_installed():
        if state["busy"]:
            return
        set_busy(True, "Listing installed snaps…")
        def job():
            snaps = backend.installed()
            state["installed"] = {s["name"] for s in snaps}
            return snaps
        worker(job, lambda snaps: (set_busy(False),
                                   show_results(snaps, "Installed")))

    def do_featured(name):
        query.set(name)
        do_search()

    def on_select(_event=None):
        sel = tree.selection()
        if not sel:
            return
        snap = next((s for s in state["results"] if s["name"] == sel[0]), None)
        if not snap:
            return
        state["selected"] = snap
        title.configure(text=snap["title"] or snap["name"])
        show_detail_icon(state["icon_data"].get(snap["name"]))
        load_screenshots(snap)
        bits = [snap["summary"]]
        if snap["publisher"]:
            bits.append(f"Publisher: {snap['publisher']}")
        if snap["version"]:
            bits.append(f"Version: {snap['version']}"
                        + (f"  (rev {snap['revision']})" if snap["revision"] else ""))
        if snap["license"]:
            bits.append(f"Licence: {snap['license']}")
        if snap["confinement"]:
            bits.append(f"Confinement: {snap['confinement']}")
        size = human_size(snap["download_size"] or snap["installed_size"])
        if size:
            bits.append(f"Size: {size}")
        bits.append("Installed ✓" if snap["name"] in state["installed"]
                    else "Not installed")
        meta.configure(text="\n".join(b for b in bits if b))
        desc.configure(state="normal")
        desc.delete("1.0", "end")
        desc.insert("1.0", snap["description"] or snap["summary"] or "")
        desc.configure(state="disabled")
        update_buttons()

    def do_action(action):
        snap = state["selected"]
        if not snap or state["busy"]:
            return
        name = snap["name"]
        classic = snap.get("confinement") == "classic"
        if action == "remove" and not messagebox.askyesno(
                APP_NAME, f"Remove {name}?"):
            return
        if action == "reinstall" and not messagebox.askyesno(
                APP_NAME, f"Reinstall {name}? It will be removed, then "
                          "installed again."):
            return
        if classic and action in ("install", "reinstall") and \
                not messagebox.askyesno(
                    APP_NAME, f"{name} uses classic confinement: it runs "
                              "with full system access, like a normal "
                              "package. Install it anyway?"):
            return
        set_busy(True, f"{action.capitalize()}ing {name}…")
        def job():
            msg = backend.do_action(
                name, action, classic=classic,
                progress=lambda t: root.after(0, status.set, t))
            state["installed"] = backend.installed_names()
            return msg
        def done(msg):
            set_busy(False)
            status.set(msg)
            show_results(state["results"], "Updated")
            if tree.exists(name):
                tree.selection_set(name)
                on_select()
        worker(job, done, show_error=True)

    ttk.Button(bar, text="Search", command=do_search).pack(side="left", padx=6)
    ttk.Button(bar, text="Installed", command=do_installed).pack(side="left")
    entry.bind("<Return>", do_search)
    tree.bind("<<TreeviewSelect>>", on_select)
    tree.bind("<Double-1>", lambda e: do_action("install"))
    btn_install.configure(command=lambda: do_action("install"))
    btn_remove.configure(command=lambda: do_action("remove"))
    btn_reinstall.configure(command=lambda: do_action("reinstall"))
    btn_refresh.configure(command=lambda: do_action("refresh"))

    featured = ttk.Frame(root, padding=(12, 0))
    featured.pack(fill="x", before=body)
    ttk.Label(featured, text="Featured:").pack(side="left")
    for name in FEATURED:
        ttk.Button(featured, text=name,
                   command=lambda n=name: do_featured(n)).pack(side="left", padx=3)

    if not backend.client.available() and not shutil.which("snap"):
        status.set("snapd not found. Install and enable it first: "
                   "sudo zypper install snapd && "
                   "sudo systemctl enable --now snapd snapd.apparmor")
    else:
        do_installed()
    update_buttons()
    root.mainloop()
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] in ("--version", "-V"):
        print(f"{APP_NAME} {__version__}")
        return 0
    if argv and argv[0] == "--check":
        backend = Backend()
        print("snapd socket:", SNAPD_SOCKET,
              "present" if backend.client.available() else "MISSING")
        print("snap CLI:", shutil.which("snap") or "MISSING")
        print("pkexec:", shutil.which("pkexec") or "MISSING")
        print("snapd polkit policy:",
              "present" if os.path.exists(
                  "/usr/share/polkit-1/actions/"
                  "io.snapcraft.snapd.policy") else "MISSING")
        try:
            print("installed snaps:", len(backend.installed()))
        except SnapdError as exc:
            print("installed snaps: error:", exc)
        return 0
    if argv and argv[0] == "search" and len(argv) > 1:
        for s in Backend().find(" ".join(argv[1:])):
            print(f"{s['name']}\t{s['version']}\t{s['publisher']}\t{s['summary']}")
        return 0
    try:
        import tkinter  # noqa: F401
    except ImportError:
        print("SuSnap needs Tkinter: sudo zypper install python3-tk",
              file=sys.stderr)
        return 1
    return run_gui()


if __name__ == "__main__":
    sys.exit(main())
