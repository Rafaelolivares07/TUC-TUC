# -*- coding: utf-8 -*-
"""Pin nomina decreto+tercero (tema 17): claves decreto_minimo/decreto_auxilio
por anio con backfill 2026, columna actualizado_por (tercero validado de la
sesion) y GET con bloque actualizacion. UI: inputs decreto + linea np-actualiz.

Corre con:  cd tests ; $env:PYTHONPATH='..' ; python test_nomina_decreto.py
Sin BD real (fakes).
"""
import io
import os
import sys
from datetime import datetime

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

check('seed: decreto_minimo', N.PARAMS_SEED.get('decreto_minimo') == '')
check('seed: decreto_auxilio', N.PARAMS_SEED.get('decreto_auxilio') == '')
check('ddl: anuales actualizado_por',
      'nomina_parametros_anuales' in SRC and 'actualizado_por INTEGER' in SRC)
check('asegurar: backfill 2026', 'Dec 1469/2025' in SRC and 'Dec 1470/2025' in SRC)
check('ui: input decreto_minimo', 'data-clave="decreto_minimo"' in TP)
check('ui: input decreto_auxilio', 'data-clave="decreto_auxilio"' in TP)
check('ui: linea actualizacion', 'id="np-actualiz"' in TP
      and 'actualizacion' in TP)
check('ui: aviso programado', 'id="np-prog"' in TP and 'NP_ANIOS' in TP
      and 'sin programar' in TP)
check('ui: copiar exige origen', 'no está programado: nada que copiar' in TP)

app = Flask(__name__)
app.secret_key = 'pin'
app.register_blueprint(N.bp)


class _Cur:
    def __init__(self, one=None, all=None):
        self._one = one
        self._all = all or []
        self.rowcount = 1

    def fetchone(self):
        return self._one

    def fetchall(self):
        return self._all


class _Conn:
    def __init__(self, terceros=None, anuales=None, ultima=None, anios=None):
        self.terceros = terceros or {}
        self.anuales = anuales or []
        self.ultima = ultima
        self.anios = anios if anios is not None else [2026, 2027]
        self.writes = []

    def execute(self, sql, *a, **k):
        p = a[0] if a else ()
        low = sql if isinstance(sql, str) else ''
        if 'DISTINCT anio' in low:
            return _Cur(all=[{'anio': y} for y in self.anios])
        if low.startswith('SELECT id FROM terceros'):
            t = self.terceros.get(int(p[0])) if p else None
            return _Cur(one={'id': t['id']} if t else None)
        if 'nomina_parametros_anuales p' in low:
            return _Cur(one=self.ultima)
        if 'nomina_parametros p' in low:
            return _Cur(one=self.ultima)
        if 'nomina_parametros_anuales' in low and 'SELECT' in low:
            return _Cur(all=self.anuales)
        if isinstance(sql, str) and (sql.startswith('INSERT') or sql.startswith('UPDATE')
                                     or sql.startswith('ALTER')):
            self.writes.append((sql, p))
            return _Cur()
        return _Cur()

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


TERC = {38: {'id': 38, 'nombre': 'RAFA PRUEBA'}}
ULT = {'por': 38, 'nombre': 'RAFA PRUEBA', 'fecha': datetime(2026, 12, 18, 8, 30)}

_orig = N.get_db_connection
try:
    # desconocida sigue 400 (no se abrio la puerta)
    N.get_db_connection = lambda: _Conn(terceros=TERC)
    with app.test_request_context('/api/nomina/parametros', method='POST',
                                  json={'parametros': {'zzz_nope': '1'}, 'anio': 2027}):
        session['usuario_id'] = 4
        session['chat_tercero_id'] = 38
        out = N.api_nomina_params_set()
        resp = out if not isinstance(out, tuple) else out[0]
        st = out[1] if isinstance(out, tuple) else resp.status_code
        check('post: desconocida 400', st == 400
              and 'desconocido' in (resp.get_json().get('error') or ''))

    # admin: estampa espejo chat_tercero_id
    conn = _Conn(terceros=TERC)
    N.get_db_connection = lambda: conn
    with app.test_request_context('/api/nomina/parametros', method='POST',
                                  json={'parametros': {'decreto_minimo': 'Dec 1/2027'},
                                        'anio': 2027}):
        session['usuario_id'] = 4
        session['chat_tercero_id'] = 38
        out = N.api_nomina_params_set()
        resp = out if not isinstance(out, tuple) else out[0]
        d = resp.get_json()
    ins = [w for w in conn.writes if 'nomina_parametros_anuales' in w[0]
           and w[0].startswith('INSERT')]
    check('post: ok decreto', d.get('ok') is True)
    check('post: estampa tercero espejo',
          len(ins) == 1 and ins[0][1] == (2027, 'decreto_minimo', 'Dec 1/2027', 38))

    # comprador: usuario_id ES tercero
    conn = _Conn(terceros=TERC)
    N.get_db_connection = lambda: conn
    with app.test_request_context('/api/nomina/parametros', method='POST',
                                  json={'parametros': {'decreto_auxilio': 'Dec 2/2027'},
                                        'anio': 2027}):
        session['usuario_id'] = 38
        out = N.api_nomina_params_set()
        resp = out if not isinstance(out, tuple) else out[0]
    ins = [w for w in conn.writes if 'nomina_parametros_anuales' in w[0]
           and w[0].startswith('INSERT')]
    check('post: comprador directo', resp.get_json().get('ok') is True
          and len(ins) == 1 and ins[0][1][3] == 38)

    # admin sin espejo ni tercero: NULL sin reventar
    conn = _Conn(terceros=TERC)
    N.get_db_connection = lambda: conn
    with app.test_request_context('/api/nomina/parametros', method='POST',
                                  json={'parametros': {'decreto_minimo': 'X'}, 'anio': 2027}):
        session['usuario_id'] = 4
        out = N.api_nomina_params_set()
        resp = out if not isinstance(out, tuple) else out[0]
    ins = [w for w in conn.writes if 'nomina_parametros_anuales' in w[0]
           and w[0].startswith('INSERT')]
    check('post: sin tercero NULL', resp.get_json().get('ok') is True
          and len(ins) == 1 and ins[0][1][3] is None)

    # GET trae actualizacion con nombre
    N.get_db_connection = lambda: _Conn(terceros=TERC, ultima=ULT)
    with app.test_request_context('/api/nomina/parametros?anio=2027'):
        session['usuario_id'] = 4
        out = N.api_nomina_params_get()
        resp = out if not isinstance(out, tuple) else out[0]
        d = resp.get_json()
        a = d.get('actualizacion') or {}
        check('get: actualizacion', d.get('ok') is True and a.get('por') == 38
              and a.get('nombre') == 'RAFA PRUEBA' and '2026-12-18' in (a.get('fecha') or ''))

    # anio vacio avisa programado=False + lista anios
    N.get_db_connection = lambda: _Conn(terceros=TERC, ultima=None)
    with app.test_request_context('/api/nomina/parametros?anio=2028'):
        session['usuario_id'] = 4
        out = N.api_nomina_params_get()
        resp = out if not isinstance(out, tuple) else out[0]
        d = resp.get_json()
        check('get: vacio programado False', d.get('programado') is False
              and d.get('anios') == [2026, 2027])
    with app.test_request_context('/api/nomina/parametros?anio=2027'):
        session['usuario_id'] = 4
        out = N.api_nomina_params_get()
        resp = out if not isinstance(out, tuple) else out[0]
        check('get: lleno programado True', resp.get_json().get('programado') is True)

    # copiar desde vacio se niega; desde lleno pasa
    N.get_db_connection = lambda: _Conn(terceros=TERC)
    with app.test_request_context('/api/nomina/parametros/copiar-anio',
                                  method='POST',
                                  json={'desde': 2028, 'hasta': 2029}):
        session['usuario_id'] = 4
        out = N.api_nomina_params_copiar()
        st = out[1] if isinstance(out, tuple) else 200
        resp = out if not isinstance(out, tuple) else out[0]
        check('copiar: origen vacio 400', st == 400
              and 'sin programar' in (resp.get_json().get('error') or ''))
    with app.test_request_context('/api/nomina/parametros/copiar-anio',
                                  method='POST',
                                  json={'desde': 2026, 'hasta': 2029}):
        session['usuario_id'] = 4
        out = N.api_nomina_params_copiar()
        resp = out if not isinstance(out, tuple) else out[0]
        d = resp.get_json()
        check('copiar: origen lleno ok', d.get('ok') is True
              and d.get('copiadas') == len(N.PARAMS_SEED))
finally:
    N.get_db_connection = _orig

print('TOTAL %d FAILS %d' % (total[0], len(fails)))
sys.exit(1 if fails else 0)
