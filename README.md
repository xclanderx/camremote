# CamRemote

Control remoto nativo de cámaras de cine **ARRI** (ALEXA 35, Mini LF, Mini, LF) y **Sony** (VENICE 2, BURANO, FX6),
sin la interfaz web oficial. Un solo código en Python + Flet: hoy Windows y después macOS, Linux, Android e iOS.

## Arrancar

```powershell
python -m pip install "flet[all]"
python main.py
```

Doble clic en `ejecutar.bat` también sirve.

## Qué hace
- Selector de cámara por **marca con su logotipo** → modelo → IP/contraseña. Modo simulación para probar sin cámara.
- **Buscar en la red** (en «Añadir cámara», por Wi-Fi y Ethernet; con cable directo sin DHCP usa además ARP y mDNS):
  detecta solo las redes activas del equipo, barre su rango /24 (puertos 7777, 80 y 443) y pregunta por SSDP.
  Solo se listan los equipos reconocidos como cámara; el resto queda plegado en «Ver otros equipos». Al elegir un resultado se rellenan marca, modelo (si se reconoce) e IP. La identificación es orientativa y
  no se envía ninguna orden. En las ARRI el modelo exacto
  (ALEXA 35, Mini, Mini LF) lo declara la propia cámara; la ALEXA LF aún no se reconoce sola. Sony no dice su modelo
  sin contraseña: se muestra si la cámara ya está en tu lista. También: `python -m camremote.cli discover --subnet 192.168.1`.
- Varias cámaras a la vez: tarjeta por cámara con estado, REC y timecode. **REC ALL / STOP ALL** (F9 / F10).
- **REC y STOP sincronizados**, **igualar time code**, **igualar cámaras** y **perfiles de configuración** (ver abajo).
- Panel por cámara: REC grande, timecode, clip, media, batería y temperatura; FPS, shutter, EI, WB, tint y ND táctiles.
- Diseño adaptable: barra lateral en escritorio y pantallas apiladas en móvil.
- Reconexión automática y un registro del tráfico en bruto por cámara (`~/.camremote/logs`).

## Conectar con la cámara
- **ARRI**: el Wi-Fi propio de la cámara usa la IP fija `192.168.153.1`. La app usa el mismo control web (puerto 80)
  que sirve la cámara, así que necesita la licencia de control Wi-Fi (WiFi Remote Access).
- **Informe de diagnóstico** (barra lateral): genera un `.zip` en `%USERPROFILE%\.camremote\diagnosticos` con puertos,
  registros y, si la cámara sirve una web, copia de sus ficheros (solo GET).

## Estado del control
| Marca | Estado |
|---|---|
| ARRI | Implementado (`arri_web`): EI, ND, FPS, shutter, WB, tint, REC/STOP, timecode (sin fotogramas: la cámara no los da), clip, media, batería, temperatura del sensor y MENU. **Probado en una ALEXA 35 real** (04/12/2026). En MENU, la cámara ignora parte de los ajustes según su configuración y la app lo avisa. LF sin comprobar. |
| Sony VENICE 2 | Implementado (`sony_web`): EI, ND, FPS (Slow & Quick), shutter, WB y tinte (en modo temperatura/tinte), REC/STOP, AWB, timecode, clip, media, batería y los ajustes de menú que la web cambia directamente. **Probado en una VENICE 2 real** (04/12/2026). Algunos ajustes la cámara los ignora según su configuración (p. ej. DF/NDF a 25p); la app lo avisa. |
| PIXBOOM Spark | Implementado (`pixboom_web`, WebSocket de eventos + HTTP de su web de control): FPS, shutter, EI, WB (se ajusta a la opción más cercana), resolución, REC/STOP, clip, temperatura, batería y reproducción (abrir, reproducir, pausa, clip anterior/siguiente, ir al clip, volver a directo). **Probado en una Spark real** (09/12/2026). Sin ND, timecode ni minutos de tarjeta (la cámara no los da). **Solo admite un cliente de control**: al conectar CamRemote se desconecta su web oficial y viceversa. Si el PC tiene el Wi-Fi de la Spark (192.168.1.1) y otra red en el mismo rango, la app prueba cada IP local hasta dar con la interfaz correcta (o fíjala con la variable `CAMREMOTE_SOURCE_IP`). |
| ARRI ALEXA Mini LF | Mismo driver `arri_web`. **Probado en una Mini LF real** (09/12/2026), incluida la reproducción; no tiene pre-grabación (la app la oculta). CAP (puerto 5055) sin implementar: no hay especificación. |
| ARRI ALEXA Mini | Mismo driver `arri_web`, con su pantalla de menú propia. **Probado en una Mini real** (10/12/2026): REC/STOP, time code, perfiles e igualado de un ajuste. |
| Sony BURANO / FX6 | Sin implementar: hace falta el informe de diagnóstico de cada una. |
| Sony FX3 / FX3A | PTP-IP (emparejar la primera vez): EI/ISO, ángulo, kelvin, imagen en directo, REC/STOP, tiempo de tarjeta y 25 fps (solo lectura) |

La primera vez en una cámara real, prueba con ella fuera de rodaje: cambia primero un ajuste inocuo (WB o EI),
compruébalo en la cámara y solo después REC.

Las listas de valores y las órdenes de grabación de ARRI se leen de la propia cámara en cada conexión. Lo que la
cámara no declare no se envía. En Sony (y en el antiguo `arri_cap`, TCP) lo que esté a `null` en
`camremote/protocols/*.json` tampoco se envía. Para completarlo, el agente `camera-protocol-engineer`.

- **Sony**: en «Añadir/Editar cámara» se indican usuario (vacío = `admin`) y contraseña del control web.

## Pantallas
- **MAIN**: disposición y colores de la pantalla de inicio de ARRI; en Sony, una aproximación en negro y ámbar.
- **MENU en ARRI**: solo la pantalla de la cámara, con la estructura y el aspecto propios de cada modelo
  (`camremote/data/menus/`: ALEXA 35, Mini LF y Mini sacados de las cámaras reales; ALEXA LF, del simulador online de ARRI,
  sin cámara para verificarlo). Se navega y se editan listas, números, textos y casillas. Las órdenes que no son un
  ajuste (borrar tarjeta, ajustes de fábrica, actualizar, exportar registros, calibrar motores…) se ven pero no se
  envían: hay que hacerlas en la cámara. «Buscar un ajuste y acciones» abre la lista de abajo.
- **MENU en lista** (resto de marcas): todos los ajustes que la cámara declara como modificables (con buscador) y las
  acciones reconocidas (balance de blancos automático, activar y desactivar pre-grabación, marcas de foco —sin probar en cámara real—, salir de reproducción). Reproducción de clips de la tarjeta
  seleccionada (abrir, reproducir, parar, clip anterior/siguiente, terminar), probada en una ALEXA 35 real el 09/12/2026;
  solo con la cámara en espera. La pestaña INFO muestra datos de solo lectura (tarjetas, look, metadatos, clips). Los cambios de red,
  licencia, fecha o idioma piden confirmación.
- En VENICE los menús conservan los nombres de la cámara (en inglés). Cada cambio se relee para comprobar que la
  cámara lo ha aplicado; el botón REC solo se pulsa una vez.
- El MENU de la VENICE se ve como el de la web de la propia cámara (mismos menús, páginas, iconos y colores,
  leídos de ella). Lo que la web no trae en su menú (look, LUT) está en «Shooting»; las filas en gris solo se
  cambian en la cámara.
- En VENICE, además del menú: look y LUT de cada salida (visor, Monitor, HDMI, SDI), Base ISO, modo de time code,
  Imager Mode y cadencia de proyecto. Estos dos reinician la imagen: la app espera a que la cámara vuelva
  (de 10 a 50 s). Probado en una VENICE 2 real (14/12/2026).
- Sin incluir todavía: formato de grabación SxS, carga de LUT de usuario desde tarjeta y reproducción de clips en VENICE, formatear tarjetas, borrar clips, ajustes de fábrica, actualizar firmware, gestión de
  ficheros (looks, setups, framelines), reproducción y asistentes Wi-Fi.
- **Identificación**: cada cámara tiene una letra mayúscula y un color (se asignan solos; se cambian en «Letra y
  color», pulsando la letra de la cabecera, o al añadir/editar). Son de la app: no cambian el *Camera Index* de la
  cámara, que se ajusta en su menú.
- **Modelos**: se muestran con su logotipo (`assets/models/<id>.png`, generados con `tools/model_logos.py`); si no
  hay, con el nombre en texto (ALEXA LF).
- **Iconos**: dibujo esquemático por modelo, con el color de la cámara. Para usar una foto propia:
  `%USERPROFILE%\.camremote\icons\<modelo>.png` (p. ej. `alexa35.png`).

## Trabajar con varias cámaras
- **REC ALL / STOP ALL**: todas se preparan y la orden sale a la vez (diferencia de envío de 0-1 ms). Cada cámara
  tarda lo suyo en reaccionar: en la prueba con Mini LF, ALEXA 35 y Mini los clips difirieron en 5-9 fotogramas.
  Si alguna no confirma, la app lo avisa y un STOP rechazado se reintenta.
- **Time code en pantalla**: las tarjetas se refrescan todas en el mismo instante, calculando el reloj de cada
  cámara a partir de sus lecturas. Si su time code salta o se detiene (Rec run), se muestra lo que ella diga.
- **Jam sync** (ARRI): deja una cámara como fuente (Preset, Free run) y engancha las demás de una en una
  con un cable de time code; comprueba los avisos de cada cámara. Se repite cada 8 horas o al apagar.
  Las cámaras no dejan poner «TC Out» por la red. El enganche con cable aún no se ha probado.
- **Igualar TC** (ARRI): envía a la vez la hora del equipo, o un valor escrito, y pone Preset y Free run si hace
  falta. Mide el desfase de cada cámara (en la prueba, 0,15 s entre ellas). No es exacto al fotograma: para eso,
  jam sync por el conector TC.
- **Igualar cámaras**: asistente en cuatro pasos (referencia y destinos, qué copiar, revisión, resultado). Los
  valores de lista se casan por su texto; red, índice de cámara, reloj y reproducción no se copian nunca.
- **Botón derecho** sobre una cámara (en la lista o en Multivista): las mismas opciones que sus tres puntos.
- **Perfiles**: guardan los ajustes de una cámara en `%USERPROFILE%\.camremote\profiles` y se envían a una o varias.
  Antes de aplicar se ve qué cambia y qué no se puede. Al guardar se pregunta dónde dejar el archivo `.json` en el
  ordenador (también con «Guardar en…»), y «Cargar desde el ordenador» los trae de vuelta (o a otro equipo).

## Logotipos
Copia los logotipos oficiales en `assets/logos/arri.svg` y `assets/logos/sony.svg` (o `.png`). Mientras no estén,
se muestra el nombre de la marca en texto. Detalles en `assets/logos/LEEME.md`.

## Estructura
```
main.py                     entrada (Flet)
camremote/core/             Python puro: parámetros, catálogo, sesión por cámara, codec, registro de tráfico
camremote/drivers/          arri_web.py, sony_web.py (+ savona.py, sony_menu.py), arri_cap.py, sony_http.py, simulator.py (+ protocols.py: carga de mapas)
camremote/protocols/        mapas de protocolo (JSON) ← aquí se completa ARRI/Sony
camremote/data/cameras.json modelos y rangos de valores
camremote/ui/               interfaz Flet
camremote/cli.py            CLI de pruebas (la usa el agente)
tests/                      pruebas contra cámaras falsas (CAP/HTTP/web)
.claude/agents/             camera-protocol-engineer, platform-porter
```

## Otras plataformas
`flet build windows | macos | linux | apk | ipa`. El agente `platform-porter` sabe qué permisos hacen falta en cada
una (red local en iOS, HTTP sin TLS en Android, etc.).

## Cámaras con IP fija

- La app acepta la IP tal como la muestra la cámara (`192.168.000.102`).
- La búsqueda hace una segunda pasada, con más margen, a los equipos que no contestan a la primera.
- Si la cámara va **por wifi**, la IP fija de sus ajustes de red es la del puerto de cable: no la pongas en la misma
  red que el wifi (contestaría a ratos). Para tener siempre la misma IP, reserva una por cámara en el router.
- Sin reserva también sirve: la app apunta la tarjeta de red de cada cámara al conectar y, si el router le da otra
  IP, la busca (cada 30 s como mucho) y actualiza la guardada. No funciona en móviles, que no dejan leer ese dato,
  ni con una cámara a la que nunca se haya conectado.

## Mac, Linux y Android

| Sistema | Cómo se usa | Estado |
|---|---|---|
| Windows | `dist\CamRemote.exe` (no necesita instalar nada), o `ejecutar.bat` desde el código | Probado |
| macOS | Descomprimir `CamRemote-mac.zip` y abrir `ejecutar.command` (la primera vez, clic derecho > Abrir) | Sin probar en un Mac |
| Linux | Descomprimir `CamRemote-linux.zip` y `bash ejecutar.sh` | Sin probar en Linux |
| Android | APK con `flet build apk` (lleva todo dentro) | Sin compilar ni probar |

Los lanzadores instalan lo que falte la primera vez (Python, y en un entorno propio en `~/.camremote/venv` las
librerías de `requirements.txt`). Los zip se generan con `python tools/paquetes.py`.
Para instaladores de verdad: sube la carpeta a un repositorio de GitHub y lanza el flujo «Construir»
(`.github/workflows/construir.yml`), que produce el APK y las apps de macOS y Linux.

## Versiones

Las tres últimas, con sus instaladores, están en la pestaña **Releases** del repositorio. La aplicación muestra
su número junto al nombre y, al arrancar, comprueba si hay una más nueva (necesita internet; sin él no dice nada).
La comprobación solo funciona si las versiones se pueden leer sin iniciar sesión.

Para publicar: subir el número de versión, generar `dist/`, `git push` y `python tools/publicar.py "Qué cambia"`.
