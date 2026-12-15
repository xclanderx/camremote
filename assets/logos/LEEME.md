# Logotipos de marca

Coloca aquí los logotipos oficiales y la app los usará automáticamente
en el selector de cámara, las tarjetas y la cabecera:

| Marca | Fichero                         |
|-------|---------------------------------|
| ARRI  | `arri.svg` (o `arri.png`)       |
| Sony  | `sony.svg` (o `sony.png`)       |

- Mejor SVG (se ve nítido a cualquier tamaño y en móvil).
- Los logos monocromos se tiñen de blanco para el tema oscuro. Si quieres
  los colores originales, en `camremote/ui/widgets.py` → `logo(..., color=None)`.
- Fuentes recomendadas: las áreas de prensa/medios de ARRI y de Sony.
  Las marcas son de sus propietarios; úsalas según sus normas de marca,
  sobre todo si distribuyes la app.

Mientras no haya fichero, se muestra el nombre de la marca en texto.
