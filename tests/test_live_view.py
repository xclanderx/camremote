"""Imagen en directo y búsqueda con dos conexiones en la misma red."""
import socket
import threading
import time
import unittest
from unittest import mock

from camremote.core import discovery
from camremote.drivers.mjpeg import MjpegView


def serve(frames):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(2)

    def run():
        try:
            c, _ = srv.accept()
        except OSError:
            return
        c.recv(4096)
        c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=frame\r\n\r\n")
        for f in frames:
            c.sendall(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\nX-Timestamp-Us: 1\r\n\r\n" % len(f)
                      + f + b"\r\n")
        time.sleep(1)
        c.close()

    threading.Thread(target=run, daemon=True).start()
    return srv


class LiveViewTests(unittest.TestCase):
    def test_keeps_the_last_frame_of_the_stream(self):
        srv = serve([b"\xff\xd8uno\xff\xd9", b"\xff\xd8dos\r\n\r\n\xff\xd9"])
        view = MjpegView("127.0.0.1", srv.getsockname()[1], "/live")
        view.start()
        try:
            end = time.monotonic() + 3
            while view.serial < 2 and time.monotonic() < end:
                time.sleep(0.02)
            self.assertEqual((view.serial, view.frame), (2, b"\xff\xd8dos\r\n\r\n\xff\xd9"))
        finally:
            view.stop()
            srv.close()


class CounterTests(unittest.TestCase):
    def test_counter_grows_with_every_request(self):
        view = MjpegView("h", 1, "/live?clientId=a", counter="reload")
        first, second = (int(view._next_path().split("reload=")[1]) for _ in range(2))
        self.assertGreater(second, first)


class FX3Tests(unittest.TestCase):
    def test_fx3_is_identified_and_a_ptp_port_marks_a_camera(self):
        self.assertEqual(discovery.identify("Sony ILME-FX3"), ("sony", "fx3"))
        with mock.patch.object(discovery, "_open", lambda ip, port, t: port == discovery.PTP_PORT):
            dev = discovery.probe_host("192.168.1.50")
        self.assertTrue(dev.is_camera)
        self.assertIsNone(dev.brand)


class SharedSubnetTests(unittest.TestCase):
    MINE = {"192.168.1.20", "192.168.1.43", "192.168.0.10"}

    def test_asks_from_every_connection_that_shares_the_network(self):
        self.assertEqual(discovery.shared_sources("192.168.1.1", self.MINE), ["192.168.1.20", "192.168.1.43"])
        self.assertEqual(discovery.shared_sources("192.168.0.22", self.MINE), [])

    def test_the_camera_wins_over_the_router_with_the_same_ip(self):
        def probe(ip, ports, timeout, source=None):
            return discovery.Device(ip, "pixboom", "pixboom_spark") if source == "192.168.1.20" else discovery.Device(ip)

        with mock.patch.object(discovery, "probe_host", probe):
            self.assertEqual(discovery.probe_any("192.168.1.1", (80,), 1, self.MINE).model_id, "pixboom_spark")


if __name__ == "__main__":
    unittest.main()
