import struct
import unittest

from camremote.core.catalog import CameraConfig, Catalog
from camremote.core.driver import CommandRejected
from camremote.core.params import Param
from camremote.drivers import create_driver
from camremote.drivers.sony_dpd import parse
from camremote.drivers.sony_ptp import SonyPtpDriver


def entry(code, kind, fmt, current, values=None, rng=None, state=1, extra=None):
    out = struct.pack("<HHBB", code, kind, 1, state) + struct.pack("<" + fmt, current) * 2
    if values is not None:
        out += struct.pack("<BH", 2, len(values)) + b"".join(struct.pack("<" + fmt, v) for v in values)
        if extra is not None:  # segunda lista de las cámaras recientes
            out += struct.pack("<H", len(extra)) + b"".join(struct.pack("<" + fmt, v) for v in extra)
    elif rng:
        out += struct.pack("<B", 1) + b"".join(struct.pack("<" + fmt, v) for v in rng)
    else:
        out += struct.pack("<B", 0)
    return out


class FakeCamera:
    camera_name = "ILME-FX3A"

    def __init__(self, card=True):
        self.card = card
        self.v = {0x5005: 32786, 0xD00E: 180000, 0xD022: 800, 0xD20F: 5500, 0xD21D: 0, 0xD21E: 800,
                  0xD286: 6, 0xD0D0: 6, 0xD248: 1, 0xD24A: 14742}

    def blob(self):
        v = self.v
        body = [
            entry(0x5005, 4, "H", v[0x5005], [2, 32786]),
            entry(0xD00E, 6, "I", v[0xD00E], [180000, 172800]),
            entry(0xD022, 4, "H", v[0xD022], [200, 800], extra=[200, 800, 1000]),
            entry(0xD20F, 4, "H", v[0xD20F], rng=(2500, 9900, 100)),
            entry(0xD21D, 2, "B", v[0xD21D]),
            entry(0xD21E, 6, "I", v[0xD21E], [800, 16777215], state=0),
            entry(0xD286, 2, "B", v[0xD286]),
            entry(0xD0D0, 2, "B", v[0xD0D0]),
            entry(0xD248, 2, "B", v[0xD248]),
            entry(0xD24A, 6, "I", v[0xD24A]),
        ]
        return struct.pack("<II", len(body), 0) + b"".join(body)

    def request(self, op, *params, data_out=None):
        if op == 37385:
            return self.blob()
        if op == 37381:
            self.v[params[0]] = int.from_bytes(data_out, "little")
        if op == 37383 and self.card:
            self.v[0xD21D] = 1 if data_out == struct.pack("<H", 2) else 0
        return b""

    def close(self):
        pass


def driver(card=True):
    model = Catalog().models["fx3"]
    d = create_driver(CameraConfig(id="1", name="FX3", model_id="fx3", host="127.0.0.1"), model)
    d.p = {**d.p, "timing": {"confirm_seconds": 0.05}}
    seen = {}
    d._emit = lambda **kw: seen.update(kw)
    d.ptp = FakeCamera(card)
    d._refresh()
    return d, seen


class SonyPtpTests(unittest.TestCase):
    def test_modelo_usa_el_driver(self):
        self.assertIsInstance(driver()[0], SonyPtpDriver)

    def test_lista_secundaria_y_lectura(self):
        d, seen = driver()
        self.assertEqual(parse(d.ptp.blob())[0xD022].values, [200, 800, 1000])
        self.assertEqual(seen["values"][Param.EI], 800)
        self.assertEqual(seen["values"][Param.SHUTTER], 180)
        self.assertEqual(seen["values"][Param.WB], 5500)
        self.assertEqual(seen["options"][Param.SHUTTER], [172.8, 180])

    def test_fps_y_tarjeta(self):
        d, seen = driver()
        self.assertEqual((seen["values"][Param.FPS], seen["values"][Param.MEDIA]), (25, 245))
        d.ptp.v.update({0xD286: 4, 0xD0D0: 4, 0xD248: 2})  # frecuencia sin comprobar y sin tarjeta
        d._refresh()
        self.assertEqual((seen["values"][Param.FPS], seen["values"][Param.MEDIA]), (None, None))

    def test_cambios(self):
        d, _ = driver()
        d.set_param(Param.EI, 1000)
        d.set_param(Param.SHUTTER, 172.8)
        d.set_param(Param.WB, 5640)
        self.assertEqual((d.ptp.v[0xD022], d.ptp.v[0xD00E], d.ptp.v[0xD20F]), (1000, 172800, 5600))
        with self.assertRaises(CommandRejected):
            d.set_param(Param.EI, 123)

    def test_kelvin_activa_el_modo(self):
        d, _ = driver()
        d.ptp.v[0x5005] = 2
        d._refresh()
        d.set_param(Param.WB, 3200)
        self.assertEqual((d.ptp.v[0x5005], d.ptp.v[0xD20F]), (32786, 3200))

    def test_grabar_y_parar(self):
        d, _ = driver()
        d.record(True)
        self.assertEqual(d.ptp.v[0xD21D], 1)
        d.record(False)
        self.assertEqual(d.ptp.v[0xD21D], 0)

    def test_sin_tarjeta_avisa(self):
        d, _ = driver(card=False)
        with self.assertRaisesRegex(CommandRejected, "tarjeta"):
            d.record(True)


if __name__ == "__main__":
    unittest.main()
