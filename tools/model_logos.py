"""Prepara assets/models/<modelo>.png a partir de los logotipos del usuario (requiere Pillow).

  python tools/model_logos.py <carpeta con los png originales>

La app es oscura: las partes negras o grises (letras) pasan a claro; los colores de marca
(amarillo ARRI) y las letras oscuras que van sobre ese amarillo se respetan.
"""
import sys
from pathlib import Path

from PIL import Image

NAMES = {  # fichero original -> id de modelo del catálogo
    "alexa-35": "alexa35", "alexa-mini-lf": "alexa_mini_lf", "alexa-mini": "alexa_mini",
    "pixboom-spark": "pixboom_spark", "sony-venice-2": "venice2", "sony-venice": "venice",
}
LIGHT = (232, 234, 237)
MONO = {"pixboom-spark", "sony-venice-2", "sony-venice"}  # negro puro: todo a claro
GREY_LETTERS = {"alexa-mini-lf", "alexa-mini"}  # letras grises junto a una pastilla amarilla


def convert(src: Path, dst: Path, stem: str) -> None:
    im = Image.open(src).convert("RGBA")
    im = im.crop(im.getchannel("A").getbbox())
    if stem in MONO or stem in GREY_LETTERS:
        px = im.load()
        # donde empieza la pastilla amarilla: a su izquierda, todo lo gris o negro son letras
        pill = min((x for x in range(im.width) for y in range(im.height)
                    if px[x, y][3] > 200 and px[x, y][0] > 200 and px[x, y][2] < 80), default=im.width)
        for y in range(im.height):
            for x in range(im.width):
                r, g, b, a = px[x, y]
                grey = max(r, g, b) - min(r, g, b) <= 14
                if a and (stem in MONO or (grey and r <= 190 and (r >= 70 or x < pill - 4))):
                    px[x, y] = (*LIGHT, a)
    if im.width > 640:
        im = im.resize((640, round(im.height * 640 / im.width)), Image.LANCZOS)
    im.save(dst, optimize=True)


def main() -> None:
    folder = Path(sys.argv[1])
    out = Path(__file__).resolve().parent.parent / "assets" / "models"
    out.mkdir(parents=True, exist_ok=True)
    for stem, model in NAMES.items():
        if (src := folder / f"{stem}.png").exists():
            convert(src, out / f"{model}.png", stem)
            print(model, Image.open(out / f"{model}.png").size)


if __name__ == "__main__":
    main()
