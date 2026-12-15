import socket
import tempfile
import unittest
import zipfile
from pathlib import Path
import http.server
import threading

from camremote.core import capture, diagnostics
from camremote.core.catalog import CameraConfig


class DiagnosticsTests(unittest.TestCase):
    def test_report_refused_port_and_no_password(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]; s.close()  # puerto libre = rechazado
        cfg = CameraConfig("A", "alexa35", "127.0.0.1", password="s3cr3t-pw")
        with tempfile.TemporaryDirectory() as d:
            path, _ = diagnostics.build_report([cfg], out_dir=Path(d), ports=(port,), run_ping=False)
            with zipfile.ZipFile(path) as z:
                text = z.read("informe.txt").decode("utf-8-sig")
        self.assertIn("rechazado", text)
        self.assertNotIn("s3cr3t-pw", text)

    def test_redact_hex(self):
        out = diagnostics.redact("00 " + b"clave".hex(" ") + " clave", ["clave"])
        self.assertEqual(out, "00 [CONTRASEÑA] [CONTRASEÑA]")

    def test_hints(self):
        h = " ".join(diagnostics.analyse("192.168.153.1", "arri_cap", {7777: "rechazado"}, ["192.168.1.98"]))
        self.assertIn("192.168.153.1 es la IP fija", h)
        self.assertIn("Wi-Fi de la cámara", h)
        self.assertIn("7777", h)

    def test_capture_script_redirect_resolves_from_root(self):
        pages = {"/rm.html": b'<script src="Common/js/main.js"></script>',
                 "/Common/js/main.js": b'self.location = "page2.html";',
                 "/page2.html": b"<html></html>"}

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                body = pages.get(self.path)
                self.send_response(200 if body is not None else 404)
                self.end_headers()
                self.wfile.write(body or b"")

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            files, _ = capture.capture_web("127.0.0.1", srv.server_address[1])
        finally:
            srv.shutdown(); srv.server_close()
        self.assertIn("/page2.html", files)

    def test_capture_same_origin_get_only(self):
        seen = []
        pages = {"/": b'<script src="js/app.js"></script><script src="http://example.invalid/x.js"></script>',
                 "/js/app.js": b'load("conf.json"); a="/cgi/do.js?cmd=rec"; b="../../etc.html"',
                 "/js/conf.json": b"{}"}

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                seen.append(self.path)
                body = pages.get(self.path)
                self.send_response(200 if body is not None else 404)
                self.end_headers()
                self.wfile.write(body or b"")

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            files, _ = capture.capture_web("127.0.0.1", srv.server_address[1])
        finally:
            srv.shutdown(); srv.server_close()
        self.assertEqual(set(files), {"/", "/js/app.js", "/js/conf.json"})
        self.assertFalse([p for p in seen if "?" in p])
        self.assertNotIn("..", capture.safe_name("/../../x.js"))


if __name__ == "__main__":
    unittest.main()
