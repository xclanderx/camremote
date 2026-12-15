"""Registro de la aplicación e informe de diagnóstico exportable.

El informe solo hace comprobaciones inofensivas (abrir puertos TCP, un GET / sin
credenciales y un ping) y nunca incluye contraseñas.
"""
from __future__ import annotations

import errno
import logging
import logging.handlers
import platform
import re
import socket
import subprocess
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .. import __version__
from ..drivers.protocols import load_protocol, protocol_path
from . import capture, discovery, traffic
from .catalog import CameraConfig, Catalog
from .paths import DATA_HOME

PORTS = (21, 22, 23, 80, 443, 554, 7777, 8000, 8080, 8443, 15740)
REPORT_DIR = DATA_HOME / "diagnosticos"


def app_log_path() -> Path:
    return traffic.LOG_DIR / "camremote.log"


def setup_logging() -> None:
    log = logging.getLogger("camremote")
    if any(isinstance(h, logging.handlers.RotatingFileHandler) for h in log.handlers):
        return
    traffic.LOG_DIR.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(app_log_path(), maxBytes=500_000, backupCount=2,
                                                   encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.info("CamRemote %s iniciado en %s", __version__, platform.platform())


# Windows tarda ~2 s en confirmar un puerto rechazado: con menos margen parecería "sin respuesta".
def check_port(ip: str, port: int, timeout: float = 3.5) -> str:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return "ABIERTO"
    except ConnectionRefusedError:
        return "rechazado"
    except TimeoutError:
        return "sin respuesta"
    except OSError as e:
        return f"error ({errno.errorcode.get(e.errno or 0, e.errno)}: {e.strerror or e})"


def ping(ip: str) -> str:
    if not re.fullmatch(r"[\w.\-:]+", ip) or ip.startswith("-"):
        return "no ejecutado (dirección no válida)"
    count = "-n" if sys.platform == "win32" else "-c"
    try:
        r = subprocess.run(["ping", count, "2", ip], capture_output=True, timeout=12,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as e:
        return f"no disponible ({e.__class__.__name__})"
    out = r.stdout.decode("cp850" if sys.platform == "win32" else "utf-8", "replace")
    return "\n".join("      " + line.strip() for line in out.splitlines() if line.strip())


def http_summary(ip: str, port: int) -> str:
    text = discovery._fetch(f"http://{ip}:{port}/", timeout=3)
    if not text:
        return "sin respuesta HTTP legible"
    headers, _, body = text.partition("\n\n")
    keep = [h for h in headers.splitlines() if not h.lower().startswith("set-cookie")]
    title = re.search(r"<title>\s*([^<]{0,80}?)\s*</title>", body, re.I)
    brand, model = discovery.identify(text)
    return "\n".join(["      " + h for h in keep] +
                     [f"      título: {title.group(1) if title else '—'}",
                      f"      identificación: marca={brand or '?'} modelo={model or '?'}"])


def analyse(host: str, driver: str, ports: dict[int, str], local: list[str]) -> list[str]:
    """Pistas en lenguaje llano. Son indicios, no certezas."""
    out = []
    expected = 7777 if driver == "arri_cap" else 80  # 7777: sin confirmar en documentación de ARRI
    if host in local:
        out.append("Esa IP es la de ESTE equipo, no la de la cámara.")
    elif re.fullmatch(r"\d+\.\d+\.\d+\.\d+", host):
        net = host.rsplit(".", 1)[0]
        same = any(ip.rsplit(".", 1)[0] == net for ip in local) or (
            host.startswith("169.254.") and any(ip.startswith("169.254.") for ip in local))
        if not same and net == "192.168.153":
            out.append("192.168.153.1 es la IP fija del Wi-Fi propio de las cámaras ARRI (según el manual de la "
                       "ALEXA Mini LF): conecta este equipo a la red Wi-Fi de la cámara.")
        elif not same:
            out.append(f"Este equipo no tiene ninguna IP en la red {net}.x. Pon en el adaptador por el que va "
                       f"la cámara una IP fija de esa red (p. ej. {net}.200, máscara 255.255.255.0), "
                       "o usa en la app la IP que muestre el menú de red de la cámara.")
        if host.endswith(".1") and net != "192.168.153":
            out.append("Una IP acabada en .1 es la cámara solo si estás conectado a su propio Wi-Fi; en una red "
                       "normal suele ser el router.")
    if any(ip.startswith("169.254.") for ip in local):
        out.append("Hay adaptadores con IP 169.254.x.x (sin DHCP, típico de cable directo). Si la cámara va por "
                   "ese cable, busca también en el rango 169.254 que indique la cámara.")
    state = ports.get(expected)
    if state == "rechazado" and driver in ("arri_web", "sony_web", "sony_http"):
        out.append(f"El equipo en {host} contesta pero no sirve el control web (puerto 80): IP de otro aparato "
                   "o acceso Wi-Fi/web desactivado en la cámara.")
    elif state == "rechazado":
        out.append(f"El equipo en {host} contesta pero no hay ningún servicio en el puerto {expected}: IP de "
                   "otro aparato, CAP desactivado (Menu > System > Camera Access Protocol) o puerto distinto "
                   "(el 7777 de ARRI no está confirmado).")
    elif state == "sin respuesta":
        out.append(f"No llega respuesta de {host}:{expected}: IP, cable/Wi-Fi, red o cortafuegos.")
    elif state == "ABIERTO":
        out.append(f"El puerto {expected} está abierto. Si la app no controla la cámara, falta el protocolo "
                   "(ver más abajo) o no es una cámara.")
    others = [p for p, s in ports.items() if s == "ABIERTO" and p != expected]
    if others:
        out.append(f"Otros puertos abiertos: {', '.join(map(str, others))}.")
    return out


def _tail(path: Path, lines: int) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except OSError:
        return "(no existe)"


def redact(text: str, secrets: list[str]) -> str:
    for s in filter(None, secrets):
        raw = s.encode()
        for form in (raw.hex(" "), raw.hex()):
            text = text.replace(form, "[CONTRASEÑA]")
        text = text.replace(s, "[CONTRASEÑA]")
    return text


def build_report(cameras: list[CameraConfig], states: dict | None = None, catalog: Catalog | None = None,
                 out_dir: Path | None = None, ports=PORTS, run_ping: bool = True) -> tuple[Path, list[str]]:
    """Bloqueante (llamar desde un hilo). Devuelve (fichero zip, pistas principales).
    El zip lleva informe.txt y, si la cámara sirve una web, copia de sus ficheros."""
    web_files: dict[str, bytes] = {}
    catalog = catalog or Catalog()
    states = states or {}
    local = discovery.local_ips()
    findings: list[str] = []
    r = [f"INFORME DE DIAGNÓSTICO CamRemote {__version__}",
         f"Fecha: {time.strftime('%Y-%m-%d %H:%M:%S')}",
         f"Sistema: {platform.platform()}  Python {platform.python_version()}",
         f"IPs de este equipo: {', '.join(local) or 'ninguna'}",
         "(Contiene direcciones IP de tu red y registros de la app. No contiene contraseñas.)", ""]

    if not cameras:
        r.append("No hay cámaras configuradas.")
    for cfg in cameras:
        model = catalog.models[cfg.model_id]
        r += ["=" * 70, f"CÁMARA «{cfg.name}»  modelo={model.name}  driver={model.driver}",
              f"IP: {cfg.host}  simulación={cfg.simulate}  contraseña={'sí' if cfg.password else 'no'}  "
              f"usuario={'propio' if cfg.user else 'por defecto'}"]
        st = states.get(cfg.id)
        if st:
            r += [f"Estado en la app: {st.status}", f"Último error: {st.error or '—'}",
                  f"Detalle técnico: {getattr(st, 'detail', None) or '—'}"]
        if cfg.simulate:
            r.append("Modo simulación: no se prueba la red.")
            continue
        with ThreadPoolExecutor(max_workers=len(ports)) as pool:
            results = dict(zip(ports, pool.map(lambda p: check_port(cfg.host, p), ports)))
        r += ["Puertos TCP:"] + [f"      {p:5} {s}" for p, s in results.items()]
        for p in (p for p in results if results[p] == "ABIERTO" and p in (80, 8000, 8080)):
            r += [f"HTTP puerto {p}:", http_summary(cfg.host, p)]
        for p in (p for p in results if results[p] == "ABIERTO" and p in (80, 8000, 8080)):
            files, notes = capture.capture_web(cfg.host, p, cfg.password, user=cfg.user or "admin")
            if not files and any("-> 401" in n for n in notes):
                findings.append(f"{cfg.name}: la cámara ha rechazado el usuario o la contraseña (401). Corrígelos y repite el informe.")
                r.append("USUARIO O CONTRASEÑA RECHAZADOS (401): no se ha podido copiar la web.")
            r += [f"Interfaz web del puerto {p}: {len(files)} fichero(s) copiados"] + [f"      {n}" for n in notes]
            for name, body in files.items():
                for secret in filter(None, [cfg.password]):
                    body = body.replace(secret.encode(), b"[CONTRASENA]")
                web_files[f"web/{capture.safe_name(cfg.name)}_{p}/{capture.safe_name(name)}"] = body
        if run_ping:
            r += ["Ping:", ping(cfg.host)]
        hints = analyse(cfg.host, model.driver, results, local)
        r += ["Pistas:"] + [f"  - {h}" for h in hints]
        findings += [f"{cfg.name}: {h}" for h in hints]

    r += ["", "=" * 70, "PROTOCOLOS"]
    for name in ("arri_web", "sony_web", "arri_cap", "sony_http"):
        p = load_protocol(name)
        r.append(f"{name}: verified={p.get('verified')}  fichero={protocol_path(name).name}  "
                 f"puerto={p.get('port')}")

    r += ["", "=" * 70, "REGISTRO DE LA APP (últimas 150 líneas)", _tail(app_log_path(), 150)]
    logs = sorted((p for p in traffic.LOG_DIR.glob("*.log") if p.name != "camremote.log"),
                  key=lambda p: p.stat().st_mtime, reverse=True)[:6]
    for p in logs:
        r += ["", f"--- TRÁFICO {p.name} (últimas 40 líneas)", _tail(p, 40)]

    out_dir = out_dir or REPORT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"CamRemote_diagnostico_{time.strftime('%Y%m%d-%H%M%S')}.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        # utf-8-sig: el Bloc de notas muestra bien los acentos.
        z.writestr("informe.txt", redact("\n".join(r), [c.password for c in cameras]).encode("utf-8-sig"))
        for name, body in web_files.items():
            z.writestr(name, body)
    return path, findings


def open_folder(path: Path) -> None:
    try:
        if sys.platform == "win32":
            subprocess.Popen(["explorer", f"/select,{path}"])
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path.parent)])
    except OSError:  # móvil: no hay explorador de archivos que abrir así
        logging.getLogger("camremote").info("Informe en %s", path)
