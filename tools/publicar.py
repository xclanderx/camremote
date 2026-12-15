"""Publica la versión actual en GitHub y deja solo las tres últimas.

    python tools/publicar.py --estado        qué hay publicado (no cambia nada)
    python tools/publicar.py "Qué cambia"    etiqueta, versión con sus instaladores y limpieza

Antes: subir el código (git push) y generar los instaladores en dist/. La versión sale de
`camremote/__init__.py`. Usa la sesión de GitHub que guarda git; no la muestra ni la escribe.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from camremote import __version__  # noqa: E402
from camremote.core.updates import REPOSITORY, number  # noqa: E402

KEEP = 3
API = f"https://api.github.com/repos/{REPOSITORY}"
ASSETS = ("CamRemote.exe", "CamRemote.apk", "CamRemote-mac.zip", "CamRemote-linux.zip",
          "CamRemote-todas-las-versiones.zip")


def token() -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    out = subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n",
                         capture_output=True, text=True, env=env, timeout=60)
    found = dict(line.split("=", 1) for line in out.stdout.splitlines() if "=" in line)
    if not found.get("password"):
        raise SystemExit("No hay sesión de GitHub guardada: ejecuta «git push» e inicia sesión.")
    return found["password"]


def call(secret: str, method: str, url: str, body=None, kind: str = "application/json", size: int | None = None):
    headers = {"Authorization": f"Bearer {secret}", "Accept": "application/vnd.github+json",
               "User-Agent": "CamRemote"}
    if body is not None:
        headers["Content-Type"] = kind
    if size is not None:
        headers["Content-Length"] = str(size)
    if isinstance(body, dict):
        body = json.dumps(body).encode()
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=900) as reply:
            text = reply.read()
    except urllib.error.HTTPError as e:
        raise SystemExit(f"GitHub ha respondido {e.code} a {method} {url.split('?')[0]}: "
                         f"{e.read().decode('utf-8', 'replace')[:300]}") from None
    return json.loads(text) if text else None


def send(secret: str, url: str, f: Path) -> None:
    """Sube un fichero grande con curl: urllib se cortaba a los ~90 s en esta red. El token va por stdin."""
    config = (f'header = "Authorization: Bearer {secret}"\nheader = "Accept: application/vnd.github+json"\n'
              'header = "Content-Type: application/octet-stream"\nuser-agent = "CamRemote"\n')
    out = subprocess.run(["curl.exe" if os.name == "nt" else "curl", "-sS", "--fail", "--max-time", "1800",
                          "-K", "-", "-X", "POST", "--data-binary", f"@{f}", url, "-o", os.devnull],
                         input=config, capture_output=True, text=True)
    if out.returncode:
        raise OSError(out.stderr.replace(secret, "***").strip()[-200:] or f"curl {out.returncode}")


def surplus(releases: list[dict], keep: int = KEEP) -> list[dict]:
    """Versiones que sobran: todas menos las `keep` de número más alto. Lo que no sea «vX.Y.Z» no se toca."""
    numbered = [r for r in releases if number(str(r.get("tag_name", "")))]
    return sorted(numbered, key=lambda r: number(r["tag_name"]), reverse=True)[keep:]


def main() -> None:
    secret = token()
    repo = call(secret, "GET", API)
    releases = call(secret, "GET", f"{API}/releases?per_page=100")
    if sys.argv[1:] == ["--estado"]:
        print(f"{repo['full_name']}: {repo['visibility']}, rama {repo['default_branch']}")
        print("versiones:", ", ".join(r["tag_name"] for r in releases) or "ninguna")
        return
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    tag = f"v{__version__}"
    same = [r for r in releases if r["tag_name"] == tag]
    if any(not r["draft"] for r in same):
        raise SystemExit(f"{tag} ya está publicada: sube el número en camremote/__init__.py")
    files = [ROOT / "dist" / name for name in ASSETS]
    if missing := [f.name for f in files if not f.exists()]:
        raise SystemExit(f"faltan instaladores en dist/: {', '.join(missing)}")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                          check=True).stdout.strip()
    # en borrador hasta tener todos los ficheros, para que la app no anuncie una versión a medias
    release = same[0] if same else call(
        secret, "POST", f"{API}/releases",
        {"tag_name": tag, "target_commitish": head, "name": f"CamRemote {__version__}",
         "body": sys.argv[1], "draft": True})  # un borrador a medias de un intento anterior se reutiliza
    upload = release["upload_url"].split("{")[0]
    for f in files:
        for attempt in range(1, 6):
            done = {a["name"]: a for a in call(secret, "GET", release["url"])["assets"]}
            if (a := done.get(f.name)) and a["state"] == "uploaded" and a["size"] == f.stat().st_size:
                break  # ya está entero
            if a:
                call(secret, "DELETE", a["url"])  # restos de un envío cortado
            try:
                send(secret, f"{upload}?name={f.name}", f)
                break
            except (OSError, SystemExit) as e:  # la red del rodaje se corta: se vuelve a intentar
                print(f"  {f.name}: intento {attempt} fallido ({str(e)[:90]})", flush=True)
                if attempt == 5:
                    raise SystemExit(f"No se ha podido subir {f.name}. Vuelve a ejecutar el script: sigue donde lo dejó.")
                time.sleep(5 * attempt)
        print("subido", f.name, flush=True)
    call(secret, "PATCH", release["url"], {"draft": False, "make_latest": "true"})
    print("publicada", tag)
    for old in surplus(call(secret, "GET", f"{API}/releases?per_page=100")):
        call(secret, "DELETE", old["url"])
        call(secret, "DELETE", f"{API}/git/refs/tags/{old['tag_name']}")
        print("borrada la antigua", old["tag_name"])


if __name__ == "__main__":
    main()
