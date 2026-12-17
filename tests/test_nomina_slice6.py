# -*- coding: utf-8 -*-
"""Pin nomina slice6 (tema 17): negocio seleccionado (desk) filtra
empleados/asistencia/horas/liquidaciones; badge+selector en paginas.

Corre con:  cd tests ; $env:PYTHONPATH='..' ; python test_nomina_slice6.py
Sin BD real (fakes).
"""
import io
import os
import sys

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

# 1) DDL negocio
check('ddl: 4 negocio_id', SRC.count('negocio_id INTEGER') >= 4)
check('ddl: unique par', 'CREATE UNIQUE INDEX IF NOT EXISTS' in SRC
      and 'nomina_empleados_negocio_tercero_key' in SRC
      and 'WHERE negocio_id IS NOT NULL' in SRC)
check('ddl: drop viejo unique', 'nomina_empleados_tercero_id_key' in SRC)
check('ddl: upsert par', 'ON CONFLICT (negocio_id, tercero_id)' in SRC)

# 2) resolver en endpoints
check('resolver x13+', SRC.count('_resolver_negocio(conn') >= 13)
check('resolver: import lazy', 'from .core import _tercero_de_sesion' in SRC)
check('resolver: lee active_negocio_id', "session.get('active_negocio_id')" in SRC)

app = Flask(__name__)
app.register_blueprint(N.bp)
app.secret_key = 'pin'


class _Cur:
    def __init__(self, one=None):
        self._one = one

    def fetchone(self):
        return self._one

    def fetchall(self):
        return []


class _Conn:
    def __init__(self, tercero=None, vinculado=False, negocio_ok=True):
        self._tercero = tercero
        self._vinculado = vinculado
        self._negocio_ok = negocio_ok

    def execute(self, sql, *a, **k):
        if 'terceros_negocios' in sql:
            return _Cur({'1': 1} if self._vinculado else None)
        if "tipo_tercero = 'negocio'" in sql:
            return _Cur({'1': 1} if self._negocio_ok else None)
        if 'SELECT id FROM terceros' in sql:
            return _Cur({'id': self._tercero} if self._tercero else None)
        return _Cur({'id': self._tercero or 9})

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


def res(conn, **ses):
    with app.test_request_context('/x'):
        for k, v in ses.items():
            session[k] = v
        return N._resolver_negocio(conn, ses.get('explicit'))


# admin: explicito valido / invalido / sesion / ninguno
neg, err = res(_Conn(), rol='Administrador', usuario_id=1, explicit=7)
check('admin explicito ok', neg == 7 and err is None)
neg, err = res(_Conn(negocio_ok=False), rol='Administrador', usuario_id=1,
               explicit=7)
check('admin explicito malo -> 400', neg is None and err[1] == 400)
neg, err = res(_Conn(), rol='Administrador', usuario_id=1,
               active_negocio_id=5)
check('admin sesion', neg == 5 and err is None)
neg, err = res(_Conn(), rol='Administrador', usuario_id=1)
check('admin none', neg is None and err is None)
neg, err = res(_Conn(), rol='Administrador', usuario_id=1, explicit='xx')
check('explicito no-numerico -> 400', neg is None and err[1] == 400)

# no-admin: sin activo -> 400; vinculado ok; ajeno 403
neg, err = res(_Conn(), usuario_id=1)
check('usuario sin activo -> 400', neg is None and err[1] == 400)
neg, err = res(_Conn(tercero=9, vinculado=True), usuario_id=1,
               active_negocio_id=5)
check('vinculado ok', neg == 5 and err is None)
neg, err = res(_Conn(tercero=9, vinculado=False), usuario_id=1,
               active_negocio_id=5)
check('ajeno -> 403', neg is None and err[1] == 403)

# 3) templates: badge + selector + switch
for tpl in ('nomina_parametros.html', 'nomina_empleados.html',
            'nomina_liquidacion.html'):
    T = io.open(os.path.join(BASE, 'templates', tpl), encoding='utf-8').read()
    check('%s: badge+switch' % tpl[:12], 'Negocio seleccionado' in T
          and 'session_negocios' in T and 'cambiarNegocio' in T
          and 'cambiarNegocio' in T)

print('---')
print('TOTAL %d FAILS %d' % (total[0], len(fails)))
sys.exit(1 if fails else 0)
