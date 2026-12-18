# -*- coding: utf-8 -*-
"""Pin mapeo global (tema 17): tercero gasto separado, overrides gasto por
area (motor cuenta_D), vista efectiva por trabajador, UI tabla+trabajador.

Corre con:  cd tests ; $env:PYTHONPATH='..' ; python test_nomina_mapeo_global.py
Sin BD real (fakes).
"""
import io
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from flask import Flask, session  # noqa: E402

from app.blueprints import nomina as N  # noqa: E402
from app.blueprints import contabilidad as C  # noqa: E402

fails = []
total = [0]


def check(nombre, cond):
    total[0] += 1
    print(('PASS ' if cond else 'FAIL ') + nombre)
    if not cond:
        fails.append(nombre)


BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
SRC = io.open(os.path.join(BASE, 'app/blueprints/nomina.py'), encoding='utf-8').read()
TPL = io.open(os.path.join(BASE, 'templates/nomina_mapeo.html'), encoding='utf-8').read()

check('ddl: mapeo_areas', 'CREATE TABLE IF NOT EXISTS nomina_mapeo_areas' in SRC
      and 'UNIQUE(area_id, rubro)' in SRC)
check('ddl: tercero_gasto', 'tercero_gasto_id INTEGER REFERENCES terceros(id)' in SRC)
check('ui: vistas', "setVista('tabla')" in TPL and "setVista('trab')" in TPL
      and 'id="map-tab-body"' in TPL and 'id="trab-body"' in TPL)
check('ui: scope+trab', 'id="map-scope"' in TPL and 'id="map-trab"' in TPL
      and 'guardarArea' in TPL and 'cargarEfectivo' in TPL)
check('ui: tercero gasto', 'Tercero gasto' in TPL and 'tercero_gasto_id' in TPL)

app = Flask(__name__)
app.secret_key = 'pin'
app.register_blueprint(N.bp)
rutas = sorted(r.rule for r in app.url_map.iter_rules())
check('ruta: mapeo areas', '/api/nomina/mapeo/areas' in rutas)
check('ruta: efectivo', '/api/nomina/mapeo/efectivo' in rutas)


class _Cur:
    def __init__(self, one=None, all=None, rc=1):
        self._one = one
        self._all = all or []
        self.rowcount = rc

    def fetchone(self):
        return self._one

    def fetchall(self):
        return self._all


class _Puc:
    puc = {5195: ('519595', 'Gasto prod')}

    def execute(self, sql, *a, **k):
        return _Cur(one={'codigo': self.puc[a[0][0]][0],
                         'nombre': self.puc[a[0][0]][1]} if a[0][0] in self.puc else None)


check('motor: sin override', C._cuenta_linea(None, 59, {}, 'x', 'D', 1, 'a', 'b') == (1, 'a', 'b'))
check('motor: override ok', C._cuenta_linea(_Puc(), 59, {'cuenta_D_x': 5195}, 'x', 'D',
                                            1, 'a', 'b') == (5195, '519595', 'Gasto prod'))
check('motor: override malo', C._cuenta_linea(_Puc(), 59, {'cuenta_D_x': 999}, 'x', 'D',
                                              1, 'a', 'b') == (1, 'a', 'b'))
check('motor: basura', C._cuenta_linea(_Puc(), 59, {'cuenta_D_x': 'zz'}, 'x', 'D',
                                       1, 'a', 'b') == (1, 'a', 'b'))


class _Conn:
    def __init__(self):
        self.areas = {100}
        self.writes = []
        self.emp = {'area_id': 100, 'area_nom': 'Producción', 'nombre': 'ANA'}
        self.mapeo = [
            {'rubro': 'sal_ordinario', 'cuenta_gasto_id': 511, 'g_cod': '5105',
             'g_nom': 'Sal', 'cuenta_cxp_id': 212, 'c_cod': '2510', 'c_nom': 'CxP',
             'tercero_id': None, 't_nom': None, 'tercero_gasto_id': None, 'tg_nom': None},
            {'rubro': 'ss_salud', 'cuenta_gasto_id': 512, 'g_cod': '5106',
             'g_nom': 'SS', 'cuenta_cxp_id': 213, 'c_cod': '2380', 'c_nom': 'Aporte',
             'tercero_id': None, 't_nom': None, 'tercero_gasto_id': 60, 'tg_nom': 'TG SA'},
        ]
        self.ov = [{'area_id': 100, 'rubro': 'ss_salud', 'cuenta_gasto_id': 5195,
                    'g_cod': '5195', 'g_nom': 'SS prod'}]
        self.erow = {'eps_id': 50, 'afp_id': None, 'arl_id': None, 'caja_id': None,
                     'fondo_cesantias_id': None}
        self.tents = [{'id': 50, 'nombre': 'SALUD TOTAL'}]

    def execute(self, sql, *a, **k):
        p = a[0] if a else ()
        if 'AS ent FROM nomina_empleados' in sql:
            col = re.search(r'SELECT (\w+) AS ent', sql).group(1)
            v = self.erow.get(col)
            return _Cur(one={'ent': v} if v else {'ent': None})
        if sql.startswith('SELECT id FROM terceros'):
            return _Cur(one={'id': int(p[0])})
        if 'tipo_tercero' in sql and 'negocio' in sql:
            return _Cur(one={'?': 1})
        if 'id, codigo, nombre FROM cuentas_puc WHERE id' in sql:
            return _Cur(one={'id': p[0], 'codigo': 'X', 'nombre': 'Y'})
        if 'FROM nomina_empleados e JOIN terceros t' in sql:
            return _Cur(one=dict(self.emp))
        if 'FROM nomina_mapeo m' in sql:
            return _Cur(all=[dict(r) for r in self.mapeo])
        if 'FROM nomina_mapeo_areas o JOIN' in sql:
            return _Cur(all=[dict(r) for r in self.ov])
        if 'FROM nomina_empleados WHERE tercero_id' in sql:
            return _Cur(one=dict(self.erow))
        if 'id = ANY' in sql:
            return _Cur(all=[dict(r) for r in self.tents])
        if sql.startswith('SELECT id FROM nomina_areas'):
            return _Cur(one={'id': p[0]} if p[0] in self.areas else None)
        if sql.startswith(('INSERT', 'UPDATE', 'DELETE')):
            self.writes.append((sql, p))
            return _Cur()
        return _Cur()

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


_orig = N.get_db_connection
try:
    # POST global con tercero gasto + areas_ov
    c = _Conn()
    N.get_db_connection = lambda: c
    entr = {cod: {'gasto_id': 511, 'cxp_id': 212} for cod, _n, _g in N.RUBROS_NOMINA}
    entr['ss_salud']['tercero_gasto_id'] = 60
    with app.test_request_context('/api/nomina/mapeo', method='POST',
                                  json={'por_pagar_id': 212, 'rubros': entr,
                                        'areas_ov': {'100': {'ss_salud': 5195,
                                                             'hextras': ''}},
                                        'negocio_id': 59}):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        d = N.api_nomina_mapeo_post().get_json()
        ins = [w for w in c.writes if w[0].startswith('INSERT INTO nomina_mapeo ')]
        tgd = [w for w in ins if w[1][1] == 'ss_salud']
        check('post: tercero gasto', d.get('ok') is True and len(ins) == len(N.RUBROS_NOMINA)
              and len(tgd) == 1 and tgd[0][1][5] == 60)
        check('post: areas upsert+del',
              any(w[0].startswith('INSERT INTO nomina_mapeo_areas') for w in c.writes)
              and any(w[0].startswith('DELETE FROM nomina_mapeo_areas') for w in c.writes))

    # POST areas solo
    c = _Conn()
    N.get_db_connection = lambda: c
    with app.test_request_context('/api/nomina/mapeo/areas', method='POST',
                                  json={'areas_ov': {'100': {'sal_ordinario': 5190}},
                                        'negocio_id': 59}):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        d = N.api_nomina_mapeo_areas_post().get_json()
        check('post areas: ok', d.get('ok') is True and d.get('areas') == 1)
    with app.test_request_context('/api/nomina/mapeo/areas', method='POST',
                                  json={'areas_ov': {'999': {'sal_ordinario': 5190}},
                                        'negocio_id': 59}):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        out = N.api_nomina_mapeo_areas_post()
        st = out[1] if isinstance(out, tuple) else 200
        check('post areas: mala 400', st == 400)

    # GET trae tercero gasto + areas_ov
    N.get_db_connection = lambda: _Conn()
    with app.test_request_context('/api/nomina/mapeo?negocio_id=59'):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        d = N.api_nomina_mapeo_get().get_json()
        m = d.get('mapeo') or {}
        check('get: tercero gasto+ov', d.get('ok') is True
              and (m.get('ss_salud') or {}).get('tercero_gasto', {}).get('id') == 60
              and (d.get('areas_ov') or {}).get('100', {}).get('ss_salud', {})
              .get('gasto', {}).get('id') == 5195)

    # efectivo: area + empleado manda; sin nada falta entidad
    N.get_db_connection = lambda: _Conn()
    with app.test_request_context('/api/nomina/mapeo/efectivo?negocio_id=59&tercero_id=38'):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        d = N.api_nomina_mapeo_efectivo().get_json()
        fl = {f['rubro']: f for f in d.get('filas') or []}
        ss = fl.get('ss_salud') or {}
        check('efectivo: area+empleado', d.get('ok') is True
              and (ss.get('gasto') or {}).get('de_area') is True
              and (ss.get('gasto') or {}).get('codigo') == '5195'
              and (ss.get('tercero_cxp') or {}).get('nombre') == 'SALUD TOTAL'
              and ss.get('fuente_cxp') == 'empleado' and ss.get('falta') is None)
        so = fl.get('sal_ordinario') or {}
        check('efectivo: devengo trabajador',
              (so.get('tercero_cxp') or {}).get('id') == 38
              and so.get('fuente_cxp') == 'trabajador')
    c = _Conn()
    c.erow = dict.fromkeys(c.erow, None)
    c.tents = []
    N.get_db_connection = lambda: c
    with app.test_request_context('/api/nomina/mapeo/efectivo?negocio_id=59&tercero_id=39'):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        d = N.api_nomina_mapeo_efectivo().get_json()
        fl = {f['rubro']: f for f in d.get('filas') or []}
        ss = fl.get('ss_salud') or {}
        check('efectivo: falta entidad', ss.get('falta') == 'entidad'
              and ss.get('tercero_cxp') is None)
finally:
    N.get_db_connection = _orig

print('TOTAL %d FAILS %d' % (total[0], len(fails)))
sys.exit(1 if fails else 0)
