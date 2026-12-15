import unittest

from camremote.core.params import Param
from camremote.ui.screen import SKINS, value_size


class ScreenTests(unittest.TestCase):
    def test_values_fit_their_cells(self):
        for skin in SKINS.values():
            for row in (skin.top, skin.bottom):
                for width in (330, 400, 640, 900, 1600):
                    for p in row:
                        size = value_size(p, row, width)
                        self.assertTrue(13 <= size <= 40)
        arri = SKINS["arri"]
        self.assertLess(value_size(Param.WB, arri.bottom, 420), value_size(Param.WB, arri.bottom, 900))


if __name__ == "__main__":
    unittest.main()
