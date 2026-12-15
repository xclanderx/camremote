import unittest

from camremote.core.catalog import CameraConfig, Catalog
from camremote.drivers import create_driver


class SimulatorModelsTests(unittest.TestCase):
    def test_every_model_can_be_simulated(self):
        """Una cámara simulada de cualquier modelo (también sin lista de FPS) no puede tumbar el arranque."""
        catalog = Catalog()
        for model in catalog.models.values():
            with self.subTest(model=model.id):
                driver = create_driver(CameraConfig(name="x", model_id=model.id, host="sim", simulate=True), model)
                driver.poll()


if __name__ == "__main__":
    unittest.main()
