"""Funciones de la VENICE que no salen del menú simple: LUT, Base ISO, time code, Imager Mode y cadencia."""
import unittest
from unittest import mock

from camremote.core.driver import CommandRejected, Setting
from camremote.drivers import sony_extra, sony_menu, sony_preview, sony_rules, sony_web
from camremote.drivers.protocols import load_protocol
from camremote.drivers.sony_web import SonyWebDriver


def _list(ident, number, entries):
    attrs = "".join(f'new MenuAttr(0, "{n}", "RESID", {i}), new MenuAttr(1, "{v}", "INT", {i}),'
                    for i, v, n in entries)
    return (f'new MenuNode(2, "{ident}", {number}, [], [{attrs}], "", [], "", '
            '"SYSTEMFREQUENCY_OR_IMAGERMODE_SELECT", "", "", "", "PULLDOWN", 4, "x", "x", 14)')


MENU = 'var t = new MenuNode(0, "ROOT", 0, [%s, %s], [], "", [], "", "", "", "", "", "ROOT", 0, "r", "r", 14);' % (
    _list("L3_IMAGER_MODE", 16778403, [(13, 17, "8.6K 3:2 FF"), (14, 18, "8.6K 17:9 (FF)")]),
    _list("L3_SYSTEM_FRAME_RATE", 16778404, [(1, 6, "24"), (2, 4, "25")]))
CONST = """
Const.IMAGER_MODE_DISP_86K_3_2  = [ 8640, 5760, 'None', '3',  '2', false, '8.6K 3:2'  , 0, ''];
Const.IMAGER_MODE_DISP_86K_17_9 = [ 8640, 4556, 'None', '17', '9', false, '8.6K 17:9' , 0, ''];
"""
VF = "Output.Video.ViewFinder.LUT.Value"


def values(**extra):
    out = {"Video.Format.Width": {"main": 8640}, "Video.Format.Height": {"main": 5760},
           "Video.Format.AspectRatio.Width": {"main": 3.0}, "Video.Format.AspectRatio.Height": {"main": 2.0},
           "Video.Format.SurroundView": False, "System.Frequency": 25.0, "Camera.Gain.ISOValue": "ISO 3200",
           "P.System.Menu.TimecodeTcRunMode": "2", "Clip.Mediabox.Status": {"main": "Standby"},
           VF: {"vf": "s709", "hdmi": "Look", "monitor": "Look"}}
    out.update(extra)
    return out


LISTS = {"P.System.Menu.L3_IMAGER_MODE": ["13", "14"], "P.System.Menu.L3_SYSTEM_FRAME_RATE": ["1", "2"],
         VF + ".VF": ["Log", "s709"]}


def extra():
    out = sony_extra.Extra(load_protocol("sony_web")["extra"])
    out.load(lambda path: MENU if path == sony_extra.MENU_PATH else CONST)
    return out


class TestSonyExtra(unittest.TestCase):
    def test_reads_current_values_and_offers_only_listed_options(self):
        found = {s.name: s for s in extra().settings(values(), LISTS)}
        self.assertEqual(found["x:imager_mode"].display(), "8.6K 3:2 FF")
        self.assertEqual(found["x:project_rate"].display(), "25")
        self.assertEqual(found["x:base_iso"].value, "ISO 3200")
        self.assertEqual(found["x:tc_mode"].display(), "Preset F-Run (Ext-Lk)")
        self.assertEqual([v for _, v in found["x:lut_vf"].options], ["Log", "s709"])
        self.assertNotIn("x:lut_sdi12", found)  # la cámara no ha dado su lista

    def test_sends_what_the_camera_web_sends(self):
        x = extra()
        self.assertEqual(x.change("x:imager_mode", "14", values()).writes,
                         [{"P.System.Menu.SystemFrequencyOrImagerModeSelect": "16778403,18"}])
        self.assertEqual(x.change("x:project_rate", "1", values()).writes,
                         [{"P.System.Menu.SystemFrequencyOrImagerModeSelect": "16778404,6"}])
        self.assertEqual(x.change("x:lut_vf", "Log").writes, [{VF: {"vf": "Log"}}])
        self.assertEqual(x.change("x:tc_mode", "3").writes,
                         [{"P.System.Menu.TimecodeTcMode": "3"}, {"P.System.Menu.TimecodeTcRun": "1"}])

    def test_new_frame_rate_is_not_ready_while_the_camera_reboots(self):
        change = extra().change("x:project_rate", "1", values())
        ready = {"System.Frequency": 24.0, "Video.Format.Width": {"main": 8640},
                 "Clip.Mediabox.Status": {"main": "Standby"}}
        self.assertTrue(change.applied(values(**ready)))
        self.assertFalse(change.applied(values(**ready, **{}) | {"Video.Format.Width": {"main": 0}}))
        self.assertFalse(change.applied(values(**ready) | {"Clip.Mediabox.Status": {"main": "NoMedia"}}))

    def test_waits_until_the_change_is_stable_across_a_silence(self):
        driver = SonyWebDriver.__new__(SonyWebDriver)
        driver.client, driver.values = object(), {}
        driver.traffic = mock.Mock()
        answers = iter([{"a": 1}, OSError("sin respuesta")] + [{"a": 1}] * 20)
        clock = iter(float(n) for n in range(1000))

        def read(keys):
            answer = next(answers)
            if isinstance(answer, OSError):
                raise answer
            return answer

        with mock.patch.object(driver, "_read_supported", read), mock.patch.object(driver, "_publish", create=True), \
                mock.patch.object(driver, "_open_channel", lambda: setattr(driver, "client", object())), \
                mock.patch.object(driver, "disconnect", lambda: setattr(driver, "client", None)), \
                mock.patch.object(sony_web.time, "monotonic", lambda: next(clock)), \
                mock.patch.object(sony_web.time, "sleep"):
            self.assertTrue(driver._confirm_reconfigured(lambda: driver.values.get("a") == 1, ["a"], 100, 8))
        self.assertGreater(len(list(answers)), 0)
        driver.traffic.write.assert_called_once()

    def test_menu_screen_follows_the_camera_tree(self):
        def node(ident, kind, title, children="[]", func="", models="[]"):
            return (f'new MenuNode(1, "{ident}", 1, {children}, [], "", {models}, "", "{func}", "", "", "", "", '
                    f'{kind}, "{title}", "{title}", 15)')

        rows = "[%s, %s, %s]" % (node("L3_IMAGER_MODE", 4, "Imager Mode"),
                                 node("L3_FAN", 4, "Fan Control", func="NORMAL", models='["FAN",]'),
                                 node("L3_HIDDEN", 20, "Oculto"))
        pages = "[%s, %s]" % (node("L2_BASIC", 2, "Basic Setting", rows), node("L2_X__SETINH", 2, "Oculta", rows))
        menu = node("ROOT", 0, "Root", "[%s, %s]" % (node("L1_SHOOTING__SETINH", 1, "Shooting"),
                                                     node("L1_PROJECT", 1, "Project", pages)))
        converter = ("var savonaPrefix = 'P.';\nConverterManager.addCommandSender('FAN', function (cmd, items) { "
                     "var value = items[cmd]; var key = savonaPrefix + 'Fan'; SavonaClient.property.SetValue({}); });")
        tree = sony_menu.tree("var t = " + menu + ";", converter)
        setting = lambda name, group: Setting(name, name, group, "enum", "1", [("Uno", "1")])
        out = sony_menu.place(tree, [setting("P.Fan", "Project"), setting("x:imager_mode", "Project"),
                                     setting("x:look", "LUT / Look")], {"L3_IMAGER_MODE": "x:imager_mode"})
        self.assertEqual([(m["number"], m["title"]) for m in out], [(2, "Project"), (1, "Shooting")])
        self.assertEqual([(r["label"], r["setting"].name) for r in out[0]["pages"][0]["rows"]],
                         [("Imager Mode", "x:imager_mode"), ("Fan Control", "P.Fan")])
        self.assertEqual(out[1]["pages"][0]["rows"][0]["setting"].name, "x:look")


class TestSonyTimecode(unittest.TestCase):
    def driver(self, fps=25.0, mode="2", drop="1"):
        d = SonyWebDriver.__new__(SonyWebDriver)
        d.p = load_protocol("sony_web")
        spec = d.p["timecode_set"]
        d.values = {spec["set"]: "0", spec["mode"]: mode, spec["drop"]: drop, d.key("project_fps"): fps,
                    d.key("timecode"): {"main": "08:00:00:00"}, d.key("rec"): {"main": "Standby"}}
        d.traffic = mock.Mock()
        return d

    def test_info_reports_free_run_and_rate(self):
        info = self.driver().timecode_info()
        self.assertEqual((info["ready"], info["fps"], info["drop"]), (True, 25, False))
        self.assertFalse(self.driver(mode="1").timecode_info()["ready"])

    def test_one_byte_per_field_and_frame_rules(self):
        d = self.driver()
        self.assertEqual(d._tc_packed((1, 2, 3, 4), d.timecode_info()), 0x01020304)
        self.assertEqual(d._tc_packed((1, 0, 0, 40), d.timecode_info()) & 0xFF, 24)   # 25 fps: 0–24
        d = self.driver(fps=23.976)
        self.assertEqual(d._tc_packed((1, 0, 0, 13), d.timecode_info()) & 0xFF, 12)   # múltiplos de 4
        d = self.driver(fps=29.97, drop="0")
        self.assertTrue(d.timecode_info()["drop"])
        self.assertEqual(d._tc_packed((1, 1, 0, 0), d.timecode_info()) & 0xFF, 2)     # sin cuadros 00 y 01

    def test_sends_the_value_to_the_camera(self):
        d = self.driver()
        sent = []
        with mock.patch.object(d, "_read_supported", lambda keys: {}), mock.patch.object(d, "_write",
                                                                                     lambda body, what: sent.append(body)):
            d.prepare_timecode((1, 2, 3, 4))()
        self.assertEqual(sent, [{"P.System.Menu.Timecode": str(0x01020304)}])

    def test_switches_to_free_run_first(self):
        d = self.driver(mode="1")
        calls = []
        with mock.patch.object(d, "_read_supported", lambda keys: {}), mock.patch.object(
                d, "set_setting", lambda name, value: (calls.append((name, value)), d.values.update(
                    {d.p["timecode_set"]["mode"]: value}))), mock.patch.object(d, "_write"):
            d.prepare_timecode((1, 2, 3, 4))
        self.assertEqual(calls, [("x:tc_mode", "2")])

    def test_polling_feeds_the_clock_that_aligns_cameras(self):
        d = self.driver()
        d.client, d._failures, d._polls, d.known = object(), 0, 0, [d.key("timecode")]
        d.SLOW_EVERY = 10 ** 6
        d.disconnect = lambda: None
        seconds = iter([100.0, 101.2, 102.4])
        for _ in range(3):
            clock_now = next(seconds)
            d.values[d.key("timecode")] = {"main": "00:01:%02d:05" % int(clock_now - 40)}
            with mock.patch.object(d, "_read_supported", lambda keys: {}), mock.patch.object(d, "_publish", create=True), \
                    mock.patch.object(sony_web.time, "monotonic", lambda c=clock_now: c):
                d.poll()
        self.assertIsNotNone(d.tc_clock.offset)
        self.assertEqual(d.tc_clock.text(102.4), "00:01:62"[:0] + "00:02:02")

    def test_refuses_while_recording(self):
        d = self.driver()
        d.values[d.key("rec")] = {"main": "Recording"}
        with self.assertRaises(sony_web.CommandRejected):
            d.prepare_timecode((1, 2, 3, 4))


class TestSonyRules(unittest.TestCase):
    senders = {"CLIPNAMING_CAMERAID_TWO_DIGIT_ONOFF": "P.TwoDigit", "SW_AUDIO_MONITORCH": "P.Mon",
               "PAINT_CONTROL_ONOFF": "P.Paint", "USER_BOX_SELECT": "P.Box", "USER_BOX_2_SELECT": "P.Box2",
               "MARKER_USER_BOX_1_USER_FILE_SELECT": "P.File1"}

    def shown(self, item, notify, **values):
        return sony_rules.shown(item, notify, self.senders, {"P." + k: v for k, v in values.items()})

    def test_camera_id_has_one_or_two_digits(self):
        self.assertTrue(self.shown("L3_CAMERAID", "CAMID_SETTING", TwoDigit="0"))
        self.assertFalse(self.shown("L3_CAMERAID_TWO_DIGIT", "CAMID_SETTING", TwoDigit="0"))
        self.assertTrue(self.shown("L3_CAMERAID_TWO_DIGIT", "CAMID_SETTING", TwoDigit="1"))

    def test_unknown_state_keeps_the_row_visible(self):
        self.assertTrue(self.shown("L3_CAMERAID", "CAMID_SETTING"))
        self.assertTrue(self.shown("L3_PL_LENS_DATA_INPUT", "PULLDOWN"))

    def test_camera_property_hides_rows(self):
        flag = {"P.System.Menu.PlLensDataInput.Visiable": False}
        self.assertFalse(sony_rules.shown("L3_PL_LENS_DATA_INPUT", "PULLDOWN", self.senders, flag))

    def test_paint_control_rows_and_page(self):
        self.assertFalse(self.shown("L3_SDR_GAIN", "SDR_GAIN", Paint="0"))
        self.assertTrue(self.shown("L3_SDR_GAIN", "SDR_GAIN", Paint="1"))
        self.assertTrue(self.shown("L3_X", "REMOTE_CONTROL_ENABLE", Paint="0"))
        self.assertFalse(sony_rules.page_shown("L2_USER_GAMMA", "PAINT_MENU", self.senders, {"P.Paint": 0}))
        self.assertTrue(sony_rules.page_shown("L2_USER_GAMMA", "PAINT_MENU", self.senders, {"P.Paint": 1}))

    def test_user_frame_line_rows_follow_the_selection(self):
        self.assertTrue(self.shown("L3_USER_BOX_PRESET_ASPECT", "USER_BOX_1_PRESET", Box="1"))
        self.assertFalse(self.shown("L3_USER_BOX_PRESET_ASPECT", "USER_BOX_1_PRESET", Box="0"))
        self.assertFalse(self.shown("L3_USER_BOX_2_PRESET_ASPECT", "USER_BOX_2_PRESET", Box="1", Box2="0"))
        self.assertTrue(self.shown("L3_USER_BOX_USER_FILE_1_X", "USER_BOX_FRAME_LINE_FILE_SETTING", Box="2", File1="1"))
        self.assertFalse(self.shown("L3_USER_BOX_USER_FILE_2_X", "USER_BOX_FRAME_LINE_FILE_SETTING", Box="2", File1="1"))


class TestSonyPreview(unittest.TestCase):
    def test_list_shows_the_name_of_the_current_value(self):
        attrs = [[0, "Off"], [1, "0"], [0, "On"], [1, "1"]]
        row = {"preview": "PULLDOWN", "attrs": attrs, "props": ["p"]}
        self.assertEqual(sony_preview.text(row, {"p": "1"}), "On")
        self.assertIsNone(sony_preview.text(row, {"p": "9"}))

    def test_bar_value_unit_and_position(self):
        attrs = [[4, 0], [8, 0], [10, 100], [17, 3]]
        row = {"preview": "PROGRESSBAR", "attrs": attrs, "props": ["p"]}
        self.assertEqual(sony_preview.text(row, {"p": 41}), "41%")
        self.assertEqual(sony_preview.bar(row, {"p": 25})["spot"], 0.25)

    def test_decimals_and_sign(self):
        attrs = [[4, 1], [8, -99], [10, 99], [13, 1]]
        row = {"preview": "PROGRESSBAR", "attrs": attrs, "props": ["p"]}
        self.assertEqual(sony_preview.text(row, {"p": 15}), "+1.5")
        self.assertEqual(sony_preview.text(row, {"p": 0}), "±0.0")

    def test_camera_formats(self):
        self.assertEqual(sony_preview.text({"preview": "CAMERAID_SETTING", "props": ["p"]}, {"p": "65"}), "A")
        self.assertEqual(sony_preview.text({"preview": "REELNUM_SETTING", "props": ["p"]}, {"p": "17"}), "017")
        self.assertEqual(sony_preview.text({"preview": "TIMECODE_SETTING", "props": ["p"]}, {"p": 0x01020304}),
                         "01:02:03:04")
        self.assertEqual(sony_preview.text({"preview": "SYNC_SHIFT", "props": ["p"]}, {"p": "0"}), "0(0.000 μs)")

    def test_row_kinds(self):
        self.assertEqual(sony_preview.describe({"nav": True}, None, {})["kind"], "nav")
        self.assertEqual(sony_preview.describe({"type": 22}, None, {})["text"], "Run")
        self.assertEqual(sony_preview.describe({"type": 6, "preview": "PROGRESSBAR"}, None, {})["kind"], "bar")
        self.assertTrue(sony_preview.describe({"type": 16, "preview": "ASPECT_RATIO_PIXELS", "props": ["p"]}, None,
                                              {"p": "2.00:1"})["plain"])


if __name__ == "__main__":
    unittest.main()


class TestSonyPlayer(unittest.TestCase):
    def driver(self, status="Standby", total=3, position=2, speed=0.0, recording=None):
        d = SonyWebDriver.__new__(SonyWebDriver)
        d.p = load_protocol("sony_web")
        k = d.p["playback"]["keys"]
        d.values = {k["status"]: {"main": status}, k["speed"]: {"main": speed}, k["clip"]: {"main": "A017C005\x00"},
                    k["total"]: {"main": total}, k["position"]: {"main": position}, k["fps"]: {"main": "59.94"},
                    k["codec"]: {"main": "Unknown", "sub": "Unknown"}, k["width"]: {"main": 0}, k["height"]: {"main": 0},
                    k["bitrate"]: {"main": 100}, k["protected"]: {"main": False}, k["subclip"]: {"main": False},
                    k["flag"]: {"main": "ClipFlagNone"}, k["playable"]: {"selectClip": True},
                    k["storage"]: {"player": ["media.4"], "recorder": ["media.4"]},
                    k["write_protected"]: {"media.4": False},
                    d.key("rec"): {"main": recording or status}, d.key("timecode"): {"main": "15:22:30:10"}}
        d.traffic, d.client, d._publish = mock.Mock(), mock.Mock(), mock.Mock()
        d._read_supported = lambda keys: {}
        d._request = mock.Mock(return_value={})
        return d

    def test_screen_follows_the_camera(self):
        screen = self.driver().play_screen()
        self.assertEqual((screen["clip"], screen["number"], screen["total"], screen["fps"]), ("A017C005", "002", "003", "59.94"))
        self.assertEqual(screen["media"], {"type": "AXS", "slot": "A", "protect": False})
        self.assertEqual(screen["format"], "")  # formato desconocido: no se inventa

    def test_buttons_follow_playcontrol_rules(self):
        enabled = lambda s: {b["id"]: b["enabled"] for b in s["buttons"]}
        self.assertEqual(enabled(self.driver().play_screen()),
                         {"Rewind": False, "PlayPause": True, "Forward": False, "Prev": True, "Stop": False, "Next": True})
        self.assertTrue(all(enabled(self.driver("Playing", speed=1).play_screen()).values()))
        self.assertFalse(enabled(self.driver(total=0, position=0).play_screen())["PlayPause"])

    def test_status_icon_by_speed(self):
        from camremote.drivers import sony_play
        self.assertIsNone(sony_play.status_icon(False, 1, True))
        self.assertIn("pause_small", sony_play.status_icon(True, 0, True))
        self.assertIn("play_small", sony_play.status_icon(True, 1, True))
        self.assertIn("ffwd_x4_small", sony_play.status_icon(True, 4, True))
        self.assertIn("frev_x2_small", sony_play.status_icon(True, -2, True))

    def test_button_sends_the_key_of_the_camera(self):
        d = self.driver()
        d.run_action("Next")
        d._request.assert_called_once_with("Button.SendKeys", [["Next"]])
        d._request.reset_mock()
        d.run_action("PlayPause")
        d._request.assert_called_once_with("Button.SendKeys", [["Play"]])

    def test_disabled_button_and_recording_are_refused(self):
        with self.assertRaises(CommandRejected):
            self.driver().run_action("Rewind")  # en la lista de clips no vale
        with self.assertRaises(CommandRejected):
            self.driver("Recording").run_action("Next")

    def test_info_and_status_for_the_player_tab(self):
        d = self.driver()
        self.assertEqual(d.playback_status()["index"], 2)
        self.assertEqual(dict(d.info()[0][1])["Posición"], "002 / 003")
        self.assertEqual(len(d.playback_actions()), 6)
        self.assertIsNone(self.driver(total=0, position=0).playback_status())

