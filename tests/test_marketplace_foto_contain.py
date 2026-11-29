# -*- coding: utf-8 -*-
"""Marketplace resultados: foto completa sin recorte (contain + fondo blanco, sin blur)."""
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
fails = []
total = [0]


def check(nombre, cond):
    total[0] += 1
    print(("PASS" if cond else "FAIL"), nombre)
    if not cond:
        fails.append(nombre)


with open(os.path.join(ROOT, "static", "marketplace", "busqueda.css"), encoding="utf-8") as fh:
    raw = re.sub(r"/\*.*?\*/", "", fh.read(), flags=re.S)
    css = re.sub(r"\s+", "", raw)
with open(os.path.join(ROOT, "templates", "marketplace.html"), encoding="utf-8") as fh:
    tpl = fh.read()

check("fondo blanco tile", ".card-photo{background:#fff}" in css)
check("foto contain sin recorte", ".card-photoimg{object-fit:contain}" in css)
check("sin blur", "blur" not in css)
check("thumbs sugerencias intactas", ".market-thumbimg{display:block;object-fit:cover" in css)
check("css despues de estilos", tpl.index("marketplace_estilos.html") < tpl.index("busqueda.css"))
check("link con version", "busqueda.css" in tpl and "v=" in tpl)

print(f"== {total[0] - len(fails)}/{total[0]} OK ==")
sys.exit(1 if fails else 0)
