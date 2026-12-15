"""Detección con IP fijas: ceros a la izquierda, segunda pasada y cámaras con dos direcciones."""
import socket
import tempfile
import unittest
from pathlib import Path

from camremote.core import discovery
from camremote.core.catalog import CameraConfig, CameraStore, normalize_ip


class Network(unittest.TestCase):
    def test_leading_zeros(self):
        self.assertEqual(normalize_ip(" 192.168.000.102 "), "192.168.0.102")
        self.assertEqual(CameraConfig("a", "alexa35", "192.168.000.011").host, "192.168.0.11")
        self.assertEqual(normalize_ip("camara.local"), "camara.local")
        self.assertEqual(normalize_ip("sim"), "sim")
        self.assertEqual(discovery.parse_subnets("192.168.000.0/24"), ["192.168.0"])

    def test_double_address_of_one_camera(self):
        table = {"192.168.0.11": "aa", "192.168.0.101": "aa", "192.168.0.100": "bb",
                 "192.168.0.2": "cc", "192.168.0.3": "cc", "192.168.0.4": "cc", "192.168.9.9": "bb"}
        self.assertEqual(discovery.double_addresses(table, ["192.168.0"]), [["192.168.0.11", "192.168.0.101"]])

    def test_second_pass_asks_the_silent_and_the_unclear(self):
        found = {"192.168.0.100": discovery.Device("192.168.0.100", "arri", "alexa35", ports={80}),
                 "192.168.0.102": discovery.Device("192.168.0.102", ports={80})}
        table = {"192.168.0.100": "a", "192.168.0.101": "b", "192.168.0.102": "c", "192.168.0.10": "d",
                 "10.0.0.1": "e"}
        self.assertEqual(discovery.second_pass(found, table, ["192.168.0"], {"192.168.0.10"}),
                         ["192.168.0.101", "192.168.0.102"])

    def test_web_that_never_answers_is_flagged(self):
        with socket.create_server(("127.0.0.1", 0)) as server:  # acepta la conexión y no dice nada
            port = server.getsockname()[1]
            dev = discovery.probe_host("127.0.0.1", ports=(port,), timeout=0.5)
        self.assertTrue(dev.mute)
        self.assertFalse(dev.is_camera)

    def test_camera_followed_by_network_card(self):
        cams = [CameraConfig("movida", "alexa35", "192.168.0.101", mac="aa"),
                CameraConfig("quieta", "alexa35", "192.168.0.22", mac="bb"),
                CameraConfig("apagada", "alexa35", "192.168.0.23", mac="cc"),
                CameraConfig("sin tarjeta", "alexa35", "192.168.0.30"),
                CameraConfig("dos direcciones", "alexa35", "192.168.0.40", mac="dd")]
        alive = {"192.168.0.21": "aa", "192.168.0.101": "zz", "192.168.0.22": "bb",
                 "192.168.0.41": "dd", "192.168.0.42": "dd"}
        self.assertEqual([(c.name, ip) for c, ip in discovery.moved(cams, alive)], [("movida", "192.168.0.21")])

    def test_network_card_is_saved_apart(self):
        with tempfile.TemporaryDirectory() as folder:
            store = CameraStore(Path(folder) / "cameras.json")
            store.save([CameraConfig("a", "alexa35", "192.168.0.22", mac="c0:ee:40:00:00:01")])
            self.assertNotIn("mac", store.path.read_text(encoding="utf-8"))  # versiones anteriores
            self.assertEqual(store.load()[0].mac, "c0:ee:40:00:00:01")


if __name__ == "__main__":
    unittest.main()
