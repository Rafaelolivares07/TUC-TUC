# -*- coding: utf-8 -*-
"""Pastillero V2 fase 1: DDL + helpers puros + rutas. Seguro, stdlib+flask."""
import importlib.util
import os
import sys
import types
from datetime import datetime, date, timedelta
from decimal import Decimal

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
sys.modules["app.db"] = types.ModuleType("app.db")
bp_pkg = types.ModuleType("app.blueprints")
bp_pkg.__path__ = [os.path.join(ROOT, "app", "blueprints")]
sys.modules["app.blueprints"] = bp_pkg
spec = importlib.util.spec_from_file_location(
    "app.blueprints.pastillero", os.path.join(ROOT, "app", "blueprints", "pastillero.py"))
pt = importlib.util.module_from_spec(spec)
sys.modules["app.blueprints.pastillero"] = pt
spec.loader.exec_module(pt)

ddl = "\n".join(pt.DDL)
for tabla in ["pastilleros", "pastillero_usuarios", "relaciones_pastillero",
              "pastillero_contactos_adicionales"]:
    check("ddl tabla " + tabla, "CREATE TABLE IF NOT EXISTS " + tabla in ddl)
for col in ["horas_entre_tomas", "proxima_toma", "recordatorio_activo",
            "tipo_medicamento", "alerta_reposicion", "nivel_minimo_alerta",
            "fecha_inicio_tratamiento", "fecha_fin_tratamiento",
            "tomas_completadas", "alerta_pospuesta_hasta"]:
    check("ddl col " + col, col in ddl)
check("ddl unique relacion", "UNIQUE(pastillero_id, usuario_id)" in ddl)

check("orden alfabetico", pt._order_by("alfabetico") == "ORDER BY LOWER(p.nombre) ASC")
check("orden recientes", pt._order_by("recientes") == "ORDER BY p.fecha_actualizado DESC")
check("orden basura cae a recientes", pt._order_by("x") == "ORDER BY p.fecha_actualizado DESC")

check("parse sintomas", pt._parse_sintomas(" Tos, FIEBRE ") == ["tos", "fiebre"])
check("parse vacio", pt._parse_sintomas("") == [] and pt._parse_sintomas(None) == [])
check("norm tildes", pt._norm("Acetaminofén") == "acetaminofen")

check("toma normal", pt._tras_toma(10, 5, 3) == (9, 6, False))
check("toma dispara alerta", pt._tras_toma(4, 0, 3) == (3, 1, True))
check("toma piso cero", pt._tras_toma(0, 2, 3) == (0, 3, True))
check("toma sin nivel no alerta", pt._tras_toma(1, 0, None) == (0, 1, False))

hoy = date(2026, 11, 30)
check("pendientes 2 dias c8h", pt._tomas_pendientes(8, hoy + timedelta(days=2), hoy) == 7)
check("pendientes fin pasado", pt._tomas_pendientes(8, hoy - timedelta(days=1), hoy) == 0)
check("pendientes sin horas", pt._tomas_pendientes(None, hoy, hoy) is None)

check("jsonable decimal/fecha", pt._jsonable([{"a": Decimal("2.5"),
      "b": datetime(2026, 11, 30, 8, 0)}]) == [{"a": 2.5, "b": "2026-11-30T08:00:00"}])

from flask import Flask
app = Flask(__name__)
app.register_blueprint(pt.bp)
reglas = {(r.rule, tuple(sorted(r.methods - {"HEAD", "OPTIONS"}))) for r in app.url_map.iter_rules()
          if r.rule.startswith("/api/pastiller")}
esperadas = {
    ("/api/pastillero", ("GET",)),
    ("/api/pastillero/agregar", ("POST",)),
    ("/api/pastillero/<int:mid>/tomar", ("POST",)),
    ("/api/pastillero/<int:mid>/activar-recordatorio", ("POST",)),
    ("/api/pastillero/<int:mid>/desactivar-recordatorio", ("POST",)),
    ("/api/pastillero/alertas", ("GET",)),
    ("/api/pastillero/alertas/posponer/<int:mid>", ("POST",)),
    ("/api/pastillero/alertas/desactivar/<int:mid>", ("POST",)),
    ("/api/pastilleros/mis-pastilleros", ("GET",)),
    ("/api/pastilleros/crear", ("POST",)),
    ("/api/pastilleros/cambiar-activo", ("POST",)),
    ("/api/pastilleros/compartir", ("POST",)),
    ("/api/pastilleros/responder-invitacion", ("POST",)),
}
check("13 rutas pastillero", reglas == esperadas)

with open(os.path.join(ROOT, "app", "asegurar.py"), encoding="utf-8") as f:
    check("precalentar incluye pastillero", "('pastillero', '_asegurar_tablas')" in f.read())
with open(os.path.join(ROOT, "app", "__init__.py"), encoding="utf-8") as f:
    init = f.read()
check("blueprint registrado", "pastillero_bp" in init and init.count("pastillero_bp") >= 2)

print(f"== {total[0] - len(fails)}/{total[0]} OK ==")
sys.exit(1 if fails else 0)
