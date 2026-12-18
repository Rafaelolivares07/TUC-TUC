# -*- coding: utf-8 -*-
"""Pin nomina slice11 (tema 17): tercero real por fondo.
Entidades por empleado (EPS/AFP/ARL/caja/fondo) + tercero por linea
en el motor (override tercero_C_<var>) + respaldo mapeo.

Corre con:  cd tests ; $env:PYTHONPATH='..' ; python test_nomina_slice11.py
Sin BD real (fakes; motor stub).
"""
import io
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from flask import Flask, session  # noqa: E402

from app.blueprints import nomina as N  # noqa: E402
from app.blueprints.contabilidad import _tercero_linea  # noqa: E402

fails = []
total = [0]


def check(nombre, cond):
    total[0] += 1
    print(('PASS ' if cond else 'FAIL ') + nombre)
    if not cond:
        fails.append(nombre)


BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..')
SRC = io.open(os.path.join(BASE, 'app/blueprints/nomina.py'), encoding='utf-8').read()
CONT = io.open(os.path.join(BASE, 'app/blueprints/contabilidad.py'), encoding='utf-8').read()

# 1) motor: helper + integracion
check('helper lado', _tercero_linea({'tercero_C_ss_salud': 44}, 'ss_salud', 'C', 21) == 44)
check('helper no pega D', _tercero_linea({'tercero_C_ss_salud': 44}, 'ss_salud', 'D', 21) == 21)
check('helper generico', _tercero_linea({'tercero_ss_salud': 44}, 'ss_salud', 'C', 21) == 44)
check('helper lado gana', _tercero_linea({'tercero_C_x': 1, 'tercero_x': 2}, 'x', 'C', 21) == 1)
check('helper malo', _tercero_linea({'tercero_C_x': 'zz'}, 'x', 'C', 21) == 21)
check('helper sin var', _tercero_linea({}, None, 'C', 21) == 21)
check('engine integra', "'tercero_id':    _tercero_linea(variables" in CONT
      and CONT.count("m.get('tercero_id') or tercero_id") == 2)

# 2) modelo entidades
for col in ('eps_id', 'afp_id', 'arl_id', 'caja_id', 'fondo_cesantias_id'):
    check('ddl ' + col, col in SRC)
check('mapa rubro-entidad', N.RUBRO_ENTIDAD.get('ss_salud') == 'eps_id'
      and N.RUBRO_ENTIDAD.get('paraf_sena') == 'caja_id'
      and N.RUBRO_ENTIDAD.get('pres_cesantias') == 'fondo_cesantias_id')
check('fondo estricto', 'ded_fsp' in N._RUBROS_FONDO and 'ss_arl' in N._RUBROS_FONDO)

# 3) comportamiento con fake
app = Flask(__name__)
app.register_blueprint(N.bp)
app.secret_key = 'pin'


class _Cur:
    def __init__(self, one=None, many=None):
        self._one = one
        self._many = many or []

    def fetchone(self):
        return self._one

    def fetchall(self):
        return self._many


CALLS = []


class _Conn:
    def __init__(self, mode='ok'):
        self.sqls = []
        self.mode = mode

    def execute(self, sql, *a, **k):
        p = a[0] if a else ()
        self.sqls.append(sql)
        if 'AS ent FROM nomina_empleados' in sql:
            if self.mode == 'sinent':
                return _Cur({'ent': None})
            return _Cur({'ent': 44})
        if 'FROM nomina_empleados e JOIN terceros' in sql:
            return _Cur(None, [{'id': 7, 'tercero_id': 21, 'nombre': 'Ana',
                                'salario_base': 100.0, 'auxilio_transporte': 0,
                                'activo': True, 'semana_empieza_dia': 'LUN',
                                'area_id': None, 'area_nom': None,
                                'eps_id': 44, 'afp_id': None, 'arl_id': None,
                                'caja_id': None, 'fondo_cesantias_id': None,
                                'eps_nom': 'EPS', 'afp_nom': None, 'arl_nom': None,
                                'caja_nom': None, 'fondo_nom': None}])
        if 'INSERT INTO nomina_empleados' in sql:
            return _Cur({'id': 7, 'tercero_id': p[0], 'salario_base': p[2],
                         'auxilio_transporte': p[3], 'activo': True,
                         'semana_empieza_dia': p[4], 'area_id': p[5],
                         'eps_id': p[6], 'afp_id': p[7],
                         'arl_id': p[8], 'caja_id': p[9], 'fondo_cesantias_id': p[10]})
        if 'SELECT id FROM terceros' in sql:
            return _Cur({'id': p[0]}) if str(p[0]).isdigit() else _Cur(None)
        if 'FROM nomina_liquidaciones WHERE id' in sql:
            return _Cur({'id': 9, 'desde': datetime(2026, 12, 1),
                         'hasta': datetime(2026, 12, 15), 'negocio_id': 5,
                         'comprobantes': []})
        if 'FROM nomina_liquidacion_valores v' in sql:
            return _Cur(None, [
                {'tercero_id': 21, 'nombre': 'Ana', 'rubro': 'sal_ordinario',
                 'valor': 900000.0},
                {'tercero_id': 21, 'nombre': 'Ana', 'rubro': 'ded_salud',
                 'valor': 36000.0}])
        if 'FROM nomina_mapeo WHERE negocio_id' in sql:
            tmap = None if self.mode == 'sinent' else 45
            return _Cur(None, [
                {'rubro': 'sal_ordinario', 'cuenta_gasto_id': 701,
                 'cuenta_cxp_id': 800, 'tercero_id': None, 'tercero_gasto_id': None},
                {'rubro': 'ded_salud', 'cuenta_gasto_id': 800,
                 'cuenta_cxp_id': 801, 'tercero_id': tmap, 'tercero_gasto_id': None}])
        if 'INSERT INTO parametros_contables_negocio' in sql:
            return _Cur({'id': 101})
        if 'v.modulo !=' in sql:
            return _Cur(None)
        if 'modulo_variables_contables WHERE modulo' in sql:
            return _Cur(None, [{'id': 501, 'codigo': 'sal_ordinario'},
                                {'id': 502, 'codigo': 'ded_salud'}])
        if 'INSERT INTO tipos_documento_negocio' in sql:
            return _Cur({'id': 31, 'codigo': 'CAU_NOM', 'nombre': 'Causacion',
                         'tipo_movimiento': 'nomina'})
        if "tipo_movimiento = 'nomina'" in sql:
            return _Cur(None)
        if "tipo_tercero = 'negocio'" in sql:
            return _Cur({'1': 1})
        return _Cur({'id': 1})

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


N._asegurar_nomina_real = N._asegurar_nomina
N._asegurar_nomina = lambda conn: None  # noqa: E731
N.get_db_connection_real = N.get_db_connection
N._asiento_auto_real = N._asiento_auto


def fake_engine(conn, neg, doc, variables, **kw):
    CALLS.append(dict(variables))
    return 9001


N._asiento_auto = fake_engine

# resolucion directa
check('res: empleado manda', N._tercero_rubro(_Conn(), 5, 21, 'ss_salud', 45) == 44)
check('res: mapeo respaldo', N._tercero_rubro(_Conn('sinent'), 5, 21, 'ss_salud', 45) == 45)
check('res: fondo sin nada', N._tercero_rubro(_Conn('sinent'), 5, 21, 'ss_salud', None) is None)
check('res: worker libre', N._tercero_rubro(_Conn(), 5, 21, 'sal_ordinario', None) == 21)
check('res: fsp mapeo', N._tercero_rubro(_Conn(), 5, 21, 'ded_fsp', 46) == 46)


def post_emp(body):
    conn = _Conn()
    N.get_db_connection = lambda: conn  # noqa: E731
    with app.test_request_context('/x', method='POST', json=body):
        session['usuario_id'] = 1
        session['rol'] = 'Administrador'
        session['active_negocio_id'] = 5
        return N.api_nomina_empleados_crear(), conn


out, conn = post_emp({'tercero_id': 21, 'eps_id': 44})
d = out.get_json()
check('POST entidades', d.get('ok') is True and d['empleado']['entidades']['eps'] == 44)
check('POST upsert entidades', any('fondo_cesantias_id' in s for s in conn.sqls))
out2, _c2 = post_emp({'tercero_id': 21, 'eps_id': 'xx'})
check('POST entidad mala -> 400', out2[1] == 400)


def get_emp():
    N.get_db_connection = lambda: _Conn()  # noqa: E731
    with app.test_request_context('/x?negocio_id=5'):
        session['usuario_id'] = 1
        session['rol'] = 'Administrador'
        return N.api_nomina_empleados_listar()


g = get_emp().get_json()
check('GET entidades', g['empleados'][0]['entidades']['eps'] == {'id': 44, 'nombre': 'EPS'}
      and g['empleados'][0]['entidades']['afp'] is None)


def pcont(mode='ok'):
    global CALLS
    CALLS = []
    conn = _Conn(mode)
    N.get_db_connection = lambda: conn  # noqa: E731
    with app.test_request_context('/x', method='POST', json={}):
        session['usuario_id'] = 1
        session['rol'] = 'Administrador'
        out = N.api_nomina_contabilizar(9)
    return out, conn


out3, _c3 = pcont()
check('contab override', out3.get_json().get('ok') is True
      and CALLS[0].get('tercero_C_ded_salud') == 44)
out4, _c4 = pcont('sinent')
check('contab falta entidad -> 400', out4[1] == 400
      and 'falta entidad' in out4[0].get_json().get('error', ''))

N._asegurar_nomina = N._asegurar_nomina_real
N.get_db_connection = N.get_db_connection_real
N._asiento_auto = N._asiento_auto_real

# 4) templates
TE = io.open(os.path.join(BASE, 'templates/nomina_empleados.html'), encoding='utf-8').read()
check('emp UI entidades', all('ent-%s-q' % k in TE for k in (
      'eps', 'afp', 'arl', 'caja', 'fondo')) and 'editarEmpleado' in TE
      and 'nuevoEmpleado' in TE)
TM = io.open(os.path.join(BASE, 'templates/nomina_mapeo.html'), encoding='utf-8').read()
check('mapeo UI respaldo', 'manda sobre el tercero del mapeo' in TM)

print('---')
print('TOTAL %d FAILS %d' % (total[0], len(fails)))
sys.exit(1 if fails else 0)
