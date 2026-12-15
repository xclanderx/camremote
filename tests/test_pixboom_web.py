"""Driver PIXBOOM Spark contra una Spark simulada (HTTP + WebSocket en 127.0.0.1)."""
import base64
import hashlib
import json
import socket
import struct
import threading
import time
import unittest

from camremote.core.catalog import Catalog, CameraConfig
from camremote.core.driver import CommandRejected, NotSupported
from camremote.core.params import Param
from camremote.drivers import create_driver

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def group(value, items, current):
    return {"value": value, "currentIndex": current,
            "items": [{"index": i, "label": l} for i, l in enumerate(items)]}


class FakeSpark:
    def __init__(self, deny_control=False):
        self.deny = deny_control
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.port = self.srv.getsockname()[1]
        self.clients: list[socket.socket] = []
        self.posts: list[tuple[str, dict]] = []
        self.busy_next = 0
        self.lock = threading.Lock()
        self.state = {
            "activeMode": "live", "canAdjustParams": True, "cameraTransitionBusy": False, "isRecording": False,
            "reel": "A0001 C001", "voltage": 15.9, "thermal": {"sensor": 30.5, "soc": 36.0},
            "whiteBalance": "5500K+00",
            "quickParams": {
                "fps": group("25", ["24", "25", "30"], 1),
                "shutter": group("180", ["90", "180", "270"], 1),
                "iso": group("1600", ["800", "1600"], 1),
                "whiteBalance": group("5500K+00", ["2500k+00", "5500k+00", "8000k+00"], 1),
                "resolution": group("4608x3072", ["4608x3072", "4096x2160"], 0),
            },
            "recording": {"isRecording": False, "availableCommands": ["start_record", "start_pre"]},
            "playback": {"selectedFile": "A.mov", "state": "paused", "totalFrames": 100, "currentFrames": 0,
                         "files": [{"name": n, "index": i} for i, n in enumerate(("A.mov", "B.mov", "C.mov"))]},
        }
        self.running = True
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self.running = False
        self.srv.close()
        for c in self.clients:
            try:
                c.close()
            except OSError:
                pass

    def _accept(self):
        while self.running:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        try:
            head = b""
            while b"\r\n\r\n" not in head:
                chunk = c.recv(4096)
                if not chunk:
                    return
                head += chunk
            header, _, rest = head.partition(b"\r\n\r\n")
            lines = header.decode().split("\r\n")
            method, path, _ = lines[0].split(" ")
            hdrs = {l.split(":", 1)[0].lower(): l.split(":", 1)[1].strip() for l in lines[1:] if ":" in l}
            if "upgrade" in hdrs:
                return self._ws(c, hdrs)
            n = int(hdrs.get("content-length", 0))
            body = rest
            while len(body) < n:
                body += c.recv(4096)
            self._http(c, method, path, json.loads(body) if body else {})
        except (OSError, ValueError):
            pass
        finally:
            if not self.clients or c not in self.clients:
                c.close()

    def _reply(self, c, status, data):
        raw = json.dumps(data).encode()
        c.sendall(f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {len(raw)}\r\n"
                  f"Connection: close\r\n\r\n".encode() + raw)

    def _http(self, c, method, path, body):
        if path.startswith("/api/v1/health"):
            return self._reply(c, 200, {"ok": True, "status": "ready"})
        with self.lock:
            self.posts.append((path, body))
            if self.busy_next:
                self.busy_next -= 1
                return self._reply(c, 409, {"ok": False, "error": {"code": "CAMERA_TRANSITION_BUSY",
                                                                      "message": "Camera display is switching"}})
            s = self.state
            if path.startswith("/api/v1/parameters/"):
                key = path.rsplit("/", 1)[1]
                src = {"whiteBalance": "whiteBalance"}.get(key, key)
                g = s["quickParams"][src]
                g["currentIndex"] = body["optionIndex"]
                g["value"] = g["items"][body["optionIndex"]]["label"]
                if src == "whiteBalance":
                    s["whiteBalance"] = g["value"]
            elif path.endswith("/recording/commands"):
                rec = body["command"] == "start_record"
                s["isRecording"] = s["recording"]["isRecording"] = rec
                s["recording"]["availableCommands"] = ["stop_record"] if rec else ["start_record", "start_pre"]
                if not rec:
                    s["reel"] = "A0001 C002"
            elif path.endswith("/mode"):
                s["activeMode"] = body["mode"]
            elif path.endswith("/playback/commands"):
                pb = s["playback"]
                if body["command"] == "load_clip":
                    pb["selectedFile"] = pb["files"][body["index"]]["name"]
                elif body["command"] == "play":
                    pb["state"] = "playing"
                elif body["command"] == "pause":
                    pb["state"] = "paused"
        self._reply(c, 200, {"ok": True, "accepted": True})
        self.push()

    def _frame(self, obj):
        raw = json.dumps(obj).encode()
        n = len(raw)
        head = b"\x81" + (bytes([n]) if n < 126 else b"\x7e" + struct.pack(">H", n))
        return head + raw

    def push(self):
        with self.lock:
            frame = self._frame({"type": "state.snapshot", "seq": 1, "data": self.state})
        for c in list(self.clients):
            try:
                c.sendall(frame)
            except OSError:
                pass

    def _ws(self, c, hdrs):
        accept = base64.b64encode(hashlib.sha1((hdrs["sec-websocket-key"] + GUID).encode()).digest()).decode()
        c.sendall(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                  f"Sec-WebSocket-Accept: {accept}\r\n\r\n".encode())
        self.clients.append(c)
        buf = b""
        while self.running:
            chunk = c.recv(4096)
            if not chunk:
                return
            buf += chunk
            while len(buf) >= 6:
                n = buf[1] & 0x7F
                off = 2
                if n == 126:
                    n = struct.unpack(">H", buf[2:4])[0]
                    off = 4
                if len(buf) < off + 4 + n:
                    break
                mask = buf[off:off + 4]
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(buf[off + 4:off + 4 + n]))
                buf = buf[off + 4 + n:]
                msg = json.loads(data)
                if msg.get("type") == "hello":
                    if self.deny:
                        c.sendall(self._frame({"type": "control.denied"}))
                    else:
                        c.sendall(self._frame({"type": "control.granted"}))
                        self.push()


class PixboomTests(unittest.TestCase):
    def setUp(self):
        self.spark = FakeSpark()
        self.model = Catalog().models["pixboom_spark"]
        self.vals, self.opts, self.notes = {}, {}, []
        self.d = self._driver()
        self.d.connect()
        self.d.poll()

    def _driver(self):
        d = create_driver(CameraConfig("T", self.model.id, "127.0.0.1", id="t"), self.model)
        d.p = {**d.p, "port": self.spark.port}
        d._emit = lambda values=None, options=None, notice=None, **kw: (
            self.vals.update(values or {}), self.opts.update(options or {}), self.notes.append(notice) if notice else None)
        return d

    def tearDown(self):
        self.d.disconnect()
        self.spark.close()

    def test_reads_state_and_options_from_the_camera(self):
        self.assertEqual(self.vals[Param.FPS], 25)
        self.assertEqual(self.vals[Param.EI], 1600)
        self.assertEqual(self.vals[Param.WB], 5500)
        self.assertEqual(self.opts[Param.FPS], [24, 25, 30])
        self.assertEqual(self.opts[Param.WB], [2500, 8000])
        self.assertIs(self.vals[Param.REC], False)

    def test_set_param_sends_option_index_and_confirms(self):
        self.d.set_param(Param.FPS, 30)
        self.assertIn(("/api/v1/parameters/fps", {"optionIndex": 2, "clientId": self.d.client_id}),
                      [(p, b) for p, b in self.spark.posts])
        self.assertEqual(self.vals[Param.FPS], 30)

    def test_wb_snaps_to_nearest_option(self):
        self.d.set_param(Param.WB, 7000)
        self.assertEqual(self.vals[Param.WB], 8000)

    def test_values_not_offered_are_rejected_without_sending(self):
        for param, value in ((Param.FPS, 33), (Param.WB, 99999), (Param.EI, 123)):
            with self.assertRaises(CommandRejected):
                self.d.set_param(param, value)
        with self.assertRaises(NotSupported):
            self.d.set_param(Param.ND, "0.6")
        self.assertEqual(self.spark.posts, [])

    def test_recording_start_stop_and_noop_stop(self):
        self.d.record(False)
        self.assertEqual(self.spark.posts, [])  # parar sin grabar no envía nada
        self.d.record(True)
        self.assertIs(self.vals[Param.REC], True)
        with self.assertRaises(CommandRejected):
            self.d.set_param(Param.FPS, 24)  # grabando no se ajusta
        self.d.record(False)
        self.assertIs(self.vals[Param.REC], False)
        self.assertEqual(self.vals[Param.CLIP], "A0001 C002")

    def test_busy_transition_is_retried(self):
        self.spark.busy_next = 1
        self.d.record(True)
        self.assertIs(self.vals[Param.REC], True)
        self.assertEqual(len([p for p in self.spark.posts if p[0].endswith("recording/commands")]), 1 + 1)

    def test_playback_flow(self):
        self.assertIsNone(self.d.playback_status())
        with self.assertRaises(CommandRejected):
            self.d.run_action("PlayGo")
        self.d.run_action("PlayOpen")
        st = self.d.playback_status()
        self.assertEqual((st["index"], st["total"], st["playing"]), (1, 3, False))
        self.d.run_action("PlayGoto:3")
        self.assertEqual(self.d.playback_status()["name"], "C.mov")
        self.d.run_action("PlayPrev")
        self.assertEqual(self.d.playback_status()["index"], 2)
        with self.assertRaises(CommandRejected):
            self.d.run_action("PlayGoto:9")
        self.d.run_action("PlayGo")
        self.assertTrue(self.d.playback_status()["playing"])
        self.d.run_action("PlayStop")
        self.assertFalse(self.d.playback_status()["playing"])
        with self.assertRaises(CommandRejected):
            self.d.set_param(Param.FPS, 24)  # en reproducción no se ajusta
        self.d.run_action("PlayEnd")
        self.assertIsNone(self.d.playback_status())

    def test_frame_step_and_seek(self):
        self.d.run_action("PlayOpen")
        self.spark.posts.clear()
        self.d.run_action("PlayStep")
        self.d.run_action("PlaySeek:50")
        sent = [{k: v for k, v in body.items() if k != "clientId"} for path, body in self.spark.posts]
        self.assertEqual(sent, [{"command": "step_forward", "frames": 1},
                                {"command": "seek", "frame": 49, "percent": 50}])
        with self.assertRaises(CommandRejected):
            self.d.run_action("PlayFast")  # solo reproduciendo

    def test_live_view_uses_the_control_client(self):
        view = self.d.live_view()
        self.assertEqual(view.port, 18081)
        self.assertIn(self.d.client_id, view.path)
        self.d.disconnect()
        self.assertIsNone(self.d.live_view())

    def test_resolution_setting(self):
        s = self.d.settings()[0]
        self.assertEqual((s.name, s.value), ("resolution", 0))
        self.d.set_setting("resolution", 1)
        self.assertEqual(self.d.settings()[0].value, 1)
        with self.assertRaises(CommandRejected):
            self.d.set_setting("resolution", 7)

    def test_second_client_is_denied_with_a_clear_message(self):
        self.spark.deny = True
        other = self._driver()
        other.TIMEOUT = 1.0
        with self.assertRaises(ConnectionError) as cm:
            other.connect()
        self.assertIn("otro cliente", str(cm.exception))

    def test_lost_connection_is_reported(self):
        self.spark.close()
        with self.assertRaises(ConnectionError):
            for _ in range(10):
                self.d.poll()
                time.sleep(0.1)


if __name__ == "__main__":
    unittest.main()
