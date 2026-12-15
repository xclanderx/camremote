"""Driver Sony contra una VENICE falsa en 127.0.0.1: Digest, WebSocket y MessagePack.

La cámara falsa reproduce lo que hace la web real; no sustituye a probar con la cámara.
"""
import hashlib
import re
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from camremote.core.catalog import CameraConfig, Catalog
from camremote.core.driver import AuthError, CommandRejected
from camremote.core.params import Param, format_value
from camremote.drivers import savona, sony_menu
from camremote.drivers.protocols import load_protocol
from camremote.drivers.sony_web import SonyWebDriver, speed_wire

USER, PASSWORD, REALM = "operador", "clave-camara", "Please enter your ID and password."
CHANNEL = ("canal", "secreto-del-canal")

MENU = """
var menuTree = new MenuNode(0, "ITEM_ID_ROOT", 0, [
  new MenuNode(1, "L1_TECH", 1, [
    new MenuNode(2, "L2_FAN", 2, [], [
        new MenuAttr(0, "Auto", "RESID", 0), new MenuAttr(1, "0", "INT", 0),
        new MenuAttr(0, "Max", "RESID", 1), new MenuAttr(1, "4", "INT", 1),
      ], "", ["FAN",], "", "NORMAL", "", "", "", "PULLDOWNONMENU", 4, "Fan Control", "Fan Control", 14),
    new MenuNode(2, "L2_RESET", 3, [], [
        new MenuAttr(0, "A", "RESID", 0), new MenuAttr(1, "0", "INT", 0),
        new MenuAttr(0, "B", "RESID", 1), new MenuAttr(1, "1", "INT", 1),
      ], "", ["RESET",], "", "NORMAL", "", "", "", "PULLDOWNONMENU", 4, "Reset", "Reset", 14),
  ], [], "", [], "", "", "", "", "", "SUBLISTMENU", 1, "Technical", "Technical", 14),
], [], "", [], "", "", "", "", "", "ROOT", 0, "Root", "Root", 14);
"""


def _sender(ident, prop):
    return ("ConverterManager.addCommandSender('%s',\n function(cmd, items) {\n var value = items[cmd];\n"
            " var key = savonaPrefix + '%s';\n SavonaClient.property.SetValue({ params : { [key]:value } });\n });\n"
            % (ident, prop))


CONVERTER = "var savonaPrefix = 'P.System.Menu.';\n" + _sender("FAN", "FanControl") + _sender("RESET", "ResetThing")


def properties():
    return {
        "Clip.Mediabox.Status": {"main": "Standby"},
        "Clip.Mediabox.TimeCode.Value": {"main": "01:02:03:04"},
        "Clip.Mediabox.ClipName": {"main": "A001C003\x00"},
        "Storage.Media.AvailableTime": {"media.4": 5400, "media.1": 600},
        "System.Storage": {"recorder": ["media.4"], "player": []},
        "System.Battery.Active.Remain.Voltage": 27.46,
        "System.Frequency": 23.976,
        "Camera.SlowAndQuickMotion.FrameRate": 48,
        "Camera.SlowAndQuickMotion.FrameRate.Denominator": 1,
        "Camera.SlowAndQuickMotion.Enabled": False,
        "Camera.Gain.ExposureIndex.Value": "800EI",
        "Camera.NDFilter.Value": {"cam": 1},
        "Camera.NDFilter.Mode": {"cam": "PresetClear"},
        "Camera.Shutter.Mode": "Angle",
        "Camera.Shutter.Angle.DisplayValue": "180.0",
        "Camera.Shutter.Speed.DisplayValue": "48.00",
        "Camera.WhiteBalance.ColorTemperature.Value": "5600",
        "Camera.WhiteBalance.ColorTemperature.Tint.Value": "0",
        "Camera.WhiteBalance.Mode": "ColorTempTint",
        "Camera.WhiteBalance.ColorTemperature.Type": "User",
        "Camera.WhiteBalance.ColorTemperature.EditMode": False,
        "P.System.Menu.FanControl": "0",
    }


LISTS = {
    "Camera.Gain.ExposureIndex.Value": ["500EI", "800EI", "1250EI"],
    "Camera.SlowAndQuickMotion.FrameRate": [24, 25, 48, 3333],
    "Camera.Shutter.Angle": ["180.0", "172.8", "90.0"],
    "Camera.Shutter.Speed": ["48.00", "50.00", "96.50"],
}


WB_KEY = "Camera.WhiteBalance.ColorTemperature."
WB_LISTS = {WB_KEY + "Value": [True, "", ["5600", "3200", "5600"]],
            WB_KEY + "Tint.Value": [True, "", ["0", "0", "0"]],
            WB_KEY + "Type": [True, "", ["User", "Preset", "User"]]}


class FakeVenice:
    def __init__(self, socket_auth=False):
        self.props, self.socket_auth = properties(), socket_auth
        self.sent, self.attempts = [], 0
        self.locked, self.ignored = set(), set()
        self.process_result = "Completed"
        self.after: list = []
        cam = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def authorized(self):
                header = self.headers.get("Authorization", "")
                if not header:
                    return False
                cam.attempts += 1
                f = {k: a or b for k, a, b in re.findall(r'(\w+)=(?:"([^"]*)"|([^\s,]+))', header)}
                md5 = lambda s: hashlib.md5(s.encode()).hexdigest()
                ha1, ha2 = md5(f"{USER}:{REALM}:{PASSWORD}"), md5(f"GET:{self.path}")
                return f.get("response") == md5(f"{ha1}:n1:{f.get('nc')}:{f.get('cnonce')}:auth:{ha2}")

            def reply(self, code, body=b"", headers=()):
                self.send_response(code)
                for k, v in headers:
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)
                self.close_connection = True

            def do_GET(self):
                challenge = [("WWW-Authenticate", f'Digest realm="{REALM}", nonce="n1", qop="auth", algorithm=MD5')]
                if self.path == "/linear":
                    if cam.socket_auth and not self.authorized():
                        return self.reply(401, headers=challenge)
                    self.send_response(101)
                    self.send_header("Upgrade", "websocket")
                    self.send_header("Connection", "Upgrade")
                    self.send_header("Sec-WebSocket-Accept", savona.accept_key(self.headers["Sec-WebSocket-Key"]))
                    self.end_headers()
                    self.close_connection = True
                    return cam.serve(self.connection)
                if not self.authorized():
                    return self.reply(401, headers=challenge)
                files = {"/cgi-bin/getsavonacred.cgi": ":".join(CHANNEL),
                         "/Common/javascript/View/FullMenu/WebMenu.js": MENU,
                         "/Common/javascript/Converter/FullMenuAutoGeneratedConverter.js": CONVERTER}
                if self.path in files:
                    return self.reply(200, files[self.path].encode())
                self.reply(404)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def serve(self, conn):
        ws = savona.WebSocket.__new__(savona.WebSocket)
        ws.sock, ws.buf, ws._parts = conn, b"", b""
        try:
            while True:
                (_, msgid, method, params), _ = savona.unpack(ws.receive(time.monotonic() + 30))
                error, result = self.handle(method, params)
                # un aviso intercalado no debe confundirse con la respuesta
                after, self.after = self.after, []
                for message in ([2, "Notify.Property.Value.Changed", [{}]], [1, msgid, error, result], *after):
                    conn.sendall(savona.frame(2, savona.pack(message), mask=False))
        except (OSError, ValueError):
            pass

    def handle(self, method, params):
        if method == "Alternate.Authentication.Basic":
            ok = (params[0]["username"], params[0]["password"]) == CHANNEL
            return (None, True) if ok else ([403, "Forbidden"], None)
        if method == "Property.GetValue":
            return None, {k: self.props[k] for k in params[0] if k in self.props}
        if method == "Property.GetStatus":
            return None, {k: "Locked" if k in self.locked else "Unlocked" for k in params[0]}
        if method == "Capability.GetValue":
            key = params[0][0]
            if key == WB_KEY + "Value":
                return None, WB_LISTS
            return (None, {key: [True, "", LISTS[key]]}) if key in LISTS else ([404, "no"], None)
        self.sent.append((method, params))
        if method == "Process.Execute.AutomaticAdjustment":
            extra = [[5001, "ErrID:101"]] if self.process_result == "ErrorOccurred" else []
            self.after = [[2, "Notify.Process." + self.process_result, ["Camera.WhiteBalance", 33, *extra]]]
            return None, {"Camera.WhiteBalance": 33}
        if method == "Property.SetValue":
            if WB_KEY + "Value" in params[0] or WB_KEY + "Tint.Value" in params[0]:
                # como la real: un cambio parcial de balance se admite pero no se aplica
                if not {WB_KEY + n for n in ("Value", "Tint.Value", "Type")} <= params[0].keys():
                    return None, True
            for k, v in params[0].items():
                if k not in self.ignored:
                    old = self.props.get(k)
                    if isinstance(old, dict):  # la real solo cambia las salidas que se le dicen
                        v = {**old, **v} if isinstance(v, dict) else {"cam": v}
                    self.props[k] = v
        if method == "Button.SendKeys" and params == [["Rec"]]:
            state = self.props["Clip.Mediabox.Status"]
            state["main"] = {"Standby": "Recording", "Recording": "Standby"}.get(state["main"], state["main"])
        return None, True

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def wb(temp, tint, kind):
    return {WB_KEY + "Value": temp, WB_KEY + "Tint.Value": tint, WB_KEY + "Type": kind, WB_KEY + "EditMode": False}


class SonyWebTests(unittest.TestCase):
    def make(self, password=PASSWORD, **kw):
        cam = FakeVenice(**kw)
        self.addCleanup(cam.close)
        protocol = load_protocol("sony_web")
        protocol["port"] = cam.port
        catalog = Catalog()
        config = CameraConfig("V", "venice2", "127.0.0.1", password=password, user=USER)
        got = {"values": {}, "options": {}}

        def emit(values=None, **extra):
            got["values"].update(values or {})
            got.update(extra)

        driver = SonyWebDriver(config, catalog.models["venice2"], emit, protocol=protocol)
        driver.CONFIRM = driver.REC_CONFIRM = 0.5
        self.addCleanup(driver.disconnect)
        return cam, driver, got

    def connected(self, **kw):
        cam, driver, got = self.make(**kw)
        driver.connect()
        return cam, driver, got

    def test_catalog_uses_this_driver_for_venice(self):
        self.assertEqual(Catalog().models["venice2"].driver, "sony_web")

    def test_reads_state_and_declared_choices(self):
        _, driver, got = self.connected()
        v = got["values"]
        self.assertEqual((v[Param.EI], v[Param.ND], v[Param.SHUTTER], v[Param.WB], v[Param.TINT]),
                         (800, "Clear", 180, 5600, 0))
        self.assertEqual((v[Param.FPS], v[Param.REC], v[Param.TIMECODE], v[Param.CLIP]),
                         (23.98, False, "01:02:03:04", "A001C003"))
        self.assertEqual((v[Param.MEDIA], v[Param.BATTERY]), (90, 27.5))
        self.assertEqual(got["options"][Param.EI], [500, 800, 1250])
        self.assertEqual(got["options"][Param.FPS], [24, 25, 48, 33.33])
        self.assertEqual(driver.unsupported(), {Param.TEMP})

    def test_socket_that_also_asks_for_digest(self):
        _, _, got = self.connected(socket_auth=True)
        self.assertEqual(got["values"][Param.EI], 800)

    def test_set_params_send_what_the_web_sends(self):
        cam, driver, got = self.connected()
        for param, value, body in (
                (Param.EI, 1250, {"Camera.Gain.ExposureIndex.Value": "1250EI"}),
                (Param.ND, "0.6", {"Camera.NDFilter.Mode": "Preset", "Camera.NDFilter.Value": 4}),
                (Param.SHUTTER, 172.8, {"Camera.Shutter.Mode": "Angle", "Camera.Shutter.Angle.DisplayValue": "172.8"}),
                (Param.FPS, 33.33, {"Camera.SlowAndQuickMotion.Enabled": True,
                                    "Camera.SlowAndQuickMotion.FrameRate": 3333,
                                    "Camera.SlowAndQuickMotion.FrameRate.Denominator": 100}),
                (Param.WB, 3200, wb("3200", "0", "Preset")),
                (Param.TINT, -5, wb("3200", "-5", "User"))):
            driver.set_param(param, value)
            self.assertEqual(cam.sent[-1], ("Property.SetValue", [body]))
            self.assertEqual(got["values"][param], value)

    def test_shutter_speed_mode(self):
        cam, driver, got = self.make()
        cam.props["Camera.Shutter.Mode"] = "Speed"
        driver.connect()
        self.assertEqual(got["values"][Param.SHUTTER], "1/48")
        self.assertEqual(format_value(Param.SHUTTER, "1/48"), "1/48")
        driver.set_param(Param.SHUTTER, "1/96.50")
        self.assertEqual(cam.sent[-1][1][0]["Camera.Shutter.Speed.DisplayValue"], "96.50")
        self.assertEqual([speed_wire(x) for x in ("48", "96.5", "50.00")], ["48.00", "96.50", "50.00"])

    def test_refusals_do_not_pretend_success(self):
        cam, driver, _ = self.connected()
        with self.assertRaises(CommandRejected):
            driver.set_param(Param.EI, 999)  # la cámara no lo ofrece
        with self.assertRaises(CommandRejected):
            driver.set_param(Param.WB, 90000)
        cam.locked.add("Camera.Gain.ExposureIndex.Value")
        with self.assertRaisesRegex(CommandRejected, "bloqueado"):
            driver.set_param(Param.EI, 1250)
        self.assertEqual(cam.sent, [])
        cam.ignored.add("Camera.NDFilter.Value")
        with self.assertRaisesRegex(CommandRejected, "no ha aplicado"):
            driver.set_param(Param.ND, "0.6")
        cam.props["Camera.WhiteBalance.Mode"] = "Preset"
        driver.poll()
        with self.assertRaisesRegex(CommandRejected, "temperatura"):
            driver.set_param(Param.WB, 4300)

    def test_record_presses_the_button_once(self):
        cam, driver, got = self.connected()
        press = ("Button.SendKeys", [["Rec"]])
        driver.record(True)
        driver.record(True)  # ya graba: no volver a pulsar (pararía)
        self.assertEqual(cam.sent, [press])
        self.assertTrue(got["values"][Param.REC])
        driver.record(False)
        self.assertEqual(cam.sent, [press, press])
        self.assertFalse(got["values"][Param.REC])
        cam.props["Clip.Mediabox.Status"]["main"] = "NoMedia"
        with self.assertRaisesRegex(CommandRejected, "tarjeta"):
            driver.record(True)
        self.assertEqual(len(cam.sent), 2)

    def test_menu_settings_and_action(self):
        cam, driver, got = self.connected()
        found = {s.name: s for s in driver.settings()}
        fan = found["P.System.Menu.FanControl"]
        self.assertEqual((fan.group, fan.label, fan.display()), ("Technical", "Fan Control", "Auto"))
        self.assertNotIn("P.System.Menu.ResetThing", found)
        driver.set_setting(fan.name, "4")
        self.assertEqual(cam.sent[-1], ("Property.SetValue", [{fan.name: "4"}]))
        driver.set_setting("slow_and_quick", True)
        self.assertTrue(cam.props["Camera.SlowAndQuickMotion.Enabled"])
        driver.run_action("awb")
        self.assertEqual(cam.sent[-1], ("Process.Execute.AutomaticAdjustment", [["Camera.WhiteBalance"]]))
        self.assertIn("completado", got["notice"])
        cam.process_result = "ErrorOccurred"
        driver.client.events.clear()
        with self.assertRaisesRegex(CommandRejected, "ErrID:101"):
            driver.run_action("awb")

    def test_wrong_password_is_tried_once(self):
        cam, driver, _ = self.make(password="mala")
        with self.assertRaises(AuthError):
            driver.connect()
        self.assertEqual(cam.attempts, 1)

    def test_channel_credentials_never_reach_the_log(self):
        _, driver, _ = self.connected()
        written = []
        driver.traffic.write = lambda *a: written.append(" ".join(map(str, a)))
        driver.disconnect()
        driver.connect()
        text = "\n".join(written)
        self.assertNotIn(CHANNEL[1], text)
        self.assertNotIn(PASSWORD, text)

    def test_short_network_cut_is_recovered(self):
        _, driver, got = self.connected()
        driver.client.ws.sock.close()
        driver.poll()  # falla y suelta el canal
        driver.poll()  # lo reabre
        self.assertEqual(got["values"][Param.EI], 800)
        self.assertIsNotNone(driver.client)


class TransportTests(unittest.TestCase):
    def test_messagepack_round_trip(self):
        message = [0, 70000, "Property.SetValue", [{"a": -1, "b": 3333, "c": "x" * 40, "d": [True, None, 1.5, -200]}]]
        data = savona.pack(message)
        self.assertEqual(savona.unpack(data), (message, len(data)))
        with self.assertRaises(savona.Incomplete):
            savona.unpack(data[:-1])
        self.assertEqual(savona.pack([1, "ab"]), b"\x92\x01\xa2ab")

    def test_menu_parser_ignores_code_it_does_not_understand(self):
        self.assertEqual(sony_menu.build("", "", "x", "y"), [])


if __name__ == "__main__":
    unittest.main()
