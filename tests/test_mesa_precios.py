# -*- coding: utf-8 -*-
"""Mesa de precios V1 (F6): motor fiel + rutas + pantalla. Seguro, stdlib+flask."""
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
sys.modules["app.db"] = types.ModuleType("app.db")
bp_pkg = types.ModuleType("app.blueprints")
bp_pkg.__path__ = [os.path.join(ROOT, "app", "blueprints")]
sys.modules["app.blueprints"] = bp_pkg
spec = importlib.util.spec_from_file_location(
    "app.blueprints.farmacia", os.path.join(ROOT, "app", "blueprints", "farmacia.py"))
fm = importlib.util.module_from_spec(spec)
sys.modules["app.blueprints.farmacia"] = fm
spec.loader.exec_module(fm)

CFG = {"recargo_1_cotizacion": 11, "recargo_escaso": 8, "ganancia_min_escaso": 1500,
       "ganancia_max_escaso": 50000, "descuento_competencia": 200,
       "precio_domicilio": 5000, "costo_operario_domicilio": 3333,
       "pedido_min_domicilio_gratis": 50000, "redondeo_superior": 100}

check("motor vacio None", fm._precio_politica([], CFG) is None)
check("motor 1cot minimo", fm._precio_politica([10000], CFG) == 11500)
check("motor 1cot pct", fm._precio_politica([50000], CFG) == 55500)
check("motor bisolvon vivo", fm._precio_politica([31838, 36050], CFG) == 39000)
check("motor 3cot brecha chica", fm._precio_politica([30000, 31000, 31100], CFG) == 31100)
check("motor 3cot brecha grande", fm._precio_politica([30000, 31000, 36000], CFG) == 35800)
check("motor 3cot piso ganancia", fm._precio_politica([100000, 110000, 115000], CFG) == 114900)
check("motor desordena solo", fm._precio_politica([36050, 31838], CFG) == 39000)
check("motor sin redondeo", fm._precio_politica([10000], dict(CFG, redondeo_superior=0)) == 11500)

import datetime
from decimal import Decimal


class _FakeCur:
    def __init__(self, rows):
        self._rows = rows

    def fetchall(self):
        return self._rows


class _FakeConn:
    def __init__(self, rows):
        self._rows = rows
        self.sql = ""

    def execute(self, sql, params=None):
        self.sql = sql
        return _FakeCur(self._rows)


fc = _FakeConn([{"cot_id": 270, "precio": Decimal("31838.0"), "competidor_id": 12,
                 "competidor": "Farmatodo", "fecha": datetime.datetime(2025, 11, 27, 0, 14),
                 "url": "https://www.farmatodo.com.co/producto/1", "activo": True,
                 "inactivo_hasta": None, "observaciones": "nota"}])
cots = fm._cots_oferta(fc, 7, 6)
check("cots detalle", len(cots) == 1 and cots[0]["competidor"] == "Farmatodo"
      and isinstance(cots[0]["precio"], float) and cots[0]["fecha"] == "27/11/25"
      and cots[0]["url"].endswith("/producto/1")
      and cots[0]["id"] == 270 and cots[0]["competidor_id"] == 12
      and cots[0]["vigente"] is True and cots[0]["observaciones"] == "nota"
      and cots[0]["inactivo"] == "")
check("cots join terceros", "terceros" in fc.sql and "COALESCE(pc.activo, TRUE)" in fc.sql)
fc2 = _FakeConn([{"cot_id": None, "precio": 10000, "competidor_id": None,
                  "competidor": None, "fecha": None, "url": None, "activo": False,
                  "inactivo_hasta": datetime.datetime(2030, 1, 1), "observaciones": None}])
c2 = fm._cots_oferta(fc2, 1, 1)[0]
check("cots nulos seguros", c2["competidor"] == "s/n" and c2["fecha"] == "" and c2["url"] is None
      and c2["vigente"] is False and c2["inactivo"] == "01/01/30"
      and c2["observaciones"] == "")


class _FakeConn3:
    def __init__(self):
        self.ops = []

    def execute(self, sql, params=None):
        self.ops.append((sql, params))

        class _C:
            def fetchone(self):
                return None

            def fetchall(self):
                return []

        return _C()


g = _FakeConn3()
check("gestion temporal", fm._gestionar_cotizacion(g, 5, "temporal", 30) is True
      and "inactivo_hasta = NOW()" in g.ops[0][0] and g.ops[0][1] == (30, 5))
g2 = _FakeConn3()
check("gestion reactivar", fm._gestionar_cotizacion(g2, 5, "reactivar") is True
      and "inactivo_hasta = NULL" in g2.ops[0][0])
g3 = _FakeConn3()
check("gestion eliminar", fm._gestionar_cotizacion(g3, 5, "eliminar") is True
      and g3.ops[0][0].startswith("DELETE"))
check("gestion mala", fm._gestionar_cotizacion(_FakeConn3(), 5, "otra") is False)
check("url imagen", fm._url_imagen("") == "" and fm._url_imagen("a.jpg") == "/static/uploads/a.jpg"
      and fm._url_imagen("data:image/png;base64,x") == "data:image/png;base64,x"
      and fm._url_imagen("http://x/y.png") == "http://x/y.png")
_ext, _raw = fm._parse_data_url("data:image/png;base64,iVBORw0KGgo=")
check("parse data url", _ext == "png" and _raw == b"\x89PNG\r\n\x1a\n"
      and fm._parse_data_url("xxx") == (None, None)
      and fm._parse_data_url("data:image/bmp;base64,xx") == (None, None))


class _FakeConn2:
    def __init__(self, one=None, nid=1009):
        self._one = one
        self._nid = nid
        self.ops = []

    def execute(self, sql, params=None):
        conn = self

        class _C:
            def fetchone(self):
                if "MAX(id)" in sql:
                    return {"nid": conn._nid}
                return conn._one

            def fetchall(self):
                return []

        conn.ops.append(sql)
        return _C()


cid, acc = fm._guardar_cotizacion(_FakeConn2(one={"id": 5}), 7, 6, 12, 31000, "http://x")
check("cot update", (cid, acc) == (5, "actualizada"))
g2 = _FakeConn2(one=None)
cid2, acc2 = fm._guardar_cotizacion(g2, 7, 6, 12, 31000, "")
check("cot insert", (cid2, acc2) == (1009, "creada")
      and any("MAX(id)" in s for s in g2.ops))

check("ddl columna fab", any("fabricante_id" in s and "ADD COLUMN" in s for s in fm.DDL_MESA))
check("ddl backfill labs", any("FABRICANTES" in s and "substring(p.nombre" in s for s in fm.DDL_MESA))
check("ddl inactivo timestamp", any("inactivo_hasta TYPE TIMESTAMP" in s for s in fm.DDL_MESA))
check("whitelist 14", len(fm.CFG_PRECIOS_CAMPOS) == 14
      and "recargo_1_cotizacion" in fm.CFG_PRECIOS_CAMPOS)

from flask import Flask
app = Flask(__name__)
app.register_blueprint(fm.bp)
reglas = {(r.rule, tuple(sorted(r.methods - {"HEAD", "OPTIONS"}))) for r in app.url_map.iter_rules()
          if r.rule.startswith("/api/farmacia") or r.rule == "/admin/precios-dinamicos"}
esperadas = {
    ("/api/farmacia/buscar", ("GET",)),
    ("/api/farmacia/precio-sugerido", ("GET",)),
    ("/api/farmacia/mesa-data", ("GET",)),
    ("/api/farmacia/aplicar-precio", ("POST",)),
    ("/api/farmacia/config-precios", ("GET",)),
    ("/api/farmacia/config-precios", ("POST",)),
    ("/api/farmacia/competidores", ("GET",)),
    ("/api/farmacia/cotizacion", ("POST",)),
    ("/api/farmacia/cotizacion/eliminar", ("POST",)),
    ("/api/farmacia/cotizacion/gestionar", ("POST",)),
    ("/api/farmacia/imagen-producto", ("POST",)),
    ("/admin/precios-dinamicos", ("GET",)),
}
check("12 reglas mesa", reglas == esperadas)

with open(os.path.join(ROOT, "templates", "mesa_precios.html"), encoding="utf-8") as f:
    tpl = f.read()
check("tpl titulo", "Mesa de precios" in tpl)
check("tpl aplica", "aplicar-precio" in tpl and "Aplicar" in tpl)
check("tpl config", "config-precios" in tpl)
check("tpl escapa", "function esc(" in tpl)
check("tpl divs balanceados", tpl.count("<div") == tpl.count("</div>"))
check("tpl col lab", ">Lab</th>" in tpl and "o.fab" in tpl)
check("tpl comp detalle", "c.competidor" in tpl and "c.fecha" in tpl
      and "_blank" in tpl and "noopener" in tpl)
check("tpl comps vacio", 'comps || "—"' in tpl)
check("tpl muestra todo", 'id="f-cambios" type="checkbox">' in tpl)
check("tpl editor cots", "data-cots" in tpl and "editorHTML" in tpl
      and "/api/farmacia/cotizacion" in tpl and "data-del" in tpl)
check("tpl aplazar", "data-aplazar" in tpl and "data-reactivar" in tpl
      and "cotizacion/gestionar" in tpl and "Pausa hasta" in tpl)
check("tpl obs", "data-f='obs'" in tpl and "observaciones" in tpl)
check("tpl ficha", "/admin/medicamento/" in tpl and "medicamento_id" in tpl)
check("tpl imagen", "data-imgpid" in tpl and "imagen-producto" in tpl
      and "clipboard.read" in tpl and "o.imagen" in tpl)

with open(os.path.join(ROOT, "app", "asegurar.py"), encoding="utf-8") as f:
    check("precalentar farmacia", "('farmacia', '_asegurar_tablas')" in f.read())
with open(os.path.join(ROOT, "app", "buscador_motor.py"), encoding="utf-8") as f:
    cat = f.read()
check("desk catalogo mesa", "'mesa_precios', 'Mesa de precios (Droguería)', 'farmacia.mesa_precios_page'" in cat
      and "'/admin/precios-dinamicos'" in cat)

print(f"== {total[0] - len(fails)}/{total[0]} OK ==")
sys.exit(1 if fails else 0)
