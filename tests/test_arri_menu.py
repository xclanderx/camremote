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
