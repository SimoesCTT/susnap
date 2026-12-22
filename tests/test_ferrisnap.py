import json
import os
import socket
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import ferrisnap
from ferrisnap import Backend, SnapdClient, SnapdError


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
                                      body.decode()))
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
        rows = ferrisnap.parse_snap_find(
            "Name       Version  Publisher  Notes  Summary\n"
            "ferrilint  1.0      simoes-ctt -      RPM and ELF auditor\n")
        self.assertEqual(rows[0]["name"], "ferrilint")
        self.assertEqual(rows[0]["summary"], "RPM and ELF auditor")

    def test_parse_list(self):
        rows = ferrisnap.parse_snap_list(
            "Name  Version  Rev  Tracking       Publisher  Notes\n"
            "core  16-2     123  latest/stable  canonical  core\n")
        self.assertTrue(rows[0]["installed"])
        self.assertEqual(rows[0]["revision"], "123")

    def test_human_size(self):
        self.assertEqual(ferrisnap.human_size(2048), "2.0 KiB")
        self.assertEqual(ferrisnap.human_size(None), "")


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
        backend._pkexec_action = lambda n, a, progress=None: f"pkexec {a} {n}"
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


if __name__ == "__main__":
    unittest.main()
