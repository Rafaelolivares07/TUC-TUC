# -*- coding: utf-8 -*-
"""Pin nomina slice5 (tema 17): parametros por anio (programar 2027),
copiar-anio, calculos con anio que corresponde.

Corre con:  cd tests ; $env:PYTHONPATH='..' ; python test_nomina_slice5.py
Sin BD real (fakes).
"""
import io
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from flask import Flask, session  # noqa: E402

from app.blueprints import nomina as N  # noqa: E402

fails = []
total = [0]


def check(nombre, cond):
    total[0] += 1
    print(('PASS ' if cond else 'FAIL ') + nombre)
    if not cond:
        fails.append(nombre)


BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
SRC = io.open(os.path.join(BASE, 'app/blueprints/nomina.py'), encoding='utf-8').read()
TP = io.open(os.path.join(BASE, 'templates/nomina_parametros.html'), encoding='utf-8').read()

check('ddl: anuales', 'CREATE TABLE IF NOT EXISTS nomina_parametros_anuales' in SRC)
check('anio: validador', N._anio_param('2027') == 2027)
check('anio: malo', N._anio_param('xx') is None and N._anio_param(1999) is None)

app = Flask(__name__)
app.register_blueprint(N.bp)
rutas = sorted(r.rule for r in app.url_map.iter_rules())
check('ruta: copiar-anio', '/api/nomina/parametros/copiar-anio' in rutas)
app.secret_key = 'pin'


class _Cur:
    def __init__(self, all=None):
        self._all = all or []
        self.rowcount = 1

    def fetchone(self):
        return None

    def fetchall(self):
        return self._all


class _Conn:
    def __init__(self, anuales=None):
        self._anuales = anuales or []

    def execute(self, sql, *a, **k):
        if 'DISTINCT anio' in sql:
            return _Cur(all=[{'anio': 2026}])
        if 'nomina_parametros_anuales' in sql and 'SELECT' in sql:
            return _Cur(all=self._anuales)
        return _Cur()

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


_orig = N.get_db_connection
try:
    # fallback a seed cuando el anio no tiene nada
    N.get_db_connection = lambda: _Conn(anuales=[])
    with app.test_request_context('/api/nomina/parametros?anio=2027'):
        session['usuario_id'] = 1
        out = N.api_nomina_params_get()
        resp = out if not isinstance(out, tuple) else out[0]
        d = resp.get_json()
        check('anio: seed fallback', d.get('ok') is True
              and d.get('anio') == 2027
              and d['parametros'].get('salario_minimo') == '1750905')
    # programado gana al seed
    N.get_db_connection = lambda: _Conn(
        anuales=[{'clave': 'salario_minimo', 'valor': '999'}])
    with app.test_request_context('/api/nomina/parametros?anio=2027'):
        session['usuario_id'] = 1
        out = N.api_nomina_params_get()
        resp = out if not isinstance(out, tuple) else out[0]
        d = resp.get_json()
        check('anio: programado gana',
              d['parametros'].get('salario_minimo') == '999')
    # copiar valida
    with app.test_request_context('/api/nomina/parametros/copiar-anio',
                                  method='POST',
                                  json={'desde': 2027, 'hasta': 2027}):
        session['usuario_id'] = 1
        out = N.api_nomina_params_copiar()
        check('copiar: igual -> 400', out[1] == 400)
    # copiar feliz cuenta filas
    N.get_db_connection = lambda: _Conn(anuales=[])
    with app.test_request_context('/api/nomina/parametros/copiar-anio',
                                  method='POST',
                                  json={'desde': 2026, 'hasta': 2027}):
        session['usuario_id'] = 1
        out = N.api_nomina_params_copiar()
        resp = out if not isinstance(out, tuple) else out[0]
        d = resp.get_json()
        check('copiar: 32 filas', d.get('ok') is True
              and d.get('copiadas') == 32)
finally:
    N.get_db_connection = _orig

check('tpl: selector anio', 'np-anio' in TP)
check('tpl: copiar', 'copiar-anio' in TP)
check('tpl: JS anio', 'anio:NP_ANIO' in TP)

print('---')
print('TOTAL %d FAILS %d' % (total[0], len(fails)))
sys.exit(1 if fails else 0)
