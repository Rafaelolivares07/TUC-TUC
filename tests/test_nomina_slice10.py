# -*- coding: utf-8 -*-
"""Pin nomina slice10 (tema 17): contabilizar liquidacion.
Doc mov-nomina (auto CAU_NOM) + sync mapeo + asiento x empleado
(tercero=trabajador) + candado re-posteo.

Corre con:  cd tests ; $env:PYTHONPATH='..' ; python test_nomina_slice10.py
Sin BD real (fakes; motor stub).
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

# 1) estatica
check('col comprobantes', 'comprobantes JSONB' in SRC)
check('ruta contabilizar', "/contabilizar', methods=['POST']" in SRC)
check('auto CAU_NOM', "'CAU_NOM'" in SRC and 'Causacion nomina' in SRC)
check('candado 409', "'ya contabilizada'" in SRC)
check('mapeo incompleto', "'mapeo incompleto" in SRC)
check('exige doc nomina', "'documento no es de nomina'" in SRC)
check('engine import', '_ejecutar_asiento_automatico as _asiento_auto' in SRC)
check('origen nomina', "origen_tipo='nomina'" in SRC)
check('lista flag', "'contabilizada'" in SRC)

# 2) comportamiento con fake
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


def fake_engine(conn, neg, doc, variables, **kw):
    CALLS.append({'tercero': kw.get('tercero_id'), 'vars': dict(variables),
                  'doc': doc, 'origen': kw.get('origen_tipo')})
    return 9000 + len(CALLS)


class _Conn:
    def __init__(self, mode='ok'):
        self.sqls = []
        self.mode = mode

    def execute(self, sql, *a, **k):
        p = a[0] if a else ()
        self.sqls.append(sql)
        if 'FROM nomina_liquidaciones WHERE id' in sql:
            comps = {'repost': [901], 'sinval': [], 'sinmap': []}.get(self.mode, [])
            return _Cur({'id': 9, 'desde': datetime(2026, 12, 1),
                         'hasta': datetime(2026, 12, 15), 'negocio_id': 5,
                         'comprobantes': comps})
        if 'FROM nomina_liquidacion_valores v' in sql:
            if self.mode == 'sinval':
                return _Cur(None, [])
            return _Cur(None, [
                {'tercero_id': 21, 'nombre': 'Ana', 'rubro': 'sal_ordinario', 'valor': 900000.0},
                {'tercero_id': 21, 'nombre': 'Ana', 'rubro': 'ded_salud', 'valor': 36000.0},
                {'tercero_id': 22, 'nombre': 'Beto', 'rubro': 'sal_ordinario', 'valor': 800000.0},
                {'tercero_id': 22, 'nombre': 'Beto', 'rubro': 'total_nomina', 'valor': 800000.0}])
        if 'AS ent FROM nomina_empleados' in sql:
            return _Cur({'ent': 44})
        if 'FROM nomina_mapeo WHERE negocio_id' in sql:
            if self.mode == 'sinmap':
                return _Cur(None, [])
            return _Cur(None, [
                {'rubro': 'sal_ordinario', 'cuenta_gasto_id': 701, 'cuenta_cxp_id': 800,
                 'tercero_id': None, 'tercero_gasto_id': None},
                {'rubro': 'ded_salud', 'cuenta_gasto_id': 800, 'cuenta_cxp_id': 801,
                 'tercero_id': 45, 'tercero_gasto_id': None}])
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
        if 'FROM tipos_documento_negocio' in sql and 'activo = TRUE' in sql:
            return _Cur({'id': p[0], 'codigo': 'X', 'nombre': 'Doc',
                         'tipo_movimiento': 'gasto'})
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
N._asiento_auto = fake_engine


def pcont(body, mode='ok'):
    global CALLS
    CALLS = []
    conn = _Conn(mode)
    N.get_db_connection = lambda: conn  # noqa: E731
    with app.test_request_context('/x', method='POST', json=body):
        session['usuario_id'] = 1
        session['rol'] = 'Administrador'
        out = N.api_nomina_contabilizar(9)
    return out, conn


out, conn = pcont({})
d = out.get_json()
check('POST ok', d.get('ok') is True and d.get('comprobantes') == [9001, 9002]
      and d.get('empleados') == 2 and d.get('tipo_doc_id') == 31)
check('auto-doc insert', any('CAU_NOM' in s or 'Causacion nomina' in s for s in conn.sqls))
check('sync lineas', sum('INSERT INTO parametros_lineas_contables' in s for s in conn.sqls) == 4)
check('engine x empleado', len(CALLS) == 2 and CALLS[0]['tercero'] == 21
      and CALLS[1]['tercero'] == 22 and CALLS[0]['origen'] == 'nomina')
check('total excluido', 'total_nomina' not in CALLS[1]['vars'])
check('devengado', d.get('devengado') == 1700000.0)
check('guarda comps', any('SET comprobantes' in s for s in conn.sqls))

out2, _c2 = pcont({}, mode='repost')
check('repost -> 409', out2[1] == 409)

out3, _c3 = pcont({}, mode='sinval')
check('sin valores -> 400', out3[1] == 400)

out4, _c4 = pcont({}, mode='sinmap')
check('mapeo incompleto -> 400', out4[1] == 400
      and 'sal_ordinario' in out4[0].get_json().get('error', ''))

out5, _c5 = pcont({'tipo_doc_id': 77})
check('doc no-nomina -> 400', out5[1] == 400)

N._asegurar_nomina = N._asegurar_nomina_real
N.get_db_connection = N.get_db_connection_real
N._asiento_auto = N._asiento_auto_real

# 3) template
TL = io.open(os.path.join(BASE, 'templates/nomina_liquidacion.html'), encoding='utf-8').read()
check('liq UI contabilizar', 'contabilizar(' in TL and 'cargarDocsNomina' in TL
      and 'CAU_NOM' in TL and 'contabilizada?' in TL)

print('---')
print('TOTAL %d FAILS %d' % (total[0], len(fails)))
sys.exit(1 if fails else 0)
