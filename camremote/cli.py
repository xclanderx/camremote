"""CLI sin interfaz gráfica: pensado para pruebas rápidas y para el agente.

Ejemplos:
  python -m camremote.cli models
  python -m camremote.cli validate
  python -m camremote.cli status --model alexa35 --host 192.168.1.50 [--password X] [--sim]
  python -m camremote.cli set ei 1600 --model venice2 --host 10.0.0.20 --sim
  python -m camremote.cli rec on --model burano --host 10.0.0.21
  python -m camremote.cli probe --host 192.168.1.50
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import threading
import time
from pathlib import Path

from .core import diagnostics
from .core.catalog import CameraConfig, CameraStore, Catalog
from .core.discovery import discover, parse_subnets
from .core.driver import CameraSession
from .core.params import Param, format_value
from .core.paths import DATA_HOME
from .core.traffic import LOG_DIR
from .drivers import create_driver
from .drivers.protocols import load_protocol, protocol_path


def _parse_value(s: str):
    for t in (int, float):
        try:
            return t(s)
        except ValueError:
            pass
    return s


def validate() -> int:
    """Informe de qué está mapeado/verificado en cada protocolo."""
    rc = 0
    for name in ("arri_cap", "sony_http"):
        p = load_protocol(name)
        print(f"\n== {name}  ({protocol_path(name)})  verified={p.get('verified')}")
        if name == "arri_cap":
            groups = {"message_types": p["message_types"], "commands": p["commands"],
                      "variables": {k: v.get("id") for k, v in p["variables"].items()}}
        else:
            groups = {"status.path": {"path": p["status"]["path"]}, "status.fields": p["status"]["fields"],
                      "set": {k: v.get("path") for k, v in p["set"].items()},
                      "rec": {"rec_start": p["rec_start"]["path"], "rec_stop": p["rec_stop"]["path"]}}
        for g, items in groups.items():
            done = [k for k, v in items.items() if v not in (None, "")]
            todo = [k for k, v in items.items() if v in (None, "")]
            print(f"  {g:14} {len(done)}/{len(items)} mapeados" + (f"  · pendientes: {', '.join(todo)}" if todo else ""))
            if todo:
                rc = 1
    return rc


def probe(host: str) -> int:
    """Comprueba qué puertos de control responden (ARRI CAP 7777, HTTP 80/443)."""
    for port, label in ((7777, "ARRI CAP"), (80, "HTTP"), (443, "HTTPS")):
        try:
            with socket.create_connection((host, port), timeout=2):
                print(f"  {port:5} abierto   ({label})")
        except OSError as e:
            print(f"  {port:5} cerrado   ({label}: {e.__class__.__name__})")
    return 0


def run_session(args, action) -> int:
    cat = Catalog()
    model = cat.models[args.model]
    cfg = CameraConfig(name=args.name or model.name, model_id=model.id, host=args.host,
                       password=args.password or "", simulate=args.sim, user=args.user or "")
    changed = threading.Event()
    sess = CameraSession(create_driver(cfg, model), lambda s: changed.set())
    sess.start()
    deadline = time.time() + args.timeout
    while not sess.state.connected and time.time() < deadline:
        changed.wait(0.2); changed.clear()
    if not sess.state.connected:
        print(f"ERROR: no conecta ({sess.state.error})", file=sys.stderr)
        sess.stop()
        return 2
    action(sess)
    time.sleep(1.5)
    st = sess.state
    out = {p.value: st.values.get(p) for p in Param}
    if args.json:
        print(json.dumps({"status": st.status, "error": st.error, "values": out,
                          "unsupported": sorted(p.value for p in st.unsupported)}, default=str, indent=2))
    else:
        print(f"{cfg.name} [{model.name}] {cfg.host} -> {st.status}" + (f"  ERROR: {st.error}" if st.error else ""))
        for p in Param:
            mark = "  (sin mapear)" if p in st.unsupported else ""
            print(f"  {p.value:9} {format_value(p, st.values.get(p))}{mark}")
        print(f"\nTráfico registrado en: {LOG_DIR}")
    sess.stop()
    return 1 if st.error else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="camremote")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("models")
    sub.add_parser("validate")
    sub.add_parser("diagnose")
    pr = sub.add_parser("probe"); pr.add_argument("--host", required=True)
    di = sub.add_parser("discover"); di.add_argument("--subnet", help="p. ej. 192.168.1 (por defecto, la propia)")

    def cam(p):
        p.add_argument("--model", required=True); p.add_argument("--host", required=True)
        p.add_argument("--user"); p.add_argument("--password"); p.add_argument("--name"); p.add_argument("--sim", action="store_true")
        p.add_argument("--json", action="store_true"); p.add_argument("--timeout", type=float, default=8)
    cam(sub.add_parser("status"))
    s = sub.add_parser("set"); s.add_argument("param", choices=[p.value for p in Param]); s.add_argument("value"); cam(s)
    r = sub.add_parser("rec"); r.add_argument("state", choices=["on", "off"]); cam(r)
    a = ap.parse_args(argv)

    if a.cmd == "models":
        for m in Catalog().models.values():
            print(f"  {m.id:14} {m.brand:5} {m.name:15} driver={m.driver}")
        return 0
    if a.cmd == "diagnose":
        diagnostics.setup_logging()
        store = CameraStore(DATA_HOME / "cameras.json")
        path, findings = diagnostics.build_report(store.load())
        print(*findings, f"Informe: {path}", sep="\n")
        return 0
    if a.cmd == "validate":
        return validate()
    if a.cmd == "probe":
        return probe(a.host)
    if a.cmd == "discover":
        found = discover(parse_subnets(a.subnet) if a.subnet else None)
        for d in found:
            print(f"  {d.ip:15} {d.brand or '?':5} {d.model_id or d.name or '-':14} "
                  f"puertos={sorted(d.ports)} {', '.join(d.evidence)}")
        print(f"{len(found)} equipo(s)")
        return 0
    if a.cmd == "status":
        return run_session(a, lambda s: None)
    if a.cmd == "set":
        return run_session(a, lambda s: s.set(Param(a.param), _parse_value(a.value)))
    if a.cmd == "rec":
        return run_session(a, lambda s: s.record(a.state == "on"))
    return 1


if __name__ == "__main__":
    sys.exit(main())
