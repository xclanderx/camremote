"""Catálogo de marcas/modelos y configuración de cámaras guardadas."""
from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def normalize_ip(text: str) -> str:
    """«192.168.000.102», como lo muestra la cámara, es 192.168.0.102. Lo que no sea una IP, sin tocar."""
    text = text.strip()
    parts = text.split(".")
    if len(parts) == 4 and all(p.isascii() and p.isdigit() and len(p) <= 3 and int(p) <= 255 for p in parts):
        return ".".join(str(int(p)) for p in parts)
    return text


@dataclass(frozen=True)
class Brand:
    id: str
    name: str
    accent: str
    logo: str  # ruta relativa a assets/, sin extensión


@dataclass(frozen=True)
class CameraModel:
    id: str
    brand: str
    name: str
    driver: str
    options: dict  # fps, shutter, ei, nd -> lista; wb, tint -> [min, max]


@dataclass
class CameraConfig:
    name: str
    model_id: str
    host: str
    password: str = ""
    simulate: bool = False
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    user: str = ""  # usuario del control web; vacío = el del protocolo (admin en Sony)
    # IP local desde la que conectar. Solo hace falta si el PC tiene Wi-Fi de la cámara y otra red en el mismo
    # rango (p. ej. Spark 192.168.1.1 y el router de casa): vacío = que elija el sistema.
    source_ip: str = ""
    # identificación en la app: letra mayúscula (A-Cam, B-Cam…) y color; se asignan solos si están vacíos
    letter: str = ""
    color: str = ""
    # tarjeta de red de la cámara: permite encontrarla si el router le da otra IP. Se aprende al conectar.
    mac: str = ""

    def __post_init__(self):
        self.host = normalize_ip(self.host)


class Catalog:
    def __init__(self, path: Path = DATA_DIR / "cameras.json"):
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.brands = {k: Brand(k, **v) for k, v in raw["brands"].items()}
        self.models: dict[str, CameraModel] = {}
        for mid, m in raw["models"].items():
            m = dict(m)
            brand, name, driver = m.pop("brand"), m.pop("name"), m.pop("driver")
            self.models[mid] = CameraModel(mid, brand, name, driver, m)

    def models_for(self, brand_id: str) -> list[CameraModel]:
        return [m for m in self.models.values() if m.brand == brand_id]


class CameraStore:
    """Guarda las cámaras configuradas en un JSON en la carpeta del usuario."""

    def __init__(self, path: Path):
        self.path = path

    # letra, color y tarjeta van en un fichero aparte: las versiones anteriores descartan la lista entera si
    # cameras.json trae campos que no conocen
    IDENTITY = ("letter", "color", "mac")

    @property
    def identity_path(self) -> Path:
        return self.path.with_name("identity.json")

    def load(self) -> list[CameraConfig]:
        if not self.path.exists():
            return []
        try:
            known = {f.name for f in fields(CameraConfig)}
            cams = [CameraConfig(**{k: v for k, v in c.items() if k in known})
                    for c in json.loads(self.path.read_text(encoding="utf-8-sig"))]
        except (ValueError, TypeError, AttributeError):
            return []
        try:
            identity = json.loads(self.identity_path.read_text(encoding="utf-8-sig"))
            for cam in cams:
                for key in self.IDENTITY:
                    setattr(cam, key, identity.get(cam.id, {}).get(key, getattr(cam, key)))
        except (OSError, ValueError, AttributeError):
            pass
        return cams

    def save(self, cams: list[CameraConfig]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Nota: la contraseña se guarda en local. En móvil usar el keystore del SO.
        plain = [{k: v for k, v in asdict(c).items() if k not in self.IDENTITY} for c in cams]
        self.path.write_text(json.dumps(plain, indent=2), encoding="utf-8")
        identity = {c.id: {k: getattr(c, k) for k in self.IDENTITY} for c in cams}
        self.identity_path.write_text(json.dumps(identity, indent=2), encoding="utf-8")
