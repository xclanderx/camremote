"""Búsqueda de cámaras en la red local (Python puro, válido en escritorio y móvil).

Métodos, todos inofensivos (solo preguntan; no envían órdenes a ningún equipo):
  1. SSDP/UPnP: pregunta estándar por multicast y lectura de la descripción.
  2. Barrido del rango /24: ¿está abierto el 7777 (ARRI CAP), 80 o 443?
     Si hay web, un GET / sin credenciales para leer cabeceras.
  3. Cable sin DHCP (Ethernet, 169.254.x.x): la cámara puede estar en cualquier punto del /16, así que
     además se prueban los equipos que el sistema ya ve por el cable (tabla ARP) y los que responden a mDNS.

La identificación se basa en puertos y textos que anuncia el equipo; en las ARRI, además, en lo que
declara la propia cámara (ver arri_model).
Solo cuenta como cámara lo que da un indicio propio de cámara (ver Device.is_camera).
"""
from __future__ import annotations

import functools
import http.client
import ipaddress
import json
import logging
import re
import socket
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable

from .catalog import normalize_ip

log = logging.getLogger("camremote")

ARRI_PORT = 7777
PTP_PORT = 15740  # PTP-IP: control remoto de cámaras sin web (p. ej. Sony FX3)
PORTS = (80, ARRI_PORT, 443, PTP_PORT)
ARRI_WIFI_IP = "192.168.153.1"           # IP fija del Wi-Fi propio de las cámaras ARRI
CAMERA_IPS = (ARRI_WIFI_IP, "192.168.1.1")  # la segunda: Wi-Fi propio de VENICE (visto en una VENICE 2)
SCAN_TIMEOUT = 3.5     # Windows repite la petición al 1 y a los 3 s: así hay tres intentos si el Wi-Fi pierde alguno
PRIORITY_TIMEOUT = 8.0
SCAN_WORKERS = 96      # equipos a la vez; con más, el Wi-Fi y el router empiezan a perder peticiones

_MODELS = (  # patrón -> (marca, id de modelo). El orden importa.
    (r"alexa[\s_-]*35", "arri", "alexa35"),
    (r"alexa[\s_-]*mini[\s_-]*lf", "arri", "alexa_mini_lf"),
    (r"alexa[\s_-]*mini(?![\s_-]*lf)", "arri", "alexa_mini"),
    (r"alexa[\s_-]*lf", "arri", "alexa_lf"),
    (r"venice[\s_-]*2|mpc-362[68]", "sony", "venice2"),
    (r"burano|mpc-2610", "sony", "burano"),
    (r"\bfx6\b|ilme-fx6", "sony", "fx6"),
    (r"\bfx3a?\b|ilme-fx3", "sony", "fx3"),
    (r"pixboom", "pixboom", "pixboom_spark"),  # el único modelo de la marca
    (r"komodo[\s_-]*x", "red", "red_komodo_x"),
    (r"komodo", "red", "red_komodo"),
    (r"v-?raptor[\s_-]*xl", "red", "red_vraptor_xl"),
    (r"v-?raptor", "red", "red_vraptor"),
    (r"c300[\s_-]*(mark|mk)?[\s_-]*(iii|3)", "canon", "canon_c300_3"),
    (r"c500[\s_-]*(mark|mk)?[\s_-]*(ii|2)", "canon", "canon_c500_2"),
    (r"eos[\s_-]*c70", "canon", "canon_c70"),
    (r"xf[\s_-]*605", "canon", "canon_xf605"),
)

# Número de SystemCameraType según los scripts de las propias ARRI: 1 Amira, 2 Mini, 3 «Mila» (la Mini LF,
# que contesta 3). El 4 («Pia») no se ha comprobado con ninguna cámara y no se traduce.
_ARRI_TYPES = {1: (None, "AMIRA"), 2: ("alexa_mini", "ALEXA Mini"), 3: ("alexa_mini_lf", "ALEXA Mini LF")}
_ARRI_35_EI_STEPS = 20  # EI 160-6400; la Mini y la Mini LF declaran 14 (160-3200)

# La web de la VENICE no dice quién es sin contraseña: se reconoce por el texto con que la pide
# (cabeceras vistas en una VENICE 2).
_VENICE_LOGIN = re.compile(r'www-authenticate:\s*digest[^\n]*realm="please enter your id and password\."', re.I)

# Sin proxy: las cámaras están en la red local.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


@dataclass
class Device:
    ip: str
    brand: str | None = None
    model_id: str | None = None
    name: str = ""
    ports: set[int] = field(default_factory=set)
    evidence: list[str] = field(default_factory=list)
    confirmed: bool = False  # indicio propio de cámara aunque no se sepa el modelo
    mute: bool = False  # acepta la conexión web pero no llega ninguna respuesta

    @property
    def is_camera(self) -> bool:
        """«Sony» a secas no basta: televisores y consolas también lo anuncian."""
        return bool(self.model_id) or self.brand == "arri" or self.confirmed


def identify(text: str) -> tuple[str | None, str | None]:
    """(marca, modelo) a partir de cualquier texto anunciado por el equipo."""
    low = text.lower()
    for pattern, brand, model in _MODELS:
        if re.search(pattern, low):
            return brand, model
    for brand in ("arri", "sony", "pixboom"):  # RED y Canon solo por modelo: «red» o Canon también salen en routers e impresoras
        if re.search(rf"\b{brand}\b", low):
            return brand, None
    return None, None


def local_ips() -> list[str]:
    found: list[str] = []
    try:  # interfaz de la ruta por defecto (UDP: no se envía nada)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        found += [i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)]
    except OSError:
        pass
    return [ip for ip in dict.fromkeys(found) if not ip.startswith(("127.", "0."))]


def default_subnets() -> list[str]:
    """Prefijos /24 de este equipo, p. ej. ['192.168.1']."""
    return list(dict.fromkeys(ip.rsplit(".", 1)[0] for ip in local_ips()))


def auto_subnets() -> list[str]:
    """Redes a barrer sin preguntar: las de las conexiones activas de este equipo. Solo locales,
    y las 169.254 (cable directo) al final."""
    out = []
    for net in default_subnets():
        ip = ipaddress.IPv4Address(net + ".1")
        if ip.is_private or ip.is_link_local:
            out.append(net)
    return sorted(out, key=lambda n: n.startswith("169.254."))


def is_cable(address: str) -> bool:
    """169.254.x.x: conexión sin DHCP, lo normal al unir cámara y equipo con un cable de red."""
    return address.startswith("169.254.")


def in_nets(ip: str, nets: list[str]) -> bool:
    return ip.rsplit(".", 1)[0] in nets or (is_cable(ip) and any(is_cable(n) for n in nets))


def cable_unresolved(nets: list[str], devices) -> bool:
    """Hay un cable sin dirección configurada y por él no ha aparecido ninguna cámara."""
    return any(is_cable(n) for n in nets) and not any(d.is_camera and is_cable(d.ip) for d in devices)


def arp_table() -> dict[str, str]:
    """{IP: tarjeta de red} que el sistema conoce. Vacío si el sistema no ofrece la tabla (p. ej. móvil)."""
    try:
        out = subprocess.run(["arp", "-a"], capture_output=True, timeout=5, stdin=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    found, doubled = {}, set()
    for line in out.decode("ascii", "replace").splitlines():
        mac = re.search(r"\b(?:[0-9a-f]{1,2}[:-]){5}[0-9a-f]{1,2}\b", line, re.I)
        ip = re.search(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])", line)
        if not (mac and ip):
            continue
        card = ":".join(f"{int(p, 16):02x}" for p in re.split(r"[:-]", mac.group(0)))
        last = ip.group(0).rsplit(".", 1)[1]
        # fuera difusión y multidifusión: no son equipos
        if card != "ff:ff:ff:ff:ff:ff" and not card.startswith("01:00:5e") and last != "255":
            if found.setdefault(ip.group(0), card) != card:
                doubled.add(ip.group(0))  # misma IP en dos redes: no se sabe de quién es
    return {ip: card for ip, card in found.items() if ip not in doubled}


def neighbors() -> list[str]:
    """Direcciones 169.254 que el sistema ya conoce."""
    return [ip for ip in arp_table() if is_cable(ip)]


def double_addresses(table: dict[str, str], nets: list[str]) -> list[list[str]]:
    """Equipos que contestan en dos direcciones de la misma red con la misma tarjeta. En una cámara pasa
    cuando la IP fija del cable cae en la red del Wi-Fi: responde unas veces sí y otras no."""
    groups: dict[tuple[str, str], list[str]] = {}
    for ip, card in table.items():
        net = ip.rsplit(".", 1)[0]
        if net in nets and not is_cable(ip):
            groups.setdefault((card, net), []).append(ip)
    # tres o más suele ser un router o un punto de acceso, no una cámara
    return [sorted(ips, key=ipaddress.IPv4Address) for ips in groups.values() if len(ips) == 2]


def present(subnets: list[str], timeout: float = SCAN_TIMEOUT) -> dict[str, str]:
    """{IP: tarjeta} de los equipos con web o puerto de cámara que contestan ahora mismo. Solo los que aceptan
    la conexión: la tabla ARP guarda un rato direcciones que el equipo ya no tiene."""
    mine = set(local_ips())
    hosts = [h for n in subnets for i in range(1, 255) if (h := f"{n}.{i}") not in mine]
    with ThreadPoolExecutor(max_workers=64) as pool:
        answers = pool.map(lambda ip: bool(_open_ports(ip, (80, ARRI_PORT), timeout)), hosts)
        alive = [ip for ip, ok in zip(hosts, answers) if ok]
    table = arp_table()
    return {ip: table[ip] for ip in alive if ip in table}


def moved(cameras, alive: dict[str, str]) -> list[tuple]:
    """[(cámara, IP nueva)] de las guardadas cuya tarjeta contesta ahora en otra dirección."""
    out = []
    for cam in cameras:
        if cam.simulate or not cam.mac or alive.get(cam.host) == cam.mac:
            continue
        ips = [ip for ip, card in alive.items() if card == cam.mac]
        if len(ips) == 1:  # con dos direcciones no se sabe cuál es la buena
            out.append((cam, ips[0]))
    return out


def mdns_search(local_ip: str, timeout: float = 3.0) -> list[str]:
    """Pregunta mDNS por el adaptador indicado y devuelve quién contesta (no se interpreta la respuesta)."""
    names = ("_services._dns-sd._udp.local", "_http._tcp.local")
    query = struct.pack(">6H", 0, 0, len(names), 0, 0, 0)
    for name in names:
        query += b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0" + struct.pack(">2H", 12, 0x8001)
    found: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind((local_ip, 0))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(local_ip))
            s.sendto(query, ("224.0.0.251", 5353))
            end = time.monotonic() + timeout
            while (left := end - time.monotonic()) > 0:
                s.settimeout(left)
                found.append(s.recvfrom(9000)[1][0])
    except OSError:  # incluye el timeout final
        pass
    return [ip for ip in dict.fromkeys(found) if ip != local_ip]


def parse_subnets(text: str) -> list[str]:
    """Acepta '192.168.1', '192.168.1.0/24' o '192.168.1.50', separados por comas.
    Solo redes privadas o link-local: no se barren direcciones públicas."""
    out = []
    for item in filter(None, (p.strip() for p in re.split(r"[,;\s]+", text))):
        item = item.split("/")[0]
        if item.count(".") == 2:
            item += ".0"
        item = normalize_ip(item)
        try:
            ip = ipaddress.IPv4Address(item)
        except ValueError:
            raise ValueError(f"Rango no válido: {item}") from None
        if not (ip.is_private or ip.is_link_local):
            raise ValueError(f"{item} no es una red local")
        out.append(str(ip).rsplit(".", 1)[0])
    return list(dict.fromkeys(out))


def shared_sources(ip: str, mine) -> list[str]:
    """Si este equipo tiene dos conexiones en la misma red que `ip` (p. ej. el Wi-Fi propio de una cámara
    y el router de casa usan 192.168.1.x), las IP desde las que hay que preguntar. Si no, ninguna."""
    net = ip.rsplit(".", 1)[0]
    same = sorted(m for m in mine if m.rsplit(".", 1)[0] == net)
    return same if len(same) > 1 else []


def _opener(source: str | None):
    if not source:
        return _OPENER

    class Bound(urllib.request.HTTPHandler):
        def http_open(self, req):
            return self.do_open(functools.partial(http.client.HTTPConnection, source_address=(source, 0)), req)

    return urllib.request.build_opener(urllib.request.ProxyHandler({}), Bound())


def _open(ip: str, port: int, timeout: float, source: str | None = None) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout,
                                      source_address=(source, 0) if source else None):
            return True
    except OSError:
        return False


def _open_ports(ip: str, ports, timeout: float, source: str | None = None) -> set[int]:
    """Puertos abiertos, preguntados a la vez: un equipo que no contesta cuesta una sola espera."""
    with ThreadPoolExecutor(max_workers=len(ports)) as pool:
        ask = (lambda p: _open(ip, p, timeout, source)) if source else (lambda p: _open(ip, p, timeout))
        return {p for p, ok in zip(ports, pool.map(ask, ports)) if ok}


def _fetch(url: str, timeout: float = 1.5, source: str | None = None) -> str:
    """Cabeceras + primeros bytes de la respuesta (también en errores 401/404)."""
    try:
        try:
            r = _opener(source).open(url, timeout=timeout)
        except urllib.error.HTTPError as e:
            r = e
        with r:
            return f"{r.headers}\n{r.read(8192).decode('utf-8', 'replace')}"
    except Exception:  # equipos con HTTP raro: simplemente no se identifican
        return ""


def arri_model(variables: dict) -> tuple[str | None, str]:
    """(modelo, nombre) a partir de las variables que declara una ARRI en all.cgi."""
    def entry(name: str) -> dict:
        value = variables.get(name)
        return value if isinstance(value, dict) else {}

    top = entry("ExposureIndex").get("max")
    if isinstance(top, int) and top + 1 >= _ARRI_35_EI_STEPS:
        return "alexa35", "ALEXA 35"
    kind = entry("SystemCameraType").get("value")
    return _ARRI_TYPES.get(kind, (None, "")) if isinstance(kind, int) else (None, "")


def _arri_variables(base: str, timeout: float = 8.0, source: str | None = None) -> dict:
    """La misma lectura que hace la web de la cámara al abrirse (no pide contraseña ni cambia nada)."""
    for _ in range(2):  # recién encendida o por Wi-Fi puede fallar la primera
        try:
            with _opener(source).open(f"{base}/all.cgi", timeout=timeout) as r:
                data = json.loads(r.read(4_000_000).decode("utf-8", "replace"), strict=False)
            variables = data.get("variables")
            return variables if isinstance(variables, dict) else {}
        except Exception:  # sin licencia de control, otra marca, sin respuesta
            continue
    return {}


def probe_any(ip: str, ports, timeout: float, mine) -> Device | None:
    """probe_host probando, si hace falta, desde cada conexión que comparte esa red; manda la que dé una cámara."""
    sources = shared_sources(ip, mine)
    if not sources:
        return probe_host(ip, ports, timeout)
    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        answers = [d for d in pool.map(lambda s: probe_host(ip, ports, timeout, s), sources) if d]
    return min(answers, key=lambda d: (not d.is_camera, d.brand is None)) if answers else None


def probe_host(ip: str, ports=PORTS, timeout: float = SCAN_TIMEOUT, source: str | None = None) -> Device | None:
    opened = _open_ports(ip, ports, timeout, source)
    if not opened:
        return None
    dev = Device(ip, ports=opened)
    for port in opened - {ARRI_PORT, 443, PTP_PORT}:
        wait = max(2.0, timeout * 2)
        bound = {"source": source} if source else {}
        text = _fetch(f"http://{ip}:{port}/", wait, **bound) or _fetch(f"http://{ip}:{port}/", wait, **bound)
        dev.mute = not text
        brand, model = identify(text)
        if brand:
            dev.brand, dev.model_id = brand, model
            dev.evidence.append(f"web del puerto {port}")
        if _VENICE_LOGIN.search(text):
            dev.brand, dev.confirmed = "sony", True
            dev.evidence.append("pide la contraseña como el control web de VENICE")
        title = re.search(r"<title>\s*([^<]{1,60}?)\s*</title>", text, re.I)
        if title:
            dev.name = title.group(1)
        if dev.brand == "arri" or ip == ARRI_WIFI_IP:
            model, name = arri_model(_arri_variables(f"http://{ip}:{port}", **bound))
            if name:  # lo que declara la cámara manda sobre cualquier texto de su web
                dev.brand, dev.model_id, dev.name = "arri", model, name
                dev.evidence.append(f"la cámara declara que es {name}")
    if ARRI_PORT in opened and dev.brand in (None, "arri"):
        dev.brand = "arri"
        dev.evidence.insert(0, f"puerto {ARRI_PORT} (ARRI CAP) abierto")
    if PTP_PORT in opened:  # la marca no se sabe: también lo usan cámaras de otros fabricantes
        dev.confirmed = True
        dev.evidence.append(f"puerto {PTP_PORT} (control de cámara PTP-IP) abierto")
    if ip == ARRI_WIFI_IP and dev.brand is None:
        dev.brand = "arri"
        dev.evidence.append("IP fija del Wi-Fi ARRI")
    return dev


def priority_hosts(subnets: list[str], known: list[str]) -> list[str]:
    """Direcciones que se prueban primero y con más paciencia: las cámaras ya guardadas y las
    IP habituales, siempre que estén en los rangos pedidos."""
    out = []
    for ip in [*known, *CAMERA_IPS]:
        try:
            ipaddress.IPv4Address(ip)
        except ValueError:
            continue
        if ip.rsplit(".", 1)[0] in subnets:
            out.append(ip)
    return list(dict.fromkeys(out))


def ssdp_search(local_ip: str | None = None, timeout: float = 2.0) -> list[Device]:
    msg = ('M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: "ssdp:discover"\r\n'
           "MX: 1\r\nST: ssdp:all\r\n\r\n").encode()
    replies: dict[str, str] = {}
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            if local_ip:
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(local_ip))
            s.sendto(msg, ("239.255.255.250", 1900))
            end = time.monotonic() + timeout
            while (left := end - time.monotonic()) > 0:
                s.settimeout(left)
                data, addr = s.recvfrom(4096)
                replies[addr[0]] = replies.get(addr[0], "") + data.decode("utf-8", "replace")
    except OSError:  # incluye el timeout final y redes sin multicast
        pass

    out = []
    for ip, text in replies.items():
        loc = re.search(r"^location:\s*(\S+)", text, re.I | re.M)
        # Solo se sigue LOCATION si apunta al mismo equipo que respondió.
        if loc and urllib.parse.urlsplit(loc.group(1)).hostname == ip:
            text += _fetch(loc.group(1))
        brand, model = identify(text)
        if brand:
            fn = re.search(r"<friendlyName>([^<]{1,60})</friendlyName>", text, re.I)
            out.append(Device(ip, brand, model, fn.group(1) if fn else "", evidence=["anuncio SSDP"]))
    return out


def _merge(found: dict[str, Device], dev: Device) -> None:
    old = found.get(dev.ip)
    if not old:
        found[dev.ip] = dev
        return
    old.brand = old.brand or dev.brand
    old.model_id = old.model_id or dev.model_id
    old.name = old.name or dev.name
    old.ports |= dev.ports
    old.confirmed = old.confirmed or dev.confirmed
    old.mute = old.mute and dev.mute
    old.evidence += [e for e in dev.evidence if e not in old.evidence]


def discover(subnets: list[str] | None = None, *, ports=PORTS, timeout: float = SCAN_TIMEOUT,
             use_ssdp: bool = True, cancel: threading.Event | None = None,
             progress: Callable[[int, int], None] | None = None, known: list[str] = (),
             on_device: Callable[[Device], None] | None = None) -> list[Device]:
    """Bloqueante (llamar desde un hilo). Devuelve primero los equipos identificados.
    `known`: IP ya guardadas. `on_device` avisa de cada equipo en cuanto aparece."""
    cancel = cancel or threading.Event()
    subnets = default_subnets() if subnets is None else subnets
    mine = set(local_ips())
    first = [ip for ip in priority_hosts(subnets, list(known)) if ip not in mine]
    rest = [h for n in subnets for i in range(1, 255)
            if (h := f"{n}.{i}") not in mine and h not in first]
    seen_before = arp_table()  # los equipos que el sistema ya ha visto van delante: aparecen antes
    hosts = first + sorted(rest, key=lambda h: h not in seen_before)
    found: dict[str, Device] = {}
    started = time.monotonic()
    log.info("Búsqueda en %s (IP de este equipo: %s)", ", ".join(subnets), ", ".join(sorted(mine)) or "ninguna")

    def task(ip: str):
        if cancel.is_set():
            return None
        return probe_any(ip, ports, max(timeout, PRIORITY_TIMEOUT) if ip in first else timeout, mine)

    def add(dev: Device):
        _merge(found, dev)
        log.info("Búsqueda: %s marca=%s puertos=%s (%s)", dev.ip, dev.brand or "?", sorted(dev.ports),
                 ", ".join(dev.evidence))
        if on_device:
            on_device(found[dev.ip])

    with ThreadPoolExecutor(max_workers=SCAN_WORKERS) as pool:
        ssdp = [pool.submit(ssdp_search, ip) for ip in (mine or [None])] if use_ssdp else []
        scans = [pool.submit(task, ip) for ip in hosts]
        for n, fut in enumerate(as_completed(scans), 1):
            if dev := fut.result():
                add(dev)
            if progress:
                progress(n, len(hosts))
        for fut in ssdp:
            for dev in fut.result():
                add(dev)
        if not cancel.is_set():
            retry = second_pass(found, arp_table(), subnets, mine, first)
            if retry:
                log.info("Búsqueda, segunda pasada: %s", ", ".join(retry))
                with ThreadPoolExecutor(max_workers=16) as calm:  # pocas a la vez: por Wi-Fi se atascan
                    for dev in calm.map(lambda ip: probe_any(ip, ports, PRIORITY_TIMEOUT, mine), retry):
                        if dev:
                            add(dev)
        if any(is_cable(n) for n in subnets) and not cancel.is_set():  # tras el barrido, la tabla ARP está al día
            asked = [pool.submit(mdns_search, ip) for ip in mine if is_cable(ip)]
            seen = neighbors() + [ip for fut in asked for ip in fut.result()]
            extra = [ip for ip in dict.fromkeys(seen) if is_cable(ip) and ip not in mine and ip not in hosts]
            log.info("Búsqueda por cable: %d equipo(s) más que probar (%s)", len(extra), ", ".join(extra) or "ninguno")
            for fut in as_completed([pool.submit(probe_host, ip, ports, PRIORITY_TIMEOUT) for ip in extra]):
                if dev := fut.result():
                    add(dev)
    log.info("Búsqueda terminada: %d cámara(s) y %d equipo(s) más en %.0f s",
             sum(d.is_camera for d in found.values()), sum(not d.is_camera for d in found.values()),
             time.monotonic() - started)
    return sort_devices(found.values())


def second_pass(found: dict[str, Device], table: dict[str, str], subnets: list[str], mine: set[str],
                expected: list[str] = ()) -> list[str]:
    """A quién volver a preguntar: equipos que están en la red y no contestaron a la primera, webs
    que no llegaron a identificarse (una cámara por Wi-Fi puede tardar varios segundos) y las
    direcciones donde se esperaba una cámara (`expected`) y no ha aparecido."""
    silent = [ip for ip in table
              if ip not in found and ip not in mine and not is_cable(ip) and ip.rsplit(".", 1)[0] in subnets]
    unclear = [ip for ip, d in found.items()
               if 80 in d.ports and not d.model_id and (not d.is_camera or d.brand == "arri")]
    missing = [ip for ip in expected if ip not in found]
    return sorted(set(silent + unclear + missing), key=ipaddress.IPv4Address)


def sort_devices(devices) -> list[Device]:
    return sorted(devices, key=lambda d: (not d.is_camera, d.brand is None, ipaddress.IPv4Address(d.ip)))
