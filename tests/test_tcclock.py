"""Las tarjetas deben enseñar el mismo segundo cuando las cámaras marcan lo mismo."""
import random
import unittest

from camremote.core.tcclock import TimecodeClock, aligned_texts

START = 45_000.3  # time code de la cámara cuando el reloj del equipo marca 0


def read(clock, instant, rtt, start=START):
    clock.observe(int(start + instant + rtt / 2) % 86400, instant, instant + rtt)


class Clock(unittest.TestCase):
    def test_cameras_read_at_different_moments_agree(self):
        rng = random.Random(7)
        clocks = [TimecodeClock() for _ in range(3)]
        times = [0.0, 0.33, 0.71]  # cada una se lee en su momento
        for _ in range(60):
            for i, clock in enumerate(clocks):
                times[i] += rng.uniform(0.7, 1.1)
                read(clock, times[i], rng.uniform(0.02, 0.2))
        for clock in clocks:
            self.assertAlmostEqual(clock.seconds(100.0), (START + 100.0) % 86400, delta=0.15)

    def test_a_slow_answer_after_stop_does_not_move_it(self):
        clock = TimecodeClock()
        for n in range(30):
            read(clock, n * 0.87, 0.03)
        before = clock.seconds(40.0)
        read(clock, 30.0, 1.4)  # la cámara tarda en contestar mientras cierra el clip
        self.assertAlmostEqual(clock.seconds(40.0), before, delta=0.2)

    def test_a_new_time_code_is_taken_at_once(self):
        clock = TimecodeClock()
        for n in range(20):
            read(clock, n * 0.9, 0.03)
        read(clock, 19.0, 0.03, start=100.0)
        self.assertIsNone(clock.seconds(19.5))  # se enseña lo leído hasta tener dos datos
        read(clock, 20.1, 0.03, start=100.0)
        self.assertAlmostEqual(clock.seconds(30.0), 130.0, delta=0.7)

    def test_a_stopped_time_code_is_not_run(self):
        clock = TimecodeClock()
        for n in range(10):
            read(clock, n * 0.9, 0.03)
        for n in range(6):
            clock.observe(500, 10 + n * 0.9, 10.03 + n * 0.9)
        self.assertIsNone(clock.text(20.0))

    def test_equal_cameras_show_the_same_and_different_ones_do_not(self):
        clocks = {}
        for key, start in (("a", START), ("b", START - 0.15), ("c", START + 3)):
            clocks[key] = TimecodeClock()
            for n in range(40):
                read(clocks[key], n * 0.87, 0.03, start=start)
        for tenth in range(30):
            texts = aligned_texts(clocks, 40 + tenth / 10)
            self.assertEqual(texts["a"], texts["b"])
            self.assertNotEqual(texts["a"], texts["c"])

    def test_midnight(self):
        clock = TimecodeClock()
        for n in range(40):
            read(clock, n * 0.87, 0.03, start=86390.2)
        self.assertEqual(clock.text(30.5), "00:00:20")


if __name__ == "__main__":
    unittest.main()
