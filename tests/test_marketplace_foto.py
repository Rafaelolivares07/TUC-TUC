# -*- coding: utf-8 -*-
"""Marketplace _foto_publica: nombre de archivo -> /static/uploads/ citado. Seguro, stdlib."""
import importlib.util
import os
import sys
import types

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
fails = []
total = [0]


def check(nombre, cond):
    total[0] += 1
    print(("PASS" if cond else "FAIL"), nombre)
    if not cond:
        fails.append(nombre)


app_pkg = types.ModuleType("app")
app_pkg.__path__ = [os.path.join(ROOT, "app")]
sys.modules["app"] = app_pkg
for name in ["app.asegurar", "app.db"]:
    sys.modules[name] = types.ModuleType(name)
sys.modules["app.db"].get_db_connection = lambda: None
sys.modules["app.asegurar"].asegurar_una_vez = lambda *a, **k: None
com = types.ModuleType("app.marketplace_comisiones")
sys.modules["app.marketplace_comisiones"] = com
to = types.ModuleType("app.tipo_oferta")
to.TIPO_OFERTA_SQL = "'x'"
to.asegurar_tipo_oferta = lambda *a, **k: None
sys.modules["app.tipo_oferta"] = to
bp_pkg = types.ModuleType("app.blueprints")
bp_pkg.__path__ = [os.path.join(ROOT, "app", "blueprints")]
sys.modules["app.blueprints"] = bp_pkg
spec = importlib.util.spec_from_file_location(
    "app.blueprints.marketplace", os.path.join(ROOT, "app", "blueprints", "marketplace.py"))
mp = importlib.util.module_from_spec(spec)
sys.modules["app.blueprints.marketplace"] = mp
spec.loader.exec_module(mp)
f = mp._foto_publica

check("archivo simple", f("v1p_58.png") == "/static/uploads/v1p_58.png")
check("espacios citados", f("Ibuprofeno 400mg.jpg") == "/static/uploads/Ibuprofeno%20400mg.jpg")
check("tildes citadas", f("Acetaminofén_Procaps.jpg") == "/static/uploads/Acetaminof%C3%A9n_Procaps.jpg")
check("traversal fuera", f("../../etc/passwd") == "")
check("slash fuera", f("a/b.jpg") == "")
check("puntos fuera", f("..") == "" and f(".") == "")
check("static pasa", f("/static/uploads/x.jpg") == "/static/uploads/x.jpg")
check("https pasa", f("https://x.co/a.jpg") == "https://x.co/a.jpg")
check("vacio y largo fuera", f("") == "" and f("x" * 1501) == "")

from flask import Flask
Flask(__name__).test_request_context().push()
s = mp._servir_imagen
r = s({"imagen": "v1p_612.png"})
check("ruta archivo redirige", r.status_code == 302 and r.headers["Location"] == "/static/uploads/v1p_612.png")
r = s({"imagen": "Ibuprofeno 400mg.jpg"})
check("ruta archivo cita", r.headers["Location"] == "/static/uploads/Ibuprofeno%20400mg.jpg")
r = s({"imagen": "https://x.co/a.jpg"})
check("ruta https redirige", r.status_code == 302 and r.headers["Location"] == "https://x.co/a.jpg")
r = s({"imagen": "/static/uploads/x.jpg"})
check("ruta static redirige", r.status_code == 302 and r.headers["Location"] == "/static/uploads/x.jpg")
for malo in ("../x.png", "a/b.png", "..", "http://x.co/a.jpg", ""):
    try:
        s({"imagen": malo})
        check("ruta mala 404 " + malo, False)
    except Exception as e:
        check("ruta mala 404 " + malo, getattr(e, "code", None) == 404)
try:
    s(None)
    check("ruta sin fila 404", False)
except Exception as e:
    check("ruta sin fila 404", getattr(e, "code", None) == 404)
r = s({"imagen": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="})
check("ruta data sirve", r.status_code == 200 and r.mimetype == "image/png")

print(f"== {total[0] - len(fails)}/{total[0]} OK ==")
sys.exit(1 if fails else 0)
