# -*- coding: utf-8 -*-
"""Pin nomina slice7 (tema 17): PDFs (total + individual firma) y
pantalla prestaciones sociales. Especificado antes, construido tras
slice10 (necesitaba valores congelados).

Corre con:  cd tests ; $env:PYTHONPATH='..' ; python test_nomina_slice7.py
Sin BD real (fakes); PDF real con fpdf2 (requirements).
"""
import io
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from flask import Flask, session  # noqa: E402

from app.blueprints import nomina as N  # noqa: E402
from app.buscador_motor import _CATALOGO_PANTALLAS  # noqa: E402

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
check('ruta pdf empleado', "/pdf/empleado/<int:tid>')" in SRC)
check('ruta pdf total', "/pdf/total')" in SRC)
check('ruta prestaciones', "'/nomina/prestaciones')" in SRC)
check('ruta api prestaciones', "'/api/nomina/prestaciones'" in SRC)
check('firma empleado', 'Firma empleado' in SRC)
check('mimetype pdf', "mimetype='application/pdf'" in SRC)
check('latin1', '_pdf_limpio' in SRC)
pre = [c for c in _CATALOGO_PANTALLAS if c[0] == 'nomina_prestaciones']
check('catalogo prestaciones', len(pre) == 1 and pre[0][4] == 'Nómina'
      and pre[0][6] == '/nomina/prestaciones')
check('catalogo 82', len(_CATALOGO_PANTALLAS) == 82)

# 2) datos + PDF real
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


class _Conn:
    def __init__(self, mode='ok'):
        self.mode = mode

    def execute(self, sql, *a, **k):
        if 'FROM nomina_liquidaciones WHERE id' in sql:
            if self.mode == 'noliq':
                return _Cur(None)
            return _Cur({'id': 9, 'desde': datetime(2026, 12, 1),
                         'hasta': datetime(2026, 12, 15), 'negocio_id': 5,
                         'comprobantes': []})
        if 'FROM nomina_liquidaciones l JOIN terceros' in sql:
            return _Cur({'id': 9, 'desde': datetime(2026, 12, 1),
                         'hasta': datetime(2026, 12, 15), 'negocio_id': 5,
                         'negocio': 'Rancho Dapa'})
        if 'FROM nomina_empleados e' in sql:
            return _Cur({'nombre': 'Ana Pérez', 'salario_base': 1750905})
        if 'FROM nomina_liquidacion_valores' in sql and 'AND tercero_id' in sql:
            if self.mode == 'sinval':
                return _Cur(None, [])
            return _Cur(None, [
                {'rubro': 'sal_ordinario', 'valor': 900000.0},
                {'rubro': 'aux_transporte', 'valor': 100000.0},
                {'rubro': 'ded_salud', 'valor': 36000.0},
                {'rubro': 'total_nomina', 'valor': 1000000.0}])
        if 'GROUP BY v.tercero_id' in sql:
            return _Cur(None, [
                {'tercero_id': 21, 'nombre': 'Ana', 'rubro': 'pres_cesantias',
                 'total': 80000.0, 'area_nom': None},
                {'tercero_id': 21, 'nombre': 'Ana', 'rubro': 'pres_prima',
                 'total': 80000.0, 'area_nom': None}])
        if 'FROM nomina_liquidacion_valores v' in sql:
            if self.mode == 'sinval':
                return _Cur(None, [])
            return _Cur(None, [
                {'tercero_id': 21, 'nombre': 'Ana', 'rubro': 'sal_ordinario',
                 'valor': 900000.0},
                {'tercero_id': 22, 'nombre': 'Beto', 'rubro': 'sal_ordinario',
                 'valor': 800000.0}])
        if 'SELECT nombre FROM terceros WHERE id' in sql:
            return _Cur({'nombre': 'Rancho Dapa'})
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

dat = N._datos_desprendible(_Conn(), 9, 21)
check('desprendible datos', dat is not None and dat[0]['neto'] == 964000.0
      and dat[0]['empleado'] == 'Ana Pérez')
check('fpdf disponible', N.FPDF is not None)
b1 = N._pdf_desprendible(dat[0], dat[1])
check('pdf individual', b1[:4] == b'%PDF' and len(b1) > 1500)
b2 = N._pdf_total({'id': 9, 'negocio': 'Rancho Dapa', 'desde': 'a', 'hasta': 'b'},
                  [{'nombre': 'Ana', 'devengado': 100.0, 'deducciones': 4.0, 'neto': 96.0}])
check('pdf total', b2[:4] == b'%PDF' and len(b2) > 1000)
check('limpio tildes', N._pdf_limpio('áé📦') == 'áé?')


def get_pdf(mode='ok'):
    N.get_db_connection = lambda: _Conn(mode)  # noqa: E731
    with app.test_request_context('/x'):
        session['usuario_id'] = 1
        session['rol'] = 'Administrador'
        return N.pdf_nomina_empleado(9, 21)


r = get_pdf()
check('ruta pdf ok', r.status_code == 200 and r.mimetype == 'application/pdf'
      and r.data[:4] == b'%PDF')
r2 = get_pdf('noliq')
check('pdf liq 404', r2[1] == 404)
r3 = get_pdf('sinval')
check('pdf sin valores 400', r3[1] == 400)


def get_pres():
    N.get_db_connection = lambda: _Conn()  # noqa: E731
    with app.test_request_context('/api/nomina/prestaciones?desde=2026-12-01&hasta=2026-12-31&negocio_id=5'):
        session['usuario_id'] = 1
        session['rol'] = 'Administrador'
        return N.api_nomina_prestaciones()


g = get_pres().get_json()
check('prestaciones sumas', g.get('ok') is True
      and g['empleados'][0]['rubros']['pres_cesantias'] == 80000.0
      and g['empleados'][0]['total'] == 160000.0
      and g['totales']['pres_prima'] == 80000.0)

N._asegurar_nomina = N._asegurar_nomina_real
N.get_db_connection = N.get_db_connection_real

# 3) templates
TP = io.open(os.path.join(BASE, 'templates/nomina_prestaciones.html'), encoding='utf-8').read()
check('pres UI', '/api/nomina/prestaciones' in TP and 'pre-tab' in TP
      and 'Negocio seleccionado' in TP)
TL = io.open(os.path.join(BASE, 'templates/nomina_liquidacion.html'), encoding='utf-8').read()
check('liq UI pdfs', '/pdf/total' in TL and '/pdf/empleado/' in TL)

print('---')
print('TOTAL %d FAILS %d' % (total[0], len(fails)))
sys.exit(1 if fails else 0)
