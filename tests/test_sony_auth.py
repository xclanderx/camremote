import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from camremote.core.capture import capture_web
from camremote.core.catalog import CameraConfig, CameraStore, Catalog
from camremote.core.driver import CameraSession
from camremote.drivers.protocols import load_protocol
from camremote.drivers.sony_http import SonyHttpDriver


class Deny(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Digest realm="x", nonce="n", algorithm=MD5, qop="auth"')
        self.send_header("Content-Length", "0")
        self.end_headers()


class SonyAuthTests(unittest.TestCase):
    def test_wrong_password_is_reported_and_not_retried(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Deny)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        protocol = load_protocol("sony_http")
        protocol["port"] = server.server_address[1]
        cfg = CameraConfig(name="V", model_id="venice2", host="127.0.0.1", password="mala")
        sess = CameraSession(SonyHttpDriver(cfg, Catalog().models["venice2"], None, protocol), lambda s: None)
        sess.start()
        end = time.time() + 8
        while sess.state.status != "Acceso rechazado" and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(sess.state.status, "Acceso rechazado")
        self.assertFalse(sess.state.connected)
        sess._thread.join(3)
        self.assertFalse(sess._thread.is_alive())

    def test_custom_user_is_sent_and_stored(self):
        seen = []

        class Check(Deny):
            def do_GET(self):
                auth = self.headers.get("Authorization", "")
                if 'username="operador"' not in auth:
                    return super().do_GET()
                seen.append(auth)
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Check)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        protocol = load_protocol("sony_http")
        protocol["port"] = server.server_address[1]
        cfg = CameraConfig(name="V", model_id="venice2", host="127.0.0.1", password="x", user="operador")
        SonyHttpDriver(cfg, Catalog().models["venice2"], None, protocol).connect()
        self.assertTrue(seen)
        files, _ = capture_web("127.0.0.1", protocol["port"], "x", user="operador")
        self.assertIn("/", files)
        with tempfile.TemporaryDirectory() as tmp:
            store = CameraStore(Path(tmp) / "c.json")
            store.save([cfg])
            self.assertEqual(store.load()[0].user, "operador")


if __name__ == "__main__":
    unittest.main()
