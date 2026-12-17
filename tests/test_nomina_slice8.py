# -*- coding: utf-8 -*-
"""Pin nomina slice8 (tema 17): mapeo contable (causacion + erogacion).
Misma pantalla en ambos mundos (gemelas catalogo).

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

# 1) seed: 6 variables modulo nomina
check('seed: 6 vars nomina', CONT.count("('nomina',") >= 6)
for v in ('sal_ordinario', 'hextras', 'rec_nocturno', 'dom_festivos',
          'aux_transporte', 'total_nomina'):
    check('seed var ' + v, "'%s'" % v in CONT)

# 2) endpoints + escritor quirurgico
check('rubros const 5', len(N.RUBROS_NOMINA) == 5)
check('ruta GET+POST mapeo', "'/api/nomina/mapeo', methods=['GET']" in SRC
      and "'/api/nomina/mapeo', methods=['POST']" in SRC)
check('ruta pagina mapeo', "'/nomina/mapeo'" in SRC)
check('delete quirurgico', 'USING modulo_variables_contables v' in SRC
      and "v.modulo = 'nomina'" in SRC)
check('conflicto modulo', 'ya usa modulo' in SRC)
check('dinamica pago', "'metodo_pago_pago'" in SRC)
check('documentos distintos', 'documentos distintos' in SRC)

# 3) gemelas catalogo
gem = [c for c in _CATALOGO_PANTALLAS if c[2] == 'nomina.pagina_mapeo']
check('gemelas: 2 entradas', len(gem) == 2)
check('gemelas: modulos', sorted(c[4] for c in gem) == ['Contabilidad', 'Nómina'])
check('gemelas: query difiere', gem[0][5] != gem[1][5]
      and 'origen=' in gem[0][5] and 'origen=' in gem[1][5])
check('catalogo 81', len(_CATALOGO_PANTALLAS) == 81)

# 4) template
TPL = io.open(os.path.join(BASE, 'templates/nomina_mapeo.html'), encoding='utf-8').read()
check('tpl: origen', 'origen-tag' in TPL and ".get('origen')" in TPL)
check('tpl: puc', '/api/contabilidad/puc' in TPL)
check('tpl: tipos-doc', '/tipos-doc' in TPL)
check('tpl: rubros js', all(c in TPL for c, _n in N.RUBROS_NOMINA))
check('tpl: badge global', 'Negocio seleccionado' in TPL and 'cambiarNegocio' in TPL)

# 5) comportamiento POST con fake
app = Flask(__name__)
app.register_blueprint(N.bp)
app.secret_key = 'pin'

VARS = [('sal_ordinario', 501), ('hextras', 502), ('rec_nocturno', 503),
        ('dom_festivos', 504), ('aux_transporte', 505), ('total_nomina', 506)]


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
        self._pid = [100]

    def execute(self, sql, *a, **k):
        p = a[0] if a else ()
        self.sqls.append(sql)
        if 'INSERT INTO parametros_contables_negocio' in sql:
            self._pid[0] += 1
            return _Cur({'id': self._pid[0]})
        if 'v.modulo !=' in sql:
            return _Cur(None)
        if 'modulo_variables_contables WHERE modulo' in sql:
            return _Cur(None, [{'id': i, 'codigo': c} for c, i in VARS])
        if 'FROM tipos_documento_negocio' in sql and 'activo = TRUE' in sql:
            return _Cur({'id': p[0], 'codigo': 'T%d' % p[0], 'nombre': 'Doc',
                         'tipo_movimiento': 'gasto'})
        if "tipo_tercero = 'negocio'" in sql:
            return _Cur({'1': 1})
        if 'FROM cuentas_puc WHERE id' in sql:
            return _Cur({'id': p[0], 'codigo': '5%d' % p[0], 'nombre': 'Cta'})
        if 'GROUP BY p.id' in sql:
            return _Cur(None, [
                {'id': 101, 'tipo_doc_id': 11, 'codigo': 'CAU', 'nombre': 'Causacion',
                 'tipo_movimiento': 'gasto', 'es_pago': False},
                {'id': 102, 'tipo_doc_id': 12, 'codigo': 'PAG', 'nombre': 'Pago',
                 'tipo_movimiento': 'pago', 'es_pago': True}])
        if 'l.parametro_id = %s' in sql and 'v.modulo' in sql:
            if p[0] == 101:
                rows = []
                for c, _i in VARS[:5]:
                    rows.append({'var': c, 'tipo_mov': 'D', 'cuenta_puc_id': 700,
                                 'cta': '5700', 'cta_nom': 'Gasto'})
                    rows.append({'var': c, 'tipo_mov': 'C', 'cuenta_puc_id': 800,
                                 'cta': '2505', 'cta_nom': 'Por pagar'})
                return _Cur(None, rows)
            return _Cur(None, [
                {'var': 'total_nomina', 'tipo_mov': 'D', 'cuenta_puc_id': 800,
                 'cta': '2505', 'cta_nom': 'Por pagar'},
                {'var': 'total_nomina', 'tipo_mov': 'C', 'cuenta_puc_id': 800,
                 'cta': '2505', 'cta_nom': 'Por pagar'}])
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

BODY = {'tipo_doc_causa_id': 11, 'tipo_doc_pago_id': 12,
        'rubros': {'sal_ordinario': 701, 'hextras': 702, 'rec_nocturno': 703,
                   'dom_festivos': 704, 'aux_transporte': 705},
        'por_pagar_id': 800}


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
check('POST ok', d.get('ok') is True and d.get('param_causa_id') == 101
      and d.get('param_pago_id') == 102)
check('POST 12 lineas', sum('INSERT INTO parametros_lineas_contables' in s for s in conn.sqls) == 12)
check('POST 2 deletes', sum('DELETE FROM parametros_lineas_contables' in s for s in conn.sqls) == 2)

out2, _c2 = post(dict(BODY, tipo_doc_pago_id=11))
check('POST mismo doc -> 400', out2[1] == 400)

b3 = dict(BODY)
b3['rubros'] = dict(BODY['rubros'])
del b3['rubros']['hextras']
out3, _c3 = post(b3)
check('POST rubro sin cuenta -> 400', out3[1] == 400)


def get():
    conn = _Conn()
    N.get_db_connection = lambda: conn  # noqa: E731
    with app.test_request_context('/api/nomina/mapeo?negocio_id=5'):
        session['usuario_id'] = 1
        session['rol'] = 'Administrador'
        out = N.api_nomina_mapeo_get()
    return out


g = get().get_json()
check('GET ok', g.get('ok') is True and len(g.get('mapeos')) == 2)
cau = [m for m in g['mapeos'] if m['kind'] == 'causa'][0]
pag = [m for m in g['mapeos'] if m['kind'] == 'pago'][0]
check('GET causa rubros+pp', len(cau['rubros']) == 5 and cau['por_pagar']['codigo'] == '2505')
check('GET pago pp', pag['por_pagar']['codigo'] == '2505')

N._asegurar_nomina = N._asegurar_nomina_real
N.get_db_connection = N.get_db_connection_real

print('---')
print('TOTAL %d FAILS %d' % (total[0], len(fails)))
sys.exit(1 if fails else 0)
