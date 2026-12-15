"""Arranque desde el código: instala lo que falte (solo la primera vez) y abre CamRemote.

Lo usan ejecutar.bat (Windows), ejecutar.command (macOS) y ejecutar.sh (Linux). Las apps empaquetadas
(.exe, .apk) ya llevan todo dentro y no pasan por aquí. Solo biblioteca estándar.
"""
from __future__ import annotations

import os
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REQUIREMENTS = ROOT / "requirements.txt"
ENVIRONMENT = Path.home() / ".camremote" / "venv"  # propio: no toca el Python del sistema


def requirements(path: Path = REQUIREMENTS) -> dict[str, str]:
    lines = (line.split("#")[0].strip() for line in path.read_text("utf-8").splitlines())
    return dict(line.split("==", 1) for line in lines if line)


def venv_python(folder: Path) -> Path:
    return folder / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def ready(python: str | Path) -> bool:
    """True si ese intérprete ya tiene las versiones exactas que pide la app."""
    check = ("import sys; from importlib.metadata import version; "
             "sys.exit(any(version(n) != v for n, v in (a.split('==') for a in sys.argv[1:])))")
    wanted = [f"{n}=={v}" for n, v in requirements().items()]
    try:
        return subprocess.run([str(python), "-c", check, *wanted], capture_output=True).returncode == 0
    except OSError:
        return False


def install(folder: Path = ENVIRONMENT) -> Path:
    print("Primera vez: instalando lo que necesita CamRemote (hace falta internet)…", flush=True)
    venv.EnvBuilder(with_pip=True, clear=True).create(folder)
    python = venv_python(folder)
    subprocess.check_call([str(python), "-m", "pip", "install", "--disable-pip-version-check",
                           "-r", str(REQUIREMENTS)])
    return python


def interpreter() -> str | Path:
    for python in (sys.executable, venv_python(ENVIRONMENT)):
        if ready(python):
            return python
    return install()


def main() -> int:
    if sys.version_info < (3, 10):
        print("CamRemote necesita Python 3.10 o posterior.")
        return 1
    try:
        python = interpreter()
    except (OSError, subprocess.CalledProcessError) as e:
        print(f"No se ha podido instalar: {e}\nComprueba la conexión a internet y vuelve a abrirlo.")
        return 1
    os.chdir(ROOT)
    return subprocess.call([str(python), str(ROOT / "main.py"), *sys.argv[1:]])


if __name__ == "__main__":
    sys.exit(main())
