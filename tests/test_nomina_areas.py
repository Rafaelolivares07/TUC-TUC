# -*- coding: utf-8 -*-
"""Pin nomina AREAS (tema 17): tabla nomina_areas por negocio, asignacion en
empleados con creacion al vuelo (get-or-create insensitive), vista general
ordenable + individual en UI.

Corre con:  cd tests ; $env:PYTHONPATH='..' ; python test_nomina_areas.py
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
TP = io.open(os.path.join(BASE, 'templates/nomina_empleados.html'), encoding='utf-8').read()

check('ddl: nomina_areas', 'CREATE TABLE IF NOT EXISTS nomina_areas' in SRC
      and 'UNIQUE (negocio_id, nombre)' in SRC)
check('ddl: empleados area_id', 'area_id INTEGER REFERENCES nomina_areas(id)' in SRC)
check('asegurar: advisory lock', 'pg_advisory_xact_lock(72718125)' in SRC)
check('ui: combo area', 'id="emp-area-q"' in TP and 'id="emp-area-grid"' in TP
      and 'Nueva' in TP and 'crearArea' in TP)
check('ui: eliminar area', 'eliminarArea' in TP and 'area-del' in TP
      and "method:'DELETE'" in TP)
check('ui: tercero nuevo entidad', 'Nuevo tercero' in TP and 'crearNuevo' in TP
      and '/api/inventario/proveedores/crear' in TP)
TPL_LIQ = io.open(os.path.join(BASE, 'templates/nomina_liquidacion.html'), encoding='utf-8').read()
TPL_PRE = io.open(os.path.join(BASE, 'templates/nomina_prestaciones.html'), encoding='utf-8').read()
check('ui liq: filtro area', 'id="liq-area"' in TPL_LIQ and 'filtrarResumen' in TPL_LIQ
      and 'data-area' in TPL_LIQ)
check('ui pre: area+subtotal', 'id="pre-area"' in TPL_PRE and 'renderPres' in TPL_PRE
      and 'Subtotal' in TPL_PRE)
check('api: area vistas', SRC.count('area_nom') >= 3)
check('ui: tabla ordenable', 'id="emp-tab"' in TP and TP.count('data-sort=') == 5
      and 'ordenarEmps' in TP and "cambiarSort('area')" in TP)
check('ui: individual trae area', "x.area?x.area.nombre:''" in TP)

app = Flask(__name__)
app.secret_key = 'pin'
app.register_blueprint(N.bp)
rutas = sorted(r.rule for r in app.url_map.iter_rules())
check('ruta: areas', '/api/nomina/areas' in rutas)


class _Cur:
    def __init__(self, one=None, all=None, rc=1):
        self._one = one
        self._all = all or []
        self.rowcount = rc

    def fetchone(self):
        return self._one

    def fetchall(self):
        return self._all


class _Conn:
    def __init__(self):
        self.areas = {}
        self.seq = [100]
        self.emp_rows = []
        self.linked = {}
        self.writes = []

    def execute(self, sql, *a, **k):
        p = a[0] if a else ()
        if 'FROM nomina_areas' in sql and 'LOWER(nombre)' in sql:
            hit = self.areas.get(str(p[1]).strip().lower())
            return _Cur(one=dict(hit) if hit else None)
        if sql.startswith('INSERT INTO nomina_areas'):
            _id = self.seq[0]
            self.seq[0] += 1
            self.areas[str(p[1]).strip().lower()] = {'id': _id, 'nombre': p[1]}
            self.writes.append((sql, p))
            return _Cur(one={'id': _id})
        if sql.startswith('SELECT id, nombre FROM nomina_areas WHERE id'):
            for v in self.areas.values():
                if v['id'] == p[0]:
                    return _Cur(one=dict(v))
            return _Cur(one=None)
        if 'COUNT(*) AS n' in sql:
            return _Cur(one={'n': self.linked.get(p[0], 0)})
        if sql.startswith('DELETE FROM nomina_areas'):
            self.writes.append((sql, p))
            for k, v in list(self.areas.items()):
                if v['id'] == p[0]:
                    del self.areas[k]
            return _Cur(rc=1)
        if 'FROM nomina_areas' in sql:
            if 'negocio_id = %s AND nombre = %s' in sql:
                hit = self.areas.get(str(p[1]).strip().lower())
                return _Cur(one=dict(hit) if hit else None)
            if sql.startswith('SELECT id FROM nomina_areas'):
                for v in self.areas.values():
                    if v['id'] == p[0]:
                        return _Cur(one={'id': v['id']})
                return _Cur(one=None)
            return _Cur(all=[dict(v) for v in self.areas.values()])
        if sql.startswith('SELECT id FROM terceros'):
            return _Cur(one={'id': int(p[0])})
        if 'tipo_tercero' in sql and 'negocio' in sql:
            return _Cur(one={'?': 1})
        if sql.startswith('INSERT INTO nomina_empleados'):
            self.writes.append((sql, p))
            return _Cur(one={'id': 7, 'tercero_id': p[0], 'salario_base': p[2],
                             'auxilio_transporte': p[3], 'activo': True,
                             'semana_empieza_dia': p[4], 'area_id': p[5],
                             'eps_id': None, 'afp_id': None, 'arl_id': None,
                             'caja_id': None, 'fondo_cesantias_id': None})
        if 'FROM nomina_empleados e JOIN' in sql:
            return _Cur(all=self.emp_rows)
        if 'FROM nomina_asistencia a JOIN' in sql:
            return _Cur(all=getattr(self, 'resumen', []))
        if 'FROM nomina_liquidacion_valores v JOIN terceros' in sql:
            return _Cur(all=getattr(self, 'vrows', []))
        if 'FROM nomina_liquidaciones WHERE id' in sql:
            return _Cur(one={'id': 1, 'negocio_id': 59, 'comprobantes': []})
        if 'FROM nomina_empleados e LEFT JOIN nomina_areas' in sql:
            return _Cur(all=getattr(self, 'amap', []))
        if 'pres_cesantias' in sql:
            return _Cur(all=getattr(self, 'prows', []))
        return _Cur()

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


_orig = N.get_db_connection
try:
    # resolver: crea, repite insensitive, vacio None
    c = _Conn()
    a1 = N._area_resolver(c, 59, 'Producción')
    a2 = N._area_resolver(c, 59, 'producción ')
    check('resolver: crea+reusa', a1 == 100 and a2 == 100 and len(c.areas) == 1)
    check('resolver: vacio None', N._area_resolver(c, 59, '  ') is None)

    # POST areas: crea, dupe, 400 vacio
    c = _Conn()
    N.get_db_connection = lambda: c
    with app.test_request_context('/api/nomina/areas', method='POST',
                                  json={'nombre': 'Mantenimiento', 'negocio_id': 59}):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        d = N.api_nomina_areas_crear().get_json()
        check('post areas: crea', d.get('ok') is True and d.get('creada') is True
              and d['area']['nombre'] == 'Mantenimiento')
    with app.test_request_context('/api/nomina/areas', method='POST',
                                  json={'nombre': 'mantenimiento', 'negocio_id': 59}):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        d = N.api_nomina_areas_crear().get_json()
        check('post areas: dupe reusa', d.get('ok') is True and d.get('creada') is False
              and d['area']['id'] == 100)
    with app.test_request_context('/api/nomina/areas', method='POST',
                                  json={'nombre': ' ', 'negocio_id': 59}):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        out = N.api_nomina_areas_crear()
        st = out[1] if isinstance(out, tuple) else 200
        check('post areas: vacio 400', st == 400)
    with app.test_request_context('/api/nomina/areas?negocio_id=59'):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        d = N.api_nomina_areas_listar().get_json()
        check('get areas: lista', d.get('ok') is True and len(d.get('areas')) == 1)

    # empleado exige area existente (crear es explicito)
    c = _Conn()
    N.get_db_connection = lambda: c
    with app.test_request_context('/api/nomina/empleados', method='POST',
                                  json={'tercero_id': 38, 'negocio_id': 59,
                                        'area_nombre': 'Fantasma'}):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        out = N.api_nomina_empleados_crear()
        st = out[1] if isinstance(out, tuple) else 200
        resp = out if not isinstance(out, tuple) else out[0]
        check('post emp: area nueva 400', st == 400
              and 'inexistente' in (resp.get_json().get('error') or ''))
    with app.test_request_context('/api/nomina/areas', method='POST',
                                  json={'nombre': 'Comercial', 'negocio_id': 59}):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        N.api_nomina_areas_crear()
    with app.test_request_context('/api/nomina/empleados', method='POST',
                                  json={'tercero_id': 38, 'negocio_id': 59,
                                        'area_nombre': 'comercial'}):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        d = N.api_nomina_empleados_crear().get_json()
        emp = d.get('empleado') or {}
        check('post emp: area existente ok', d.get('ok') is True
              and emp.get('area_id') == 100 and len(c.areas) == 1)

    # empleado con area_id invalida
    with app.test_request_context('/api/nomina/empleados', method='POST',
                                  json={'tercero_id': 38, 'negocio_id': 59,
                                        'area_id': 999}):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        out = N.api_nomina_empleados_crear()
        st = out[1] if isinstance(out, tuple) else 200
        resp = out if not isinstance(out, tuple) else out[0]
        check('post emp: area mala 400', st == 400
              and 'area' in (resp.get_json().get('error') or ''))

    # DELETE area: libre ok, con gente 409, inexistente 404
    c = _Conn()
    c.areas = {'a': {'id': 100, 'nombre': 'Libre'},
               'b': {'id': 101, 'nombre': 'Ocupada'}}
    c.linked = {101: 2}
    N.get_db_connection = lambda: c
    with app.test_request_context('/api/nomina/areas/100', method='DELETE'):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        d = N.api_nomina_areas_eliminar(100).get_json()
        check('del area: libre ok', d.get('ok') is True and 100 not in [
            v['id'] for v in c.areas.values()])
    with app.test_request_context('/api/nomina/areas/101', method='DELETE'):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        out = N.api_nomina_areas_eliminar(101)
        st = out[1] if isinstance(out, tuple) else 200
        resp = out if not isinstance(out, tuple) else out[0]
        check('del area: ocupada 409', st == 409
              and 'trabajadores' in (resp.get_json().get('error') or ''))
    with app.test_request_context('/api/nomina/areas/999', method='DELETE'):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        out = N.api_nomina_areas_eliminar(999)
        st = out[1] if isinstance(out, tuple) else 200
        check('del area: mala 404', st == 404)

    # GET empleados trae area
    c = _Conn()
    c.emp_rows = [{'id': 7, 'tercero_id': 38, 'nombre': 'ANA',
                   'salario_base': 2000000, 'auxilio_transporte': 0, 'activo': True,
                   'semana_empieza_dia': None, 'area_id': 100, 'area_nom': 'Comercial',
                   'eps_id': None, 'afp_id': None, 'arl_id': None, 'caja_id': None,
                   'fondo_cesantias_id': None, 'eps_nom': None, 'afp_nom': None,
                   'arl_nom': None, 'caja_nom': None, 'fondo_nom': None}]
    N.get_db_connection = lambda: c
    with app.test_request_context('/api/nomina/empleados?negocio_id=59'):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        d = N.api_nomina_empleados_listar().get_json()
        emps = d.get('empleados') or []
        check('get emp: trae area', d.get('ok') is True and len(emps) == 1
              and (emps[0].get('area') or {}).get('nombre') == 'Comercial')

    # resumen/valores/prestaciones traen area
    c = _Conn()
    c.resumen = [{'tercero_id': 38, 'nombre': 'ANA', 'registros': 4,
                  'horas': 8.0, 'area_nom': 'Producción'}]
    c.vrows = [{'tercero_id': 38, 'nombre': 'ANA', 'rubro': 'sal_ordinario',
                'valor': 100.0}]
    c.amap = [{'tercero_id': 38, 'nombre': 'Producción'}]
    c.prows = [{'tercero_id': 38, 'nombre': 'ANA', 'rubro': 'pres_prima',
                'total': 50.0, 'area_nom': 'Producción'}]
    N.get_db_connection = lambda: c
    with app.test_request_context('/api/nomina/asistencia/resumen?negocio_id=59'):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        d = N.api_nomina_asistencia_resumen().get_json()
        check('resumen: trae area', (d.get('resumen') or [{}])[0].get('area') == 'Producción')
    with app.test_request_context('/api/nomina/liquidaciones/1/valores'):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        d = N.api_nomina_valores(1).get_json()
        check('valores: trae area', (d.get('empleados') or [{}])[0].get('area') == 'Producción')
    with app.test_request_context('/api/nomina/prestaciones?negocio_id=59&desde=2026-12-01&hasta=2026-12-15'):
        session['rol'] = 'Administrador'
        session['usuario_id'] = 4
        d = N.api_nomina_prestaciones().get_json()
        check('prestaciones: trae area',
              (d.get('empleados') or [{}])[0].get('area') == 'Producción')
finally:
    N.get_db_connection = _orig

print('TOTAL %d FAILS %d' % (total[0], len(fails)))
sys.exit(1 if fails else 0)
