# -*- coding: utf-8 -*-
"""Gasto fijo contrapartida: bancos + CxP, protecciones, lista dividida."""
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
PANE = os.path.join(ROOT, 'templates', 'gastos_pane.html')
CONT = os.path.join(ROOT, 'app', 'blueprints', 'contabilidad.py')
fails = []
total = [0]


def check(nombre, cond):
    total[0] += 1
    print(('PASS' if cond else 'FAIL'), nombre)
    if not cond:
        fails.append(nombre)


part = open(PANE, encoding='utf-8').read()
src = open(CONT, encoding='utf-8').read()

# Autocomplete ofrece bancos (ademas de CxP)
check('ac: busca 1110', "p.codigo LIKE '1110%%'" in src)
check('ac: busca 1120', "p.codigo LIKE '1120%%'" in src)

# POST valida bancos, rechaza caja con mensaje claro
check('post: acepta bancos', "startswith('1110')" in src and "startswith('1120')" in src)
check('post: rechaza caja', 'Las cajas no se acreditan solas' in src)
check('post: orden egreso banco', "['COMP_EGRESO', 'CAU', 'CXP', 'GAS']" in src)
check('post: guarda modo', "'modo_contrapartida'" in src)
check('get: expone modo', "d['modo_contrapartida']" in src)

# Motor: region acotada
ini = src.index('def _ejecutar_asiento_gasto_recurrente')
fin = src.index('_last_prog_check_time', ini)
eng = src[ini:fin]
check('motor: sin fallback debito', "LIKE '51%%'" not in eng)
check('motor: sin fallback credito', "LIKE '2335%%'" not in eng)
check('motor: exige activas', eng.count('activo IS TRUE') >= 2)
check('motor: valida tercero', 'if tercero_id and not _validar_tercero_id(conn, tercero_id):' in eng)
check('motor: detecta banco', "es_banco = str(cod_cred).startswith(('1110', '1120'))" in eng)
check('motor: banco sin saldo', 'if tercero_id and cta_cred and not es_banco:' in eng)
check('motor: rotulo debito', '"Débito automático - ' in eng)
check('ejecutar: mensaje banco', 'ejecutado exitosamente.' in src and 'Débito automático ejecutado' in src)

# Frontend: insignia, ayuda, lista dividida
check('ac: insignia banco/cxp', part.count("startsWith('1110')") >= 2)
check('modal: ayuda contrapartida', 'bito automático de cuenta bancaria' in part)
check('lista: seccion bancos', 'DÉBITO AUTOMÁTICO — BANCOS' in part)
check('lista: seccion cxp', 'CUENTAS POR PAGAR' in part)

print('%d/%d checks' % (total[0] - len(fails), total[0]))
sys.exit(1 if fails else 0)
