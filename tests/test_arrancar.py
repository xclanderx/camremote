import sys
import unittest
from unittest import mock

import arrancar


class Arranque(unittest.TestCase):
    def test_requirements_are_pinned(self):
        self.assertEqual(set(arrancar.requirements()), {"flet", "flet-desktop"})

    def test_installs_only_when_missing(self):
        with mock.patch.object(arrancar, "install", return_value="nuevo") as install:
            with mock.patch.object(arrancar, "ready", return_value=True):
                self.assertEqual(arrancar.interpreter(), sys.executable)
            install.assert_not_called()
            with mock.patch.object(arrancar, "ready", return_value=False):
                self.assertEqual(arrancar.interpreter(), "nuevo")

    def test_this_interpreter_is_ready(self):
        self.assertTrue(arrancar.ready(sys.executable))


if __name__ == "__main__":
    unittest.main()
