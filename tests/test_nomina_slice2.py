# -*- coding: utf-8 -*-
"""Pin nomina slice2 (tema 17): empleados + liquidacion UI, resumen E/S,
edicion marcas, liquidaciones (header+lineas), ultimo-corte, omni x3.

Corre con:  cd tests ; $env:PYTHONPATH='..' ; python test_nomina_slice2.py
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
TE = io.open(os.path.join(BASE, 'templates/nomina_empleados.html'), encoding='utf-8').read()
TL = io.open(os.path.join(BASE, 'templates/nomina_liquidacion.html'), encoding='utf-8').read()
MOTOR = io.open(os.path.join(BASE, 'app/buscador_motor.py'), encoding='utf-8').read()

# 1) Tablas nuevas
for tab in ('nomina_liquidaciones', 'nomina_liquidacion_horas'):
    check('ddl: %s' % tab, 'CREATE TABLE IF NOT EXISTS %s' % tab in SRC)
check('ddl: liquidador col', 'liquidador_usuario_id' in SRC)

# 2) Rutas
app = Flask(__name__)
app.register_blueprint(N.bp)
rutas = sorted(r.rule for r in app.url_map.iter_rules())
for rt in ('/api/nomina/asistencia/resumen', '/api/nomina/asistencia/<int:rid>',
           '/api/nomina/liquidaciones', '/api/nomina/liquidaciones/ultimo-corte',
           '/nomina/empleados', '/nomina/liquidacion'):
    check('ruta: %s' % rt, rt in rutas)

# 3) Filtros desde/hasta en GETs
check('filtros x3+', SRC.count("request.args.get('desde')") >= 3)

# 4) Validaciones liquidar (pre-BD)
app.secret_key = 'pin'
with app.test_request_context('/api/nomina/liquidaciones', method='POST',
                              json={'desde': 'x', 'hasta': 'y', 'lineas': []}):
    session['usuario_id'] = 1
    out = N.api_nomina_liquidaciones_crear()
    check('liq: sin lineas -> 400', out[1] == 400)
with app.test_request_context('/api/nomina/liquidaciones', method='POST',
                              json={'desde': 'x', 'hasta': 'y', 'lineas': [
                                  {'tercero_id': 1, 'tipologia': 'XX',
                                   'cantidad': 2, 'fecha_hora': 'z'}]}):
    session['usuario_id'] = 1
    out = N.api_nomina_liquidaciones_crear()
    check('liq: tipologia mala -> 400', out[1] == 400)
with app.test_request_context('/api/nomina/liquidaciones', method='POST',
                              json={'desde': 'x'}):
    session['usuario_id'] = 1
    out = N.api_nomina_liquidaciones_crear()
    check('liq: sin hasta -> 400', out[1] == 400)


class _Cur:
    def __init__(self, one=None, all=None):
        self._one = one
        self._all = all or []

    def fetchone(self):
        return self._one

    def fetchall(self):
        return self._all


class _Conn:
    def __init__(self, one=None, all=None):
        self._one = one
        self._all = all

    def execute(self, *a, **k):
        return _Cur(self._one, self._all)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


_orig = N.get_db_connection
try:
    N.get_db_connection = lambda: _Conn(one={'hasta': None})
    with app.test_request_context('/api/nomina/liquidaciones/ultimo-corte'):
        session['usuario_id'] = 1
        out = N.api_nomina_ultimo_corte()
        resp = out if not isinstance(out, tuple) else out[0]
        d = resp.get_json()
        check('corte: ok + null', d.get('ok') is True and d.get('hasta') is None)
finally:
    N.get_db_connection = _orig

# 5) Templates
check('emp: marcador', 'nomina-emp-v1' in TE)
check('emp: autocomplete 280+teclado',
      '280' in TE and 'ArrowDown' in TE and 'Escape' in TE)
check('emp: busca terceros', '/api/inventario/terceros/buscar' in TE)
check('emp: defaults minimo', '/api/nomina/parametros' in TE)
check('liq: marcador', 'nomina-liq-v1' in TL)
check('liq: rango+corte', 'datetime-local' in TL and 'ultimo-corte' in TL)
check('liq: tipos jinja', 'tipos_hora|tojson' in TL)
check('liq: confirmar', '/api/nomina/liquidaciones' in TL and 'method' in TL)

# 6) Omni x3 Nomina
check('omni: empleados', "'nomina_empleados'" in MOTOR)
check('omni: liquidacion', "'nomina_liquidacion'" in MOTOR)
check('omni: 3 Nomina', MOTOR.count("'Nómina'") >= 3)

print('---')
print('TOTAL %d FAILS %d' % (total[0], len(fails)))
sys.exit(1 if fails else 0)
