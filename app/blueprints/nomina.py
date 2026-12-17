# -*- coding: utf-8 -*-
"""Nomina (tema 17, 2026-12-17): parametros generales, festivos CO,
empleados, asistencia y horas por tipologia. Un solo desarrollo para
todos los negocios; acceso solo desde el desk.

Tablas (nuevas, _asegurar): festivos, nomina_parametros,
nomina_empleados, nomina_asistencia, nomina_horas. Empleado = tercero
+ datos laborales (doctrina: todos somos terceros; jamas nombres
copiados, solo codigo de tercero).
"""
from datetime import datetime
from zoneinfo import ZoneInfo

from flask import Blueprint, jsonify, redirect, render_template, request, session, url_for

from ..db import get_db_connection

bp = Blueprint('nomina', __name__)

BOGOTA = ZoneInfo('America/Bogota')

# Tipologias de hora: CODIGO corto en BD, texto hardcodeado aqui
# (orden Rafa: no vale tablita de 6-10 filas intocable; jamas slugs).
TIPOS_HORA = {
    'ORD': 'Ordinaria',
    'NOCT': 'Nocturna',
    'FEST': 'Festiva',
    'REC': 'Con recargo',
}

# Rubros nomina -> variables contables modulo 'nomina' (seed en
# contabilidad._seed_variables). CODIGO en BD, texto hardcodeado.
RUBROS_NOMINA = (
    ('sal_ordinario', 'Salario / ordinarias'),
    ('hextras', 'Horas extras'),
    ('rec_nocturno', 'Recargo nocturno'),
    ('dom_festivos', 'Dominicales y festivos'),
    ('aux_transporte', 'Auxilio de transporte'),
)
VAR_TOTAL_NOMINA = 'total_nomina'

# Parametros generales iniciales (editables en UI; piso legal 2026).
PARAMS_SEED = {
    'salario_minimo': '1750905',
    'auxilio_transporte': '249095',
    'modo_auxilio': 'completo_42',
    'tope_auxilio': '3501810',
    'semana_empieza_dia': 'LUN',
    'horas_semana_ordinarias': '42',
    'cesantias_pct': '8.33',
    'intereses_cesantias_pct': '12.0',
    'prima_pct': '8.33',
    'vacaciones_pct': '4.17',
    'salud_empleador_pct': '8.5',
    'salud_empleado_pct': '4.0',
    'pension_empleador_pct': '12.0',
    'pension_empleado_pct': '4.0',
    'arl_nivel_1_pct': '0.522',
    'arl_nivel_2_pct': '1.044',
    'arl_nivel_3_pct': '2.436',
    'arl_nivel_4_pct': '4.350',
    'arl_nivel_5_pct': '6.960',
    'hora_nocturna_desde': '19',
    'hora_nocturna_hasta': '6',
}

_DDL = [
    """CREATE TABLE IF NOT EXISTS festivos (
        id SERIAL PRIMARY KEY,
        fecha DATE UNIQUE NOT NULL,
        nombre TEXT NOT NULL,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )""",
    """CREATE TABLE IF NOT EXISTS nomina_parametros (
        clave TEXT PRIMARY KEY,
        valor TEXT NOT NULL,
        tipo TEXT DEFAULT 'numero',
        updated_at TIMESTAMPTZ DEFAULT NOW()
    )""",
    """CREATE TABLE IF NOT EXISTS nomina_empleados (
        id SERIAL PRIMARY KEY,
        tercero_id INTEGER NOT NULL REFERENCES terceros(id),
        negocio_id INTEGER,
        salario_base NUMERIC(14,2) DEFAULT 0,
        auxilio_transporte NUMERIC(14,2) DEFAULT 0,
        activo BOOLEAN DEFAULT TRUE,
        semana_empieza_dia TEXT,
        created_at TIMESTAMPTZ DEFAULT NOW(),
        UNIQUE (negocio_id, tercero_id)
    )""",
    """CREATE TABLE IF NOT EXISTS nomina_asistencia (
        id SERIAL PRIMARY KEY,
        tercero_id INTEGER NOT NULL REFERENCES terceros(id),
        negocio_id INTEGER,
        entrada TIMESTAMPTZ,
        salida TIMESTAMPTZ,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )""",
    """CREATE TABLE IF NOT EXISTS nomina_horas (
        id SERIAL PRIMARY KEY,
        tercero_id INTEGER NOT NULL REFERENCES terceros(id),
        negocio_id INTEGER,
        fecha_hora TIMESTAMPTZ NOT NULL,
        tipologia TEXT NOT NULL,
        cantidad NUMERIC(8,2) NOT NULL DEFAULT 0,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )""",
    """CREATE TABLE IF NOT EXISTS nomina_liquidaciones (
        id SERIAL PRIMARY KEY,
        desde TIMESTAMPTZ NOT NULL,
        hasta TIMESTAMPTZ NOT NULL,
        liquidador_usuario_id INTEGER,
        negocio_id INTEGER,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )""",
    """CREATE TABLE IF NOT EXISTS nomina_parametros_anuales (
        anio INTEGER NOT NULL,
        clave TEXT NOT NULL,
        valor TEXT NOT NULL,
        updated_at TIMESTAMPTZ DEFAULT NOW(),
        PRIMARY KEY (anio, clave)
    )""",
    """CREATE TABLE IF NOT EXISTS nomina_liquidacion_horas (
        id SERIAL PRIMARY KEY,
        liquidacion_id INTEGER NOT NULL REFERENCES nomina_liquidaciones(id) ON DELETE CASCADE,
        tercero_id INTEGER NOT NULL REFERENCES terceros(id),
        tipologia TEXT NOT NULL,
        cantidad NUMERIC(8,2) NOT NULL DEFAULT 0,
        fecha_hora TIMESTAMPTZ NOT NULL,
        created_at TIMESTAMPTZ DEFAULT NOW()
    )""",
]


def _asegurar_nomina(conn):
    for ddl in _DDL:
        conn.execute(ddl)
    for clave, valor in PARAMS_SEED.items():
        conn.execute(
            "INSERT INTO nomina_parametros (clave, valor) VALUES (%s, %s)"
            " ON CONFLICT (clave) DO NOTHING",
            (clave, valor),
        )
    anio_actual = datetime.now(BOGOTA).year
    conn.execute(
        "INSERT INTO nomina_parametros_anuales (anio, clave, valor)"
        " SELECT %s, clave, valor FROM nomina_parametros"
        " ON CONFLICT (anio, clave) DO NOTHING",
        (anio_actual,))
    for _tb in ('nomina_empleados', 'nomina_asistencia', 'nomina_horas',
                'nomina_liquidaciones'):
        conn.execute("ALTER TABLE %s ADD COLUMN IF NOT EXISTS negocio_id INTEGER" % _tb)
    conn.execute("ALTER TABLE nomina_empleados DROP CONSTRAINT IF EXISTS"
                 " nomina_empleados_tercero_id_key")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS"
                 " nomina_empleados_negocio_tercero_key ON nomina_empleados"
                 " (negocio_id, tercero_id) WHERE negocio_id IS NOT NULL")
    conn.execute("ALTER TABLE nomina_empleados ADD COLUMN IF NOT EXISTS"
                 " semana_empieza_dia TEXT")
    # 2026-12-17: seed slice1 iba redondeado (1751000/249000); corrige
    # solo si conserva esos valores (respeta edicion del usuario).
    conn.execute("UPDATE nomina_parametros SET valor = '1750905'"
                 " WHERE clave = 'salario_minimo' AND valor = '1751000'")
    conn.execute("UPDATE nomina_parametros SET valor = '249095'"
                 " WHERE clave = 'auxilio_transporte' AND valor = '249000'")
    conn.commit()


def _sin_login():
    if 'usuario_id' not in session and 'rol' not in session:
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    return None


def _num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _params_dict(conn, anio=None):
    """anio None = vigentes + programado del anio actual encima (gana lo
    programado: rollover automatico). anio explicito = anuales + seed."""
    out = dict(PARAMS_SEED)
    if anio is None:
        rows = conn.execute("SELECT clave, valor FROM nomina_parametros").fetchall() or []
        for r in rows:
            out[r['clave']] = r['valor']
        hoy = datetime.now(BOGOTA).year
        rows = conn.execute(
            "SELECT clave, valor FROM nomina_parametros_anuales WHERE anio = %s",
            (hoy,)).fetchall() or []
        for r in rows:
            out[r['clave']] = r['valor']
        return out
    rows = conn.execute(
        "SELECT clave, valor FROM nomina_parametros_anuales WHERE anio = %s",
        (anio,)).fetchall() or []
    for r in rows:
        out[r['clave']] = r['valor']
    return out


def _anio_param(v):
    try:
        a = int(v)
    except (TypeError, ValueError):
        return None
    return a if 2000 <= a <= 2100 else None


def _tercero_existe(conn, tercero_id):
    try:
        tid = int(tercero_id)
    except (TypeError, ValueError):
        return None
    row = conn.execute("SELECT id FROM terceros WHERE id = %s", (tid,)).fetchone()
    return row['id'] if row else None


def _resolver_negocio(conn, explicit=None):
    """(negocio_id|None, err|None). Admin sin activo -> None (sin filtro);
    resto sin activo -> 400. Explicito siempre se valida acceso."""
    from .core import _tercero_de_sesion
    cand = None
    if explicit not in (None, ''):
        try:
            cand = int(explicit)
        except (TypeError, ValueError):
            return None, (jsonify({'ok': False, 'error': 'negocio invalido'}), 400)
    if cand is None and session.get('active_negocio_id'):
        try:
            cand = int(session.get('active_negocio_id'))
        except (TypeError, ValueError):
            cand = None
    if session.get('rol') == 'Administrador':
        if cand is None:
            return None, None
        row = conn.execute(
            "SELECT 1 FROM terceros WHERE id = %s AND tipo_tercero = 'negocio'",
            (cand,)).fetchone()
        if not row:
            return None, (jsonify({'ok': False, 'error': 'negocio inexistente'}), 400)
        return cand, None
    if cand is None:
        return None, (jsonify({'ok': False, 'error': 'elige negocio'}), 400)
    tid = _tercero_de_sesion(conn, session)
    row = conn.execute(
        "SELECT 1 FROM terceros_negocios WHERE tercero_id = %s AND negocio_id = %s"
        " AND activo = TRUE", (tid, cand)).fetchone() if tid else None
    if not row:
        return None, (jsonify({'ok': False, 'error': 'sin acceso al negocio'}), 403)
    return cand, None


# ---------------------------------------------------------------- festivos
@bp.route('/api/parametros/festivos', methods=['GET'])
def api_festivos_listar():
    fallo = _sin_login()
    if fallo:
        return fallo
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        rows = conn.execute(
            "SELECT id, fecha, nombre FROM festivos ORDER BY fecha").fetchall() or []
        return jsonify({'ok': True, 'festivos': [
            {'id': r['id'], 'fecha': str(r['fecha']), 'nombre': r['nombre']}
            for r in rows]})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/parametros/festivos', methods=['POST'])
def api_festivos_crear():
    fallo = _sin_login()
    if fallo:
        return fallo
    data = request.get_json(silent=True) or {}
    fecha = (data.get('fecha') or '').strip()
    nombre = (data.get('nombre') or '').strip()
    try:
        datetime.strptime(fecha, '%Y-%m-%d')
    except ValueError:
        return jsonify({'ok': False, 'error': 'fecha invalida (YYYY-MM-DD)'}), 400
    if not nombre:
        return jsonify({'ok': False, 'error': 'nombre requerido'}), 400
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        row = conn.execute(
            "INSERT INTO festivos (fecha, nombre) VALUES (%s, %s)"
            " ON CONFLICT (fecha) DO UPDATE SET nombre = EXCLUDED.nombre"
            " RETURNING id, fecha, nombre",
            (fecha, nombre)).fetchone()
        conn.commit()
        return jsonify({'ok': True, 'festivo': {
            'id': row['id'], 'fecha': str(row['fecha']), 'nombre': row['nombre']}})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/parametros/festivos/<int:fid>', methods=['DELETE'])
def api_festivos_eliminar(fid):
    fallo = _sin_login()
    if fallo:
        return fallo
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        conn.execute("DELETE FROM festivos WHERE id = %s", (fid,))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# ------------------------------------------------------- parametros generales
@bp.route('/api/nomina/parametros', methods=['GET'])
def api_nomina_params_get():
    fallo = _sin_login()
    if fallo:
        return fallo
    anio = None
    if request.args.get('anio'):
        anio = _anio_param(request.args.get('anio'))
        if anio is None:
            return jsonify({'ok': False, 'error': 'anio invalido'}), 400
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        return jsonify({'ok': True, 'anio': anio or 'vigentes',
                        'parametros': _params_dict(conn, anio)})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/nomina/parametros', methods=['POST'])
def api_nomina_params_set():
    fallo = _sin_login()
    if fallo:
        return fallo
    data = request.get_json(silent=True) or {}
    cambios = data.get('parametros') or {}
    if not isinstance(cambios, dict) or not cambios:
        return jsonify({'ok': False, 'error': 'parametros requeridos'}), 400
    for clave in cambios:
        if clave not in PARAMS_SEED:
            return jsonify({'ok': False, 'error': 'parametro desconocido: %s' % clave}), 400
    anio = None
    if data.get('anio'):
        anio = _anio_param(data.get('anio'))
        if anio is None:
            return jsonify({'ok': False, 'error': 'anio invalido'}), 400
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        hoy = datetime.now(BOGOTA).year
        for clave, valor in cambios.items():
            if anio is None:
                conn.execute(
                    "INSERT INTO nomina_parametros (clave, valor, updated_at)"
                    " VALUES (%s, %s, NOW())"
                    " ON CONFLICT (clave) DO UPDATE SET valor = EXCLUDED.valor,"
                    " updated_at = NOW()",
                    (clave, str(valor)))
            conn.execute(
                "INSERT INTO nomina_parametros_anuales (anio, clave, valor, updated_at)"
                " VALUES (%s, %s, %s, NOW())"
                " ON CONFLICT (anio, clave) DO UPDATE SET valor = EXCLUDED.valor,"
                " updated_at = NOW()",
                (anio or hoy, clave, str(valor)))
        conn.commit()
        return jsonify({'ok': True, 'anio': anio or 'vigentes',
                        'parametros': _params_dict(conn, anio)})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/nomina/parametros/copiar-anio', methods=['POST'])
def api_nomina_params_copiar():
    """Programa un anio copiando otro (solo llena faltantes)."""
    fallo = _sin_login()
    if fallo:
        return fallo
    data = request.get_json(silent=True) or {}
    src = _anio_param(data.get('desde'))
    dst = _anio_param(data.get('hasta'))
    if src is None or dst is None or src == dst:
        return jsonify({'ok': False, 'error': 'desde/hasta invalidos'}), 400
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        base = _params_dict(conn, src)
        n = 0
        for clave, valor in base.items():
            cur = conn.execute(
                "INSERT INTO nomina_parametros_anuales (anio, clave, valor)"
                " VALUES (%s, %s, %s) ON CONFLICT (anio, clave) DO NOTHING",
                (dst, clave, valor))
            n += cur.rowcount if cur.rowcount else 0
        conn.commit()
        return jsonify({'ok': True, 'desde': src, 'hasta': dst, 'copiadas': n})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/nomina/empleados', methods=['GET'])
def api_nomina_empleados_listar():
    fallo = _sin_login()
    if fallo:
        return fallo
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        neg, err = _resolver_negocio(conn, request.args.get('negocio_id'))
        if err:
            return err
        cond, vals = '', []
        if neg is not None:
            cond, vals = 'WHERE e.negocio_id = %s', [neg]
        rows = conn.execute(
            "SELECT e.id, e.tercero_id, t.nombre, e.salario_base,"
            " e.auxilio_transporte, e.activo, e.semana_empieza_dia"
            " FROM nomina_empleados e JOIN terceros t ON t.id = e.tercero_id "
            + cond + " ORDER BY t.nombre", tuple(vals)).fetchall() or []
        return jsonify({'ok': True, 'empleados': [
            {'id': r['id'], 'tercero_id': r['tercero_id'], 'nombre': r['nombre'],
             'salario_base': float(r['salario_base'] or 0),
             'auxilio_transporte': float(r['auxilio_transporte'] or 0),
             'activo': bool(r['activo']),
             'semana_empieza_dia': r['semana_empieza_dia']} for r in rows]})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/nomina/empleados', methods=['POST'])
def api_nomina_empleados_crear():
    fallo = _sin_login()
    if fallo:
        return fallo
    data = request.get_json(silent=True) or {}
    dia = (data.get('semana_empieza_dia') or '').strip().upper() or None
    if dia is not None and dia not in DIAS_SEMANA:
        return jsonify({'ok': False,
                        'error': 'semana_empieza_dia invalida (LUN..DOM)'}), 400
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        tid = _tercero_existe(conn, data.get('tercero_id'))
        if not tid:
            return jsonify({'ok': False, 'error': 'tercero inexistente'}), 400
        neg, err = _resolver_negocio(conn, data.get('negocio_id'))
        if err:
            return err
        if neg is None:
            return jsonify({'ok': False, 'error': 'negocio requerido'}), 400
        params = _params_dict(conn)
        sal = data.get('salario_base')
        aux = data.get('auxilio_transporte')
        sal = _num(params.get('salario_minimo')) if sal in (None, '') else _num(sal)
        aux = _num(params.get('auxilio_transporte')) if aux in (None, '') else _num(aux)
        row = conn.execute(
            "INSERT INTO nomina_empleados (tercero_id, negocio_id, salario_base,"
            " auxilio_transporte, semana_empieza_dia)"
            " VALUES (%s, %s, %s, %s, %s)"
            " ON CONFLICT (negocio_id, tercero_id) DO UPDATE SET salario_base = EXCLUDED.salario_base,"
            " auxilio_transporte = EXCLUDED.auxilio_transporte,"
            " semana_empieza_dia = EXCLUDED.semana_empieza_dia, activo = TRUE"
            " RETURNING id, tercero_id, salario_base, auxilio_transporte, activo,"
            " semana_empieza_dia",
            (tid, neg, sal, aux, dia)).fetchone()
        conn.commit()
        return jsonify({'ok': True, 'empleado': {
            'id': row['id'], 'tercero_id': row['tercero_id'],
            'salario_base': float(row['salario_base'] or 0),
            'auxilio_transporte': float(row['auxilio_transporte'] or 0),
            'activo': bool(row['activo']),
            'semana_empieza_dia': row['semana_empieza_dia']}})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# ---------------------------------------------------------------- asistencia
@bp.route('/api/nomina/asistencia', methods=['GET'])
def api_nomina_asistencia_listar():
    fallo = _sin_login()
    if fallo:
        return fallo
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        neg, err = _resolver_negocio(conn, request.args.get('negocio_id'))
        if err:
            return err
        tid = request.args.get('tercero_id')
        conds, vals = [], []
        if neg is not None:
            conds.append('negocio_id = %s')
            vals.append(neg)
        if tid:
            conds.append('tercero_id = %s')
            vals.append(int(tid))
        if request.args.get('desde'):
            conds.append('entrada >= %s')
            vals.append(request.args.get('desde'))
        if request.args.get('hasta'):
            conds.append('entrada <= %s')
            vals.append(request.args.get('hasta'))
        cond = ('WHERE ' + ' AND '.join(conds)) if conds else ''
        rows = conn.execute(
            "SELECT id, tercero_id, entrada, salida FROM nomina_asistencia "
            + cond + " ORDER BY entrada DESC NULLS LAST, id DESC LIMIT 500",
            tuple(vals)).fetchall() or []
        return jsonify({'ok': True, 'registros': [
            {'id': r['id'], 'tercero_id': r['tercero_id'],
             'entrada': r['entrada'].isoformat() if r['entrada'] else None,
             'salida': r['salida'].isoformat() if r['salida'] else None}
            for r in rows]})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/nomina/asistencia', methods=['POST'])
def api_nomina_asistencia_crear():
    fallo = _sin_login()
    if fallo:
        return fallo
    data = request.get_json(silent=True) or {}
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        tid = _tercero_existe(conn, data.get('tercero_id'))
        if not tid:
            return jsonify({'ok': False, 'error': 'tercero inexistente'}), 400
        neg, err = _resolver_negocio(conn, data.get('negocio_id'))
        if err:
            return err
        if neg is None:
            return jsonify({'ok': False, 'error': 'negocio requerido'}), 400
        row = conn.execute(
            "INSERT INTO nomina_asistencia (tercero_id, negocio_id, entrada, salida)"
            " VALUES (%s, %s, %s, %s) RETURNING id, tercero_id, entrada, salida",
            (tid, neg, data.get('entrada'), data.get('salida'))).fetchone()
        conn.commit()
        return jsonify({'ok': True, 'registro': {
            'id': row['id'], 'tercero_id': row['tercero_id'],
            'entrada': row['entrada'].isoformat() if row['entrada'] else None,
            'salida': row['salida'].isoformat() if row['salida'] else None}})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# -------------------------------------------------------------------- horas
@bp.route('/api/nomina/horas', methods=['GET'])
def api_nomina_horas_listar():
    fallo = _sin_login()
    if fallo:
        return fallo
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        neg, err = _resolver_negocio(conn, request.args.get('negocio_id'))
        if err:
            return err
        tid = request.args.get('tercero_id')
        conds, vals = [], []
        if neg is not None:
            conds.append('negocio_id = %s')
            vals.append(neg)
        if tid:
            conds.append('tercero_id = %s')
            vals.append(int(tid))
        if request.args.get('desde'):
            conds.append('fecha_hora >= %s')
            vals.append(request.args.get('desde'))
        if request.args.get('hasta'):
            conds.append('fecha_hora <= %s')
            vals.append(request.args.get('hasta'))
        cond = ('WHERE ' + ' AND '.join(conds)) if conds else ''
        rows = conn.execute(
            "SELECT id, tercero_id, fecha_hora, tipologia, cantidad"
            " FROM nomina_horas " + cond + " ORDER BY fecha_hora DESC, id DESC LIMIT 500",
            tuple(vals)).fetchall() or []
        return jsonify({'ok': True, 'horas': [
            {'id': r['id'], 'tercero_id': r['tercero_id'],
             'fecha_hora': r['fecha_hora'].isoformat(),
             'tipologia': r['tipologia'],
             'tipologia_texto': TIPOS_HORA.get(r['tipologia'], r['tipologia']),
             'cantidad': float(r['cantidad'] or 0)} for r in rows]})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/nomina/horas', methods=['POST'])
def api_nomina_horas_crear():
    fallo = _sin_login()
    if fallo:
        return fallo
    data = request.get_json(silent=True) or {}
    tipo = (data.get('tipologia') or '').strip().upper()
    if tipo not in TIPOS_HORA:
        return jsonify({'ok': False,
                        'error': 'tipologia invalida (ORD/NOCT/FEST/REC)'}), 400
    cant = _num(data.get('cantidad'))
    if cant <= 0:
        return jsonify({'ok': False, 'error': 'cantidad debe ser > 0'}), 400
    if not data.get('fecha_hora'):
        return jsonify({'ok': False, 'error': 'fecha_hora requerida'}), 400
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        tid = _tercero_existe(conn, data.get('tercero_id'))
        if not tid:
            return jsonify({'ok': False, 'error': 'tercero inexistente'}), 400
        neg, err = _resolver_negocio(conn, data.get('negocio_id'))
        if err:
            return err
        if neg is None:
            return jsonify({'ok': False, 'error': 'negocio requerido'}), 400
        row = conn.execute(
            "INSERT INTO nomina_horas (tercero_id, negocio_id, fecha_hora, tipologia, cantidad)"
            " VALUES (%s, %s, %s, %s, %s)"
            " RETURNING id, tercero_id, fecha_hora, tipologia, cantidad",
            (tid, neg, data.get('fecha_hora'), tipo, cant)).fetchone()
        conn.commit()
        return jsonify({'ok': True, 'hora': {
            'id': row['id'], 'tercero_id': row['tercero_id'],
            'fecha_hora': row['fecha_hora'].isoformat(),
            'tipologia': row['tipologia'],
            'tipologia_texto': TIPOS_HORA.get(row['tipologia'], row['tipologia']),
            'cantidad': float(row['cantidad'] or 0)}})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/nomina/horas/totales', methods=['GET'])
def api_nomina_horas_totales():
    """Totales por tipologia para un tercero (captura muestra corridos)."""
    fallo = _sin_login()
    if fallo:
        return fallo
    tid = request.args.get('tercero_id')
    try:
        tid = int(tid)
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'error': 'tercero_id requerido'}), 400
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        neg, err = _resolver_negocio(conn, request.args.get('negocio_id'))
        if err:
            return err
        cond, vals = 'tercero_id = %s', [tid]
        if neg is not None:
            cond += ' AND negocio_id = %s'
            vals.append(neg)
        if request.args.get('desde'):
            cond += ' AND fecha_hora >= %s'
            vals.append(request.args.get('desde'))
        if request.args.get('hasta'):
            cond += ' AND fecha_hora <= %s'
            vals.append(request.args.get('hasta'))
        rows = conn.execute(
            "SELECT tipologia, SUM(cantidad) AS horas FROM nomina_horas"
            " WHERE " + cond + " GROUP BY tipologia ORDER BY tipologia",
            tuple(vals)).fetchall() or []
        return jsonify({'ok': True, 'tercero_id': tid, 'totales': [
            {'tipologia': r['tipologia'],
             'tipologia_texto': TIPOS_HORA.get(r['tipologia'], r['tipologia']),
             'horas': float(r['horas'] or 0)} for r in rows]})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# ------------------------------------------------------------------- pagina
@bp.route('/nomina/parametros')
def pagina_parametros():
    if 'usuario_id' not in session and 'rol' not in session:
        return redirect(url_for('auth.entrar'))
    return render_template('nomina_parametros.html', tipos_hora=TIPOS_HORA)


@bp.route('/nomina/empleados')
def pagina_empleados():
    if 'usuario_id' not in session and 'rol' not in session:
        return redirect(url_for('auth.entrar'))
    return render_template('nomina_empleados.html')


@bp.route('/nomina/liquidacion')
def pagina_liquidacion():
    if 'usuario_id' not in session and 'rol' not in session:
        return redirect(url_for('auth.entrar'))
    return render_template('nomina_liquidacion.html', tipos_hora=TIPOS_HORA)


@bp.route('/nomina/mapeo')
def pagina_mapeo():
    if 'usuario_id' not in session and 'rol' not in session:
        return redirect(url_for('auth.entrar'))
    return render_template('nomina_mapeo.html')


# --------------------------------------------- resumen + edicion asistencia
@bp.route('/api/nomina/asistencia/resumen', methods=['GET'])
def api_nomina_asistencia_resumen():
    """Por tercero: registros E/S y horas marcadas en el rango."""
    fallo = _sin_login()
    if fallo:
        return fallo
    desde = request.args.get('desde')
    hasta = request.args.get('hasta')
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        neg, err = _resolver_negocio(conn, request.args.get('negocio_id'))
        if err:
            return err
        cond, vals = 'WHERE 1=1', []
        if neg is not None:
            cond += ' AND a.negocio_id = %s'
            vals.append(neg)
        if desde:
            cond += ' AND a.entrada >= %s'
            vals.append(desde)
        if hasta:
            cond += ' AND a.entrada <= %s'
            vals.append(hasta)
        rows = conn.execute(
            "SELECT a.tercero_id, t.nombre, COUNT(*) AS registros,"
            " COALESCE(SUM(EXTRACT(EPOCH FROM (a.salida - a.entrada)) / 3600.0)"
            " FILTER (WHERE a.salida IS NOT NULL), 0) AS horas"
            " FROM nomina_asistencia a JOIN terceros t ON t.id = a.tercero_id "
            + cond + " GROUP BY a.tercero_id, t.nombre ORDER BY t.nombre",
            tuple(vals)).fetchall() or []
        return jsonify({'ok': True, 'resumen': [
            {'tercero_id': r['tercero_id'], 'nombre': r['nombre'],
             'registros': int(r['registros']),
             'horas': round(float(r['horas'] or 0), 2)} for r in rows]})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/nomina/asistencia/<int:rid>', methods=['PUT'])
def api_nomina_asistencia_editar(rid):
    fallo = _sin_login()
    if fallo:
        return fallo
    data = request.get_json(silent=True) or {}
    if 'entrada' not in data and 'salida' not in data:
        return jsonify({'ok': False, 'error': 'nada que actualizar'}), 400
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        neg, err = _resolver_negocio(conn, data.get('negocio_id'))
        if err:
            return err
        sets, vals = [], []
        if 'entrada' in data:
            sets.append('entrada = %s')
            vals.append(data.get('entrada'))
        if 'salida' in data:
            sets.append('salida = %s')
            vals.append(data.get('salida'))
        vals.append(rid)
        if neg is not None:
            vals.append(neg)
        row = conn.execute(
            "UPDATE nomina_asistencia SET " + ', '.join(sets) + " WHERE id = %s" + (" AND negocio_id = %s" if neg is not None else "")
            + " RETURNING id, tercero_id, entrada, salida", tuple(vals)).fetchone()
        if not row:
            conn.rollback()
            return jsonify({'ok': False, 'error': 'registro inexistente'}), 404
        conn.commit()
        return jsonify({'ok': True, 'registro': {
            'id': row['id'], 'tercero_id': row['tercero_id'],
            'entrada': row['entrada'].isoformat() if row['entrada'] else None,
            'salida': row['salida'].isoformat() if row['salida'] else None}})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# ------------------------------------------------------------- liquidacion
@bp.route('/api/nomina/liquidaciones/ultimo-corte', methods=['GET'])
def api_nomina_ultimo_corte():
    fallo = _sin_login()
    if fallo:
        return fallo
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        row = conn.execute(
            "SELECT MAX(hasta) AS hasta FROM nomina_liquidaciones").fetchone()
        return jsonify({'ok': True,
                        'hasta': row['hasta'].isoformat() if row and row['hasta'] else None})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/nomina/liquidaciones', methods=['GET'])
def api_nomina_liquidaciones_listar():
    fallo = _sin_login()
    if fallo:
        return fallo
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        neg, err = _resolver_negocio(conn, request.args.get('negocio_id'))
        if err:
            return err
        cond, vals = '', []
        if neg is not None:
            cond, vals = 'WHERE l.negocio_id = %s', [neg]
        rows = conn.execute(
            "SELECT l.id, l.desde, l.hasta, l.liquidador_usuario_id,"
            " COUNT(h.id) AS lineas, COALESCE(SUM(h.cantidad), 0) AS horas"
            " FROM nomina_liquidaciones l"
            " LEFT JOIN nomina_liquidacion_horas h ON h.liquidacion_id = l.id "
            + cond + " GROUP BY l.id ORDER BY l.id DESC LIMIT 100", tuple(vals)).fetchall() or []
        return jsonify({'ok': True, 'liquidaciones': [
            {'id': r['id'], 'desde': r['desde'].isoformat(),
             'hasta': r['hasta'].isoformat(),
             'liquidador_usuario_id': r['liquidador_usuario_id'],
             'lineas': int(r['lineas']), 'horas': float(r['horas'] or 0)}
            for r in rows]})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/nomina/liquidaciones', methods=['POST'])
def api_nomina_liquidaciones_crear():
    fallo = _sin_login()
    if fallo:
        return fallo
    data = request.get_json(silent=True) or {}
    if not data.get('desde') or not data.get('hasta'):
        return jsonify({'ok': False, 'error': 'desde/hasta requeridos'}), 400
    lineas = data.get('lineas') or []
    if not isinstance(lineas, list) or not lineas:
        return jsonify({'ok': False, 'error': 'lineas requeridas'}), 400
    for i, ln in enumerate(lineas):
        if (ln.get('tipologia') or '').strip().upper() not in TIPOS_HORA:
            return jsonify({'ok': False,
                            'error': 'linea %d: tipologia invalida' % (i + 1)}), 400
        if _num(ln.get('cantidad')) <= 0:
            return jsonify({'ok': False,
                            'error': 'linea %d: cantidad > 0' % (i + 1)}), 400
        if not ln.get('fecha_hora') or not ln.get('tercero_id'):
            return jsonify({'ok': False,
                            'error': 'linea %d: tercero/fecha requeridos' % (i + 1)}), 400
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        neg, err = _resolver_negocio(conn, data.get('negocio_id'))
        if err:
            return err
        if neg is None:
            return jsonify({'ok': False, 'error': 'negocio requerido'}), 400
        for i, ln in enumerate(lineas):
            if not _tercero_existe(conn, ln.get('tercero_id')):
                return jsonify({'ok': False,
                                'error': 'linea %d: tercero inexistente' % (i + 1)}), 400
        liq = conn.execute(
            "INSERT INTO nomina_liquidaciones (desde, hasta, liquidador_usuario_id, negocio_id)"
            " VALUES (%s, %s, %s, %s) RETURNING id, desde, hasta",
            (data.get('desde'), data.get('hasta'),
             session.get('usuario_id'), neg)).fetchone()
        for ln in lineas:
            conn.execute(
                "INSERT INTO nomina_liquidacion_horas"
                " (liquidacion_id, tercero_id, tipologia, cantidad, fecha_hora)"
                " VALUES (%s, %s, %s, %s, %s)",
                (liq['id'], int(ln.get('tercero_id')),
                 (ln.get('tipologia') or '').strip().upper(),
                 _num(ln.get('cantidad')), ln.get('fecha_hora')))
        conn.commit()
        return jsonify({'ok': True, 'liquidacion': {
            'id': liq['id'], 'desde': liq['desde'].isoformat(),
            'hasta': liq['hasta'].isoformat(), 'lineas': len(lineas)}})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# --------------------------------------- clasificacion automatica (slice3)
def _fragmentar_jornada(ini, fin, ini_noche=19, fin_noche=6):
    """Fragmentos (inicio, fin) cortados en 00/inicio/fin noche (Bogota)."""
    from datetime import timedelta
    frags = []
    cur = ini.astimezone(BOGOTA)
    fin = fin.astimezone(BOGOTA)
    if fin <= cur:
        return frags
    while cur < fin:
        d = cur.date()
        base = datetime(d.year, d.month, d.day, tzinfo=BOGOTA)
        cortes = [base, base + timedelta(hours=fin_noche),
                  base + timedelta(hours=ini_noche), base + timedelta(days=1)]
        siguientes = [c for c in cortes if c > cur]
        nxt = min(siguientes) if siguientes else fin
        nxt = min(nxt, fin)
        if nxt <= cur:
            break
        frags.append((cur, nxt))
        cur = nxt
    return frags


def _es_nocturno(dt, ini_noche=19, fin_noche=6):
    return dt.hour >= ini_noche or dt.hour < fin_noche


def clasificar_marcas(registros, festivos, ini_noche=19, fin_noche=6):
    """registros: [(entrada, salida)] aware; festivos: set[date].
    Nocturna manda sobre festivo; domingo/festivo diurno -> FEST."""
    tot = {'ORD': 0.0, 'NOCT': 0.0, 'FEST': 0.0}
    for ini, fin in registros:
        if not ini or not fin:
            continue
        for a, b in _fragmentar_jornada(ini, fin, ini_noche, fin_noche):
            h = (b - a).total_seconds() / 3600.0
            if h <= 0:
                continue
            f = a.date()
            fes = f in festivos or f.weekday() == 6
            if _es_nocturno(a, ini_noche, fin_noche):
                tot['NOCT'] += h
            elif fes:
                tot['FEST'] += h
            else:
                tot['ORD'] += h
    return {k: round(v, 2) for k, v in tot.items()}


@bp.route('/api/nomina/asistencia/clasificacion', methods=['GET'])
def api_nomina_clasificacion():
    fallo = _sin_login()
    if fallo:
        return fallo
    try:
        tid = int(request.args.get('tercero_id'))
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'error': 'tercero_id requerido'}), 400
    desde = request.args.get('desde')
    hasta = request.args.get('hasta')
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        try:
            anio_c = datetime.fromisoformat(hasta).year if hasta else datetime.now(BOGOTA).year
        except ValueError:
            anio_c = datetime.now(BOGOTA).year
        params = _params_dict(conn, anio_c)
        ini_n, fin_n = _cortes_noche(params)
        emp = conn.execute(
            "SELECT semana_empieza_dia FROM nomina_empleados WHERE tercero_id = %s",
            (tid,)).fetchone()
        dia = ((emp and emp['semana_empieza_dia'])
               or params.get('semana_empieza_dia') or 'LUN').strip().upper()
        empieza = DIAS_SEMANA.get(dia, 0)
        try:
            tope = float(params.get('horas_semana_ordinarias', 42))
        except (TypeError, ValueError):
            tope = 42.0
        neg, err = _resolver_negocio(conn, request.args.get('negocio_id'))
        if err:
            return err
        cond, vals = 'tercero_id = %s', [tid]
        if neg is not None:
            cond += ' AND negocio_id = %s'
            vals.append(neg)
        if desde:
            cond += ' AND entrada >= %s'
            vals.append(desde)
        if hasta:
            cond += ' AND entrada <= %s'
            vals.append(hasta)
        rows = conn.execute(
            "SELECT entrada, salida FROM nomina_asistencia WHERE " + cond
            + " ORDER BY entrada", tuple(vals)).fetchall() or []
        frows = conn.execute("SELECT fecha FROM festivos").fetchall() or []
        fest = set()
        for r in frows:
            f = r['fecha']
            fest.add(f if hasattr(f, 'weekday') else datetime.strptime(
                str(f), '%Y-%m-%d').date())
        regs = [(r['entrada'], r['salida']) for r in rows]
        cerrados = sum(1 for i, f in regs if i and f)
        tot, sem = clasificar_semanal(regs, fest, ini_n, fin_n, empieza, tope)
        return jsonify({'ok': True, 'tercero_id': tid,
                        'clasificacion': tot, 'semanas': sem,
                        'semana_empieza': dia,
                        'hora_nocturna_desde': ini_n, 'hora_nocturna_hasta': fin_n,
                        'registros': len(regs), 'cerrados': cerrados})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


DIAS_SEMANA = {'LUN': 0, 'MAR': 1, 'MIE': 2, 'JUE': 3, 'VIE': 4, 'SAB': 5,
               'DOM': 6}


def _cortes_noche(params):
    try:
        ini_n = int(float(params.get('hora_nocturna_desde', 19)))
        fin_n = int(float(params.get('hora_nocturna_hasta', 6)))
    except (TypeError, ValueError):
        return 19, 6
    if not 0 <= ini_n <= 23 or not 0 <= fin_n <= 23:
        return 19, 6
    return ini_n, fin_n


def inicio_semana(fecha, empieza=0):
    from datetime import timedelta
    return fecha - timedelta(days=(fecha.weekday() - empieza) % 7)


def _fragmentos_clasificados(registros, festivos, ini_noche, fin_noche):
    frags = []
    for ini, fin in registros:
        if not ini or not fin:
            continue
        for a, b in _fragmentar_jornada(ini, fin, ini_noche, fin_noche):
            h = (b - a).total_seconds() / 3600.0
            if h <= 0:
                continue
            f = a.date()
            fes = f in festivos or f.weekday() == 6
            if _es_nocturno(a, ini_noche, fin_noche):
                bucket = 'NOCT'
            elif fes:
                bucket = 'FEST'
            else:
                bucket = 'ORD'
            frags.append((a, h, bucket))
    frags.sort(key=lambda x: x[0])
    return frags


def clasificar_semanal(registros, festivos, ini_noche=19, fin_noche=6,
                       empieza=0, tope=42.0):
    """Suma semanal por empleado; sobre el tope va a REC (extras)."""
    tot = {'ORD': 0.0, 'NOCT': 0.0, 'FEST': 0.0, 'REC': 0.0}
    sem = {}
    for a, h, bucket in _fragmentos_clasificados(registros, festivos,
                                                 ini_noche, fin_noche):
        key = inicio_semana(a.date(), empieza)
        acc = sem.get(key, 0.0)
        en_bucket = min(h, max(0.0, tope - acc))
        tot[bucket] += en_bucket
        tot['REC'] += h - en_bucket
        sem[key] = acc + h
    return {k: round(v, 2) for k, v in tot.items()}, \
        {k.isoformat(): round(v, 2) for k, v in sorted(sem.items())}


def liquidar_auxilio(modo, auxilio, semanas_horas, dias_asistidos, tope=42.0):
    """Puro. semanas_horas: {sem_iso: horas}; dias: int. -> (valor, detalle).
    proporcional_descanso recibe dias = union(asistidos, descansos)."""
    auxilio = float(auxilio or 0)
    if modo in ('proporcional_30', 'proporcional_descanso'):
        dias = int(dias_asistidos or 0)
        vd = round(auxilio / 30.0, 2)
        return min(round(vd * dias, 2), round(auxilio, 2)), {'dias': dias,
                                                             'valor_dia': vd}
    n = len(semanas_horas) or 1
    share = auxilio / n
    ok = sum(1 for h in semanas_horas.values() if h >= tope)
    return round(share * ok, 2), {'semanas': n, 'completas': ok,
                                  'valor_semana': round(share, 2)}


@bp.route('/api/nomina/auxilio', methods=['GET'])
def api_nomina_auxilio():
    fallo = _sin_login()
    if fallo:
        return fallo
    try:
        tid = int(request.args.get('tercero_id'))
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'error': 'tercero_id requerido'}), 400
    try:
        mes = datetime.strptime((request.args.get('mes') or ''), '%Y-%m')
    except ValueError:
        return jsonify({'ok': False, 'error': 'mes invalido (YYYY-MM)'}), 400
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        neg, err = _resolver_negocio(conn, request.args.get('negocio_id'))
        if err:
            return err
        import calendar
        params = _params_dict(conn, mes.year)
        emp = conn.execute(
            "SELECT salario_base, semana_empieza_dia FROM nomina_empleados"
            " WHERE tercero_id = %s", (tid,)).fetchone()
        if not emp:
            return jsonify({'ok': False, 'error': 'tercero no es empleado'}), 400
        auxilio = _num(params.get('auxilio_transporte'))
        minimo = _num(params.get('salario_minimo'))
        tope_apl = _num(params.get('tope_auxilio')) or 2 * minimo
        if float(emp['salario_base'] or 0) > tope_apl:
            return jsonify({'ok': True, 'tercero_id': tid,
                            'mes': request.args.get('mes'), 'auxilio': 0.0,
                            'aplica': False, 'motivo': 'supera tope'})
        dia = ((emp['semana_empieza_dia'])
               or params.get('semana_empieza_dia') or 'LUN').strip().upper()
        empieza = DIAS_SEMANA.get(dia, 0)
        try:
            tope = float(params.get('horas_semana_ordinarias', 42))
        except (TypeError, ValueError):
            tope = 42.0
        ultimo = calendar.monthrange(mes.year, mes.month)[1]
        d1 = '%04d-%02d-01T00:00' % (mes.year, mes.month)
        d2 = '%04d-%02d-%02dT23:59' % (mes.year, mes.month, ultimo)
        rows = conn.execute(
            "SELECT entrada, salida FROM nomina_asistencia"
            " WHERE tercero_id = %s AND entrada >= %s AND entrada <= %s" + (" AND negocio_id = %s" if neg is not None else ""),
            ((tid, d1, d2) + ((neg,) if neg is not None else ()))).fetchall() or []
        hrows = conn.execute(
            "SELECT fecha_hora FROM nomina_horas"
            " WHERE tercero_id = %s AND fecha_hora >= %s AND fecha_hora <= %s" + (" AND negocio_id = %s" if neg is not None else ""),
            ((tid, d1, d2) + ((neg,) if neg is not None else ()))).fetchall() or []
        sem = {}
        dias = set()
        for r in rows:
            ini, fin = r['entrada'], r['salida']
            if not ini:
                continue
            dias.add(ini.date() if hasattr(ini, 'date') else ini)
            if fin and fin > ini:
                h = (fin - ini).total_seconds() / 3600.0
                key = inicio_semana(ini.date(), empieza)
                sem[key] = sem.get(key, 0.0) + h
        for r in hrows:
            f = r['fecha_hora']
            if f:
                dias.add(f.date() if hasattr(f, 'date') else f)
        modo = params.get('modo_auxilio') or 'completo_42'
        descanso = set(dias_descanso_mes(mes.year, mes.month, empieza))
        union = dias | descanso
        ndias = len(union) if modo == 'proporcional_descanso' else len(dias)
        valor, det = liquidar_auxilio(modo, auxilio,
                                      {k.isoformat(): v for k, v in sem.items()},
                                      ndias, tope)
        det['semana_empieza'] = dia
        det['dias_descanso_mes'] = len(descanso)
        return jsonify({'ok': True, 'tercero_id': tid,
                        'mes': request.args.get('mes'), 'modo': modo,
                        'auxilio': valor, 'aplica': True, 'detalle': det})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def dias_descanso_mes(anio, mes, empieza=0):
    """Fechas del dia de descanso en el mes (el anterior al inicio)."""
    import calendar
    from datetime import date
    rest = (empieza - 1) % 7
    n = calendar.monthrange(anio, mes)[1]
    return [date(anio, mes, d) for d in range(1, n + 1)
            if date(anio, mes, d).weekday() == rest]

# ------------------------------------------------------- mapeo contable
def _cuenta_puc(conn, cid):
    try:
        cid = int(cid)
    except (TypeError, ValueError):
        return None
    return conn.execute(
        "SELECT id, codigo, nombre FROM cuentas_puc WHERE id = %s", (cid,)).fetchone()


def _tipo_doc_negocio(conn, negocio_id, tid):
    try:
        tid = int(tid)
    except (TypeError, ValueError):
        return None
    return conn.execute(
        "SELECT id, codigo, nombre, tipo_movimiento FROM tipos_documento_negocio"
        " WHERE id = %s AND negocio_id = %s AND activo = TRUE", (tid, negocio_id)).fetchone()


def _vars_nomina(conn):
    rows = conn.execute(
        "SELECT id, codigo FROM modulo_variables_contables WHERE modulo = 'nomina'"
    ).fetchall() or []
    return {r['codigo']: r['id'] for r in rows}


def _param_upsert(conn, negocio_id, tipo_doc_id, descripcion):
    return conn.execute(
        "INSERT INTO parametros_contables_negocio (negocio_id, tipo_doc_id, descripcion_asiento, activo)"
        " VALUES (%s, %s, %s, TRUE)"
        " ON CONFLICT (negocio_id, tipo_doc_id) DO UPDATE SET descripcion_asiento = EXCLUDED.descripcion_asiento,"
        " activo = TRUE RETURNING id",
        (negocio_id, tipo_doc_id, descripcion)).fetchone()['id']


def _param_modulo_conflicto(conn, pid, modulo='nomina'):
    return conn.execute(
        "SELECT v.modulo FROM parametros_lineas_contables l"
        " JOIN modulo_variables_contables v ON v.id = l.variable_id"
        " WHERE l.parametro_id = %s AND l.origen = 'H' AND l.activo = TRUE AND v.modulo != %s"
        " LIMIT 1", (pid, modulo)).fetchone()


def _lineas_nomina_limpiar(conn, pid):
    conn.execute(
        "DELETE FROM parametros_lineas_contables l USING modulo_variables_contables v"
        " WHERE l.parametro_id = %s AND l.variable_id = v.id AND v.modulo = 'nomina'", (pid,))


@bp.route('/api/nomina/mapeo', methods=['GET'])
def api_nomina_mapeo_get():
    fallo = _sin_login()
    if fallo:
        return fallo
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        neg, err = _resolver_negocio(conn, request.args.get('negocio_id'))
        if err:
            return err
        if neg is None:
            return jsonify({'ok': False, 'error': 'negocio requerido'}), 400
        params = conn.execute(
            "SELECT p.id, p.tipo_doc_id, t.codigo, t.nombre, t.tipo_movimiento,"
            " BOOL_OR(l.cuenta_dinamica IS NOT NULL) AS es_pago"
            " FROM parametros_contables_negocio p"
            " JOIN tipos_documento_negocio t ON t.id = p.tipo_doc_id"
            " JOIN parametros_lineas_contables l ON l.parametro_id = p.id AND l.activo = TRUE AND l.origen = 'H'"
            " JOIN modulo_variables_contables v ON v.id = l.variable_id AND v.modulo = 'nomina'"
            " WHERE p.negocio_id = %s AND p.activo = TRUE"
            " GROUP BY p.id, p.tipo_doc_id, t.codigo, t.nombre, t.tipo_movimiento"
            " ORDER BY p.id", (neg,)).fetchall() or []
        mapeos = []
        for p in params:
            lins = conn.execute(
                "SELECT v.codigo AS var, l.tipo_mov, l.cuenta_puc_id, c.codigo AS cta, c.nombre AS cta_nom"
                " FROM parametros_lineas_contables l"
                " JOIN modulo_variables_contables v ON v.id = l.variable_id"
                " JOIN cuentas_puc c ON c.id = l.cuenta_puc_id"
                " WHERE l.parametro_id = %s AND l.activo = TRUE AND l.origen = 'H' AND v.modulo = 'nomina'"
                " ORDER BY l.orden", (p['id'],)).fetchall() or []
            rubros, por_pagar = {}, None
            for ln in lins:
                cta = {'id': ln['cuenta_puc_id'], 'codigo': ln['cta'], 'nombre': ln['cta_nom']}
                if p['es_pago']:
                    if ln['tipo_mov'] == 'D':
                        por_pagar = cta
                elif ln['tipo_mov'] == 'D':
                    rubros[ln['var']] = cta
                else:
                    por_pagar = cta
            mapeos.append({'tipo_doc_id': p['tipo_doc_id'], 'codigo': p['codigo'], 'nombre': p['nombre'],
                           'tipo_movimiento': p['tipo_movimiento'],
                           'kind': 'pago' if p['es_pago'] else 'causa',
                           'rubros': rubros, 'por_pagar': por_pagar})
        return jsonify({'ok': True, 'mapeos': mapeos,
                        'rubros': [{'codigo': c, 'nombre': n} for c, n in RUBROS_NOMINA]})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/nomina/mapeo', methods=['POST'])
def api_nomina_mapeo_post():
    fallo = _sin_login()
    if fallo:
        return fallo
    data = request.get_json(silent=True) or {}
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        neg, err = _resolver_negocio(conn, data.get('negocio_id'))
        if err:
            return err
        if neg is None:
            return jsonify({'ok': False, 'error': 'negocio requerido'}), 400
        td_causa = _tipo_doc_negocio(conn, neg, data.get('tipo_doc_causa_id'))
        td_pago = _tipo_doc_negocio(conn, neg, data.get('tipo_doc_pago_id'))
        if not td_causa or not td_pago:
            return jsonify({'ok': False, 'error': 'tipos de documento invalidos'}), 400
        if td_causa['id'] == td_pago['id']:
            return jsonify({'ok': False, 'error': 'causacion y pago requieren documentos distintos'}), 400
        rubros = data.get('rubros') or {}
        ctas = {}
        for cod, _nom in RUBROS_NOMINA:
            c = _cuenta_puc(conn, rubros.get(cod))
            if not c:
                return jsonify({'ok': False, 'error': 'cuenta invalida: %s' % cod}), 400
            ctas[cod] = c['id']
        pp = _cuenta_puc(conn, data.get('por_pagar_id'))
        if not pp:
            return jsonify({'ok': False, 'error': 'cuenta nomina por pagar invalida'}), 400
        vids = _vars_nomina(conn)
        if any(c not in vids for c, _n in RUBROS_NOMINA) or VAR_TOTAL_NOMINA not in vids:
            return jsonify({'ok': False, 'error': 'variables nomina sin seed'}), 500
        pid_c = _param_upsert(conn, neg, td_causa['id'], 'Mapeo nomina - causacion')
        pid_p = _param_upsert(conn, neg, td_pago['id'], 'Mapeo nomina - erogacion')
        for pid in (pid_c, pid_p):
            otro = _param_modulo_conflicto(conn, pid)
            if otro:
                conn.rollback()
                return jsonify({'ok': False, 'error': "el documento ya usa modulo '%s'" % otro['modulo']}), 400
        _lineas_nomina_limpiar(conn, pid_c)
        _lineas_nomina_limpiar(conn, pid_p)
        orden = 10
        for cod, _nom in RUBROS_NOMINA:
            conn.execute(
                "INSERT INTO parametros_lineas_contables (parametro_id, cuenta_puc_id, tipo_mov, origen, variable_id, orden)"
                " VALUES (%s, %s, 'D', 'H', %s, %s)", (pid_c, ctas[cod], vids[cod], orden))
            conn.execute(
                "INSERT INTO parametros_lineas_contables (parametro_id, cuenta_puc_id, tipo_mov, origen, variable_id, orden)"
                " VALUES (%s, %s, 'C', 'H', %s, %s)", (pid_c, pp['id'], vids[cod], orden + 50))
            orden += 10
        conn.execute(
            "INSERT INTO parametros_lineas_contables (parametro_id, cuenta_puc_id, tipo_mov, origen, variable_id, orden)"
            " VALUES (%s, %s, 'D', 'H', %s, 10)", (pid_p, pp['id'], vids[VAR_TOTAL_NOMINA]))
        conn.execute(
            "INSERT INTO parametros_lineas_contables (parametro_id, cuenta_puc_id, tipo_mov, origen, variable_id, orden, cuenta_dinamica)"
            " VALUES (%s, %s, 'C', 'H', %s, 20, 'metodo_pago_pago')",
            (pid_p, pp['id'], vids[VAR_TOTAL_NOMINA]))
        conn.commit()
        return jsonify({'ok': True, 'param_causa_id': pid_c, 'param_pago_id': pid_p})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()
