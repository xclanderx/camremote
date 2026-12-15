import json
import tempfile
import unittest
from pathlib import Path

from camremote.core.catalog import CameraConfig, CameraStore
from camremote.drivers.arri_meta import Meta
from camremote.ui.arri_menu import TOGGLES, _aliases, _toggle, load_menu


class MenuFiles(unittest.TestCase):
    def test_each_model_has_its_own_menu(self):
        menus = {m: load_menu(m) for m in ("alexa35", "alexa_mini_lf", "alexa_mini", "alexa_lf")}
        for model, menu in menus.items():
            self.assertTrue(menu, model)
            self.assertIn(menu["root"], menu["pages"], model)
            for pid, page in menu["pages"].items():
                for row in page["rows"]:
                    if row.get("target"):
                        self.assertIn(row["target"], menu["pages"], f"{model}:{pid}:{row['label']}")
        self.assertEqual(menus["alexa_lf"].get("style"), "classic")
        self.assertEqual(menus["alexa_mini"].get("style"), "mini")
        self.assertNotEqual(menus["alexa35"]["pages"], menus["alexa_mini_lf"]["pages"])

    def test_model_without_menu(self):
        self.assertIsNone(load_menu("venice2"))

    def test_aliases(self):
        self.assertIn("SensorFormat", _aliases("SensorFormatName"))
        self.assertIn("Foo", _aliases("FooRead"))


class _Session:
    def __init__(self, value):
        self.state = type("State", (), {"connected": True})()
        self.driver = type("Driver", (), {"vars": {name: {"value": value} for name in TOGGLES}})()


class IndirectToggles(unittest.TestCase):
    def test_plain_toggle_sends_the_opposite(self):
        state, changes = _toggle(_Session(False), {"var": "NetworkWLanIsOn"}, {"NetworkWLanIsOn_Set": None})
        self.assertFalse(state)
        self.assertEqual(changes, [("NetworkWLanIsOn_Set", True)])

    def test_inverted_toggle(self):
        # "pantalla táctil desbloqueada" escribe en "bloquear": para desbloqueada=True -> bloquear=True
        state, changes = _toggle(_Session(True), {"var": "IsMvfTouchUnlocked"}, {"MvfTouchLock": None})
        self.assertTrue(state)
        self.assertEqual(changes, [("MvfTouchLock", True)])

    def test_only_variables_the_camera_has(self):
        row = {"var": "ButtonsLensAllShallLock"}
        _, changes = _toggle(_Session(False), row, {"ButtonLensIrisShallLock": None})
        self.assertEqual([n for n, _ in changes], ["ButtonLensIrisShallLock"])
        self.assertIsNone(_toggle(_Session(False), row, {}))


class _Camera:
    """Cámara que solo declara algunas variables, con su `display` como el de la web."""
    def __init__(self, **values):
        self.vars = {k: {"value": v} for k, v in values.items()}

    def display(self, name):
        v = self.vars.get(name, {}).get("value")
        return v if isinstance(v, str) else None


def _sess(**values):
    return type("S", (), {"state": type("St", (), {"connected": True})(), "driver": _Camera(**values)})()


class RowsFollowTheCamera(unittest.TestCase):
    def test_toggle_the_camera_does_not_declare_is_deduced_from_its_targets(self):
        sess = _sess(MvfTouchLock=True, ButtonLensIrisShallLock=True, ButtonLensRETShallLock=False)
        state, changes = _toggle(sess, {"var": "IsMvfTouchUnlocked"}, {"MvfTouchLock": None})
        self.assertFalse(state)  # bloqueada -> no está desbloqueada
        self.assertEqual(changes, [("MvfTouchLock", False)])
        state, _ = _toggle(sess, {"var": "ButtonsLensAllShallLock"},
                           {"ButtonLensIrisShallLock": None, "ButtonLensRETShallLock": None})
        self.assertFalse(state)  # no todos bloqueados

    def test_hides_rows_whose_variable_the_camera_lacks(self):
        from camremote.ui.arri_menu import shown_rows, visible
        sess = _sess(EVFPeakingIsOn=True, SensorFormatName="x")
        page = {"rows": [{"label": "a", "var": "EVFPeakingIsOn"}, {"label": "b", "var": "SDI1PeakingIsOn"},
                         {"label": "c", "target": "p"}, {"label": "d", "var": "ButtonsLensAllShallLock"},
                         {"label": "e", "vars": ["LensName"]}]}
        self.assertEqual([r["label"] for r in shown_rows(sess, page)], ["a", "c", "e"])
        self.assertTrue(visible(sess, {"var": "SDI1PeakingIsOn", "target": "x"}))
        offline = type("S", (), {"state": type("St", (), {"connected": False})(), "driver": _Camera()})()
        self.assertEqual(len(shown_rows(offline, page)), 5)  # sin conexión se ve el árbol entero

    def test_text_built_from_several_variables(self):
        from camremote.ui.arri_menu import ArriMenu
        sess = _sess(LDAActiveVendor="Cooke", LDAActiveModel="S7/i", LDAActiveScaleClass="", LensName="")
        value = lambda row: ArriMenu._value(None, sess, row, {})[1]
        self.assertEqual(value({"vars": ["LDAActiveVendor", "LDAActiveModel", "LDAActiveScaleClass"]}), "Cooke S7/i")
        self.assertEqual(value({"vars": ["LensName", "LDAActiveModel"], "first": True}), "S7/i")
        self.assertEqual(value({"vars": ["LensName"]}), "")

    def test_lens_info_texts_match_the_web_of_a_camera_with_a_lens(self):
        from camremote.drivers.arri_web import ArriWebDriver
        d = ArriWebDriver.__new__(ArriWebDriver)
        d.vars = {k: {"value": v} for k, v in {
            "LensName": "Supreme Prime 85/T1.5", "LensSerialNumberString": "Z50098503", "LDAActiveVendor": "",
            "LDAActiveModel": "", "LDAActiveScaleClass": "", "LDSConverterDescrShort": "", "DiopterFilename": "",
            "FrontDiopterPowerValue": 0, "LDSZoomValue": 85000, "LDSFocusValueFeet": -1, "LDSIrisSubStops": 5}.items()}
        d.display = lambda name, real=d.display: "T 1.4" if name == "LDSIrisFullStops" else real(name)
        d._meta = None
        d.vars["LDSIrisFullStops"] = {"value": 3}
        got = {n: d._composite(n) for n in ("@LensType", "@Extender", "@Diopter", "@FocalLength", "@Focus", "@Iris")}
        self.assertEqual(got, {"@LensType": "/i lens", "@Extender": "-", "@Diopter": "-", "@FocalLength": "85.0mm",
                               "@Focus": "∞", "@Iris": "T 1.4 5/10"})
        d.vars["LDAActiveVendor"], d.vars["LDAActiveModel"] = {"value": "Cooke"}, {"value": "S7/i"}
        self.assertEqual(d._composite("@LensType"), "Cooke  S7/i")
        d.vars["LDSFocusValueFeet"] = {"value": 12}
        self.assertIsNone(d._composite("@Focus"))  # solo con valores que se han visto en la web
        for var in ("LensName", "LensSerialNumberString"):
            d.vars[var] = {"value": ""}
        self.assertIsNone(d._composite("@FocalLength"))  # sin objetivo no hay nada que enseñar

    def test_ptp_and_lens_info_rows_are_bound(self):
        rows = {(p["title"], r["label"]): r for p in load_menu("alexa35")["pages"].values() for r in p["rows"]}
        self.assertEqual(rows[("PTP", "Status")]["var"], "PTPStatus")
        self.assertEqual(rows[("Lens Info", "Model")]["vars"], ["LensName"])


class EnumTables(unittest.TestCase):
    def test_letter_list_and_spaced_definition(self):
        script = ('var t={A:1,Character:"ABC".split("")};'
                  'c.CameraIndex={name:"CameraIndex",value:"A",type:"Character"};'
                  'c.ProjectRate= {name:"ProjectRate",value:"24",type:"ProjectRate"};')
        meta = Meta.parse(script)
        self.assertEqual(meta.tables.get("Character"), ["A", "B", "C"])
        self.assertEqual(meta.types.get("ProjectRate"), "ProjectRate")


class Identity(unittest.TestCase):
    def test_letter_and_color_stay_out_of_the_camera_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = CameraStore(Path(tmp) / "cameras.json")
            store.save([CameraConfig("A-Cam", "alexa35", "10.0.0.2", letter="C", color="#2ECC71")])
            raw = json.loads(store.path.read_text(encoding="utf-8"))
            self.assertNotIn("letter", raw[0])
            self.assertNotIn("color", raw[0])
            cam = store.load()[0]
            self.assertEqual((cam.letter, cam.color), ("C", "#2ECC71"))


if __name__ == "__main__":
    unittest.main()
