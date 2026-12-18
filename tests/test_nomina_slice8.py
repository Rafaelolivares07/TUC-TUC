# -*- coding: utf-8 -*-
"""Pin nomina slice8 (tema 17): mapeo contable causacion.
Rubro -> gasto/cxp/tercero, sin documentos (doctrina 3737: el doc se
elige en liquidacion; el pago va por tesoreria). Misma pantalla en
ambos mundos (gemelas catalogo).

Corre con:  cd tests ; $env:PYTHONPATH='..' ; python test_nomina_slice8.py
Sin BD real (fakes).
"""
import io
import os
import sys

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
CONT = io.open(os.path.join(BASE, 'app/blueprints/contabilidad.py'), encoding='utf-8').read()

# 1) seed: 16 variables modulo nomina
check('seed: 16 vars nomina', CONT.count("('nomina',") >= 16)
for v in ('sal_ordinario', 'hextras', 'rec_nocturno', 'dom_festivos',
          'aux_transporte', 'total_nomina', 'ss_salud', 'ss_pension',
          'ss_arl', 'pres_cesantias', 'pres_intereses', 'pres_prima',
          'pres_vacaciones', 'paraf_caja', 'paraf_sena', 'paraf_icbf'):
    check('seed var ' + v, "'%s'" % v in CONT)

# 2) modelo + endpoints sin documentos
check('tabla nomina_mapeo', 'CREATE TABLE IF NOT EXISTS nomina_mapeo' in SRC
      and 'UNIQUE(negocio_id, rubro)' in SRC)
check('rubros const 18', len(N.RUBROS_NOMINA) == 18)
check('rubros grupos', sorted(set(g for _c, _n, g in N.RUBROS_NOMINA)) == [
      'Deducciones', 'Pago directo', 'Parafiscales', 'Prestaciones',
      'Seguridad social'])
check('ruta GET+POST mapeo', "'/api/nomina/mapeo', methods=['GET']" in SRC
      and "'/api/nomina/mapeo', methods=['POST']" in SRC)
check('sin docs en mapeo', 'tipo_doc_causa_id' not in SRC and 'tipo_doc_pago_id' not in SRC)
check('movimiento nomina', "'nomina'" in CONT)
check('helpers posting reservados', '_param_upsert' in SRC and '_lineas_nomina_limpiar' in SRC)

# 3) gemelas catalogo
gem = [c for c in _CATALOGO_PANTALLAS if c[2] == 'nomina.pagina_mapeo']
check('gemelas: 2 entradas', len(gem) == 2)
check('gemelas: modulos', sorted(c[4] for c in gem) == ['Contabilidad', 'Nómina'])
check('gemelas: query difiere', gem[0][5] != gem[1][5]
      and 'origen=' in gem[0][5] and 'origen=' in gem[1][5])
check('catalogo 82', len(_CATALOGO_PANTALLAS) == 82)

# 4) template
TPL = io.open(os.path.join(BASE, 'templates/nomina_mapeo.html'), encoding='utf-8').read()
check('tpl: origen', 'origen-tag' in TPL and ".get('origen')" in TPL)
check('tpl: puc', '/api/contabilidad/puc' in TPL)
check('tpl: terceros', '/api/inventario/terceros/buscar' in TPL)
check('tpl: etiquetas antes de uso',
      TPL.index('const lG=') < TPL.index("' + lG + '")
      and TPL.index('const lG=') < TPL.index("' + lC + '"))
check('tpl: sin docs', 'td-causa' not in TPL and 'td-pago' not in TPL)
check('tpl: grupos', 'construirFilas' in TPL)
check('tpl: badge global', 'Negocio seleccionado' in TPL and 'cambiarNegocio' in TPL)

# 5) comportamiento con fake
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
    def __init__(self):
        self.sqls = []

    def execute(self, sql, *a, **k):
        p = a[0] if a else ()
        self.sqls.append(sql)
        if 'INSERT INTO nomina_mapeo' in sql:
            return _Cur({'id': 1})
        if 'FROM nomina_mapeo m' in sql:
            return _Cur(None, [
                {'rubro': 'sal_ordinario', 'cuenta_gasto_id': 701, 'g_cod': '51',
                 'g_nom': 'Gasto', 'cuenta_cxp_id': 800, 'c_cod': '2505',
                 'c_nom': 'Por pagar', 'tercero_id': None, 't_nom': None,
                 'tercero_gasto_id': None, 'tg_nom': None},
                {'rubro': 'ss_salud', 'cuenta_gasto_id': 702, 'g_cod': '52',
                 'g_nom': 'Gasto', 'cuenta_cxp_id': 801, 'c_cod': '2370',
                 'c_nom': 'Salud', 'tercero_id': 33, 't_nom': 'EPS',
                 'tercero_gasto_id': None, 'tg_nom': None}])
        if "tipo_tercero = 'negocio'" in sql:
            return _Cur({'1': 1})
        if 'FROM cuentas_puc WHERE id' in sql:
            return _Cur({'id': p[0], 'codigo': '5%d' % p[0], 'nombre': 'Cta'})
        if 'SELECT id FROM terceros' in sql:
            return _Cur({'id': p[0]})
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

BODY = {'por_pagar_id': 800,
        'rubros': {c: {'gasto_id': 700 + i, 'cxp_id': 800, 'tercero_id': 33}
                   for i, (c, _n, _g) in enumerate(N.RUBROS_NOMINA)}}


def post(body):
    conn = _Conn()
    N.get_db_connection = lambda: conn  # noqa: E731
    with app.test_request_context('/api/nomina/mapeo', method='POST', json=body):
        session['usuario_id'] = 1
        session['rol'] = 'Administrador'
        session['active_negocio_id'] = 5
        out = N.api_nomina_mapeo_post()
    return out, conn


out, conn = post(BODY)
d = out.get_json()
check('POST ok', d.get('ok') is True and d.get('rubros') == 18)
check('POST 18 upserts', sum('INSERT INTO nomina_mapeo' in s for s in conn.sqls) == 18)

b2 = {'por_pagar_id': 800, 'rubros': dict(BODY['rubros'])}
b2['rubros']['ss_salud'] = {'cxp_id': 801}
out2, _c2 = post(b2)
check('POST gasto faltante -> 400', out2[1] == 400)

b3 = {'por_pagar_id': 800, 'rubros': dict(BODY['rubros'])}
b3['rubros']['ss_salud'] = {'gasto_id': 702, 'tercero_id': 'xx'}
out3, _c3 = post(b3)
check('POST tercero malo -> 400', out3[1] == 400)


def get():
    conn = _Conn()
    N.get_db_connection = lambda: conn  # noqa: E731
    with app.test_request_context('/api/nomina/mapeo?negocio_id=5'):
        session['usuario_id'] = 1
        session['rol'] = 'Administrador'
        out = N.api_nomina_mapeo_get()
    return out


g = get().get_json()
check('GET ok', g.get('ok') is True and len(g.get('rubros')) == 18)
check('GET tercero merge', g['mapeo']['ss_salud']['tercero']['nombre'] == 'EPS'
      and 'tercero' not in g['mapeo']['sal_ordinario'])
check('GET grupo', g['rubros'][5]['grupo'] == 'Seguridad social')

N._asegurar_nomina = N._asegurar_nomina_real
N.get_db_connection = N.get_db_connection_real

print('---')
print('TOTAL %d FAILS %d' % (total[0], len(fails)))
sys.exit(1 if fails else 0)
