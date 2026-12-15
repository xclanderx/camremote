"""Modelo exacto en la búsqueda de red."""
import unittest

from camremote.core import discovery


def declared(kind=None, ei_max=None) -> dict:
    out = {}
    if kind is not None:
        out["SystemCameraType"] = {"value": kind}
    if ei_max is not None:
        out["ExposureIndex"] = {"max": ei_max}
    return out


class ArriModel(unittest.TestCase):
    def test_models_the_camera_declares(self):
        self.assertEqual(discovery.arri_model(declared(2, 13)), ("alexa_mini", "ALEXA Mini"))
        self.assertEqual(discovery.arri_model(declared(3, 13)), ("alexa_mini_lf", "ALEXA Mini LF"))
        self.assertEqual(discovery.arri_model(declared(1, 13)), (None, "AMIRA"))
        self.assertEqual(discovery.arri_model(declared(None, 19)), ("alexa35", "ALEXA 35"))
        self.assertEqual(discovery.arri_model(declared(3, 19)), ("alexa35", "ALEXA 35"))

    def test_nothing_is_guessed(self):
        for variables in ({}, declared(4, 13), declared(0), {"SystemCameraType": "3"}):
            self.assertEqual(discovery.arri_model(variables), (None, ""))


if __name__ == "__main__":
    unittest.main()
