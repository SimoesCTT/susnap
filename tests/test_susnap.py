import base64
import json
import os
import socket
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import susnap
from susnap import Backend, SnapdClient, SnapdError


class FakeSnapd(threading.Thread):
    """One-shot snapd API server on a temp Unix socket."""

    def __init__(self, responses):
        super().__init__(daemon=True)
        self.responses = responses  # list of (status, doc)
        self.requests = []
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "snapd.socket")

    def run(self):
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(self.path)
        srv.listen(8)
        srv.settimeout(10)
        try:
            for status, doc in self.responses:
                conn, _ = srv.accept()
                data = b""
                while b"\r\n\r\n" not in data:
                    data += conn.recv(65536)
                head, _, body = data.partition(b"\r\n\r\n")
                length = 0
                for line in head.split(b"\r\n"):
                    if line.lower().startswith(b"content-length:"):
                        length = int(line.split(b":")[1])
                while len(body) < length:
                    body += conn.recv(65536)
                self.requests.append((head.split(b"\r\n")[0].decode(),
                                      body.decode(), head.decode()))
                payload = json.dumps(doc).encode()
                conn.sendall(f"HTTP/1.1 {status} OK\r\nContent-Type: "
                             f"application/json\r\nContent-Length: "
                             f"{len(payload)}\r\n\r\n".encode() + payload)
                conn.close()
        except socket.timeout:
            pass
        finally:
            srv.close()


def snap_doc(**kw):
    base = {"name": "ferrilint", "title": "ferrilint", "version": "1.0",
            "summary": "RPM auditor", "description": "Long text",
            "publisher": {"display-name": "SimoesCTT"},
            "license": "Proprietary", "confinement": "strict",
            "channels": {"latest/stable": {"version": "1.0",
                                           "download-size": 2048}}}
    base.update(kw)
    return base


class TestParsers(unittest.TestCase):
    def test_parse_find(self):
        rows = susnap.parse_snap_find(
            "Name       Version  Publisher  Notes  Summary\n"
            "ferrilint  1.0      simoes-ctt -      RPM and ELF auditor\n")
        self.assertEqual(rows[0]["name"], "ferrilint")
        self.assertEqual(rows[0]["summary"], "RPM and ELF auditor")

    def test_parse_list(self):
        rows = susnap.parse_snap_list(
            "Name  Version  Rev  Tracking       Publisher  Notes\n"
            "core  16-2     123  latest/stable  canonical  core\n")
        self.assertTrue(rows[0]["installed"])
        self.assertEqual(rows[0]["revision"], "123")

    def test_human_size(self):
        self.assertEqual(susnap.human_size(2048), "2.0 KiB")
        self.assertEqual(susnap.human_size(None), "")


class TestApi(unittest.TestCase):
    def client(self, responses):
        fake = FakeSnapd(responses)
        fake.start()
        import time
        for _ in range(100):
            if os.path.exists(fake.path):
                break
            time.sleep(0.02)
        return SnapdClient(fake.path), fake

    def test_find(self):
        client, fake = self.client(
            [(200, {"type": "sync", "result": [snap_doc()]})])
        rows = client.find("ferrilint")
        self.assertEqual(rows[0]["publisher"], "SimoesCTT")
        self.assertEqual(rows[0]["download_size"], 2048)
        self.assertIn("/v2/find?q=ferrilint", fake.requests[0][0])

    def test_installed_marks_installed(self):
        client, _ = self.client([(200, {"type": "sync", "result": [
            snap_doc(revision="7", **{"install-date": "2026-12-22"})]})])
        rows = client.installed()
        self.assertTrue(rows[0]["installed"])
        self.assertEqual(rows[0]["revision"], "7")

    def test_install_polls_change_to_done(self):
        client, fake = self.client([
            (202, {"type": "async", "change": "42"}),
            (200, {"type": "sync", "result": {
                "ready": True, "status": "Done",
                "tasks": [{"status": "Done", "summary": "Install"}]}}),
        ])
        backend = Backend(client)
        msg = backend.do_action("ferrilint", "install")
        self.assertIn("done", msg)
        self.assertIn('"action": "install"', fake.requests[0][1])

    def test_auth_refusal_falls_back_to_pkexec(self):
        client, _ = self.client([(401, {"type": "error", "result": {
            "message": "login required", "kind": "login-required"}})])
        backend = Backend(client)
        backend._pkexec_action = lambda n, a, progress=None, classic=False: \
            f"pkexec {a} {n}"
        self.assertEqual(backend.do_action("ferrilint", "remove"),
                         "pkexec remove ferrilint")

    def test_real_error_not_swallowed(self):
        client, _ = self.client([(404, {"type": "error", "result": {
            "message": "snap not found", "kind": "snap-not-found"}})])
        with self.assertRaises(SnapdError):
            Backend(client).do_action("nope", "install")

    def test_bad_action_rejected(self):
        with self.assertRaises(SnapdError):
            Backend(SnapdClient("/nonexistent")).do_action("x", "explode")

    def test_action_allows_polkit_interaction(self):
        # Regression: without X-Allow-Interaction snapd cannot prompt
        # and remove/install always refused with login-required.
        client, fake = self.client([
            (202, {"type": "async", "change": "7"}),
            (200, {"type": "sync", "result": {
                "ready": True, "status": "Done", "tasks": []}}),
        ])
        Backend(client).do_action("ferrilint", "remove")
        self.assertIn("X-Allow-Interaction: true", fake.requests[0][2])
        self.assertIn('"action": "remove"', fake.requests[0][1])

    def test_auth_cancelled_not_retried_via_pkexec(self):
        client, _ = self.client([(401, {"type": "error", "result": {
            "message": "cancelled", "kind": "auth-cancelled"}})])
        backend = Backend(client)
        backend._pkexec_action = lambda *a, **k: self.fail(
            "cancelled prompt must not be retried")
        with self.assertRaises(SnapdError) as ctx:
            backend.do_action("ferrilint", "remove")
        self.assertIn("cancelled", str(ctx.exception))

    def test_reinstall_removes_then_installs(self):
        done = (200, {"type": "sync", "result": {
            "ready": True, "status": "Done", "tasks": []}})
        client, fake = self.client([
            (202, {"type": "async", "change": "1"}), done,
            (202, {"type": "async", "change": "2"}), done,
        ])
        msg = Backend(client).do_action("ferrilint", "reinstall")
        self.assertIn("install done", msg)
        self.assertIn('"action": "remove"', fake.requests[0][1])
        self.assertIn('"action": "install"', fake.requests[2][1])

    def test_classic_install_payload(self):
        client, fake = self.client([
            (202, {"type": "async", "change": "3"}),
            (200, {"type": "sync", "result": {
                "ready": True, "status": "Done", "tasks": []}}),
        ])
        Backend(client).do_action("code", "install", classic=True)
        self.assertIn('"classic": true', fake.requests[0][1])

    def test_invalid_name_rejected_before_pkexec(self):
        backend = Backend(SnapdClient("/nonexistent"))
        backend._pkexec_action = lambda *a, **k: self.fail("must not run")
        with self.assertRaises(SnapdError):
            backend.do_action("x; rm -rf /", "remove")

    def test_pkexec_absolute_paths_and_dismissed(self):
        import unittest.mock as mock
        backend = Backend(SnapdClient("/nonexistent"))
        proc = mock.Mock()
        proc.stdout.fileno.return_value = 0
        proc.returncode = 126
        proc.wait.return_value = 126
        with mock.patch.object(susnap.shutil, "which",
                               side_effect=lambda n: f"/usr/bin/{n}"), \
             mock.patch.object(susnap.os.path, "exists", return_value=True), \
             mock.patch.object(susnap.os, "geteuid", return_value=1000), \
             mock.patch.object(susnap.os, "read", return_value=b""), \
             mock.patch.object(susnap.subprocess, "Popen",
                               return_value=proc) as popen:
            with self.assertRaises(SnapdError) as ctx:
                backend._pkexec_action("ferrilint", "remove")
        self.assertEqual(popen.call_args[0][0],
                         ["/usr/bin/pkexec", "/usr/bin/snap",
                          "remove", "ferrilint"])
        self.assertIn("dismissed", str(ctx.exception))


PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=")


class TestThumbnails(unittest.TestCase):
    def test_media_icon_and_screenshots(self):
        rows = susnap.normalise_snap(snap_doc(media=[
            {"type": "icon", "url": "https://example.com/icon.png"},
            {"type": "screenshot", "url": "https://example.com/shot.png"},
            {"type": "screenshot", "url": "http://insecure.example/shot.png"},
        ]))
        self.assertEqual(rows["icon_url"], "https://example.com/icon.png")
        self.assertEqual(rows["screenshots"], ["https://example.com/shot.png"])

    def test_bare_icon_field_and_non_https_refused(self):
        self.assertEqual(
            susnap.normalise_snap(snap_doc(icon="https://e.com/i.png"))["icon_url"],
            "https://e.com/i.png")
        self.assertEqual(
            susnap.normalise_snap(snap_doc(icon="file:///etc/passwd"))["icon_url"], "")

    def test_icon_cache_fetch_then_cached(self):
        calls = []
        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n=-1): return PNG_1PX
        def opener(req, timeout=None):
            calls.append(req.full_url)
            return Resp()
        with tempfile.TemporaryDirectory() as tmp:
            cache = susnap.IconCache(cache_dir=tmp, opener=opener)
            self.assertEqual(cache.fetch("https://e.com/i.png"), PNG_1PX)
            self.assertEqual(cache.fetch("https://e.com/i.png"), PNG_1PX)
            self.assertEqual(len(calls), 1)  # second hit served from disk

    def test_icon_cache_refuses_non_image_and_http(self):
        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n=-1): return b"<html>not an image</html>"
        cache = susnap.IconCache(cache_dir=tempfile.mkdtemp(),
                                 opener=lambda req, timeout=None: Resp())
        self.assertIsNone(cache.fetch("https://e.com/i.png"))
        self.assertIsNone(cache.fetch("http://e.com/i.png"))

    def test_subsample_factor(self):
        self.assertEqual(susnap.subsample_factor(256, 256, 32), 8)
        self.assertEqual(susnap.subsample_factor(100, 50, 32), 4)
        self.assertEqual(susnap.subsample_factor(16, 16, 32), 1)


    def test_fetch_store_media(self):
        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n=-1):
                return json.dumps({"snap": {"media": [
                    {"type": "icon", "url": "https://e.com/i.png"},
                    {"type": "screenshot", "url": "https://e.com/s.png"},
                ]}}).encode()
        seen = {}
        def opener(req, timeout=None):
            seen["url"] = req.full_url
            seen["series"] = req.headers.get("Snap-device-series")
            return Resp()
        icon, shots = susnap.fetch_store_media("ferrilint", opener=opener)
        self.assertEqual(icon, "https://e.com/i.png")
        self.assertEqual(shots, ["https://e.com/s.png"])
        self.assertIn("api.snapcraft.io/v2/snaps/info/ferrilint", seen["url"])
        self.assertEqual(susnap.fetch_store_media("../etc", opener=opener), ("", []))
        self.assertEqual(
            susnap.fetch_store_media("x", opener=lambda r, timeout=None: 1/0),
            ("", []))


if __name__ == "__main__":
    unittest.main()
