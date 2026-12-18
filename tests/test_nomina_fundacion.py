# -*- coding: utf-8 -*-
"""Pin fundacion nomina (tema 17, slice 1): tablas, festivos revividos,
parametros generales, empleados/asistencia/horas API, pagina desk, omni.

Corre con:  cd tests ; $env:PYTHONPATH='..' ; python test_nomina_fundacion.py
Sin BD real (get_db_connection parcheada / fakes).
"""
import io
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from flask import Flask  # noqa: E402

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
TPL = io.open(os.path.join(BASE, 'templates/nomina_parametros.html'), encoding='utf-8').read()
MOTOR = io.open(os.path.join(BASE, 'app/buscador_motor.py'), encoding='utf-8').read()
INIT = io.open(os.path.join(BASE, 'app/__init__.py'), encoding='utf-8').read()

# 1) Tablas en ensure
for tab in ('festivos', 'nomina_parametros', 'nomina_empleados',
            'nomina_asistencia', 'nomina_horas'):
    check('ddl: %s' % tab, 'CREATE TABLE IF NOT EXISTS %s' % tab in SRC)

# 2) Seed parametros (15 claves)
check('seed: 32 claves', len(N.PARAMS_SEED) == 32)
for k in ('salario_minimo', 'auxilio_transporte', 'cesantias_pct', 'prima_pct',
          'vacaciones_pct', 'salud_empleador_pct', 'salud_empleado_pct',
          'pension_empleador_pct', 'pension_empleado_pct'):
    check('seed: %s' % k, k in N.PARAMS_SEED)
check('seed: minimo 2026', N.PARAMS_SEED.get('salario_minimo') == '1750905')
check('seed: auxilio 2026', N.PARAMS_SEED.get('auxilio_transporte') == '249095')
check('seed: modo auxilio', N.PARAMS_SEED.get('modo_auxilio') == 'completo_42')
check('seed: corrige redondeo slice1',
      "valor = '1750905'" in SRC and "valor = '249095'" in SRC
      and "AND valor = '1751000'" in SRC)

# 3) Tipologias: codigos + textos hardcodeados, jamas slugs
check('tipos: 4 codigos', set(N.TIPOS_HORA) == {'ORD', 'NOCT', 'FEST', 'REC'})
check('tipos: textos', N.TIPOS_HORA.get('ORD') == 'Ordinaria')
check('tipos: sin campo slug', "'slug'" not in SRC and '_slug' not in SRC)

# 4) Rutas registradas en el blueprint
app = Flask(__name__)
app.register_blueprint(N.bp)
rutas = sorted(r.rule for r in app.url_map.iter_rules())
for rt in ('/api/parametros/festivos', '/api/parametros/festivos/<int:fid>',
           '/api/nomina/parametros', '/api/nomina/empleados',
           '/api/nomina/asistencia', '/api/nomina/horas',
           '/api/nomina/horas/totales', '/nomina/parametros'):
    check('ruta: %s' % rt, rt in rutas)

# 5) Contrato {ok} + conn dentro del try (leccion caja 16-dic)
check('contrato: ok True x10+', SRC.count("'ok': True") >= 10)
check('contrato: BD caida JSON', SRC.count('BD no disponible') >= 10)

# 6) 403 sin sesion
app.secret_key = 'pin'
with app.test_request_context('/api/nomina/parametros'):
    out = N.api_nomina_params_get()
    resp, code = (out if isinstance(out, tuple) else (out, out.status_code))
    check('auth: params sin login -> 403', code == 403)
    check('auth: params ok:false', resp.get_json().get('ok') is False)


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
        if a and isinstance(a[0], str) and 'DISTINCT anio' in a[0]:
            return _Cur(None, [{'anio': 2026}])
        return _Cur(self._one, self._all)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


_orig = N.get_db_connection
try:
    # 7) params GET con fake
    N.get_db_connection = lambda: _Conn(
        all=[{'clave': 'salario_minimo', 'valor': '1751000'}])
    with app.test_request_context('/api/nomina/parametros'):
        from flask import session
        session['usuario_id'] = 1
        out = N.api_nomina_params_get()
        resp = out if not isinstance(out, tuple) else out[0]
        d = resp.get_json()
        check('params GET: ok + minimo', d.get('ok') is True
              and d['parametros'].get('salario_minimo') == '1751000')

    # 8) horas POST valida tipologia sin tocar BD
    with app.test_request_context('/api/nomina/horas', method='POST',
                                  json={'tipologia': 'XX', 'cantidad': 5,
                                        'fecha_hora': '2026-12-17T08:00:00-05:00',
                                        'tercero_id': 1}):
        from flask import session
        session['usuario_id'] = 1
        out = N.api_nomina_horas_crear()
        resp, code = (out if isinstance(out, tuple) else (out, out.status_code))
        check('horas: tipologia mala -> 400', code == 400)

    # 9) totales exige tercero
    with app.test_request_context('/api/nomina/horas/totales'):
        from flask import session
        session['usuario_id'] = 1
        out = N.api_nomina_horas_totales()
        resp, code = (out if isinstance(out, tuple) else (out, out.status_code))
        check('totales: sin tercero -> 400', code == 400)
finally:
    N.get_db_connection = _orig

# 10) Template
check('tpl: marcador v1', 'nomina-params-v1' in TPL)
check('tpl: 32 data-clave', TPL.count('data-clave=') == 32)
check('tpl: festivos colapsable', '<details' in TPL and 'fest-lista' in TPL)
check('tpl: endpoints', '/api/nomina/parametros' in TPL and '/api/parametros/festivos' in TPL)

# 11) Omni + registro app
check('omni: fila nomina', "'nomina_parametros'" in MOTOR and "'Nómina'" in MOTOR)
check('init: import+register', INIT.count('nomina_bp') >= 2)

print('---')
print('TOTAL %d FAILS %d' % (total[0], len(fails)))
sys.exit(1 if fails else 0)
