"""Pruebas de los drivers contra servidores falsos locales.

Usan mapas de protocolo de PRUEBA (IDs inventados) solo para comprobar que el
codec y los drivers hacen lo que dice el JSON. No validan el protocolo real.
"""
import copy
import http.server
import json
import os
import socket
import tempfile
import threading
import time
import unittest

os.environ.setdefault("CAMREMOTE_LOG_DIR", tempfile.mkdtemp())

from camremote.core.catalog import CameraConfig, Catalog
from camremote.core.codec import FrameCodec, decode_value, encode_value
from camremote.core.driver import CameraSession
from camremote.core.params import Param
from camremote.drivers.arri_cap import ArriCapDriver
from camremote.drivers.protocols import load_protocol
from camremote.drivers.sony_http import SonyHttpDriver

CAT = Catalog()


def wait(cond, t=3.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_cap_map():
    p = copy.deepcopy(load_protocol("arri_cap"))
    p["message_types"] = {"command": 1, "reply": 2, "event": 3}
    p["commands"] = {k: i + 1 for i, k in enumerate(p["commands"])}
    for i, v in enumerate(p["variables"].values()):
        v["id"] = 100 + i
    return p


class FakeCapServer(threading.Thread):
    """Guarda las variables que le escriben y devuelve [id][valor] en get_variable."""

    def __init__(self, proto):
        super().__init__(daemon=True)
        self.p, self.codec = proto, FrameCodec(proto["framing"])
        self.srv = socket.socket(); self.srv.bind(("127.0.0.1", 0)); self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.store, self.received = {}, []

    def run(self):
        c, _ = self.srv.accept()
        with c, self.srv:
            try:
                self._serve(c)
            except OSError:
                pass  # el cliente cerró

    def _serve(self, c):
        cmds = {v: k for k, v in self.p["commands"].items()}
        idt = self.p["variable_id_type"]
        types = {v["id"]: v["type"] for v in self.p["variables"].values()}
        while True:
            head = c.recv(self.codec.header_size)
            if not head:
                return
            h = self.codec.unpack_header(head)
            n = self.codec.payload_len(h)
            payload = c.recv(n) if n else b""
            name = cmds[h["command"]]
            self.received.append(name)
            if name == "set_variable":
                vid, off = decode_value(idt, payload)
                self.store[vid], _ = decode_value(types[vid], payload, off)
            elif name == "get_variable":
                vid, _ = decode_value(idt, payload)
                body = encode_value(idt, vid) + encode_value(types[vid], self.store[vid])
                c.sendall(self.codec.pack(body, type=2, msg_id=h["msg_id"], command=h["command"]))


class CodecTests(unittest.TestCase):
    def test_roundtrip(self):
        for t, v in [("u8", 7), ("u16be", 513), ("f32be", 23.5), ("string", "A001C003"), ("bool", True), ("fixed1000_u32be", 23.976)]:
            self.assertAlmostEqual(decode_value(t, encode_value(t, v))[0], v, places=3) if isinstance(v, float) \
                else self.assertEqual(decode_value(t, encode_value(t, v))[0], v)

    def test_frame(self):
        c = FrameCodec(load_protocol("arri_cap")["framing"])
        f = c.pack(b"\x01\x02", type=1, msg_id=9, command=0x30)
        h = c.unpack_header(f)
        self.assertEqual((h["length"], h["msg_id"], c.payload_len(h)), (len(f), 9, 2))


class ArriTests(unittest.TestCase):
    def test_unmapped_refuses_to_send(self):
        cfg = CameraConfig("A", "alexa35", "127.0.0.1")
        d = ArriCapDriver(cfg, CAT.models["alexa35"], lambda **k: None)
        self.assertIn(Param.EI, d.unsupported())
        self.assertIn(Param.REC, d.unsupported())

    def test_set_and_readback(self):
        proto = test_cap_map()
        srv = FakeCapServer(proto); proto["port"] = srv.port; srv.start()
        cfg = CameraConfig("A", "alexa35", "127.0.0.1", password="x")
        s = CameraSession(ArriCapDriver(cfg, CAT.models["alexa35"], None, protocol=proto), lambda _: None)
        s.start()
        self.assertTrue(wait(lambda: s.state.connected))
        s.set(Param.EI, 1600)
        s.set(Param.ND, "1.2")
        self.assertTrue(wait(lambda: s.state.values.get(Param.ND) == "1.2"))
        self.assertEqual(s.state.values[Param.EI], 1600)
        s.record(True)
        self.assertTrue(wait(lambda: "rec_start" in srv.received))
        self.assertEqual(srv.received[0], "client_login")
        s.stop()


class SonyTests(unittest.TestCase):
    def test_http_status_and_set(self):
        calls = []

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                calls.append(self.path)
                body = json.dumps({"cam": {"iso": 800, "rec": "Stby", "tc": "01:00:00:00"}}).encode()
                self.send_response(200); self.end_headers(); self.wfile.write(body)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        p = copy.deepcopy(load_protocol("sony_http"))
        p.update(port=srv.server_address[1], auth={"method": "none"})
        p["status"]["path"] = "/test/status"
        p["status"]["fields"].update(ei="cam.iso", rec="cam.rec", timecode="cam.tc")
        p["set"]["ei"]["path"] = "/test/set?ei={value}"
        cfg = CameraConfig("S", "venice2", "127.0.0.1")
        s = CameraSession(SonyHttpDriver(cfg, CAT.models["venice2"], None, protocol=p), lambda _: None)
        s.start()
        self.assertTrue(wait(lambda: s.state.values.get(Param.TIMECODE) == "01:00:00:00"))
        self.assertIs(s.state.values[Param.REC], False)
        s.set(Param.EI, 3200)
        self.assertTrue(wait(lambda: "/test/set?ei=3200" in calls))
        s.stop(); srv.shutdown()


if __name__ == "__main__":
    unittest.main()
