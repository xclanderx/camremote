"""Piezas visuales reutilizables: tema, logotipos de marca, tarjetas."""
from __future__ import annotations

from pathlib import Path

import flet as ft

from ..core.paths import DATA_HOME
from ..core.catalog import Brand

ASSETS = Path(__file__).resolve().parents[2] / "assets"

BG = "#0B0D10"
PANEL = "#14171C"
PANEL_2 = "#1B1F26"
LINE = "#262B33"
TEXT = "#E8EAED"
MUTED = "#8A929E"
REC_RED = "#E5322D"
OK_GREEN = "#2ECC71"
WARN = "#F5A623"
# sólidos y bien distintos: rojo, naranja, ámbar, amarillo, lima, verde, verde oscuro, turquesa, cian, celeste,
# azul, índigo, morado, magenta, rosa, granate, marrón, arena, gris y blanco
CAMERA_COLORS = ("#E50914", "#FF6D00", "#FFAB00", "#FFEA00", "#AEEA00", "#00C853", "#1B7A2F", "#00897B", "#00E5FF",
                 "#0091EA", "#1D4ED8", "#4527A0", "#8E24AA", "#F500C4", "#FF80AB", "#8E1B1B", "#795034", "#C8A165",
                 "#8C9299", "#FFFFFF")
# colores de versiones anteriores -> su equivalente sólido
OLD_COLORS = {"#4DA3FF": "#1D4ED8", "#F5A623": "#FF6D00", "#2ECC71": "#00C853", "#E56BD0": "#F500C4",
              "#F2E14C": "#FFEA00", "#4FE0D6": "#00E5FF", "#FF6B5E": "#E50914", "#A98BFF": "#8E24AA",
              "#9AA4B2": "#8C9299"}
USER_ICONS = DATA_HOME / "icons"  # fotos o dibujos propios: <modelo>.png|.svg


def logo(brand: Brand, height: float = 28, color: str | None = TEXT) -> ft.Control:
    """Logotipo real de la marca si existe en assets/logos/<marca>.svg|.png.

    Si el logo es monocromo, `color` lo tiñe (blanco sobre fondo oscuro).
    Pasa color=None para mostrarlo con sus colores originales.
    Sin fichero de logo se muestra un rótulo de texto como reserva.
    """
    for ext in ("svg", "png"):
        if (ASSETS / f"{brand.logo}.{ext}").exists():
            return ft.Image(
                src=f"{brand.logo}.{ext}", height=height, fit=ft.BoxFit.CONTAIN,
                color=color, color_blend_mode=ft.BlendMode.SRC_IN if color else None,
                semantics_label=brand.name,
            )
    # Reserva: rótulo tipográfico (no es el logotipo oficial)
    if brand.id == "sony":
        return ft.Text(brand.name.upper(), size=height * 0.8, weight=ft.FontWeight.BOLD,
                       font_family="Times New Roman", color=color or TEXT, style=ft.TextStyle(letter_spacing=height * 0.12))
    return ft.Text(brand.name.upper(), size=height * 0.8, weight=ft.FontWeight.W_900,
                   color=color or TEXT, style=ft.TextStyle(letter_spacing=height * 0.05, italic=True))


def camera_icon(model, color: str, width: float = 36) -> ft.Control:
    """Silueta del modelo (assets/cameras/<id>.svg), teñida con el color de la cámara.
    Un fichero propio en ~/.camremote/icons tiene prioridad y se muestra sin teñir."""
    for ext in ("png", "jpg", "svg"):
        own = USER_ICONS / f"{model.id}.{ext}"
        if own.exists():
            return ft.Image(src=str(own), width=width, height=width * 0.7, fit=ft.BoxFit.CONTAIN)
    if (ASSETS / "cameras" / f"{model.id}.svg").exists():
        return ft.Image(src=f"cameras/{model.id}.svg", width=width, height=width * 0.7, fit=ft.BoxFit.CONTAIN,
                        color=color, color_blend_mode=ft.BlendMode.SRC_IN, semantics_label=model.name)
    return ft.Icon(ft.Icons.VIDEOCAM, color=color, size=width * 0.7)

def model_logo(model, height: float = 18) -> ft.Control:
    """Logotipo del modelo (assets/models/<id>.png, con sus colores); sin fichero, el nombre en texto."""
    if (ASSETS / "models" / f"{model.id}.png").exists():
        return ft.Image(src=f"models/{model.id}.png", height=height, fit=ft.BoxFit.CONTAIN, semantics_label=model.name)
    return ft.Text(model.name, size=height * 0.85, weight=ft.FontWeight.W_700, color=TEXT, max_lines=1)


def ink_on(color: str) -> str:
    """Negro o blanco, el que más contraste dé sobre `color` (#RRGGBB)."""
    if not (color.startswith("#") and len(color) == 7):
        return "#101215"
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return "#101215" if r * 299 + g * 587 + b * 114 > 128000 else "#FFFFFF"


def letter_badge(letter: str, color: str, size: float = 30) -> ft.Container:
    """Letra de cámara sobre su color, como la identificación A/B/C de rodaje."""
    return ft.Container(
        ft.Text(letter or "?", size=size * 0.6, weight=ft.FontWeight.W_900,
                color=ink_on(color), text_align=ft.TextAlign.CENTER),
        width=size, height=size, bgcolor=color, border_radius=size * 0.2, alignment=ft.Alignment.CENTER)


def status_dot(color: str, size: int = 10) -> ft.Container:
    return ft.Container(width=size, height=size, border_radius=size, bgcolor=color)


def section_label(text: str) -> ft.Text:
    return ft.Text(text.upper(), size=11, color=MUTED, weight=ft.FontWeight.W_600,
                   style=ft.TextStyle(letter_spacing=1.2))
