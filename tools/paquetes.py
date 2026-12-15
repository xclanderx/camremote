"""Genera dist/CamRemote-mac.zip y dist/CamRemote-linux.zip (código + lanzador que instala lo que falte)."""
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parent.parent
COMMON = ["main.py", "arrancar.py", "requirements.txt", "README.md"]
FOLDERS = ["camremote", "assets"]
LAUNCHERS = {"mac": "ejecutar.command", "linux": "ejecutar.sh"}


def files():
    yield from (ROOT / name for name in COMMON)
    for folder in FOLDERS:
        yield from sorted(p for p in (ROOT / folder).rglob("*") if p.is_file() and "__pycache__" not in p.parts)


def add(z: zipfile.ZipFile, path: Path, mode: int) -> None:
    info = zipfile.ZipInfo("CamRemote/" + path.relative_to(ROOT).as_posix())
    info.external_attr = (0o100000 | mode) << 16  # permisos Unix, para que el lanzador sea ejecutable
    info.compress_type = zipfile.ZIP_DEFLATED
    z.writestr(info, path.read_bytes())


def main() -> None:
    (ROOT / "dist").mkdir(exist_ok=True)
    for system, launcher in LAUNCHERS.items():
        target = ROOT / "dist" / f"CamRemote-{system}.zip"
        with zipfile.ZipFile(target, "w") as z:
            for path in files():
                add(z, path, 0o644)
            add(z, ROOT / launcher, 0o755)
        print(target, target.stat().st_size)


if __name__ == "__main__":
    main()
