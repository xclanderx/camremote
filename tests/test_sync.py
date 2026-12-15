"""REC ALL / STOP ALL simultáneos."""
import tempfile
import time
import unittest
from pathlib import Path

from camremote.core import traffic
from camremote.core.catalog import CameraConfig, Catalog
from camremote.core.driver import CameraDriver, CameraSession, CommandRejected
from camremote.core.sync import SyncRun
from camremote.drivers.arri_web import ArriWebDriver
from camremote.drivers.protocols import load_protocol
from tests.test_arri_web import FakeAlexa


class _Camera(CameraDriver):
    """Cámara de mentira: tarda `delay` en prepararse y apunta cuándo se le dispara."""

    def __init__(self, name, delay=0.0, prepare_error=False, reject=0):
        super().__init__(CameraConfig(name, "alexa35", "x"), Catalog().models["alexa35"], lambda **kw: None)
        self.delay, self.prepare_error, self.reject, self.calls = delay, prepare_error, reject, []

    def connect(self):
        pass

    def prepare_record(self, start):
        time.sleep(self.delay)
        if self.prepare_error:
            raise OSError("sin respuesta al preparar")
        return lambda: self.record(start)

    def record(self, start):
        self.calls.append((start, time.monotonic()))
        if self.reject:
            self.reject -= 1
            raise CommandRejected("no ha parado")


class SyncTests(unittest.TestCase):
    def run_sync(self, cameras, start=True, timeout=2.5):
        sessions = [CameraSession(c, lambda s: None) for c in cameras]
        for s in sessions:
            s.start()
            self.addCleanup(s.stop)
        deadline = time.monotonic() + 3
        while not all(s.state.connected for s in sessions) and time.monotonic() < deadline:
            time.sleep(0.01)
        run = SyncRun(start, {s.config.id: s.config.name for s in sessions}, timeout)
        for s in sessions:
            s.record_sync(run)
        deadline = time.monotonic() + 8
        while not run.done and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(run.done)
        return run

    def test_slow_camera_does_not_desynchronize(self):
        cameras = [_Camera("A"), _Camera("B", delay=0.4), _Camera("C", delay=0.15)]
        run = self.run_sync(cameras)
        self.assertEqual(run.failures(), [])
        self.assertLess(run.spread_ms(), 50)
        sent = [c.calls[0][1] for c in cameras]
        self.assertGreater(min(sent) - run.created, 0.35, "nadie dispara antes de que esté lista la más lenta")

    def test_hung_camera_only_delays_until_the_common_deadline(self):
        fast, other, hung = _Camera("A"), _Camera("B", delay=0.1), _Camera("C", delay=1.2)
        run = self.run_sync([fast, other, hung], timeout=0.5)
        self.assertLess(abs(fast.calls[0][1] - other.calls[0][1]), 0.05)
        self.assertLess(fast.calls[0][1] - run.created, 0.8)
        self.assertEqual(len(hung.calls), 1, "la rezagada también recibe la orden")
        self.assertGreater(run.spread_ms(), 400)

    def test_failed_preparation_still_sends_the_order(self):
        cameras = [_Camera("A"), _Camera("B", prepare_error=True)]
        run = self.run_sync(cameras, start=False)
        self.assertEqual(run.failures(), [])
        self.assertEqual([c.calls[0][0] for c in cameras], [False, False])

    def test_stop_is_retried(self):
        camera = _Camera("A", reject=1)
        run = self.run_sync([camera], start=False)
        self.assertEqual(len(camera.calls), 2)
        self.assertEqual(run.failures(), [])

    def test_rec_rejection_is_reported_and_not_retried(self):
        camera = _Camera("A", reject=1)
        run = self.run_sync([camera, _Camera("B")])
        self.assertEqual(len(camera.calls), 1)
        self.assertEqual(run.failures(), ["A: no ha parado"])

    def test_pending_order_is_dropped_without_connection(self):
        session = CameraSession(_Camera("A"), lambda s: None)
        run = SyncRun(True, {session.config.id: "A"})
        session.record_sync(run)
        session._drop_pending()
        self.assertTrue(run.done)
        self.assertIn("no se ha enviado", run.failures()[0])
        self.assertFalse(session.driver.interrupted())


class ArriTwoPhase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        old, traffic.LOG_DIR = traffic.LOG_DIR, Path(tmp.name)
        self.addCleanup(setattr, traffic, "LOG_DIR", old)
        self.cam = FakeAlexa()
        self.addCleanup(self.cam.close)
        protocol = load_protocol("arri_web")
        protocol["port"] = self.cam.port
        self.driver = ArriWebDriver(CameraConfig("A", "alexa35", "127.0.0.1"), Catalog().models["alexa35"],
                                    lambda **kw: None, protocol)
        self.driver.connect()

    def test_preparing_sends_nothing_and_firing_records(self):
        fire = self.driver.prepare_record(True)
        self.assertEqual(self.cam.posts, [])
        confirm = fire()
        self.assertEqual(self.cam.posts, [("/call.cgi", {"command": "_start-Id", "set": {}})])
        confirm()

        self.driver.prepare_record(False)()()
        self.assertEqual(self.cam.posts[-1][1]["command"], "_stopId")

    def test_already_in_that_state_sends_nothing(self):
        self.driver.prepare_record(False)()
        self.assertEqual(self.cam.posts, [])

    def test_camera_that_ignores_the_order_is_reported(self):
        self.cam.ignore_rec = True
        self.driver.REC_CONFIRM = 0.3
        confirm = self.driver.prepare_record(True)()
        with self.assertRaises(CommandRejected):
            confirm()


if __name__ == "__main__":
    unittest.main()
