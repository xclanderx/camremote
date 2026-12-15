"""Genera camremote/data/menus/<modelo>.json: el árbol MENU tal como lo pinta la cámara.

  python tools/arri_menu.py <dom.json> <carpeta controllers/ de la web> <salida.json> "<origen>"

`dom.json` se obtiene en la consola del navegador, con la web de la cámara en MENU (no pulsa nada):

  const hid=(e,s)=>{for(;e&&e!==s;e=e.parentElement){const c=getComputedStyle(e);
    if(c.display==='none'||c.visibility==='hidden')return 1}return 0};
  const t=e=>e.textContent.replace(/\\s+/g,' ').trim();
  copy(JSON.stringify([...document.querySelectorAll('.overlapping_menu')].map(p=>{const g=p.querySelector('.page')||p;
    return {p:p.id, t:[...g.querySelectorAll('.label')].filter(l=>!l.closest('.row')&&t(l)&&!hid(l,g)).map(t).slice(0,4),
      rows:[...p.querySelectorAll('.row')].filter(r=>r.closest('.overlapping_menu')===p).map(r=>({id:r.id,h:hid(r,g),
        k:[...r.querySelectorAll('[ng-controller]')].map(e=>[e.getAttribute('ng-controller'),e.className.split(' ')[0],
          t(e),e.offsetLeft,e.offsetTop,hid(e,r)])}))}})))
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path


def controllers(folder: Path) -> dict[str, str]:
    blob = "".join(p.read_text("utf-8", "replace") for p in sorted(folder.glob("*.js")))
    out = {}
    for chunk in re.split(r'(?=app\.controller\(")', blob):
        if m := re.match(r'app\.controller\("([^"]+)"', chunk):
            out[m.group(1)] = chunk
    return out


def build(dom: list[dict], ctl: dict[str, str], source: str) -> dict:
    known = {p["p"] for p in dom}
    pages = {}
    for page in dom:
        rows = []
        for row in page["rows"]:
            if row["h"]:
                continue  # la cámara la oculta: este modelo o esta configuración no la tiene
            body = ctl.get(row["id"], "")
            target = next((t for t in re.findall(r'X_1_Menu/(\w+)', body) if t in known and t != page["p"]), None)
            texts, shown, bound = [], [], []
            for cid, kind, text, _x, _y, hidden in row["k"]:
                if hidden:
                    continue
                names = re.findall(r'variable:"([A-Za-z]\w*)"', ctl.get(cid, ""))
                bound += names
                if text:
                    (shown if kind == "vardisplay" else texts).append(text)
            label = texts[0] if texts else (shown.pop(0) if shown else "")
            if not label:
                continue
            var = bound[0] if bound else None
            if not var and (m := re.search(r'push\("(\w+)Prepare"\);\w\.push\("(\1)"\)', body)):
                var = m.group(1)
            item = {"label": label}
            if var:
                item["var"] = var
            if target:
                item["target"] = target
            if shown:
                item["shown"] = " ".join(shown)  # texto en el momento de la captura (solo orientativo)
            rows.append(item)
        title = page["t"][0] if page["t"] else ""
        pages[page["p"]] = {"title": title, "rows": rows}
    return {"_source": source, "root": "000_Menu_root", "pages": pages}


def main() -> None:
    dom_file, folder, out, source = sys.argv[1:5]
    dom = json.loads(Path(dom_file).read_text("utf-8"))
    menu = build(dom, controllers(Path(folder)), source)
    for page in menu["pages"].values():  # los valores capturados pueden ser datos privados de la cámara
        for row in page["rows"]:
            row.pop("shown", None)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(menu, ensure_ascii=False, indent=1), encoding="utf-8")
    rows = [r for p in menu["pages"].values() for r in p["rows"]]
    print(f"{len(menu['pages'])} páginas, {len(rows)} filas, {sum('var' in r for r in rows)} con variable, "
          f"{sum('target' in r for r in rows)} con submenú")


if __name__ == "__main__":
    main()
