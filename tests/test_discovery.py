"""Búsqueda en red, probada solo contra servidores falsos en loopback."""
import http.server
import socket
import threading
import unittest
from unittest import mock

from camremote.core import discovery


class DiscoveryTests(unittest.TestCase):
    def test_identify(self):
        self.assertEqual(discovery.identify("<modelName>MPC-3628</modelName>"), ("sony", "venice2"))
        self.assertEqual(discovery.identify("ARRI ALEXA Mini LF"), ("arri", "alexa_mini_lf"))
        self.assertEqual(discovery.identify("Server: Sony"), ("sony", None))
        self.assertEqual(discovery.identify("carrier router, Amazon Alexa"), (None, None))

    def test_parse_subnets(self):
        self.assertEqual(discovery.parse_subnets("192.168.1, 10.0.0.0/24 192.168.1.7"), ["192.168.1", "10.0.0"])
        for bad in ("8.8.8", "hola"):
            with self.assertRaises(ValueError):
                discovery.parse_subnets(bad)

    def test_scan_finds_fake_devices(self):
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Digest realm="BURANO"')
                self.end_headers()

        web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        try:
            port = web.server_address[1]
            found = discovery.discover(["127.0.0"], ports=(port,), timeout=0.2, use_ssdp=False)
        finally:
            web.shutdown(); web.server_close()
        dev = next(d for d in found if d.ip == "127.0.0.1")
        self.assertEqual((dev.brand, dev.model_id), ("sony", "burano"))

    def test_cancel(self):
        ev = threading.Event(); ev.set()
        self.assertEqual(discovery.discover(["127.0.0"], cancel=ev, use_ssdp=False), [])


class PriorityTests(unittest.TestCase):
    def test_auto_subnets_only_local_networks(self):
        with mock.patch.object(discovery, "local_ips",
                               lambda: ["169.254.3.4", "8.8.8.8", "192.168.153.92", "192.168.153.93"]):
            self.assertEqual(discovery.auto_subnets(), ["192.168.153", "169.254.3"])

    def test_known_and_camera_addresses_first(self):
        got = discovery.priority_hosts(["192.168.153", "10.0.0"], ["10.0.0.7", "sim", "172.16.0.2"])
        self.assertEqual(got, ["10.0.0.7", "192.168.153.1"])

    def test_arri_wifi_address_is_arri_even_if_web_is_mute(self):
        with mock.patch.object(discovery, "_open", lambda ip, port, t: port == 80), \
                mock.patch.object(discovery, "_fetch", lambda url, t=1.5: ""):
            dev = discovery.probe_host("192.168.153.1")
        self.assertEqual(dev.brand, "arri")

    def test_devices_are_announced_while_scanning(self):
        seen = []
        probe = lambda ip, ports, t: discovery.Device(ip, "arri") if ip == "192.168.153.1" else None
        with mock.patch.object(discovery, "probe_host", probe):
            found = discovery.discover(["192.168.153"], use_ssdp=False, on_device=lambda d: seen.append(d.ip))
        self.assertEqual(seen, ["192.168.153.1"])
        self.assertEqual([d.ip for d in found], seen)


class CameraFilterTests(unittest.TestCase):
    def probe(self, answer):
        with mock.patch.object(discovery, "_open", lambda ip, port, t: port == 80), \
                mock.patch.object(discovery, "_fetch", lambda url, t=1.5: answer):
            return discovery.probe_host("192.168.1.50")

    def test_venice_is_recognised_by_its_login_prompt(self):
        dev = self.probe('WWW-Authenticate: Digest realm="Please enter your ID and password.", '
                         'charset="UTF-8", algorithm=MD5\n\n<title>401 Unauthorized</title>')
        self.assertEqual((dev.brand, dev.is_camera), ("sony", True))

    def test_other_equipment_is_not_a_camera(self):
        for answer in ('WWW-Authenticate: Digest realm="router"\n\n', "<title>Impresora</title>",
                       "Server: Sony BRAVIA TV\n\n", ""):
            self.assertFalse(self.probe(answer).is_camera, answer)

    def test_cameras_come_first(self):
        got = discovery.sort_devices([discovery.Device("10.0.0.1"), discovery.Device("10.0.0.2", "sony"),
                                      discovery.Device("10.0.0.9", "arri")])
        self.assertEqual([d.ip for d in got], ["10.0.0.9", "10.0.0.2", "10.0.0.1"])


class CableTests(unittest.TestCase):
    ARP = (b"Interfaz: 169.254.67.214 --- 0x29\n"
           b"  169.254.10.20         00-11-22-33-44-55     dinamico\n"
           b"  169.254.255.255       ff-ff-ff-ff-ff-ff     estatico\n"
           b"  192.168.1.1           aa-bb-cc-dd-ee-ff     dinamico\n")

    def test_neighbors_reads_only_link_local_devices(self):
        with mock.patch.object(discovery.subprocess, "run", return_value=mock.Mock(stdout=self.ARP)):
            self.assertEqual(discovery.neighbors(), ["169.254.10.20"])
        with mock.patch.object(discovery.subprocess, "run", side_effect=OSError):
            self.assertEqual(discovery.neighbors(), [])

    def test_camera_elsewhere_in_the_cable_network_is_probed(self):
        probe = lambda ip, ports=None, timeout=None: discovery.Device(ip, "arri") if ip == "169.254.10.20" else None
        with mock.patch.object(discovery, "local_ips", return_value=["169.254.67.214"]), \
                mock.patch.object(discovery, "neighbors", return_value=["169.254.10.20"]), \
                mock.patch.object(discovery, "mdns_search", return_value=[]), \
                mock.patch.object(discovery, "probe_host", side_effect=probe):
            found = discovery.discover(["169.254.67"], use_ssdp=False)
        self.assertEqual([d.ip for d in found], ["169.254.10.20"])
        self.assertFalse(discovery.cable_unresolved(["169.254.67"], found))
        self.assertTrue(discovery.cable_unresolved(["192.168.1", "169.254.67"], []))
        self.assertFalse(discovery.cable_unresolved(["192.168.1"], []))


if __name__ == "__main__":
    unittest.main()
