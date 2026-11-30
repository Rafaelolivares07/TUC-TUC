# -*- coding: utf-8 -*-
"""Editor clinico V1 (F5): asociador sintomas/diagnosticos + componente + Google. Seguro, stdlib+flask."""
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
    "app.blueprints.clinico", os.path.join(ROOT, "app", "blueprints", "clinico.py"))
cl = importlib.util.module_from_spec(spec)
sys.modules["app.blueprints.clinico"] = cl
spec.loader.exec_module(cl)

r = cl._limpiar_nombre("Bisolvon Jarabe 8mg/5ml x 120")
check("limpia nombre", "bisolvon" in r and "jarabe" not in r and "mg" not in r)
check("limpia vacio", cl._limpiar_nombre("Jarabe 5ml") == "medicamento"
      or "medicamento" in cl._limpiar_nombre(""))

BD = [(10, "Tos seca", ""), (11, "Dolor de cabeza", ""), (12, "Fiebre", "calentura, fiebres")]
ex, nv = cl._detectar_en_texto("este jarabe alivia la tos seca y calma el dolor de cabeza", BD, [])
check("detecta existentes", {s["nombre"] for s in ex} >= {"Tos seca", "Dolor de cabeza"}
      and all(s["tipo"] == "existente" for s in ex))
ex2, nv2 = cl._detectar_en_texto("alivia la picazon", [], [])
check("detecta nuevo", any(s["nombre_sugerido"] == "Picazon" for s in nv2))
ex3, nv3 = cl._detectar_en_texto("alivia la picazon", [], ["picazon"])
check("rechazadas filtran", nv3 == [])
ex4, nv4 = cl._detectar_en_texto("sirve para adultos y pacientes", [], [])
check("prohibidas limpian", nv4 == [])


class _FakeConn:
    def __init__(self, nid=99):
        self.ops = []
        self._nid = nid

    def execute(self, sql, params=None):
        self.ops.append((sql, params))

        class _C:
            def fetchone(self_inner):
                return {"nid": self._nid}

            def fetchall(self_inner):
                return []

        return _C()


gc = _FakeConn()
n = cl._guardar_set(gc, "MEDICAMENTO_SINTOMA", "medicamento_id", "sintoma_id", 7, [1, 1, 2])
check("guardar set", n == 2 and gc.ops[0][0].startswith("DELETE")
      and sum(1 for s, _ in gc.ops if s.startswith("INSERT")) == 2)
check("siguiente id", cl._siguiente_id(_FakeConn(nid=17255), "SINTOMAS") == 17255)

from flask import Flask
app = Flask(__name__)
app.register_blueprint(cl.bp)
reglas = {(r.rule, tuple(sorted(r.methods - {"HEAD", "OPTIONS"}))) for r in app.url_map.iter_rules()
          if r.rule.startswith("/api/clinico") or r.rule.startswith("/admin/medicamento")}
esperadas = {
    ("/admin/medicamento", ("GET",)),
    ("/admin/medicamento/<int:mid>", ("GET",)),
    ("/api/clinico/buscar-med", ("GET",)),
    ("/api/clinico/medicamento", ("POST",)),
    ("/api/clinico/sintomas", ("GET",)),
    ("/api/clinico/diagnosticos", ("GET",)),
    ("/api/clinico/medicamento/<int:mid>/sintomas", ("GET",)),
    ("/api/clinico/medicamento/<int:mid>/sintomas", ("POST",)),
    ("/api/clinico/medicamento/<int:mid>/diagnosticos", ("GET",)),
    ("/api/clinico/medicamento/<int:mid>/diagnosticos", ("POST",)),
    ("/api/clinico/medicamento/<int:mid>/hermanos", ("GET",)),
    ("/api/clinico/componentes", ("GET",)),
    ("/api/clinico/medicamento/<int:mid>/es-componente", ("GET",)),
    ("/api/clinico/buscar-sintomas", ("GET",)),
    ("/api/clinico/procesar-texto/<int:mid>", ("POST",)),
    ("/api/clinico/guardar-sugeridos/<int:mid>", ("POST",)),
    ("/api/clinico/sintomas/crear", ("POST",)),
    ("/api/clinico/sintomas/<int:sid>/actualizar", ("POST",)),
    ("/api/clinico/indicaciones/rechazar", ("POST",)),
    ("/api/clinico/medicamento/<int:mid>/imagen", ("POST",)),
}
check("20 reglas clinico", reglas == esperadas)

spec2 = importlib.util.spec_from_file_location(
    "app.sugerir_helpers", os.path.join(ROOT, "app", "sugerir_helpers.py"))
sh = importlib.util.module_from_spec(spec2)
sys.modules["app.sugerir_helpers"] = sh
spec2.loader.exec_module(sh)
check("helpers reglas", len(sh.REGLAS_DIAGNOSTICOS) > 100)
check("helpers normalizar", sh.normalizar("  Fiebre ") == "fiebre")
_dg = sh.detectar_diagnosticos_en_texto("el paciente presenta alergia y amigdalitis con fiebre alta")
check("helpers diagnosticos", {d["nombre"] for d in _dg} >= {"alergia", "amigdalitis"})
check("helpers validar", sh.validar_texto_medicamento("bisolvon para la tos seca", "Bisolvon") == (True, 100))

check("ddl cse cols", any("google_cse_key" in s for s in cl.DDL_CLINICO)
      and any("google_cse_cx" in s for s in cl.DDL_CLINICO))


class _FakeCfg:
    def __init__(self, row):
        self._row = row

    def execute(self, sql, params=None):
        row = self._row

        class _C:
            def fetchone(self):
                return row

        return _C()


check("cse config", cl._cse_config(_FakeCfg({"google_cse_key": "K", "google_cse_cx": "X"})) == ("K", "X"))
check("cse default", cl._cse_config(_FakeCfg(None)) == (cl.GOOGLE_CSE_KEY, cl.GOOGLE_CSE_CX))

with open(os.path.join(ROOT, "templates", "editor_clinico.html"), encoding="utf-8") as f:
    tpl = f.read()
check("tpl titulo", "Editor cl" in tpl)
check("tpl datos", "f-componente" in tpl and "f-activo" in tpl and "btn-guardar-med" in tpl)
check("tpl google", "google.com/search" in tpl and "tbm=isch" in tpl)
check("tpl sintomas", "lista-sint" in tpl and "btn-guardar-sint" in tpl
      and "res-sugerir" in tpl and "Copiar s" in tpl)
check("tpl diagnosticos", "lista-diag" in tpl and "btn-guardar-diag" in tpl)
check("tpl imagen", "zona-pegar" in tpl and "f-imagen" in tpl)
check("tpl pegar google", "btn-google-sint" in tpl and "txt-google" in tpl
      and "clipboard" in tpl and "res-sugerir" in tpl and "btn-online" not in tpl)
check("tpl procesar", "procesar-texto" in tpl and "guardar-sugeridos" in tpl
      and 'addEventListener("paste"' in tpl and "btn-guardar-sug" in tpl
      and "Siguiente pendiente" in tpl)
check("tpl escapa", "function esc(" in tpl)
check("tpl divs balanceados", tpl.count("<div") == tpl.count("</div>"))

with open(os.path.join(ROOT, "app", "__init__.py"), encoding="utf-8") as f:
    check("registra clinico", "clinico_bp" in f.read())
with open(os.path.join(ROOT, "app", "buscador_motor.py"), encoding="utf-8") as f:
    cat = f.read()
check("desk editor clinico", "'editor_clinico', 'Editor cl" in cat and "'/admin/medicamento'" in cat)
with open(os.path.join(ROOT, "app", "asegurar.py"), encoding="utf-8") as f:
    check("precalentar clinico", "('clinico', '_asegurar_tablas')" in f.read())
with open(os.path.join(ROOT, "app", "blueprints", "core.py"), encoding="utf-8") as f:
    core = f.read()
check("iconos menu", "'clinico': 'bi-clipboard-pulse'" in core
      and "'farmacia': 'bi-cash-coin'" in core)

print(f"== {total[0] - len(fails)}/{total[0]} OK ==")
sys.exit(1 if fails else 0)
