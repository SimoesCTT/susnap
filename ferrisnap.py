#!/usr/bin/env python3
"""FerriSnap - a Snap Store GUI for openSUSE (and any distro with snapd).

Ubuntu ships a Snap Store GUI; openSUSE does not. FerriSnap fills that gap:
search the Snap Store, see what is installed, and install / remove / refresh
snaps, talking to snapd's REST API over its Unix socket
(/run/snapd.socket) with a `snap` CLI fallback.

Privileged actions: snapd only lets root (or a polkit-authorised user)
install/remove. FerriSnap first tries the API; if snapd refuses for lack of
authorisation it retries through `pkexec snap ...`, which raises the normal
desktop password prompt. No password is ever handled by FerriSnap itself.

Standard library only (tkinter for the GUI). Python 3.9+.
Copyright (c) 2026 A. Simoes (SimoesCTT). Source-Available Licence 1.0.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import threading

__version__ = "0.1.0"
APP_NAME = "FerriSnap"
SNAPD_SOCKET = os.environ.get("FERRISNAP_SNAPD_SOCKET", "/run/snapd.socket")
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

    def request(self, method, path, body=None):
        payload = b""
        headers = [f"{method} {path} HTTP/1.1", "Host: localhost",
                   "Accept: application/json", "Connection: close"]
        if body is not None:
            payload = json.dumps(body).encode()
            headers += ["Content-Type: application/json",
                        f"Content-Length: {len(payload)}"]
        raw = ("\r\n".join(headers) + "\r\n\r\n").encode() + payload
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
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

    def action(self, name, action):
        """install/remove/refresh. Returns the change id to poll."""
        from urllib.parse import quote
        doc = self.request("POST", f"/v2/snaps/{quote(name, safe='')}",
                           {"action": action})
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


def normalise_snap(s, installed=False):
    channels = s.get("channels") or {}
    stable = (channels.get("latest/stable") or {})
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
        "icon": s.get("icon", ""),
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
                     "revision": "", "icon": "", "website": "",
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

    def do_action(self, name, action, progress=None):
        """install/remove/refresh, with progress(text) callbacks."""
        if action not in ("install", "remove", "refresh"):
            raise SnapdError(f"unknown action {action!r}")
        if self.client.available():
            try:
                change_id = self.client.action(name, action)
                if change_id:
                    self.client.wait_change(
                        change_id,
                        progress=lambda ch: progress and progress(
                            _change_summary(ch)))
                return f"{name}: {action} done"
            except SnapdError as exc:
                if exc.status not in (401, 403) and exc.kind not in (
                        "login-required", "auth-cancelled"):
                    raise
                # fall through to pkexec: snapd wants root/polkit
        return self._pkexec_action(name, action, progress)

    def _pkexec_action(self, name, action, progress=None):
        verb = {"install": "install", "remove": "remove",
                "refresh": "refresh"}[action]
        if shutil.which("pkexec"):
            cmd = ["pkexec", "snap", verb, name]
        elif os.geteuid() == 0:
            cmd = ["snap", verb, name]
        else:
            raise SnapdError("installing needs administrator rights and "
                             "pkexec was not found; run: sudo snap "
                             f"{verb} {name}")
        if progress:
            progress(f"Waiting for administrator authorisation ({verb} {name})…")
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        last = ""
        for line in proc.stdout:
            last = line.strip()
            if progress and last:
                progress(last)
        proc.wait()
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
             "busy": False}

    header = ttk.Frame(root, padding=(12, 10, 12, 4))
    header.pack(fill="x")
    ttk.Label(header, text="🦁 FerriSnap",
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
    cols = ("name", "version", "publisher", "state")
    tree = ttk.Treeview(left, columns=cols, show="headings", height=18)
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
    title = ttk.Label(right, text="Select a snap", font=("Sans", 15, "bold"),
                      wraplength=360)
    title.pack(anchor="w")
    meta = ttk.Label(right, text="", wraplength=360, justify="left")
    meta.pack(anchor="w", pady=(4, 6))
    desc = tk.Text(right, height=12, width=46, wrap="word",
                   font=("Sans", 10), relief="flat")
    desc.pack(fill="both", expand=True)
    desc.configure(state="disabled")

    buttons = ttk.Frame(right)
    buttons.pack(fill="x", pady=8)
    btn_install = ttk.Button(buttons, text="Install")
    btn_remove = ttk.Button(buttons, text="Remove")
    btn_refresh = ttk.Button(buttons, text="Refresh")
    for b in (btn_install, btn_remove, btn_refresh):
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
        btn_refresh.configure(state="disabled" if busy or not installed else "normal")

    def show_results(snaps, label):
        state["results"] = snaps
        tree.delete(*tree.get_children())
        for s in snaps:
            mark = "Installed" if s["name"] in state["installed"] else ""
            tree.insert("", "end", iid=s["name"],
                        values=(s["name"], s["version"], s["publisher"], mark))
        status.set(f"{label}: {len(snaps)} snap(s).")
        if snaps:
            tree.selection_set(snaps[0]["name"])
            on_select()
        else:
            state["selected"] = None
            update_buttons()

    def worker(fn, done):
        def run():
            try:
                result = fn()
            except Exception as exc:  # surfaced in the status bar, not hidden
                root.after(0, lambda e=exc: (set_busy(False),
                                             status.set(f"Error: {e}")))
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
        if action == "remove" and not messagebox.askyesno(
                APP_NAME, f"Remove {name}?"):
            return
        set_busy(True, f"{action.capitalize()}ing {name}…")
        def job():
            msg = backend.do_action(
                name, action,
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
        worker(job, done)

    ttk.Button(bar, text="Search", command=do_search).pack(side="left", padx=6)
    ttk.Button(bar, text="Installed", command=do_installed).pack(side="left")
    entry.bind("<Return>", do_search)
    tree.bind("<<TreeviewSelect>>", on_select)
    tree.bind("<Double-1>", lambda e: do_action("install"))
    btn_install.configure(command=lambda: do_action("install"))
    btn_remove.configure(command=lambda: do_action("remove"))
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
        print("FerriSnap needs Tkinter: sudo zypper install python3-tk",
              file=sys.stderr)
        return 1
    return run_gui()


if __name__ == "__main__":
    sys.exit(main())
