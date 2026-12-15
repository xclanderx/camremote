import socket
import unittest

from camremote.core.catalog import Catalog, CameraConfig
from camremote.core.discovery import identify
from camremote.core.driver import NotSupported
from camremote.core.params import Param
from camremote.drivers import create_driver


class UnverifiedBrandsTests(unittest.TestCase):
    def setUp(self):
        self.catalog = Catalog()

    def test_new_brands_and_models_exist_without_invented_values(self):
        for brand in ("red", "canon"):
            models = self.catalog.models_for(brand)
            self.assertTrue(models, brand)
            for m in models:
                self.assertEqual(m.driver, "unverified")
                for key in ("fps", "shutter", "ei", "nd", "wb", "tint"):
                    self.assertNotIn(key, m.options)
        # Pixboom Spark ya tiene driver propio, verificado contra una cámara real
        self.assertEqual([m.driver for m in self.catalog.models_for("pixboom")], ["pixboom_web"])

    def test_driver_reaches_camera_but_sends_nothing(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        try:
            model = self.catalog.models["red_komodo"]
            cfg = CameraConfig("RED", model.id, "127.0.0.1")
            model.options["probe_ports"] = [port]
            d = create_driver(cfg, model)
            d.connect()
            self.assertIn("sin verificar", d.connected_status)
            self.assertEqual(d.unsupported(), set(Param))
            with self.assertRaises(NotSupported):
                d.record(True)
            with self.assertRaises(NotSupported):
                d.set_param(Param.EI, 800)
        finally:
            srv.close()

    def test_unreachable_raises(self):
        s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
        model = self.catalog.models["canon_c70"]
        model.options["probe_ports"] = [port]
        d = create_driver(CameraConfig("C", model.id, "127.0.0.1"), model)
        d.TIMEOUT = 0.5
        with self.assertRaises(TimeoutError):
            d.connect()

    def test_identify(self):
        self.assertEqual(identify("RED KOMODO-X web"), ("red", "red_komodo_x"))
        self.assertEqual(identify("Canon EOS C300 Mark III"), ("canon", "canon_c300_3"))
        self.assertEqual(identify("Canon PIXMA printer"), (None, None))
        self.assertEqual(identify("movistar router red wifi"), (None, None))


if __name__ == "__main__":
    unittest.main()
