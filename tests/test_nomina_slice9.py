# -*- coding: utf-8 -*-
"""Pin nomina slice9 (tema 17): valorizacion en el liquidador.
hora = salario/(4.33*hsem) o salario/30/hdia (2..7); recargos
parametricos; auxilio por periodo; SS+prest+parafiscales; valores
congelados por (liq, tercero, rubro).

Corre con:  cd tests ; $env:PYTHONPATH='..' ; python test_nomina_slice9.py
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

# 1) params nuevos
for k, v in (('modo_valor_hora', 'semanal_433'), ('horas_dia_valor', '5'),
             ('rec_nocturno_pct', '35'), ('rec_ext_diurna_pct', '25'),
             ('rec_ext_nocturna_pct', '75'), ('rec_dominical_pct', '75'),
             ('arl_nivel_default', '1'), ('fsp_pct', '1'),
             ('fsp_base_smlmv', '4')):
    check('seed %s=%s' % (k, v), N.PARAMS_SEED.get(k) == v)
check('tabla valores', 'CREATE TABLE IF NOT EXISTS nomina_liquidacion_valores' in SRC
      and 'UNIQUE(liquidacion_id, tercero_id, rubro)' in SRC)
check('rutas valorizar', 'valorizar' in SRC and '/valores' in SRC)

# 2) valor hora: 4.33*42 = 181.86 -> 182 de Rafa
vh, det = N._valor_hora(1750905, dict(N.PARAMS_SEED))
check('182 Rafa', det['horas_mes'] == 181.86 and round(det['horas_mes']) == 182)
check('vh semanal', abs(vh - 1750905 / 181.86) < 0.01)
vh2, det2 = N._valor_hora(1750905, dict(N.PARAMS_SEED, modo_valor_hora='diaria_30',
                                        horas_dia_valor='5'))
check('vh diaria', abs(vh2 - 1750905 / 30.0 / 5.0) < 0.01)
vh3, det3 = N._valor_hora(1750905, dict(N.PARAMS_SEED, modo_valor_hora='diaria_30',
                                        horas_dia_valor='99'))
check('hd clamp 7', det3['horas_dia'] == 7.0)

# 3) nocturnidad 19-6
check('noct 19-6', N._es_nocturna(datetime(2026, 12, 1, 19, 0)) is True
      and N._es_nocturna(datetime(2026, 12, 1, 5, 59)) is True
      and N._es_nocturna(datetime(2026, 12, 1, 6, 0)) is False
      and N._es_nocturna(datetime(2026, 12, 1, 18, 59)) is False)

# 4) validacion POST params (antes de BD)
app = Flask(__name__)
app.register_blueprint(N.bp)
app.secret_key = 'pin'


def post_params(cambios):
    with app.test_request_context('/api/nomina/parametros', method='POST',
                                  json={'parametros': cambios}):
        session['usuario_id'] = 1
        return N.api_nomina_params_set()


check('modo malo -> 400', post_params({'modo_valor_hora': 'x'})[1] == 400)
check('hd 1 -> 400', post_params({'horas_dia_valor': '1'})[1] == 400)
check('hd 8 -> 400', post_params({'horas_dia_valor': '8'})[1] == 400)
check('arl 6 -> 400', post_params({'arl_nivel_default': '6'})[1] == 400)
check('rec -1 -> 400', post_params({'rec_nocturno_pct': '-1'})[1] == 400)
check('fsp 99 -> 400', post_params({'fsp_pct': '99'})[1] == 400)
check('fsp base 0 -> 400', post_params({'fsp_base_smlmv': '0'})[1] == 400)


# 5) valorizacion con fake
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
        if 'FROM nomina_liquidaciones WHERE id' in sql:
            return _Cur({'id': 9, 'desde': datetime(2026, 12, 1, 0, 0),
                         'hasta': datetime(2026, 12, 15, 23, 59), 'negocio_id': 5,
                         'comprobantes': []})
        if 'SELECT DISTINCT tercero_id FROM nomina_liquidacion_horas' in sql:
            return _Cur(None, [{'tercero_id': 21}, {'tercero_id': 22}])
        if 'FROM nomina_empleados' in sql:
            if p and p[0] == 22:
                return _Cur(None)
            return _Cur({'salario_base': 1750905, 'auxilio_transporte': 0,
                         'semana_empieza_dia': 'LUN'})
        if 'FROM nomina_liquidacion_horas' in sql and 'tipologia' in sql:
            return _Cur(None, [
                {'tipologia': 'ORD', 'cantidad': 80, 'fecha_hora': datetime(2026, 12, 1, 8, 0)},
                {'tipologia': 'NOCT', 'cantidad': 8, 'fecha_hora': datetime(2026, 12, 1, 20, 0)},
                {'tipologia': 'FEST', 'cantidad': 8, 'fecha_hora': datetime(2026, 12, 6, 8, 0)},
                {'tipologia': 'REC', 'cantidad': 2, 'fecha_hora': datetime(2026, 12, 2, 10, 0)},
                {'tipologia': 'REC', 'cantidad': 2, 'fecha_hora': datetime(2026, 12, 2, 22, 0)}])
        if "tipo_tercero = 'negocio'" in sql:
            return _Cur({'1': 1})
        if 'FROM nomina_parametros' in sql or 'nomina_parametros_anuales' in sql:
            return _Cur(None, [])
        if 'FROM nomina_liquidacion_valores v' in sql:
            return _Cur(None, [
                {'tercero_id': 21, 'nombre': 'Ana', 'rubro': 'sal_ordinario', 'valor': 100.0},
                {'tercero_id': 21, 'nombre': 'Ana', 'rubro': 'total_nomina', 'valor': 150.0}])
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
N._auxilio_periodo_real = N._auxilio_periodo
N._auxilio_periodo = lambda *a, **k: 100000.0  # noqa: E731

P = dict(N.PARAMS_SEED)
vh, _d = N._valor_hora(1750905, P)
vals = N._valorizar_empleado(_Conn(), 5, 21, 9, datetime(2026, 12, 1),
                             datetime(2026, 12, 15), P)
check('motor base', vals['sal_ordinario'] == round(vh * 96, 2))
check('motor rec', vals['rec_nocturno'] == round(vh * 0.35 * 8, 2))
check('motor dom', vals['dom_festivos'] == round(vh * 0.75 * 8, 2))
check('motor extras', vals['hextras'] == round(vh * 1.25 * 2 + vh * 1.75 * 2, 2))
check('motor aux', vals['aux_transporte'] == 100000.0)
ibc = vals['sal_ordinario'] + vals['hextras'] + vals['rec_nocturno'] + vals['dom_festivos']
check('motor ss', vals['ss_salud'] == round(ibc * 0.085, 2)
      and vals['ss_pension'] == round(ibc * 0.12, 2))
check('motor ded', vals['ded_salud'] == round(ibc * 0.04, 2)
      and vals['ded_pension'] == round(ibc * 0.04, 2)
      and vals['ded_fsp'] == 0.0)
P2 = dict(P, fsp_base_smlmv='0')
vals2 = N._valorizar_empleado(_Conn(), 5, 21, 9, datetime(2026, 12, 1),
                              datetime(2026, 12, 15), P2)
check('motor fsp on', vals2['ded_fsp'] == round(ibc * 0.01, 2))
check('motor no-empleado', N._valorizar_empleado(_Conn(), 5, 22, 9,
      datetime(2026, 12, 1), datetime(2026, 12, 15), P) is None)


def pval():
    conn = _Conn()
    N.get_db_connection = lambda: conn  # noqa: E731
    with app.test_request_context('/x', method='POST'):
        session['usuario_id'] = 1
        session['rol'] = 'Administrador'
        out = N.api_nomina_valorizar(9)
    return out, conn


out, conn = pval()
d = out.get_json()
check('POST ok', d.get('ok') is True and d.get('empleados') == 1
      and d.get('omitidos') == [22])
check('POST 19 inserts', sum('INSERT INTO nomina_liquidacion_valores' in s for s in conn.sqls) == 19)


def gval():
    N.get_db_connection = lambda: _Conn()  # noqa: E731
    with app.test_request_context('/x'):
        session['usuario_id'] = 1
        session['rol'] = 'Administrador'
        return N.api_nomina_valores(9)


g = gval().get_json()
check('GET agrupa', g.get('ok') is True and g['empleados'][0]['total'] == 100.0)
check('GET neto', g['empleados'][0]['devengado'] == 100.0
      and g['empleados'][0]['deducciones'] == 0.0
      and g['empleados'][0]['neto'] == 100.0)

N._asegurar_nomina = N._asegurar_nomina_real
N.get_db_connection = N.get_db_connection_real
N._auxilio_periodo = N._auxilio_periodo_real

# 6) auxilio periodo: topes sin filas
c = _Conn()
check('aux no-empleado', N._auxilio_periodo(c, 5, 22, datetime(2026, 12, 1),
      datetime(2026, 12, 15), P) == 0.0)

# 7) templates
TP = io.open(os.path.join(BASE, 'templates/nomina_parametros.html'), encoding='utf-8').read()
check('params UI modo', 'data-clave="modo_valor_hora"' in TP and 'vh-hint' in TP
      and 'actualizarVhHint' in TP)
check('params UI bases', 'vh-desc' in TP and '52 semanas' in TP
      and 'title="Sobre horas NOCT' in TP)
check('params UI recargos', all('data-clave="%s"' % k in TP for k in (
      'horas_dia_valor', 'rec_nocturno_pct', 'rec_ext_diurna_pct',
      'rec_ext_nocturna_pct', 'rec_dominical_pct', 'arl_nivel_default',
      'fsp_pct', 'fsp_base_smlmv')))
TM = io.open(os.path.join(BASE, 'templates/nomina_mapeo.html'), encoding='utf-8').read()
check('mapeo UI ded', 'GDESC' in TM and 'Deducciones' in TM and "lG=ded" in TM)
TL = io.open(os.path.join(BASE, 'templates/nomina_liquidacion.html'), encoding='utf-8').read()
check('liq UI valorizar', 'valorizar(' in TL and 'verValores(' in TL and 'const fmt=' in TL
      and 'neto $' in TL)

print('---')
print('TOTAL %d FAILS %d' % (total[0], len(fails)))
sys.exit(1 if fails else 0)
