# -*- coding: utf-8 -*-
"""Pin nomina slice4 (tema 17): extras semanales (tope 42, semana
global+override), auxilio (2 modos), bases legales visibles.

Corre con:  cd tests ; $env:PYTHONPATH='..' ; python test_nomina_slice4.py
Sin BD real (puras + fakes).
"""
import io
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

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


BOG = ZoneInfo('America/Bogota')


def dt(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=BOG)


# 1) semana
check('dias 7', len(N.DIAS_SEMANA) == 7 and N.DIAS_SEMANA['DOM'] == 6)
check('inicio LUN', str(N.inicio_semana(dt(2026, 12, 16, 0).date(), 0)) ==
      '2026-12-14')
check('inicio MIE', str(N.inicio_semana(dt(2026, 12, 14, 0).date(), 2)) ==
      '2026-12-09')

# Lun-Vie 8-17 = 45h -> ORD 42 REC 3
sem = [(dt(2026, 12, d, 8), dt(2026, 12, d, 17)) for d in (14, 15, 16, 17, 18)]
tot, weeks = N.clasificar_semanal(sem, set())
check('extra 42/3', tot == {'ORD': 42.0, 'NOCT': 0.0, 'FEST': 0.0, 'REC': 3.0})
check('semana key', list(weeks) == ['2026-12-14'] and weeks['2026-12-14'] == 45.0)

tot2, _ = N.clasificar_semanal(sem, set(), 19, 6, 0, 10.0)
check('tope custom', tot2['ORD'] == 10.0 and tot2['REC'] == 35.0)

# overflow nocturno -> REC (tope 1 sobre 18-21: ORD1 NOCT2)
tot3, _ = N.clasificar_semanal([(dt(2026, 12, 14, 18), dt(2026, 12, 14, 21))],
                               set(), 19, 6, 0, 1.0)
check('noct overflow REC', tot3 == {'ORD': 1.0, 'NOCT': 0.0, 'FEST': 0.0,
                                    'REC': 2.0})

# 2) auxilio puro
v, d = N.liquidar_auxilio('completo_42', 249095,
                          {'s1': 42.0, 's2': 45.0, 's3': 42.0, 's4': 43.0}, 20)
check('aux completo full', v == 249095.0 and d['completas'] == 4)
v, d = N.liquidar_auxilio('completo_42', 120000, {'s1': 42.0, 's2': 10.0}, 9)
check('aux parcial', v == 60000.0 and d['completas'] == 1)
v, d = N.liquidar_auxilio('proporcional_30', 249095, {}, 10)
check('aux prop 10d', v == 83031.7 and d['valor_dia'] == 8303.17)
v, d = N.liquidar_auxilio('proporcional_30', 30000, {}, 31)
check('aux prop cap', v == 30000.0)
v, d = N.liquidar_auxilio('proporcional_descanso', 30000, {}, 22)
check('aux descanso union', v == 22000.0 and d['dias'] == 22)
check('descanso dom x4', len(N.dias_descanso_mes(2026, 12, 0)) == 4
      and all(f.weekday() == 6 for f in N.dias_descanso_mes(2026, 12, 0)))
check('descanso mar->lun', all(f.weekday() == 0
      for f in N.dias_descanso_mes(2026, 12, 1)))
check('seed tope', N.PARAMS_SEED.get('tope_auxilio') == '3501810')

# 3) rutas + validaciones
app = Flask(__name__)
app.register_blueprint(N.bp)
rutas = sorted(r.rule for r in app.url_map.iter_rules())
check('ruta auxilio', '/api/nomina/auxilio' in rutas)
app.secret_key = 'pin'
with app.test_request_context('/api/nomina/auxilio?tercero_id=1&mes=2026-13'):
    session['usuario_id'] = 1
    out = N.api_nomina_auxilio()
    check('aux: mes malo -> 400', out[1] == 400)
with app.test_request_context('/api/nomina/auxilio'):
    session['usuario_id'] = 1
    out = N.api_nomina_auxilio()
    check('aux: sin tercero -> 400', out[1] == 400)
with app.test_request_context('/api/nomina/empleados', method='POST',
                              json={'tercero_id': 1, 'semana_empieza_dia': 'XXX'}):
    session['usuario_id'] = 1
    out = N.api_nomina_empleados_crear()
    check('emp: dia malo -> 400', out[1] == 400)

# 4) templates
BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
TP = io.open(os.path.join(BASE, 'templates/nomina_parametros.html'),
             encoding='utf-8').read()
TE = io.open(os.path.join(BASE, 'templates/nomina_empleados.html'),
             encoding='utf-8').read()
TL = io.open(os.path.join(BASE, 'templates/nomina_liquidacion.html'),
             encoding='utf-8').read()
check('params: bases legales', '1258/1959' in TP and '2466' in TP
      and '1469' in TP)
check('params: semana+42', 'semana_empieza_dia' in TP
      and 'horas_semana_ordinarias' in TP)
check('emp: semana select', 'semana_empieza_dia' in TE)
check('liq: auxilio', '/api/nomina/auxilio' in TL)
check('seed: 32 claves', len(N.PARAMS_SEED) == 32)

print('---')
print('TOTAL %d FAILS %d' % (total[0], len(fails)))
sys.exit(1 if fails else 0)
