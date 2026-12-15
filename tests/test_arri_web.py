import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from camremote.core import traffic
from camremote.core.catalog import CameraConfig, Catalog
from camremote.core.driver import CameraSession, CommandRejected
from camremote.core.params import Param
from camremote.drivers import create_driver
from camremote.drivers.arri_web import ArriWebDriver, parse_rec_command, parse_type_table
from camremote.drivers.protocols import load_protocol

TYPES_JS = ('var d={Other:"X Y".split(" "),ExposureIndex:"EI_400 EI_800 EI_1600 EI_2560_LOW_NOISE".split(" "),'
            'NDFilter:["CLEAR","ZERO_POINT_SIX","ONE_POINT_TWO"],\nNDFilterExt:"CLEAR ZERO_THREE".split(" "),'
            'MajorState:"IDLE PLAYBACK REC STBY RECSTART RECSTOP".split(" "),FlipMode:["NONE","V","H"]},n={MajorState:{IDLE:0}};'
            'c.SensorImageFlip={name:"SensorImageFlip",value:"NONE",type:"FlipMode"};'
            'c.Hidden={name:"Hidden",value:"NONE",local:!0,type:"FlipMode"};b.en.ENUM_FlipMode_H="Horizontal";')
REC_JS = ('b=[];b.push("_stopId");a.push("Behavior_Remote");c.publishSysCmd("RecordingStop",b);'
          'function(){var a=[],b=[];b.push("_start-Id");a.push("Behavior_Remote");c.publishSysCmd("RecordingStart",b)}'
          ';b=[];b.push("_awbId");a.push("Behavior_Remote");c.publishSysCmd("AutoWB",\nb)')


class FakeAlexa:
    def __init__(self):
        self.vars = {
            "ExposureIndex": {"value": 1, "properties": [3, 3, 1, 3]},  # 1600 visible pero no habilitado
            "NDFilterPosition": {"value": 0},
            "FPSNominal": {"value": 24.0}, "FPSMin": {"value": 0.75}, "FPSMax": {"value": 60.0},
            "ShutterNominal": {"value": 172.8}, "ShutterNominalMin": {"value": 5.0},
            "ShutterNominalMax": {"value": 356.0},
            "WBCurrentKelvin": {"value": 5600.0, "min": 2000, "max": 11000},
            "WBCurrentColorComp": {"value": 0.0, "min": -16, "max": 16},
            "MajorState": {"value": 3},
            "TimecodeHours": {"value": 10}, "TimecodeMinutes": {"value": 2},
            "TimecodeSeconds": {"value": 3}, "TimecodeFrames": {"value": 4},
            "CardBIsSelected": {"value": False}, "ReelCountCardA": {"value": 7},
            "ClipNextCardA": {"value": 3}, "CardACapacityRemain_Raw": {"value": 3600},
            "Bat1LevelVolt": {"value": 14.52},
            "SensorImageFlip": {"value": 0, "type": "enumint", "readonly": 0, "properties": [3, 3, 3]},
            "Hidden": {"value": 0, "type": "enumint", "readonly": 0},
            "AudioHeadphoneVolume": {"value": 5.0, "type": "float", "min": 1, "max": 30, "readonly": 0},
            "NetworkDHCP": {"value": False, "type": "bool", "readonly": 0},
            "NetworkPassword": {"value": "secreto", "type": "string", "readonly": 0},
            "SerialNumber": {"value": 5, "type": "int", "readonly": 1},
        }
        self.license = "OK"
        self.posts = []
        self.reject = False
        self.ignored = set()
        self.changed = set()
        self.ignore_rec = False
        self.fail_updates = 0
        self.wait_result = 1
        cam = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def reply(self, body):
                data = (body if isinstance(body, str) else json.dumps(body)).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                path = self.path.split("?")[0]
                if path == "/license.cgi":
                    self.reply(cam.license)
                elif path == "/all.cgi":
                    self.reply({"id": 5, "variables": cam.vars})
                elif path == "/wait.cgi":
                    self.reply({"result": cam.wait_result, "error": "Operation started."})
                elif path == "/js/controllers/Behavior_UserButtons-dg.min.js":
                    self.reply("")
                elif path == "/update.cgi" and cam.fail_updates:
                    cam.fail_updates -= 1
                    self.close_connection = True
                elif path == "/update.cgi":
                    changed, cam.changed = cam.changed | {"MajorState"}, set()
                    self.reply({"variables": {n: cam.vars[n] for n in changed}})
                elif path == "/js/all-dg.min.js":
                    self.reply(TYPES_JS)
                elif path == "/js/controllers/Behavior_Remote-dg.min.js":
                    self.reply(REC_JS)
                else:
                    self.send_error(404)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                cam.posts.append((self.path, body))
                if self.path == "/set.cgi":
                    if cam.reject:
                        return self.reply({"result": -5})
                    for k, v in body.items():
                        if k not in cam.ignored:
                            cam.vars[k]["value"] = v
                            cam.changed.add(k)
                    self.reply({"result": 1})
                else:
                    if not cam.ignore_rec and body["command"] != "_awbId":
                        cam.vars["MajorState"] = {"value": 2 if body["command"] == "_start-Id" else 3}
                    self.reply({"result": 8})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class ArriWebTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        old, traffic.LOG_DIR = traffic.LOG_DIR, Path(tmp.name)
        self.addCleanup(setattr, traffic, "LOG_DIR", old)
        self.cam = FakeAlexa()
        self.addCleanup(self.cam.close)
        self.state = {}

    def driver(self):
        protocol = load_protocol("arri_web")
        protocol["port"] = self.cam.port

        def emit(values=None, **kw):
            self.state.setdefault("values", {}).update(values or {})
            self.state.update(kw)

        return ArriWebDriver(CameraConfig(name="A", model_id="alexa35", host="127.0.0.1"),
                             Catalog().models["alexa35"], emit, protocol)

    def test_parsers(self):
        self.assertEqual(parse_type_table(TYPES_JS, "MajorState", ["STBY", "REC"])[2], "REC")
        self.assertIsNone(parse_type_table(TYPES_JS, "MajorState", ["NOPE"]))
        self.assertEqual(parse_rec_command(REC_JS, "RecordingStart"), "_start-Id")
        self.assertEqual(parse_rec_command(REC_JS, "RecordingStop"), "_stopId")
        self.assertIsNone(parse_rec_command("nada", "RecordingStart"))

    def test_parse_playback_commands(self):
        from camremote.drivers.arri_meta import parse_playback
        script = (
            'b.push("_PrepId123456");b.push("PlaybackMediumSelected_Local");a.push("x");'
            'e.publishSysCmd("PlayBackPrepare",b);'
            'b.push("_GoId1234567");a.push("Behavior_Playback");e.publishSysCmd("PlayBackGo",b);'
            'b.push("_StopId12345");a.push("Behavior_Playback");e.publishSysCmd("PlayBackStop",b);'
            'b.push("_EndId123456");a.push("Behavior_Playback");e.publishSysCmd("PlayBackEnd",b);'
            'b.push("_PrevId12345");a.push(-1);a.push("Behavior_Playback");e.publishSysCmd("PlayBackSkipClip",b);'
            'b.push("_NextId12345");a.push(1);a.push("Behavior_Playback");e.publishSysCmd("PlayBackSkipClip",b);')
        self.assertEqual(parse_playback(script), {
            "Prepare": "_PrepId123456", "Go": "_GoId1234567", "Stop": "_StopId12345", "End": "_EndId123456",
            "Prev": "_PrevId12345", "Next": "_NextId12345"})
        self.assertEqual(parse_playback("nada"), {})
        self.assertNotIn("Go", parse_playback(script + 'b.push("_OtherId1234");e.publishSysCmd("PlayBackGo",b);'))

    def test_default_catalog_uses_web_driver(self):
        cfg = CameraConfig(name="A", model_id="alexa35", host="x")
        self.assertIsInstance(create_driver(cfg, Catalog().models["alexa35"]), ArriWebDriver)

    def test_info_shows_only_what_the_camera_declares(self):
        self.cam.vars.update({
            "CameraID": {"value": "1F3D", "type": "string"},
            "CardBSerialNumber": {"value": "27312897", "type": "string"},
            "CardAModelInfo": {"value": "", "type": "string"},
            "MetadataScene": {"value": " 12A ", "type": "string"},
            "ClipTableCardB": {"value": [[1] * 16 + ["A_0001C001_x.mxf", "Look.ALF4"],
                                         [1] * 16 + ["A_0001C002_x.mxf"]]},
        })
        d = self.driver()
        d.connect()
        info = dict(d.info())
        self.assertEqual(info["Cámara"], [("ID de cámara", "1F3D")])
        self.assertEqual(info["Tarjeta B"], [("N.º de serie", "27312897")])
        self.assertNotIn("Tarjeta A", info)
        self.assertEqual(info["Metadatos"], [("Escena", "12A")])
        self.assertEqual(info["Clips de la tarjeta B (2)"],
                         [("2", "A_0001C002_x.mxf"), ("1", "A_0001C001_x.mxf")])

    def test_reads_status(self):
        d = self.driver()
        d.connect()
        v = self.state["values"]
        self.assertEqual(v[Param.EI], 800)
        self.assertEqual(v[Param.ND], "Clear")
        self.assertEqual(v[Param.FPS], 24)
        self.assertEqual(v[Param.SHUTTER], 172.8)
        self.assertEqual(v[Param.TIMECODE], "10:02:03:04")
        self.assertEqual(v[Param.CLIP], "R0007 C003")
        self.assertEqual(v[Param.MEDIA], 60)
        self.assertEqual(v[Param.BATTERY], 14.5)
        self.assertFalse(v[Param.REC])
        self.assertEqual(self.state["options"][Param.EI], [400, 800, "2560 LN"])
        self.assertNotIn(60 + 40, self.state["options"][Param.FPS])
        self.assertEqual(d.unsupported(), {Param.TEMP})
        self.assertEqual(self.cam.posts, [], "conectar no debe enviar órdenes")

    def test_clip_name_and_sensor_temperature_like_the_real_camera(self):
        row = [0] * 16 + ["A_0001C007_261204_155127_a1F3D.mxf", "Default.ALF4"]
        self.cam.vars.update({"ClipTableCardA": {"value": [row]}, "ClipLastRecIndexCardA": {"value": 0},
                              "SensorTemperatureCelsius": {"value": 40.0123}})
        d = self.driver()
        d.connect()
        self.assertEqual(self.state["values"][Param.CLIP], "A_0001C007")
        self.assertEqual(self.state["values"][Param.TEMP], 40)
        self.assertEqual(d.unsupported(), set())

    def test_clip_name_column_differs_between_models(self):
        """Mini LF: la fila tiene 15 columnas y el nombre está en la 14 (ALEXA 35: la 16)."""
        row = [0] * 14 + ["A001C001_261209_RPAY.mxf"]
        self.cam.vars.update({"ClipTableCardB": {"value": [row]}, "ClipLastRecIndexCardB": {"value": 0},
                              "CardBIsSelected": {"value": True}})
        d = self.driver()
        d.connect()
        self.assertEqual(d._name_col([row]), 14)
        self.assertEqual(self.state["values"][Param.CLIP], "A001C001_261209_RPAY")
        self.assertEqual(d.info()[-1][1][0], ("1", "A001C001_261209_RPAY.mxf"))

    def test_negative_final_result_is_a_rejection(self):
        """La Mini LF contesta -1009 a la pre-grabación cuando no está disponible: debe verse como fallo."""
        d = self.driver()
        d.connect()
        self.cam.wait_result = -1009
        with self.assertRaisesRegex(CommandRejected, "-1009"):
            d._call("_cualquiera", "Activar pre-grabación")
        self.cam.wait_result = -1019  # «ya existe»: informativo, no es un fallo
        d._call("_cualquiera", "Copiar")

    def test_set_sends_wire_values(self):
        d = self.driver()
        d.connect()
        d.set_param(Param.EI, "2560 LN")
        d.set_param(Param.ND, "1.2")
        d.set_param(Param.WB, 3200)
        self.assertEqual([b for _, b in self.cam.posts],
                         [{"ExposureIndex": 3}, {"NDFilterPosition": 2}, {"WBCurrentKelvin": 3200}])
        self.assertEqual(self.state["values"][Param.ND], "1.2")

    def test_invalid_values_are_not_sent(self):
        d = self.driver()
        d.connect()
        for param, value in ((Param.EI, 1600), (Param.EI, 123), (Param.FPS, 500), (Param.WB, "x")):
            with self.assertRaises(CommandRejected):
                d.set_param(param, value)
        self.assertEqual(self.cam.posts, [])

    def test_accepted_but_not_applied_is_reported(self):
        d = self.driver()
        d.CONFIRM = 0.4
        d.connect()
        self.cam.ignored.add("ExposureIndex")
        with self.assertRaisesRegex(CommandRejected, "no ha aplicado"):
            d.set_param(Param.EI, 400)
        self.assertEqual(self.state["values"][Param.EI], 800)

    def test_camera_rejection(self):
        d = self.driver()
        d.connect()
        self.cam.reject = True
        with self.assertRaises(CommandRejected):
            d.set_param(Param.EI, 400)
        self.assertEqual(self.state["values"][Param.EI], 800)

    def test_record(self):
        d = self.driver()
        d.connect()
        d.record(True)
        d.poll()
        self.assertTrue(self.state["values"][Param.REC])
        d.record(False)
        d.poll()
        self.assertFalse(self.state["values"][Param.REC])
        self.assertEqual(self.cam.posts[0], ("/call.cgi", {"command": "_start-Id", "set": {}}))
        self.assertEqual(self.cam.posts[1], ("/call.cgi", {"command": "_stopId", "set": {}}))

    def test_stop_when_not_recording_sends_nothing(self):
        d = self.driver()
        d.connect()
        d.record(False)
        self.assertEqual(self.cam.posts, [], "la cámara rechaza STOP sin grabar (-1012): no se debe enviar")

    def test_model_can_hide_actions_it_does_not_have(self):
        """La Mini LF no tiene pre-grabación aunque su script web mencione la orden."""
        from unittest import mock
        mini = Catalog().models["alexa_mini_lf"]
        self.assertEqual(mini.options["no_actions"], ["PreRecActivate", "PreRecCancel"])
        with mock.patch("camremote.drivers.arri_web.arri_meta.parse_command", return_value="_id"):
            normal = self.driver()  # ALEXA 35: la web declara todas las órdenes
            normal.connect()
            self.assertIn("PreRecActivate", normal.actions())
            d = self.driver()
            d.model = mini
            d.connect()
        self.assertNotIn("PreRecActivate", d.actions())
        self.assertNotIn("PreRecCancel", d.actions())
        self.assertIn("AutoWB", d.actions())

    def test_record_not_started_is_reported(self):
        self.cam.ignore_rec = True
        self.cam.vars["CardACapacityRemain_Raw"] = {"value": 0}
        d = self.driver()
        d.REC_CONFIRM = 0.3
        d.connect()
        with self.assertRaisesRegex(CommandRejected, "tarjeta"):
            d.record(True)

    def test_all_settings(self):
        d = self.driver()
        d.connect()
        found = {s.name: s for s in d.settings()}
        self.assertEqual(sorted(found), ["AudioHeadphoneVolume", "NetworkDHCP", "SensorImageFlip"])
        self.assertEqual(found["SensorImageFlip"].options, [("NONE", 0), ("V", 1), ("Horizontal", 2)])
        self.assertTrue(found["NetworkDHCP"].sensitive)
        d.set_setting("SensorImageFlip", 2)
        d.set_setting("AudioHeadphoneVolume", 7)
        for name, bad in (("AudioHeadphoneVolume", 99), ("SensorImageFlip", 9), ("NetworkDHCP", 1)):
            with self.assertRaises(CommandRejected):
                d.set_setting(name, bad)
        self.assertEqual([b for _, b in self.cam.posts], [{"SensorImageFlip": 2}, {"AudioHeadphoneVolume": 7}])

    def test_actions(self):
        d = self.driver()
        d.connect()
        self.assertEqual(list(d.actions()), ["AutoWB"])
        d.run_action("AutoWB")
        self.assertEqual(self.cam.posts, [("/call.cgi", {"command": "_awbId", "set": {}})])
        self.assertIn("orden enviada", self.state["notice"])

    def test_short_network_cut_keeps_connection(self):
        d = self.driver()
        d.connect()
        self.cam.fail_updates = 1
        d.poll()
        d.poll()

    def test_missing_variable_is_unsupported(self):
        del self.cam.vars["NDFilterPosition"]
        d = self.driver()
        d.connect()
        self.assertIn(Param.ND, d.unsupported())

    def test_no_license(self):
        self.cam.license = "NoLicense"
        with self.assertRaisesRegex(ConnectionError, "licencia"):
            self.driver().connect()

    def test_session_survives_rejection(self):
        d = self.driver()
        sess = CameraSession(d, lambda s: None)
        sess.start()
        self.addCleanup(sess.stop)

        def wait(cond):
            end = time.time() + 8
            while not cond() and time.time() < end:
                time.sleep(0.05)
            self.assertTrue(cond())

        wait(lambda: sess.state.connected)
        sess.set(Param.FPS, 500)
        wait(lambda: sess.state.error and "rango" in sess.state.error)
        self.assertTrue(sess.state.connected)
        sess.set(Param.EI, 400)
        wait(lambda: sess.state.values.get(Param.EI) == 400)


if __name__ == "__main__":
    unittest.main()
