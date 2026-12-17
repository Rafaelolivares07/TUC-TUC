# -*- coding: utf-8 -*-
"""Pin nomina slice3 (tema 17): auto-clasificacion ORD/NOCT/FEST desde
marcas E/S + festivos/domingos + sugerencia en liquidacion.

Corre con:  cd tests ; $env:PYTHONPATH='..' ; python test_nomina_slice3.py
Sin BD real (pura + fakes).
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


# Lun 2026-12-14 .. Dom 2026-12-20 (14=lunes, 20=domingo)
LUN8, LUN17 = dt(2026, 12, 14, 8), dt(2026, 12, 14, 17)
check('ord 9h', N.clasificar_marcas([(LUN8, LUN17)], set()) ==
      {'ORD': 9.0, 'NOCT': 0.0, 'FEST': 0.0})

check('corte 19h', N.clasificar_marcas(
    [(dt(2026, 12, 14, 18), dt(2026, 12, 14, 21))], set()) ==
      {'ORD': 1.0, 'NOCT': 2.0, 'FEST': 0.0})

check('corte custom 21h', N.clasificar_marcas(
    [(dt(2026, 12, 14, 20), dt(2026, 12, 14, 23))], set(), 21, 6) ==
      {'ORD': 1.0, 'NOCT': 2.0, 'FEST': 0.0})

check('trasnocho', N.clasificar_marcas(
    [(dt(2026, 12, 14, 22), dt(2026, 12, 15, 2))], set()) ==
      {'ORD': 0.0, 'NOCT': 4.0, 'FEST': 0.0})

check('domingo diurno', N.clasificar_marcas(
    [(dt(2026, 12, 20, 8), dt(2026, 12, 20, 12))], set()) ==
      {'ORD': 0.0, 'NOCT': 0.0, 'FEST': 4.0})

check('domingo nocturno manda', N.clasificar_marcas(
    [(dt(2026, 12, 20, 22), dt(2026, 12, 21, 0))], set()) ==
      {'ORD': 0.0, 'NOCT': 2.0, 'FEST': 0.0})

check('festivo tabla', N.clasificar_marcas(
    [(dt(2026, 12, 25, 8), dt(2026, 12, 25, 12))],
    {dt(2026, 12, 25, 0).date()}) ==
      {'ORD': 0.0, 'NOCT': 0.0, 'FEST': 4.0})

check('abierta se omite', N.clasificar_marcas([(LUN8, None)], set()) ==
      {'ORD': 0.0, 'NOCT': 0.0, 'FEST': 0.0})

check('invertida se omite', N.clasificar_marcas([(LUN17, LUN8)], set()) ==
      {'ORD': 0.0, 'NOCT': 0.0, 'FEST': 0.0})

check('medias horas', N.clasificar_marcas(
    [(dt(2026, 12, 14, 8, 30), dt(2026, 12, 14, 12, 0))], set()) ==
      {'ORD': 3.5, 'NOCT': 0.0, 'FEST': 0.0})

# ruta registrada
app = Flask(__name__)
app.register_blueprint(N.bp)
rutas = sorted(r.rule for r in app.url_map.iter_rules())
check('ruta clasificacion',
      '/api/nomina/asistencia/clasificacion' in rutas)

# endpoint: exige tercero + shape con fake
app.secret_key = 'pin'
with app.test_request_context('/api/nomina/asistencia/clasificacion'):
    session['usuario_id'] = 1
    out = N.api_nomina_clasificacion()
    check('clasif: sin tercero -> 400', out[1] == 400)


class _Cur:
    def __init__(self, one=None, all=None):
        self._one = one
        self._all = all or []

    def fetchone(self):
        return self._one

    def fetchall(self):
        return self._all


class _Conn:
    def execute(self, sql, *a, **k):
        if 'FROM nomina_asistencia' in sql:
            return _Cur(all=[{'entrada': LUN8, 'salida': LUN17}])
        if 'FROM festivos' in sql:
            return _Cur(all=[{'fecha': dt(2026, 12, 25, 0).date()}])
        return _Cur()

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


_orig = N.get_db_connection
try:
    N.get_db_connection = lambda: _Conn()
    with app.test_request_context(
            '/api/nomina/asistencia/clasificacion?tercero_id=9'):
        session['usuario_id'] = 1
        session['rol'] = 'Administrador'
        out = N.api_nomina_clasificacion()
        resp = out if not isinstance(out, tuple) else out[0]
        d = resp.get_json()
        check('clasif: fake ORD 9', d.get('ok') is True
              and d.get('clasificacion', {}).get('ORD') == 9.0
              and d.get('cerrados') == 1)
finally:
    N.get_db_connection = _orig

# template: sugerencia + aplicar
BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
TL = io.open(os.path.join(BASE, 'templates/nomina_liquidacion.html'),
             encoding='utf-8').read()
check('tpl: endpoint clasif', '/api/nomina/asistencia/clasificacion' in TL)
check('tpl: aplicar', 'aplicarSugerencia' in TL and 'cargarSugerencia' in TL)

print('---')
print('TOTAL %d FAILS %d' % (total[0], len(fails)))
sys.exit(1 if fails else 0)
