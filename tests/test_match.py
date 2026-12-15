"""Igualar cámaras y perfiles."""
import tempfile
import unittest
from pathlib import Path

from camremote.core import match
from camremote.core.catalog import CameraConfig
from camremote.core.driver import CameraState, Setting
from camremote.core.params import Param
from camremote.core.profiles import ProfileStore, dump, parse


class _Session:
    def __init__(self, cid, values, settings, options=None):
        self.config = CameraConfig(cid, "alexa35", "x", id=cid)
        self.state = CameraState(connected=True, values=values, options=options or {})
        self.driver = type("Driver", (), {"settings": lambda _: list(settings)})()


def rate(value, options=(("24p", 1), ("25p", 2))):
    return Setting("ProjectRate", "Project rate", "", "enum", value, list(options))


class Match(unittest.TestCase):
    def setUp(self):
        self.source = _Session("a", {Param.FPS: 25, Param.EI: 800},
                               [rate(2), Setting("BeepOnRecStart", "Beep", "", "bool", True),
                                Setting("NetworkDHCP", "DHCP", "", "bool", True, sensitive=True),
                                Setting("CameraIndex", "Index", "", "enum", 0, [("A", 0)])])

    def test_snapshot_skips_network_and_identity(self):
        keys = [i["key"] for i in match.snapshot(self.source)]
        self.assertEqual(keys, ["p:fps", "p:ei", "s:ProjectRate", "s:BeepOnRecStart"])

    def test_values_are_matched_by_text_and_rate_goes_first(self):
        # en la otra cámara «25p» es el número 7
        target = _Session("b", {Param.FPS: 24, Param.EI: 800},
                          [rate(1, (("24p", 1), ("25p", 7))), Setting("BeepOnRecStart", "Beep", "", "bool", True)])
        changes = match.plan(match.snapshot(self.source), [target])
        self.assertEqual([c.key for c in changes], ["s:ProjectRate", "s:BeepOnRecStart", "p:fps", "p:ei"])
        self.assertEqual(changes[0].value, 7)
        self.assertEqual([c.applicable for c in changes], [True, False, True, False])

    def test_what_cannot_be_copied_says_why(self):
        target = _Session("b", {Param.FPS: 24, Param.EI: 400}, [rate(1, (("24p", 1),))], {Param.EI: [400, 500]})
        problems = {c.key: c.problem for c in match.plan(match.snapshot(self.source), [target])}
        self.assertIn("25p", problems["s:ProjectRate"])
        self.assertIsNotNone(problems["s:BeepOnRecStart"])
        self.assertIsNotNone(problems["p:ei"])
        self.assertIsNone(problems["p:fps"])

    def test_a_profile_cannot_touch_the_network(self):
        item = {"key": "s:NetworkDHCP", "label": "DHCP", "kind": "bool", "value": False, "text": "No"}
        self.assertEqual(match.plan([item], [self.source]), [])

    def test_profiles_are_saved_and_broken_files_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ProfileStore(Path(tmp) / "profiles")
            self.assertEqual(store.list(), [])
            items = match.snapshot(self.source)
            store.save("Rodaje / día", "alexa35", "A", items)
            (store.folder / "roto.json").write_text("{", encoding="utf-8")
            profile, = store.list()
            self.assertEqual(profile["items"], items)
            self.assertTrue(store.exists("Rodaje / día"))
            store.delete(profile["name"])
            self.assertEqual(store.list(), [])

    def test_profile_files_travel_between_computers(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = ProfileStore(Path(tmp) / "a")
            data = dump(store.save("Dia", "alexa35", "A", match.snapshot(self.source)))
            other = ProfileStore(Path(tmp) / "b")
            self.assertEqual(other.add(data, "Dia.json")["name"], "Dia")
            self.assertEqual(other.add(data, "Dia.json")["name"], "Dia")  # el mismo no se duplica
            changed = data.replace(b'"camera": "A"', b'"camera": "B"')
            self.assertEqual(other.add(changed, "Dia.json")["name"], "Dia 2")
            self.assertEqual(len(other.list()), 2)

    def test_foreign_files_are_rejected(self):
        bad = (b"", b"[]", b'{"items": []}', b'{"items": [1]}',
               b'{"items": [{"key": "p:rec", "label": "x", "kind": "param", "value": 1, "text": "x"}]}',
               b'{"items": [{"key": "p:fps", "label": "x", "kind": "param", "value": "25", "text": "x"}]}')
        for data in bad:
            with self.assertRaises(ValueError, msg=data):
                parse(data)


if __name__ == "__main__":
    unittest.main()
