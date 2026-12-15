"""Copia de la interfaz web que sirve la propia cámara, para analizar su protocolo.

Seguridad: solo peticiones GET a ficheros estáticos (sin parámetros), solo al
mismo equipo y puerto, y autenticación únicamente digest (la contraseña nunca
viaja ni se guarda en claro). No se envía ninguna orden.
"""
from __future__ import annotations

import posixpath
import re
import urllib.error
import urllib.parse
import urllib.request

ENTRY_PATHS = ("/", "/index.html", "/rm.html", "/rmt.html")  # rm*.html: web remota de Sony
EXTENSIONS = (".html", ".htm", ".js", ".mjs", ".json", ".css")
MAX_FILES, MAX_FILE, MAX_TOTAL, MAX_REQUESTS = 400, 3_000_000, 30_000_000, 900

_REF = re.compile(r"""["']([^"'\s<>?#]{1,200}\.(?:html?|m?js|json|css))(?:\?[^"'\s<>]*)?["']""", re.I)


class _SameOrigin(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if (old.hostname, old.port) != (new.hostname, new.port) or new.query:
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener(base: str, user: str, password: str):
    handlers = [urllib.request.ProxyHandler({}), _SameOrigin()]
    if password:
        mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        mgr.add_password(None, base, user, password)
        handlers.append(urllib.request.HTTPDigestAuthHandler(mgr))
    return urllib.request.build_opener(*handlers)


def capture_web(host: str, port: int = 80, password: str = "", user: str = "admin",
                timeout: float = 5) -> tuple[dict[str, bytes], list[str]]:
    """Devuelve ({ruta: contenido}, registro de peticiones con estado y cabeceras)."""
    base = f"http://{host}:{port}"
    opener = _opener(base, user, password)
    queue, seen = list(ENTRY_PATHS), set(ENTRY_PATHS)
    files: dict[str, bytes] = {}
    notes: list[str] = []
    total = requests = 0
    while queue and len(files) < MAX_FILES and total < MAX_TOTAL and requests < MAX_REQUESTS:
        requests += 1
        path = queue.pop(0)
        try:
            try:
                resp = opener.open(base + urllib.parse.quote(path, safe="/%-._~"), timeout=timeout)
            except urllib.error.HTTPError as e:
                resp = e
            with resp:
                code, headers = resp.code, resp.headers
                body = resp.read(MAX_FILE)
        except Exception as e:  # un fichero raro no debe cortar la captura
            notes.append(f"GET {path} -> {type(e).__name__}: {e}")
            if path == "/" and isinstance(e, OSError):
                break  # el equipo no responde
            continue
        shown = "; ".join(f"{k}: {v}" for k, v in headers.items() if k.lower() != "set-cookie")
        notes.append(f"GET {path} -> {code}  [{shown}]")
        if code != 200:
            continue
        files[path] = body
        total += len(body)
        # En un script, las rutas relativas suelen referirse a la página (raíz), no al script.
        bases = [base + path] if path.endswith((".html", ".htm", ".css", "/")) else [base + path, base + "/"]
        for ref in _REF.findall(body.decode("utf-8", "replace")):
            for origin in bases:
                url = urllib.parse.urlsplit(urllib.parse.urljoin(origin, ref))
                if (url.scheme, url.hostname, url.port or 80) != ("http", host.lower(), port):
                    continue
                new = posixpath.normpath(urllib.parse.unquote(url.path))
                if new not in seen and new.lower().endswith(EXTENSIONS):
                    seen.add(new)
                    queue.append(new)
    return files, notes


def safe_name(path: str) -> str:
    """Nombre seguro dentro del zip (sin '..' ni caracteres raros)."""
    parts = [re.sub(r"[^\w.\-]", "_", p) for p in path.split("/") if p not in ("", ".", "..")]
    return "/".join(parts) or "raiz.html"
