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
for seq in ["pastilleros_id_seq", "pastillero_usuarios_id_seq",
            "relaciones_pastillero_id_seq", "pastillero_contactos_id_seq"]:
    check("ddl seq " + seq, "CREATE SEQUENCE IF NOT EXISTS " + seq in ddl
          and "setval('%s'" % seq in ddl)
check("ddl defaults forma", "ALTER TABLE pastillero_usuarios ALTER COLUMN unidad SET DEFAULT 'pastillas'" in ddl
      and "ALTER TABLE pastillero_usuarios ALTER COLUMN tomas_completadas SET DEFAULT 0" in ddl)
check("ddl unique idx relaciones", "idx_rel_pastillero_unique" in ddl)
check("ddl posponer a timestamp", "alerta_pospuesta_hasta TYPE TIMESTAMP" in ddl)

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
          if r.rule.startswith("/api/pastiller") or r.rule in ("/botiquin", "/pastillero", "/api/medicamentos/buscar")}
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
    ("/api/pastillero/confirmar/<token>", ("GET",)),
    ("/api/pastillero/vincular-telegram", ("POST",)),
    ("/api/pastillero/<int:mid>/sumar", ("POST",)),
    ("/api/pastillero/<int:mid>/eliminar", ("POST",)),
    ("/api/medicamentos/buscar", ("GET",)),
    ("/botiquin", ("GET",)),
    ("/pastillero", ("GET",)),
}
check("20 rutas pastillero", reglas == esperadas)

with open(os.path.join(ROOT, "app", "asegurar.py"), encoding="utf-8") as f:
    check("precalentar incluye pastillero", "('pastillero', '_asegurar_tablas')" in f.read())
with open(os.path.join(ROOT, "app", "__init__.py"), encoding="utf-8") as f:
    init = f.read()
check("blueprint registrado", "pastillero_bp" in init and init.count("pastillero_bp") >= 2)

os.environ.pop("MARKETPLACE_SIGNING_KEY", None)
try:
    pt._firma_toma()
    sin_clave = False
except RuntimeError:
    sin_clave = True
check("sin clave revienta", sin_clave)
os.environ["MARKETPLACE_SIGNING_KEY"] = "clave-test-pin"
tok = pt._firma_toma().dumps({"mid": 7, "accion": "si"})
check("firma roundtrip", pt._leer_toma(tok) == {"mid": 7, "accion": "si"})
check("firma adulterada fuera", pt._leer_toma(tok + "x") is None)
check("firma accion mala fuera",
      pt._leer_toma(pt._firma_toma().dumps({"mid": 7, "accion": "otro"})) is None)
link = pt._link_toma(7, "si")
check("link forma", link.startswith("https://tuc-tuc.co/api/pastillero/confirmar/")
      and pt._leer_toma(link.rsplit("/", 1)[1]) == {"mid": 7, "accion": "si"})
os.environ["PASTILLERO_BASE_URL"] = "https://x.test/"
check("base env", pt._base_links() == "https://x.test")
del os.environ["PASTILLERO_BASE_URL"]
check("base default", pt._base_links() == "https://tuc-tuc.co")
txt = pt._texto_recordatorio("Losartán", 5, "pastillas", 8, "L1", "L2")
check("texto recordatorio", "Losartán" in txt and "5 pastillas" in txt
      and "8 horas" in txt and 'href="L1"' in txt and 'href="L2"' in txt)


class _FakeCur:
    def __init__(self, filas):
        self.filas = filas

    def fetchone(self):
        return self.filas[0] if self.filas else None

    def fetchall(self):
        return self.filas


class _FakeConn:
    def __init__(self, vencidos, token="TOK"):
        self.vencidos = vencidos
        self.token = token
        self.updates = 0
        self.commits = 0

    def execute(self, sql, params=None):
        if "telegram_token" in sql:
            return _FakeCur([{"telegram_token": self.token}])
        if "proxima_toma <=" in sql:
            return _FakeCur(self.vencidos)
        if sql.strip().upper().startswith("UPDATE"):
            self.updates += 1
            return _FakeCur([])
        raise AssertionError("SQL inesperado: " + sql[:60])

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass


enviados = []
venc = [{"id": 3, "nombre": "M", "cantidad": 4, "unidad": "pastillas",
         "horas_entre_tomas": 8, "telegram_chat_id": "999"}]
fc = _FakeConn(venc)
res = pt._procesar_vencidos(fc, enviar=lambda t, c, x: enviados.append((t, c, x)) or True)
check("procesar 1/0", res == (1, 0))
check("envio con token+chat+links", enviados and enviados[0][0] == "TOK"
      and enviados[0][1] == "999" and "confirmar" in enviados[0][2]
      and "SÍ, ya tomé" in enviados[0][2])
check("avanza toma", fc.updates == 1 and fc.commits == 1)
fc2 = _FakeConn([], token="")
check("sin token no envia", pt._procesar_vencidos(fc2, enviar=lambda *a: True) == (0, 0))
fc3 = _FakeConn(venc)
check("fallo envio cuenta", pt._procesar_vencidos(fc3, enviar=lambda *a: False) == (0, 1))

check("filtro botiquin", pt._where_tipo("botiquin") == "AND p.tipo_medicamento = 'botiquin'")
check("filtro tratamiento", pt._where_tipo("tratamiento") == "AND p.tipo_medicamento = 'tratamiento'")
check("filtro vacio/malo", pt._where_tipo("") == "" and pt._where_tipo("x") == "")
check("split sintomas", pt._split_sintomas("a,b") == ["a", "b"]
      and pt._split_sintomas(None) == [] and pt._split_sintomas("") == [])


class _FakeCur2(_FakeCur):
    pass


class _FakeConnListar:
    """Listar con sintomas (regresión 500 KeyError 30-11)."""

    def execute(self, sql, params=None):
        if "FROM terceros" in sql:
            return _FakeCur([{"id": 38}])
        if "FROM pastilleros p" in sql:
            return _FakeCur([{"id": 1}])
        if "STRING_AGG" in sql:
            base = {"medicamento_id": 5, "horas_entre_tomas": 8,
                    "proxima_toma": None, "recordatorio_activo": False,
                    "tipo_medicamento": "botiquin", "tomas_completadas": 0}
            r1 = dict(base, id=1, nombre="M1", cantidad=4, unidad="pastillas",
                      sintomas_str="tos,fiebre")
            r2 = dict(base, id=2, nombre="M2", cantidad=1, unidad="capsulas",
                      sintomas_str=None)
            return _FakeCur([r1, r2])
        raise AssertionError("SQL inesperado: " + sql[:60])

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


sys.modules["app.db"].get_db_connection = lambda: _FakeConnListar()
app2 = Flask("botiquin_listar")
app2.secret_key = "x"
app2.register_blueprint(pt.bp)
with app2.test_client() as _c:
    with _c.session_transaction() as _s:
        _s["chat_tercero_id"] = 38
    _r = _c.get("/api/pastillero?tipo=botiquin&orden=alfabetico")
    check("listar 200", _r.status_code == 200)
    _d = _r.get_json()
    check("listar sintomas split", _d["medicamentos"][0]["sintomas"] == ["tos", "fiebre"]
          and _d["medicamentos"][1]["sintomas"] == [] and "sintomas_str" not in _d["medicamentos"][0])

with open(os.path.join(ROOT, "templates", "botiquin.html"), encoding="utf-8") as f:
    tpl = f.read()
check("tpl titulo", "Mi Botiquín" in tpl)
check("tpl pestanas", "tab-botiquin" in tpl and "tab-tratamiento" in tpl)
check("tpl vincular", "vincular-telegram" in tpl and "userinfobot" in tpl)
check("tpl escapa html", "function esc(" in tpl)
check("tpl divs balanceados", tpl.count("<div") == tpl.count("</div>"))
check("tpl sin anidado a-a", tpl.count("<a ") <= 1)
check("tpl autocomplete", 'id="f-sug"' in tpl and "ac-item" in tpl and "280" in tpl
      and "ArrowDown" in tpl and "Escape" in tpl and 'id="f-medid"' in tpl)
check("tpl borrar un toque", 'data-acc="del"' in tpl and "/eliminar" in tpl)

with open(os.path.join(ROOT, "app", "scheduler.py"), encoding="utf-8") as f:
    sch = f.read()
check("scheduler registra job", "pastillero_recordatorios" in sch
      and "job_verificar_recordatorios_pastillero" in sch)

with open(os.path.join(ROOT, "app", "buscador_motor.py"), encoding="utf-8") as f:
    cat = f.read()
check("desk catalogo botiquin", "'botiquin', 'Mi Botiquín', 'pastillero.pagina_botiquin'" in cat
      and "'/botiquin'" in cat)
with open(os.path.join(ROOT, "app", "blueprints", "core.py"), encoding="utf-8") as f:
    core = f.read()
check("desk icono", "'pastillero': 'bi-capsule'" in core)
check("guardian exceptua botiquin", "'pastillero.pagina_botiquin'" in core
      and "inventarios.admin_inventario', 'core.core_ver_manual'" in core)

print(f"== {total[0] - len(fails)}/{total[0]} OK ==")
sys.exit(1 if fails else 0)
