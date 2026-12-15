# CamRemote

App nativa (Python + Flet) para controlar cámaras de cine ARRI y Sony sin su interfaz web oficial.
Hoy se usa en Windows; el objetivo es macOS, Linux, Android e iOS con el mismo código.

- Ejecutar: `python main.py` · Pruebas: `python -m unittest discover -s tests -t .`
- CLI (sin interfaz): `python -m camremote.cli --help` (`validate`, `probe`, `status`, `set`, `rec`).
- Protocolos = datos en `camremote/protocols/*.json`. `null` = sin verificar = no se envía. Nunca inventar valores.
- `camremote/core` y `camremote/drivers` deben seguir siendo Python puro (portabilidad a móvil).
- Agentes: `camera-protocol-engineer` (completar/verificar protocolos), `platform-porter` (empaquetar para otras plataformas).
- GitHub: `xclanderx/camremote` (rama `main`). Con cada versión nueva: subir el número en `camremote/__init__.py`, `pyproject.toml` y `build_exe.bat`, generar `dist/`, `git push` y `python tools/publicar.py "Qué cambia"`. Solo se conservan las tres últimas versiones (lo hace el script).
