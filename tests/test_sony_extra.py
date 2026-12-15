"""Funciones de la VENICE que no salen del menú simple: LUT, Base ISO, time code, Imager Mode y cadencia."""
import unittest
from unittest import mock

from camremote.core.driver import Setting
from camremote.drivers import sony_extra, sony_menu, sony_web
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
        self.assertEqual([(m["number"], m["title"]) for m in out], [(1, "Shooting"), (2, "Project")])
        self.assertEqual([(r["label"], r["setting"].name) for r in out[1]["pages"][0]["rows"]],
                         [("Imager Mode", "x:imager_mode"), ("Fan Control", "P.Fan")])
        self.assertEqual(out[0]["pages"][0]["rows"][0]["setting"].name, "x:look")


if __name__ == "__main__":
    unittest.main()
