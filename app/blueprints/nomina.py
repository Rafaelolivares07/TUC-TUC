# -*- coding: utf-8 -*-
"""Nomina (tema 17, 2026-12-17): parametros generales, festivos CO,
empleados, asistencia y horas por tipologia. Un solo desarrollo para
todos los negocios; acceso solo desde el desk.

Tablas (nuevas, _asegurar): festivos, nomina_parametros,
nomina_empleados, nomina_asistencia, nomina_horas. Empleado = tercero
+ datos laborales (doctrina: todos somos terceros; jamas nombres
copiados, solo codigo de tercero).
"""
import json
from datetime import datetime
from zoneinfo import ZoneInfo

from flask import Blueprint, Response, jsonify, redirect, render_template, request, session, url_for

from ..db import get_db_connection

try:
    from fpdf import FPDF
except ImportError:
    FPDF = None

try:
    from .contabilidad import _ejecutar_asiento_automatico as _asiento_auto
except ImportError:
    _asiento_auto = None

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
    ('sal_ordinario', 'Salario / ordinarias', 'Pago directo'),
    ('hextras', 'Horas extras', 'Pago directo'),
    ('rec_nocturno', 'Recargo nocturno', 'Pago directo'),
    ('dom_festivos', 'Dominicales y festivos', 'Pago directo'),
    ('aux_transporte', 'Auxilio de transporte', 'Pago directo'),
    ('ss_salud', 'Salud empleador', 'Seguridad social'),
    ('ss_pension', 'Pension empleador', 'Seguridad social'),
    ('ss_arl', 'Riesgos laborales', 'Seguridad social'),
    ('pres_cesantias', 'Cesantias', 'Prestaciones'),
    ('pres_intereses', 'Intereses cesantias', 'Prestaciones'),
    ('pres_prima', 'Prima', 'Prestaciones'),
    ('pres_vacaciones', 'Vacaciones', 'Prestaciones'),
    ('paraf_caja', 'Caja compensacion', 'Parafiscales'),
    ('paraf_sena', 'SENA', 'Parafiscales'),
    ('paraf_icbf', 'ICBF', 'Parafiscales'),
    ('ded_salud', 'Descuento salud', 'Deducciones'),
    ('ded_pension', 'Descuento pension', 'Deducciones'),
    ('ded_fsp', 'Fondo solidaridad', 'Deducciones'),
)
VAR_TOTAL_NOMINA = 'total_nomina'
RUBRO_NOMBRES = dict((c, n) for c, n, _g in RUBROS_NOMINA)
RUBRO_NOMBRES['total_nomina'] = 'Total'
_DEVENGOS = ('sal_ordinario', 'hextras', 'rec_nocturno', 'dom_festivos', 'aux_transporte')
_DEDUC = ('ded_salud', 'ded_pension', 'ded_fsp')
_PREST = ('pres_cesantias', 'pres_intereses', 'pres_prima', 'pres_vacaciones')
RUBRO_ENTIDAD = {
    'ded_salud': 'eps_id', 'ss_salud': 'eps_id',
    'ded_pension': 'afp_id', 'ss_pension': 'afp_id',
    'ss_arl': 'arl_id',
    'paraf_caja': 'caja_id', 'paraf_sena': 'caja_id', 'paraf_icbf': 'caja_id',
    'pres_cesantias': 'fondo_cesantias_id',
}
_RUBROS_FONDO = set(RUBRO_ENTIDAD) | {'ded_fsp'}

# Parametros generales iniciales (editables en UI; piso legal 2026).
PARAMS_SEED = {
    'salario_minimo': '1750905',
    'auxilio_transporte': '249095',
    'decreto_minimo': '',
    'decreto_auxilio': '',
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
    'modo_valor_hora': 'semanal_433',
    'horas_dia_valor': '5',
    'rec_nocturno_pct': '35',
    'rec_ext_diurna_pct': '25',
    'rec_ext_nocturna_pct': '75',
    'rec_dominical_pct': '75',
    'arl_nivel_default': '1',
    'fsp_pct': '1',
    'fsp_base_smlmv': '4',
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
        actualizado_por INTEGER,
        updated_at TIMESTAMPTZ DEFAULT NOW()
    )""",
    """CREATE TABLE IF NOT EXISTS nomina_areas (
        id SERIAL PRIMARY KEY,
        negocio_id INTEGER NOT NULL,
        nombre TEXT NOT NULL,
        UNIQUE (negocio_id, nombre)
    )""",
    """CREATE TABLE IF NOT EXISTS nomina_empleados (
        id SERIAL PRIMARY KEY,
        tercero_id INTEGER NOT NULL REFERENCES terceros(id),
        negocio_id INTEGER,
        area_id INTEGER REFERENCES nomina_areas(id),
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
        actualizado_por INTEGER,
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
    """CREATE TABLE IF NOT EXISTS nomina_mapeo (
        id SERIAL PRIMARY KEY,
        negocio_id INTEGER NOT NULL,
        rubro VARCHAR(30) NOT NULL,
        cuenta_gasto_id INTEGER REFERENCES cuentas_puc(id),
        cuenta_cxp_id INTEGER REFERENCES cuentas_puc(id),
        tercero_id INTEGER REFERENCES terceros(id),
        tercero_gasto_id INTEGER REFERENCES terceros(id),
        UNIQUE(negocio_id, rubro)
    )""",
    """CREATE TABLE IF NOT EXISTS nomina_mapeo_areas (
        id SERIAL PRIMARY KEY,
        area_id INTEGER NOT NULL REFERENCES nomina_areas(id),
        rubro VARCHAR(30) NOT NULL,
        cuenta_gasto_id INTEGER REFERENCES cuentas_puc(id),
        UNIQUE(area_id, rubro)
    )""",
    """CREATE TABLE IF NOT EXISTS nomina_liquidacion_valores (
        id SERIAL PRIMARY KEY,
        liquidacion_id INTEGER NOT NULL REFERENCES nomina_liquidaciones(id) ON DELETE CASCADE,
        tercero_id INTEGER NOT NULL REFERENCES terceros(id),
        rubro VARCHAR(30) NOT NULL,
        valor NUMERIC(14,2) NOT NULL DEFAULT 0,
        UNIQUE(liquidacion_id, tercero_id, rubro)
    )""",
]


def _asegurar_nomina(conn):
    # 2026-12-18: serializa DDL entre workers (2 gunicorn en prod).
    # Sin esto, CREATE+ALTER concurrentes se abrazan (deadlock 40P01).
    conn.execute("SELECT pg_advisory_xact_lock(72718125)")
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
    conn.execute("ALTER TABLE nomina_empleados ADD COLUMN IF NOT EXISTS"
                 " area_id INTEGER REFERENCES nomina_areas(id)")
    conn.execute("ALTER TABLE nomina_mapeo ADD COLUMN IF NOT EXISTS"
                 " tercero_gasto_id INTEGER REFERENCES terceros(id)")
    conn.execute("ALTER TABLE nomina_liquidaciones ADD COLUMN IF NOT EXISTS"
                 " comprobantes JSONB DEFAULT '[]'")
    conn.execute("ALTER TABLE nomina_empleados ADD COLUMN IF NOT EXISTS"
                 " eps_id INTEGER REFERENCES terceros(id)")
    conn.execute("ALTER TABLE nomina_empleados ADD COLUMN IF NOT EXISTS"
                 " afp_id INTEGER REFERENCES terceros(id)")
    conn.execute("ALTER TABLE nomina_empleados ADD COLUMN IF NOT EXISTS"
                 " arl_id INTEGER REFERENCES terceros(id)")
    conn.execute("ALTER TABLE nomina_empleados ADD COLUMN IF NOT EXISTS"
                 " caja_id INTEGER REFERENCES terceros(id)")
    conn.execute("ALTER TABLE nomina_empleados ADD COLUMN IF NOT EXISTS"
                 " fondo_cesantias_id INTEGER REFERENCES terceros(id)")
    # 2026-12-17: seed slice1 iba redondeado (1751000/249000); corrige
    # solo si conserva esos valores (respeta edicion del usuario).
    conn.execute("UPDATE nomina_parametros SET valor = '1750905'"
                 " WHERE clave = 'salario_minimo' AND valor = '1751000'")
    conn.execute("UPDATE nomina_parametros SET valor = '249095'"
                 " WHERE clave = 'auxilio_transporte' AND valor = '249000'")
    # 2026-12-18: quien actualiza + decretos respaldo por anio.
    conn.execute("ALTER TABLE nomina_parametros ADD COLUMN IF NOT EXISTS"
                 " actualizado_por INTEGER")
    conn.execute("ALTER TABLE nomina_parametros_anuales ADD COLUMN IF NOT EXISTS"
                 " actualizado_por INTEGER")
    for _dc in ('decreto_minimo', 'decreto_auxilio'):
        conn.execute(
            "INSERT INTO nomina_parametros_anuales (anio, clave, valor)"
            " SELECT DISTINCT anio, %s, '' FROM nomina_parametros_anuales"
            " ON CONFLICT (anio, clave) DO NOTHING",
            (_dc,))
    conn.execute("UPDATE nomina_parametros_anuales SET valor = 'Dec 1469/2025'"
                 " WHERE anio = 2026 AND clave = 'decreto_minimo' AND valor = ''")
    conn.execute("UPDATE nomina_parametros_anuales SET valor = 'Dec 1470/2025'"
                 " WHERE anio = 2026 AND clave = 'decreto_auxilio' AND valor = ''")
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


def _tercero_en(conn, tid):
    try:
        tid = int(tid)
    except (TypeError, ValueError):
        return None
    if tid <= 0:
        return None
    r = conn.execute("SELECT id FROM terceros WHERE id = %s", (tid,)).fetchone()
    return r['id'] if r else None


def _tercero_sesion(conn):
    """Tercero del usuario actual: admin trae espejo en chat_tercero_id;
    otros logins traen tercero directo en usuario_id. None si no hay."""
    t = _tercero_en(conn, session.get('chat_tercero_id'))
    if t is not None:
        return t
    return _tercero_en(conn, session.get('usuario_id'))


def _ultima_actualizacion(conn, anio=None):
    """Quien toco por ultimo los params (anio o vigentes)."""
    if anio is None:
        r = conn.execute(
            "SELECT p.actualizado_por AS por, t.nombre AS nombre,"
            " p.updated_at AS fecha FROM nomina_parametros p"
            " LEFT JOIN terceros t ON t.id = p.actualizado_por"
            " ORDER BY p.updated_at DESC NULLS LAST LIMIT 1").fetchone()
    else:
        r = conn.execute(
            "SELECT p.actualizado_por AS por, t.nombre AS nombre,"
            " p.updated_at AS fecha FROM nomina_parametros_anuales p"
            " LEFT JOIN terceros t ON t.id = p.actualizado_por"
            " WHERE p.anio = %s"
            " ORDER BY p.updated_at DESC NULLS LAST LIMIT 1", (anio,)).fetchone()
    if not r:
        return {'por': None, 'nombre': None, 'fecha': None}
    f = r['fecha']
    return {'por': r['por'], 'nombre': r['nombre'],
            'fecha': f.isoformat() if hasattr(f, 'isoformat') else f}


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


def _anios_programados(conn):
    rows = conn.execute(
        "SELECT DISTINCT anio FROM nomina_parametros_anuales ORDER BY anio"
    ).fetchall() or []
    return sorted(r['anio'] for r in rows)


def _tercero_existe(conn, tercero_id):
    try:
        tid = int(tercero_id)
    except (TypeError, ValueError):
        return None
    row = conn.execute("SELECT id FROM terceros WHERE id = %s", (tid,)).fetchone()
    return row['id'] if row else None


def _area_buscar(conn, neg, nombre):
    """Id del area por nombre (insensitive). None si vacio o no existe."""
    nombre = (nombre or '').strip()
    if not nombre:
        return None
    r = conn.execute(
        "SELECT id FROM nomina_areas WHERE negocio_id = %s AND LOWER(nombre) = LOWER(%s)",
        (neg, nombre)).fetchone()
    return r['id'] if r else None


def _area_resolver(conn, neg, nombre):
    """Id del area (get-or-create, insensitive). None si vacio."""
    nombre = (nombre or '').strip()
    if not nombre:
        return None
    r = conn.execute(
        "SELECT id FROM nomina_areas WHERE negocio_id = %s AND LOWER(nombre) = LOWER(%s)",
        (neg, nombre)).fetchone()
    if r:
        return r['id']
    r = conn.execute(
        "INSERT INTO nomina_areas (negocio_id, nombre) VALUES (%s, %s)"
        " ON CONFLICT (negocio_id, nombre) DO NOTHING RETURNING id",
        (neg, nombre)).fetchone()
    if r:
        return r['id']
    r = conn.execute(
        "SELECT id FROM nomina_areas WHERE negocio_id = %s AND nombre = %s",
        (neg, nombre)).fetchone()
    return r['id'] if r else None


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
        anios = _anios_programados(conn)
        return jsonify({'ok': True, 'anio': anio or 'vigentes',
                        'parametros': _params_dict(conn, anio),
                        'actualizacion': _ultima_actualizacion(conn, anio),
                        'programado': True if anio is None else anio in anios,
                        'anios': anios})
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
    if 'modo_valor_hora' in cambios and cambios['modo_valor_hora'] not in ('semanal_433', 'diaria_30'):
        return jsonify({'ok': False, 'error': 'modo_valor_hora invalido'}), 400
    if 'horas_dia_valor' in cambios:
        try:
            _hd = float(cambios['horas_dia_valor'])
        except (TypeError, ValueError):
            _hd = -1
        if _hd < 2 or _hd > 7:
            return jsonify({'ok': False, 'error': 'horas_dia_valor 2..7'}), 400
    if 'arl_nivel_default' in cambios and str(cambios['arl_nivel_default']) not in ('1', '2', '3', '4', '5'):
        return jsonify({'ok': False, 'error': 'arl_nivel_default 1..5'}), 400
    for _fc, _lo, _hi in (('fsp_pct', 0, 10), ('fsp_base_smlmv', 1, 25)):
        if _fc in cambios:
            try:
                _fv = float(cambios[_fc])
            except (TypeError, ValueError):
                _fv = -1
            if _fv < _lo or _fv > _hi:
                return jsonify({'ok': False, 'error': '%s %s..%s' % (_fc, _lo, _hi)}), 400
    for _rc in ('rec_nocturno_pct', 'rec_ext_diurna_pct', 'rec_ext_nocturna_pct', 'rec_dominical_pct'):
        if _rc in cambios:
            try:
                _rv = float(cambios[_rc])
            except (TypeError, ValueError):
                _rv = -1
            if _rv < 0 or _rv > 500:
                return jsonify({'ok': False, 'error': '%s 0..500' % _rc}), 400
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
        terc = _tercero_sesion(conn)
        for clave, valor in cambios.items():
            if anio is None:
                conn.execute(
                    "INSERT INTO nomina_parametros (clave, valor, actualizado_por,"
                    " updated_at) VALUES (%s, %s, %s, NOW())"
                    " ON CONFLICT (clave) DO UPDATE SET valor = EXCLUDED.valor,"
                    " actualizado_por = EXCLUDED.actualizado_por,"
                    " updated_at = NOW()",
                    (clave, str(valor), terc))
            conn.execute(
                "INSERT INTO nomina_parametros_anuales (anio, clave, valor,"
                " actualizado_por, updated_at)"
                " VALUES (%s, %s, %s, %s, NOW())"
                " ON CONFLICT (anio, clave) DO UPDATE SET valor = EXCLUDED.valor,"
                " actualizado_por = EXCLUDED.actualizado_por,"
                " updated_at = NOW()",
                (anio or hoy, clave, str(valor), terc))
        conn.commit()
        return jsonify({'ok': True, 'anio': anio or 'vigentes',
                        'parametros': _params_dict(conn, anio),
                        'actualizacion': _ultima_actualizacion(conn, anio)})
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
        if src not in _anios_programados(conn):
            return jsonify({'ok': False, 'error': 'anio origen sin programar'}), 400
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


@bp.route('/api/nomina/areas', methods=['GET'])
def api_nomina_areas_listar():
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
        cond, vals = ('WHERE negocio_id = %s', [neg]) if neg is not None else ('', [])
        rows = conn.execute(
            "SELECT id, nombre FROM nomina_areas " + cond + " ORDER BY nombre",
            tuple(vals)).fetchall() or []
        return jsonify({'ok': True, 'areas': [
            {'id': r['id'], 'nombre': r['nombre']} for r in rows]})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/nomina/areas', methods=['POST'])
def api_nomina_areas_crear():
    fallo = _sin_login()
    if fallo:
        return fallo
    data = request.get_json(silent=True) or {}
    nombre = (data.get('nombre') or '').strip()
    if not nombre:
        return jsonify({'ok': False, 'error': 'nombre requerido'}), 400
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
        r = conn.execute(
            "SELECT id, nombre FROM nomina_areas WHERE negocio_id = %s"
            " AND LOWER(nombre) = LOWER(%s)", (neg, nombre)).fetchone()
        if r:
            return jsonify({'ok': True, 'area': {'id': r['id'], 'nombre': r['nombre']},
                            'creada': False})
        aid = _area_resolver(conn, neg, nombre)
        conn.commit()
        return jsonify({'ok': True, 'area': {'id': aid, 'nombre': nombre}, 'creada': True})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/nomina/areas/<int:aid>', methods=['DELETE'])
def api_nomina_areas_eliminar(aid):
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
        cond, vals = ('AND negocio_id = %s', [aid, neg]) if neg is not None else ('', [aid])
        r = conn.execute(
            "SELECT id, nombre FROM nomina_areas WHERE id = %s " + cond, tuple(vals)).fetchone()
        if not r:
            return jsonify({'ok': False, 'error': 'area inexistente'}), 404
        n = conn.execute(
            "SELECT COUNT(*) AS n FROM nomina_empleados WHERE area_id = %s",
            (aid,)).fetchone()
        if n and n['n']:
            return jsonify({'ok': False, 'error': 'area con trabajadores'}), 409
        conn.execute("DELETE FROM nomina_areas WHERE id = %s", (aid,))
        conn.commit()
        return jsonify({'ok': True, 'eliminada': r['id']})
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
            " e.auxilio_transporte, e.activo, e.semana_empieza_dia,"
            " e.area_id, ar.nombre AS area_nom,"
            " e.eps_id, e.afp_id, e.arl_id, e.caja_id, e.fondo_cesantias_id,"
            " t1.nombre AS eps_nom, t2.nombre AS afp_nom, t3.nombre AS arl_nom,"
            " t4.nombre AS caja_nom, t5.nombre AS fondo_nom"
            " FROM nomina_empleados e JOIN terceros t ON t.id = e.tercero_id "
            " LEFT JOIN nomina_areas ar ON ar.id = e.area_id"
            " LEFT JOIN terceros t1 ON t1.id = e.eps_id"
            " LEFT JOIN terceros t2 ON t2.id = e.afp_id"
            " LEFT JOIN terceros t3 ON t3.id = e.arl_id"
            " LEFT JOIN terceros t4 ON t4.id = e.caja_id"
            " LEFT JOIN terceros t5 ON t5.id = e.fondo_cesantias_id "
            + cond + " ORDER BY t.nombre", tuple(vals)).fetchall() or []
        return jsonify({'ok': True, 'empleados': [
            {'id': r['id'], 'tercero_id': r['tercero_id'], 'nombre': r['nombre'],
             'salario_base': float(r['salario_base'] or 0),
             'auxilio_transporte': float(r['auxilio_transporte'] or 0),
             'activo': bool(r['activo']),
             'semana_empieza_dia': r['semana_empieza_dia'],
             'area': ({'id': r['area_id'], 'nombre': r['area_nom']}
                      if r['area_id'] else None),
             'entidades': {k: ({'id': r[c], 'nombre': r[n]} if r[c] else None)
                          for k, c, n in (('eps', 'eps_id', 'eps_nom'), ('afp', 'afp_id', 'afp_nom'),
                                          ('arl', 'arl_id', 'arl_nom'), ('caja', 'caja_id', 'caja_nom'),
                                          ('fondo', 'fondo_cesantias_id', 'fondo_nom'))}} for r in rows]})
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
        ent = {}
        for _col in ('eps_id', 'afp_id', 'arl_id', 'caja_id', 'fondo_cesantias_id'):
            _v = data.get(_col)
            if _v in (None, ''):
                ent[_col] = None
            else:
                ent[_col] = _tercero_existe(conn, _v)
                if not ent[_col]:
                    return jsonify({'ok': False, 'error': 'entidad invalida: %s' % _col}), 400
        area_id = None
        if data.get('area_nombre') not in (None, ''):
            area_id = _area_buscar(conn, neg, data.get('area_nombre'))
            if not area_id:
                return jsonify({'ok': False,
                                'error': 'area inexistente (créala con + Nueva)'}), 400
        elif data.get('area_id') not in (None, ''):
            try:
                _aid = int(data.get('area_id'))
            except (TypeError, ValueError):
                _aid = None
            if _aid:
                _ar = conn.execute(
                    "SELECT id FROM nomina_areas WHERE id = %s AND negocio_id = %s",
                    (_aid, neg)).fetchone()
                if not _ar:
                    return jsonify({'ok': False, 'error': 'area invalida'}), 400
                area_id = _ar['id']
        row = conn.execute(
            "INSERT INTO nomina_empleados (tercero_id, negocio_id, salario_base,"
            " auxilio_transporte, semana_empieza_dia, area_id,"
            " eps_id, afp_id, arl_id, caja_id, fondo_cesantias_id)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " ON CONFLICT (negocio_id, tercero_id) DO UPDATE SET salario_base = EXCLUDED.salario_base,"
            " auxilio_transporte = EXCLUDED.auxilio_transporte,"
            " semana_empieza_dia = EXCLUDED.semana_empieza_dia, activo = TRUE,"
            " area_id = EXCLUDED.area_id,"
            " eps_id = EXCLUDED.eps_id, afp_id = EXCLUDED.afp_id, arl_id = EXCLUDED.arl_id,"
            " caja_id = EXCLUDED.caja_id, fondo_cesantias_id = EXCLUDED.fondo_cesantias_id"
            " RETURNING id, tercero_id, salario_base, auxilio_transporte, activo,"
            " semana_empieza_dia, area_id,"
            " eps_id, afp_id, arl_id, caja_id, fondo_cesantias_id",
            (tid, neg, sal, aux, dia, area_id, ent['eps_id'], ent['afp_id'], ent['arl_id'],
             ent['caja_id'], ent['fondo_cesantias_id'])).fetchone()
        conn.commit()
        return jsonify({'ok': True, 'empleado': {
            'id': row['id'], 'tercero_id': row['tercero_id'],
            'salario_base': float(row['salario_base'] or 0),
            'auxilio_transporte': float(row['auxilio_transporte'] or 0),
            'activo': bool(row['activo']),
            'semana_empieza_dia': row['semana_empieza_dia'],
            'area_id': row['area_id'],
            'entidades': {k: row[c] for k, c in (('eps', 'eps_id'), ('afp', 'afp_id'),
                          ('arl', 'arl_id'), ('caja', 'caja_id'), ('fondo', 'fondo_cesantias_id'))}}})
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
            " FILTER (WHERE a.salida IS NOT NULL), 0) AS horas,"
            " MAX(ar.nombre) AS area_nom"
            " FROM nomina_asistencia a JOIN terceros t ON t.id = a.tercero_id "
            " LEFT JOIN nomina_empleados e ON e.tercero_id = a.tercero_id"
            " AND e.negocio_id = a.negocio_id"
            " LEFT JOIN nomina_areas ar ON ar.id = e.area_id "
            + cond + " GROUP BY a.tercero_id, t.nombre ORDER BY t.nombre",
            tuple(vals)).fetchall() or []
        return jsonify({'ok': True, 'resumen': [
            {'tercero_id': r['tercero_id'], 'nombre': r['nombre'],
             'registros': int(r['registros']),
             'horas': round(float(r['horas'] or 0), 2),
             'area': r['area_nom']} for r in rows]})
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
            "SELECT l.id, l.desde, l.hasta, l.liquidador_usuario_id, l.comprobantes,"
            " COUNT(h.id) AS lineas, COALESCE(SUM(h.cantidad), 0) AS horas"
            " FROM nomina_liquidaciones l"
            " LEFT JOIN nomina_liquidacion_horas h ON h.liquidacion_id = l.id "
            + cond + " GROUP BY l.id ORDER BY l.id DESC LIMIT 100", tuple(vals)).fetchall() or []
        return jsonify({'ok': True, 'liquidaciones': [
            {'id': r['id'], 'desde': r['desde'].isoformat(),
             'hasta': r['hasta'].isoformat(),
             'liquidador_usuario_id': r['liquidador_usuario_id'],
             'lineas': int(r['lineas']), 'horas': float(r['horas'] or 0),
             'contabilizada': bool(r['comprobantes'] if isinstance(r, dict) else False)}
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
        rows = conn.execute(
            "SELECT m.rubro, m.cuenta_gasto_id, g.codigo AS g_cod, g.nombre AS g_nom,"
            " m.cuenta_cxp_id, c.codigo AS c_cod, c.nombre AS c_nom,"
            " m.tercero_id, t.nombre AS t_nom,"
            " m.tercero_gasto_id, tg.nombre AS tg_nom FROM nomina_mapeo m"
            " LEFT JOIN cuentas_puc g ON g.id = m.cuenta_gasto_id"
            " LEFT JOIN cuentas_puc c ON c.id = m.cuenta_cxp_id"
            " LEFT JOIN terceros t ON t.id = m.tercero_id"
            " LEFT JOIN terceros tg ON tg.id = m.tercero_gasto_id"
            " WHERE m.negocio_id = %s", (neg,)).fetchall() or []
        mapeo = {}
        for r in rows:
            cell = {}
            if r['cuenta_gasto_id']:
                cell['gasto'] = {'id': r['cuenta_gasto_id'], 'codigo': r['g_cod'], 'nombre': r['g_nom']}
            if r['cuenta_cxp_id']:
                cell['cxp'] = {'id': r['cuenta_cxp_id'], 'codigo': r['c_cod'], 'nombre': r['c_nom']}
            if r['tercero_id']:
                cell['tercero'] = {'id': r['tercero_id'], 'nombre': r['t_nom']}
            if r['tercero_gasto_id']:
                cell['tercero_gasto'] = {'id': r['tercero_gasto_id'], 'nombre': r['tg_nom']}
            mapeo[r['rubro']] = cell
        ovs = conn.execute(
            "SELECT o.area_id, o.rubro, o.cuenta_gasto_id,"
            " g.codigo AS g_cod, g.nombre AS g_nom FROM nomina_mapeo_areas o"
            " JOIN cuentas_puc g ON g.id = o.cuenta_gasto_id"
            " JOIN nomina_areas a ON a.id = o.area_id"
            " WHERE a.negocio_id = %s", (neg,)).fetchall() or []
        areas_ov = {}
        for r in ovs:
            areas_ov.setdefault(r['area_id'], {})[r['rubro']] = {
                'gasto': {'id': r['cuenta_gasto_id'], 'codigo': r['g_cod'],
                          'nombre': r['g_nom']}}
        return jsonify({'ok': True,
                        'mapeo': mapeo,
                        'areas_ov': areas_ov,
                        'rubros': [{'codigo': c, 'nombre': n, 'grupo': g} for c, n, g in RUBROS_NOMINA]})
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
        pp = _cuenta_puc(conn, data.get('por_pagar_id'))
        if not pp:
            return jsonify({'ok': False, 'error': 'cuenta nomina por pagar invalida'}), 400
        entr = data.get('rubros') or {}
        filas = {}
        for cod, _nom, _grp in RUBROS_NOMINA:
            r = entr.get(cod) or {}
            if isinstance(r, int):
                r = {'gasto_id': r}
            g = _cuenta_puc(conn, r.get('gasto_id'))
            if not g:
                return jsonify({'ok': False, 'error': 'cuenta gasto invalida: %s' % cod}), 400
            cx = _cuenta_puc(conn, r.get('cxp_id')) if r.get('cxp_id') else None
            if r.get('cxp_id') and not cx:
                return jsonify({'ok': False, 'error': 'cuenta cxp invalida: %s' % cod}), 400
            tid = None
            if r.get('tercero_id'):
                tid = _tercero_existe(conn, r.get('tercero_id'))
                if not tid:
                    return jsonify({'ok': False, 'error': 'tercero invalido: %s' % cod}), 400
            tgd = None
            if r.get('tercero_gasto_id'):
                tgd = _tercero_existe(conn, r.get('tercero_gasto_id'))
                if not tgd:
                    return jsonify({'ok': False, 'error': 'tercero gasto invalido: %s' % cod}), 400
            filas[cod] = (g['id'], cx['id'] if cx else pp['id'], tid, tgd)
        for cod, (g_id, cx_id, tid, tgd) in filas.items():
            conn.execute(
                "INSERT INTO nomina_mapeo (negocio_id, rubro, cuenta_gasto_id, cuenta_cxp_id,"
                " tercero_id, tercero_gasto_id)"
                " VALUES (%s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (negocio_id, rubro) DO UPDATE SET cuenta_gasto_id = EXCLUDED.cuenta_gasto_id,"
                " cuenta_cxp_id = EXCLUDED.cuenta_cxp_id, tercero_id = EXCLUDED.tercero_id,"
                " tercero_gasto_id = EXCLUDED.tercero_gasto_id",
                (neg, cod, g_id, cx_id, tid, tgd))
        areas_ov = data.get('areas_ov') or {}
        nok, aerr = _areas_ov_guardar(conn, neg, areas_ov)
        if aerr:
            return jsonify({'ok': False, 'error': aerr}), 400
        conn.commit()
        return jsonify({'ok': True, 'rubros': len(filas), 'areas': nok})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def _areas_ov_guardar(conn, neg, areas_ov):
    """Guarda overrides gasto por area. (n_areas, None) o (0, error)."""
    for aid_raw, rubs in (areas_ov or {}).items():
        try:
            aid = int(aid_raw)
        except (TypeError, ValueError):
            return 0, 'area invalida'
        ar = conn.execute(
            "SELECT id FROM nomina_areas WHERE id = %s AND negocio_id = %s",
            (aid, neg)).fetchone()
        if not ar:
            return 0, 'area invalida'
        for cod, g_id in (rubs or {}).items():
            if cod not in RUBRO_NOMBRES:
                return 0, 'rubro invalido: %s' % cod
            if g_id in (None, ''):
                conn.execute(
                    "DELETE FROM nomina_mapeo_areas WHERE area_id = %s AND rubro = %s",
                    (aid, cod))
                continue
            g = _cuenta_puc(conn, g_id)
            if not g:
                return 0, 'cuenta gasto area invalida: %s' % cod
            conn.execute(
                "INSERT INTO nomina_mapeo_areas (area_id, rubro, cuenta_gasto_id)"
                " VALUES (%s, %s, %s)"
                " ON CONFLICT (area_id, rubro) DO UPDATE SET"
                " cuenta_gasto_id = EXCLUDED.cuenta_gasto_id",
                (aid, cod, g['id']))
    return len(areas_ov or {}), None


@bp.route('/api/nomina/mapeo/areas', methods=['POST'])
def api_nomina_mapeo_areas_post():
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
        nok, aerr = _areas_ov_guardar(conn, neg, data.get('areas_ov') or {})
        if aerr:
            return jsonify({'ok': False, 'error': aerr}), 400
        conn.commit()
        return jsonify({'ok': True, 'areas': nok})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/nomina/mapeo/efectivo', methods=['GET'])
def api_nomina_mapeo_efectivo():
    """Mapeo efectivo de un trabajador: gasto (area > global), CxP y terceros
    resueltos + alertas de entidad faltante."""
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
        tid = _tercero_existe(conn, request.args.get('tercero_id'))
        if not tid:
            return jsonify({'ok': False, 'error': 'trabajador inexistente'}), 400
        emp = conn.execute(
            "SELECT e.area_id, a.nombre AS area_nom, t.nombre FROM nomina_empleados e"
            " JOIN terceros t ON t.id = e.tercero_id"
            " LEFT JOIN nomina_areas a ON a.id = e.area_id"
            " WHERE e.tercero_id = %s AND e.negocio_id = %s",
            (tid, neg)).fetchone()
        if not emp:
            return jsonify({'ok': False, 'error': 'no es empleado del negocio'}), 400
        mrows = conn.execute(
            "SELECT m.rubro, m.cuenta_gasto_id, g.codigo AS g_cod, g.nombre AS g_nom,"
            " m.cuenta_cxp_id, c.codigo AS c_cod, c.nombre AS c_nom,"
            " m.tercero_id, t.nombre AS t_nom,"
            " m.tercero_gasto_id, tg.nombre AS tg_nom FROM nomina_mapeo m"
            " LEFT JOIN cuentas_puc g ON g.id = m.cuenta_gasto_id"
            " LEFT JOIN cuentas_puc c ON c.id = m.cuenta_cxp_id"
            " LEFT JOIN terceros t ON t.id = m.tercero_id"
            " LEFT JOIN terceros tg ON tg.id = m.tercero_gasto_id"
            " WHERE m.negocio_id = %s", (neg,)).fetchall() or []
        mmap = {r['rubro']: r for r in mrows}
        ov = {}
        if emp['area_id']:
            orows = conn.execute(
                "SELECT o.rubro, o.cuenta_gasto_id, g.codigo AS g_cod, g.nombre AS g_nom"
                " FROM nomina_mapeo_areas o JOIN cuentas_puc g ON g.id = o.cuenta_gasto_id"
                " WHERE o.area_id = %s", (emp['area_id'],)).fetchall() or []
            ov = {r['rubro']: r for r in orows}
        tents = {}
        if mmap:
            cols = sorted({RUBRO_ENTIDAD[r] for r in mmap if r in RUBRO_ENTIDAD})
            if cols:
                erow = conn.execute(
                    "SELECT %s FROM nomina_empleados WHERE tercero_id = %%s AND negocio_id = %%s"
                    % ', '.join(cols), (tid, neg)).fetchone() or {}
                ids = sorted({erow[c] for c in cols if erow.get(c)})
                if ids:
                    trows = conn.execute(
                        "SELECT id, nombre FROM terceros WHERE id = ANY(%s)",
                        (ids,)).fetchall() or []
                    tents = {r['id']: r['nombre'] for r in trows}
        filas = []
        for cod, nom, grp in RUBROS_NOMINA:
            m = mmap.get(cod)
            if not m or not m['cuenta_gasto_id']:
                filas.append({'rubro': cod, 'nombre': nom, 'grupo': grp,
                              'falta': 'mapeo'})
                continue
            o = ov.get(cod)
            tg = _tercero_rubro(conn, neg, tid, cod,
                                m['tercero_id']) if cod in _RUBROS_FONDO else tid
            if tg and tg != tid:
                if tg == m['tercero_id']:
                    fuente, tnom = 'mapeo', m['t_nom']
                else:
                    fuente, tnom = 'empleado', tents.get(tg)
            elif tg == tid:
                fuente, tnom = 'trabajador', emp['nombre']
            else:
                fuente, tnom = None, None
            filas.append({
                'rubro': cod, 'nombre': nom, 'grupo': grp,
                'gasto': {'id': (o['cuenta_gasto_id'] if o else m['cuenta_gasto_id']),
                          'codigo': (o['g_cod'] if o else m['g_cod']),
                          'nombre': (o['g_nom'] if o else m['g_nom']),
                          'de_area': bool(o)},
                'cxp': ({'id': m['cuenta_cxp_id'], 'codigo': m['c_cod'],
                         'nombre': m['c_nom']} if m['cuenta_cxp_id'] else None),
                'tercero_gasto': ({'id': m['tercero_gasto_id'], 'nombre': m['tg_nom']}
                                  if m['tercero_gasto_id']
                                  else {'id': tid, 'nombre': emp['nombre']}),
                'tercero_cxp': ({'id': tg, 'nombre': tnom} if tg else None),
                'fuente_cxp': fuente,
                'falta': ('entidad' if cod in _RUBROS_FONDO and not tg else None),
            })
        return jsonify({'ok': True,
                        'trabajador': {'id': tid, 'nombre': emp['nombre'],
                                       'area': ({'id': emp['area_id'],
                                                 'nombre': emp['area_nom']}
                                                if emp['area_id'] else None)},
                        'filas': filas})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# Reservados slice contabilizar: sync mapeo -> params/lineas del doc elegido
# en liquidacion (_param_upsert, _param_modulo_conflicto, _lineas_nomina_limpiar
# se usan alla; el documento NO se elige en esta pantalla).
# ------------------------------------------------- valorizacion (slice9)
def _valor_hora(salario, params):
    """(vh, detalle). semanal_433: salario/(4.33*hsem); diaria_30: salario/30/hdia."""
    modo = params.get('modo_valor_hora') or 'semanal_433'
    if modo == 'diaria_30':
        hd = _num(params.get('horas_dia_valor'), 5) or 5
        hd = min(7.0, max(2.0, hd))
        return salario / 30.0 / hd, {'modo': modo, 'horas_dia': hd}
    hs = _num(params.get('horas_semana_ordinarias'), 42) or 42
    hm = 4.33 * hs
    return salario / hm, {'modo': modo, 'horas_mes': round(hm, 2)}


def _es_nocturna(fh, h_desde=19, h_hasta=6):
    try:
        h = fh.hour if hasattr(fh, 'hour') else int(str(fh)[11:13])
    except (TypeError, ValueError):
        return False
    if h_desde <= h_hasta:
        return h_desde <= h < h_hasta
    return h >= h_desde or h < h_hasta


def _descanso_rango(d1, d2, empieza=0):
    from datetime import timedelta
    rest = (empieza - 1) % 7
    a = d1.date() if hasattr(d1, 'date') else d1
    b = d2.date() if hasattr(d2, 'date') else d2
    out, cur = [], a
    while cur <= b:
        if cur.weekday() == rest:
            out.append(cur)
        cur += timedelta(days=1)
    return out


def _auxilio_periodo(conn, neg, tid, d1, d2, params):
    """Auxilio del rango [d1,d2] (mismo nucleo que /api/nomina/auxilio)."""
    emp = conn.execute(
        "SELECT salario_base, auxilio_transporte, semana_empieza_dia FROM nomina_empleados"
        " WHERE tercero_id = %s" + (" AND negocio_id = %s" if neg is not None else ""),
        ((tid,) + ((neg,) if neg is not None else ()))).fetchone()
    if not emp:
        return 0.0
    auxilio = _num(emp['auxilio_transporte']) or _num(params.get('auxilio_transporte'))
    minimo = _num(params.get('salario_minimo'))
    tope_apl = _num(params.get('tope_auxilio')) or 2 * minimo
    if float(emp['salario_base'] or 0) > tope_apl:
        return 0.0
    dia = ((emp['semana_empieza_dia']) or params.get('semana_empieza_dia') or 'LUN').strip().upper()
    empieza = DIAS_SEMANA.get(dia, 0)
    try:
        tope = float(params.get('horas_semana_ordinarias', 42))
    except (TypeError, ValueError):
        tope = 42.0
    s1 = d1.isoformat() if hasattr(d1, 'isoformat') else str(d1)
    s2 = d2.isoformat() if hasattr(d2, 'isoformat') else str(d2)
    cond = " AND negocio_id = %s" if neg is not None else ""
    par = (tid, s1, s2) + ((neg,) if neg is not None else ())
    rows = conn.execute(
        "SELECT entrada, salida FROM nomina_asistencia"
        " WHERE tercero_id = %s AND entrada >= %s AND entrada <= %s" + cond, par).fetchall() or []
    hrows = conn.execute(
        "SELECT fecha_hora FROM nomina_horas"
        " WHERE tercero_id = %s AND fecha_hora >= %s AND fecha_hora <= %s" + cond, par).fetchall() or []
    sem, dias = {}, set()
    for r in rows:
        ini, fin = r['entrada'], r['salida']
        if not ini:
            continue
        dias.add(ini.date() if hasattr(ini, 'date') else ini)
        if fin and fin > ini:
            key = inicio_semana(ini.date(), empieza)
            sem[key] = sem.get(key, 0.0) + (fin - ini).total_seconds() / 3600.0
    for r in hrows:
        f = r['fecha_hora']
        if f:
            dias.add(f.date() if hasattr(f, 'date') else f)
    modo = params.get('modo_auxilio') or 'completo_42'
    a = d1 if hasattr(d1, 'date') else datetime.fromisoformat(str(d1))
    b = d2 if hasattr(d2, 'date') else datetime.fromisoformat(str(d2))
    descanso = set(_descanso_rango(a, b, empieza))
    union = dias | descanso
    ndias = len(union) if modo == 'proporcional_descanso' else len(dias)
    valor, _det = liquidar_auxilio(modo, auxilio, {k.isoformat(): v for k, v in sem.items()}, ndias, tope)
    return valor


def _valorizar_empleado(conn, neg, tid, liq_id, d1, d2, params):
    """Devengado + cargas por rubro. None si no es empleado del negocio."""
    emp = conn.execute(
        "SELECT salario_base FROM nomina_empleados WHERE tercero_id = %s"
        + (" AND negocio_id = %s" if neg is not None else ""),
        ((tid,) + ((neg,) if neg is not None else ()))).fetchone()
    if not emp:
        return None
    salario = float(emp['salario_base'] or 0)
    vh, vhdet = _valor_hora(salario, params)
    rows = conn.execute(
        "SELECT tipologia, cantidad, fecha_hora FROM nomina_liquidacion_horas"
        " WHERE liquidacion_id = %s AND tercero_id = %s", (liq_id, tid)).fetchall() or []
    try:
        hd = int(params.get('hora_nocturna_desde', 19))
        hh = int(params.get('hora_nocturna_hasta', 6))
    except (TypeError, ValueError):
        hd, hh = 19, 6
    h_ord = h_noct = h_fest = ext_d = ext_n = 0.0
    for r in rows:
        c = float(r['cantidad'] or 0)
        tip = (r['tipologia'] or '').strip().upper()
        if tip == 'ORD':
            h_ord += c
        elif tip == 'NOCT':
            h_noct += c
        elif tip == 'FEST':
            h_fest += c
        elif tip == 'REC':
            if _es_nocturna(r['fecha_hora'], hd, hh):
                ext_n += c
            else:
                ext_d += c
    rn = _num(params.get('rec_nocturno_pct'), 35)
    ed = _num(params.get('rec_ext_diurna_pct'), 25)
    en = _num(params.get('rec_ext_nocturna_pct'), 75)
    dg = _num(params.get('rec_dominical_pct'), 75)
    v_ord = vh * (h_ord + h_noct + h_fest)
    v_rec = vh * (rn / 100.0) * h_noct
    v_dom = vh * (dg / 100.0) * h_fest
    v_ext = vh * (1 + ed / 100.0) * ext_d + vh * (1 + en / 100.0) * ext_n
    v_aux = _auxilio_periodo(conn, neg, tid, d1, d2, params)
    ibc = v_ord + v_ext + v_rec + v_dom
    base_prest = ibc + v_aux
    niv = str(params.get('arl_nivel_default') or '1').strip()
    if niv not in ('1', '2', '3', '4', '5'):
        niv = '1'
    v = {
        'sal_ordinario': v_ord,
        'hextras': v_ext,
        'rec_nocturno': v_rec,
        'dom_festivos': v_dom,
        'aux_transporte': v_aux,
        'ss_salud': ibc * _num(params.get('salud_empleador_pct'), 8.5) / 100.0,
        'ss_pension': ibc * _num(params.get('pension_empleador_pct'), 12.0) / 100.0,
        'ss_arl': ibc * _num(params.get('arl_nivel_%s_pct' % niv), 0.522) / 100.0,
        'pres_cesantias': base_prest * _num(params.get('cesantias_pct'), 8.33) / 100.0,
        'pres_prima': base_prest * _num(params.get('prima_pct'), 8.33) / 100.0,
        'pres_vacaciones': salario * _num(params.get('vacaciones_pct'), 4.17) / 100.0,
    }
    v['pres_intereses'] = v['pres_cesantias'] * 0.01
    v['paraf_caja'] = ibc * 0.04
    v['paraf_sena'] = ibc * 0.02
    v['paraf_icbf'] = ibc * 0.03
    v['ded_salud'] = ibc * _num(params.get('salud_empleado_pct'), 4.0) / 100.0
    v['ded_pension'] = ibc * _num(params.get('pension_empleado_pct'), 4.0) / 100.0
    _fsp_on = ibc > _num(params.get('fsp_base_smlmv'), 4) * _num(params.get('salario_minimo'))
    v['ded_fsp'] = ibc * _num(params.get('fsp_pct'), 1.0) / 100.0 if _fsp_on else 0.0
    v['total_nomina'] = v_ord + v_ext + v_rec + v_dom + v_aux
    out = {k: round(x, 2) for k, x in v.items()}
    out['_detalle'] = {'valor_hora': round(vh, 2), 'ibc': round(ibc, 2),
                       'horas': {'ORD': h_ord, 'NOCT': h_noct, 'FEST': h_fest,
                                 'EXT_D': ext_d, 'EXT_N': ext_n},
                       'modo_vh': vhdet}
    return out


@bp.route('/api/nomina/liquidaciones/<int:lid>/valorizar', methods=['POST'])
def api_nomina_valorizar(lid):
    fallo = _sin_login()
    if fallo:
        return fallo
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        liq = conn.execute(
            "SELECT id, desde, hasta, negocio_id FROM nomina_liquidaciones WHERE id = %s",
            (lid,)).fetchone()
        if not liq:
            return jsonify({'ok': False, 'error': 'liquidacion inexistente'}), 404
        neg, err = _resolver_negocio(conn, liq['negocio_id'])
        if err:
            return err
        anio = liq['desde'].year if hasattr(liq['desde'], 'year') else None
        params = _params_dict(conn, anio) if anio else _params_dict(conn)
        tids = conn.execute(
            "SELECT DISTINCT tercero_id FROM nomina_liquidacion_horas WHERE liquidacion_id = %s",
            (lid,)).fetchall() or []
        if not tids:
            return jsonify({'ok': False, 'error': 'liquidacion sin lineas'}), 400
        conn.execute("DELETE FROM nomina_liquidacion_valores WHERE liquidacion_id = %s", (lid,))
        n, omit, tot = 0, [], 0.0
        for t in tids:
            tid = t['tercero_id']
            vals = _valorizar_empleado(conn, neg if neg is not None else liq['negocio_id'],
                                       tid, lid, liq['desde'], liq['hasta'], params)
            if vals is None:
                omit.append(tid)
                continue
            for rub, val in vals.items():
                if rub.startswith('_'):
                    continue
                conn.execute(
                    "INSERT INTO nomina_liquidacion_valores (liquidacion_id, tercero_id, rubro, valor)"
                    " VALUES (%s, %s, %s, %s)", (lid, tid, rub, val))
            n += 1
            tot += vals.get('total_nomina', 0)
        conn.commit()
        return jsonify({'ok': True, 'liquidacion_id': lid, 'empleados': n,
                        'omitidos': omit, 'total': round(tot, 2)})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/nomina/liquidaciones/<int:lid>/valores', methods=['GET'])
def api_nomina_valores(lid):
    fallo = _sin_login()
    if fallo:
        return fallo
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        liq = conn.execute(
            "SELECT id, negocio_id, comprobantes FROM nomina_liquidaciones WHERE id = %s", (lid,)).fetchone()
        if not liq:
            return jsonify({'ok': False, 'error': 'liquidacion inexistente'}), 404
        _neg, err = _resolver_negocio(conn, liq['negocio_id'])
        if err:
            return err
        rows = conn.execute(
            "SELECT v.tercero_id, t.nombre, v.rubro, v.valor FROM nomina_liquidacion_valores v"
            " JOIN terceros t ON t.id = v.tercero_id WHERE v.liquidacion_id = %s"
            " ORDER BY t.nombre, v.rubro", (lid,)).fetchall() or []
        arows = conn.execute(
            "SELECT e.tercero_id, ar.nombre FROM nomina_empleados e"
            " LEFT JOIN nomina_areas ar ON ar.id = e.area_id"
            " WHERE e.negocio_id = %s", (liq['negocio_id'],)).fetchall() or []
        areas = {r['tercero_id']: r['nombre'] for r in arows}
        emp = {}
        for r in rows:
            e = emp.setdefault(r['tercero_id'], {'tercero_id': r['tercero_id'],
                                                 'nombre': r['nombre'], 'rubros': {},
                                                 'total': 0.0,
                                                 'area': areas.get(r['tercero_id'])})
            e['rubros'][r['rubro']] = float(r['valor'])
        _DEV = ('sal_ordinario', 'hextras', 'rec_nocturno', 'dom_festivos', 'aux_transporte')
        _DED = ('ded_salud', 'ded_pension', 'ded_fsp')
        for e in emp.values():
            rb = e['rubros']
            e['devengado'] = round(sum(rb.get(k, 0) for k in _DEV), 2)
            e['deducciones'] = round(sum(rb.get(k, 0) for k in _DED), 2)
            e['neto'] = round(e['devengado'] - e['deducciones'], 2)
            e['total'] = round(sum(v for k, v in rb.items() if k != 'total_nomina'), 2)
        _comps = liq['comprobantes'] or []
        if isinstance(_comps, str):
            try:
                _comps = json.loads(_comps)
            except ValueError:
                _comps = []
        return jsonify({'ok': True, 'liquidacion_id': lid, 'empleados': list(emp.values()),
                        'comprobantes': _comps})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()
# ------------------------------------------------- contabilizar (slice10)
def _doc_nomina_asegurar(conn, neg, tid=None):
    """(doc, None) doc mov-nomina elegido/predeterminado; crea CAU_NOM si no hay."""
    if tid:
        d = _tipo_doc_negocio(conn, neg, tid)
        if not d:
            return None, 'documento invalido'
        if d['tipo_movimiento'] != 'nomina':
            return None, 'documento no es de nomina'
        return d, None
    d = conn.execute(
        "SELECT id, codigo, nombre, tipo_movimiento FROM tipos_documento_negocio"
        " WHERE negocio_id = %s AND tipo_movimiento = 'nomina' AND activo = TRUE"
        " ORDER BY predeterminado DESC, id LIMIT 1", (neg,)).fetchone()
    if d:
        return d, None
    return conn.execute(
        "INSERT INTO tipos_documento_negocio (negocio_id, codigo, nombre, tipo_movimiento,"
        " predeterminado, activo) VALUES (%s, 'CAU_NOM', 'Causacion nomina', 'nomina', TRUE, TRUE)"
        " ON CONFLICT (negocio_id, codigo) DO UPDATE SET activo = TRUE, tipo_movimiento = 'nomina'"
        " RETURNING id, codigo, nombre, tipo_movimiento", (neg,)).fetchone(), None


def _tercero_rubro(conn, nb, tid, rubro, map_tercero):
    """Entidad del rubro: empleado > mapeo > trabajador (solo rubros worker)."""
    col = RUBRO_ENTIDAD.get(rubro)
    if col:
        emp = conn.execute(
            "SELECT %s AS ent FROM nomina_empleados WHERE tercero_id = %%s AND negocio_id = %%s" % col,
            (tid, nb)).fetchone()
        if emp and emp['ent']:
            return emp['ent']
        return map_tercero or None
    if rubro == 'ded_fsp':
        return map_tercero or None
    return tid


def _mapeo_sync_param(conn, neg, tipo_doc_id, mmap):
    """(pid, None) volcado mapeo -> param del doc (reemplazo quirurgico nomina)."""
    pid = _param_upsert(conn, neg, tipo_doc_id, 'Mapeo nomina - causacion')
    otro = _param_modulo_conflicto(conn, pid)
    if otro:
        return None, "el documento ya usa modulo '%s'" % otro['modulo']
    _lineas_nomina_limpiar(conn, pid)
    vids = _vars_nomina(conn)
    orden = 10
    for cod, (g, c) in sorted(mmap.items()):
        if cod not in vids:
            continue
        conn.execute(
            "INSERT INTO parametros_lineas_contables (parametro_id, cuenta_puc_id, tipo_mov, origen, variable_id, orden)"
            " VALUES (%s, %s, 'D', 'H', %s, %s)", (pid, g, vids[cod], orden))
        conn.execute(
            "INSERT INTO parametros_lineas_contables (parametro_id, cuenta_puc_id, tipo_mov, origen, variable_id, orden)"
            " VALUES (%s, %s, 'C', 'H', %s, %s)", (pid, c, vids[cod], orden + 100))
        orden += 10
    return pid, None


@bp.route('/api/nomina/liquidaciones/<int:lid>/contabilizar', methods=['POST'])
def api_nomina_contabilizar(lid):
    fallo = _sin_login()
    if fallo:
        return fallo
    data = request.get_json(silent=True) or {}
    if _asiento_auto is None:
        return jsonify({'ok': False, 'error': 'motor contable no disponible'}), 500
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        liq = conn.execute(
            "SELECT id, desde, hasta, negocio_id, comprobantes FROM nomina_liquidaciones WHERE id = %s",
            (lid,)).fetchone()
        if not liq:
            return jsonify({'ok': False, 'error': 'liquidacion inexistente'}), 404
        neg, err = _resolver_negocio(conn, liq['negocio_id'])
        if err:
            return err
        nb = neg if neg is not None else liq['negocio_id']
        comps = liq['comprobantes'] or []
        if isinstance(comps, str):
            try:
                comps = json.loads(comps)
            except ValueError:
                comps = []
        if comps:
            return jsonify({'ok': False, 'error': 'ya contabilizada', 'comprobantes': comps}), 409
        vrows = conn.execute(
            "SELECT v.tercero_id, t.nombre, v.rubro, v.valor FROM nomina_liquidacion_valores v"
            " JOIN terceros t ON t.id = v.tercero_id WHERE v.liquidacion_id = %s", (lid,)).fetchall() or []
        if not vrows:
            return jsonify({'ok': False, 'error': 'valoriza primero'}), 400
        mrows = conn.execute(
            "SELECT rubro, cuenta_gasto_id, cuenta_cxp_id, tercero_id, tercero_gasto_id"
            " FROM nomina_mapeo WHERE negocio_id = %s",
            (nb,)).fetchall() or []
        mmap = {r['rubro']: (r['cuenta_gasto_id'], r['cuenta_cxp_id'], r['tercero_id'],
                             r['tercero_gasto_id']) for r in mrows}
        falta = sorted({r['rubro'] for r in vrows if r['rubro'] != 'total_nomina'}
                       - {k for k, (g, c, _t, _tg) in mmap.items() if g and c})
        if falta:
            return jsonify({'ok': False, 'error': 'mapeo incompleto: %s' % ', '.join(falta)}), 400
        doc, derr = _doc_nomina_asegurar(conn, nb, data.get('tipo_doc_id'))
        if derr:
            return jsonify({'ok': False, 'error': derr}), 400
        _pid, perr = _mapeo_sync_param(conn, nb, doc['id'],
                                           {k: v[:2] for k, v in mmap.items()})
        if perr:
            conn.rollback()
            return jsonify({'ok': False, 'error': perr}), 400
        emp = {}
        for r in vrows:
            e = emp.setdefault(r['tercero_id'], {'nombre': r['nombre'], 'vars': {}, 'over': {}})
            if r['rubro'] != 'total_nomina':
                e['vars'][r['rubro']] = float(r['valor'])
        erows = conn.execute(
            "SELECT tercero_id, area_id FROM nomina_empleados"
            " WHERE negocio_id = %s AND tercero_id = ANY(%s)",
            (nb, list(emp))).fetchall() or []
        earea = {r['tercero_id']: r['area_id'] for r in erows}
        orows = conn.execute(
            "SELECT o.area_id, o.rubro, o.cuenta_gasto_id FROM nomina_mapeo_areas o"
            " JOIN nomina_areas a ON a.id = o.area_id WHERE a.negocio_id = %s",
            (nb,)).fetchall() or []
        ovmap = {(r['area_id'], r['rubro']): r['cuenta_gasto_id'] for r in orows}
        for tid, e in emp.items():
            for rub in e['vars']:
                mm = mmap.get(rub, (None, None, None, None))
                if rub in _RUBROS_FONDO:
                    t = _tercero_rubro(conn, nb, tid, rub, mm[2])
                    if not t:
                        conn.rollback()
                        return jsonify({'ok': False, 'error': 'falta entidad: %s / %s' % (e['nombre'], rub)}), 400
                    e['over']['tercero_C_' + rub] = t
                if mm[3]:
                    e['over']['tercero_D_' + rub] = mm[3]
                ov = ovmap.get((earea.get(tid), rub))
                if ov:
                    e['over']['cuenta_D_' + rub] = ov
        comp_ids, dev = [], 0.0
        _DEV = ('sal_ordinario', 'hextras', 'rec_nocturno', 'dom_festivos', 'aux_transporte')
        fhasta = liq['hasta'].date() if hasattr(liq['hasta'], 'date') else liq['hasta']
        for tid, e in emp.items():
            cid = _asiento_auto(conn, nb, doc['id'], dict(e['vars'], **e['over']),
                                registrado_por=session.get('usuario_id'),
                                origen_tipo='nomina', origen_id=lid, tercero_id=tid,
                                tipo_documento_fisico=doc['codigo'], fecha=fhasta,
                                descripcion_override='Nomina liq #%d - %s' % (lid, e['nombre']))
            if not cid:
                conn.rollback()
                return jsonify({'ok': False, 'error': 'motor no genero asiento (%s)' % e['nombre']}), 500
            comp_ids.append(cid)
            dev += sum(v for k, v in e['vars'].items() if k in _DEV)
        conn.execute("UPDATE nomina_liquidaciones SET comprobantes = %s WHERE id = %s",
                     (json.dumps(comp_ids), lid))
        conn.commit()
        return jsonify({'ok': True, 'liquidacion_id': lid, 'tipo_doc_id': doc['id'],
                        'comprobantes': comp_ids, 'empleados': len(emp), 'devengado': round(dev, 2)})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()
# ------------------------------------------------- PDFs + prestaciones
def _liq_acceso(conn, lid):
    """(liq, negocio_efectivo, err)."""
    liq = conn.execute(
        "SELECT id, desde, hasta, negocio_id, comprobantes FROM nomina_liquidaciones WHERE id = %s",
        (lid,)).fetchone()
    if not liq:
        return None, None, (jsonify({'ok': False, 'error': 'liquidacion inexistente'}), 404)
    neg, err = _resolver_negocio(conn, liq['negocio_id'])
    if err:
        return None, None, err
    return liq, (neg if neg is not None else liq['negocio_id']), None


def _datos_desprendible(conn, lid, tid):
    """(cab, rubros) o None. cab: negocio, periodo, empleado, salario."""
    liq = conn.execute(
        "SELECT l.id, l.desde, l.hasta, l.negocio_id, t.nombre AS negocio"
        " FROM nomina_liquidaciones l JOIN terceros t ON t.id = l.negocio_id WHERE l.id = %s",
        (lid,)).fetchone()
    if not liq:
        return None
    emp = conn.execute(
        "SELECT t.nombre, e.salario_base FROM nomina_empleados e"
        " JOIN terceros t ON t.id = e.tercero_id"
        " WHERE e.tercero_id = %s AND e.negocio_id = %s", (tid, liq['negocio_id'])).fetchone()
    if not emp:
        return None
    vals = conn.execute(
        "SELECT rubro, valor FROM nomina_liquidacion_valores"
        " WHERE liquidacion_id = %s AND tercero_id = %s", (lid, tid)).fetchall() or []
    if not vals:
        return None
    rubros = {r['rubro']: float(r['valor']) for r in vals}
    dev = sum(rubros.get(k, 0) for k in _DEVENGOS)
    ded = sum(rubros.get(k, 0) for k in _DEDUC)
    cab = {'negocio': liq['negocio'], 'desde': liq['desde'], 'hasta': liq['hasta'],
           'empleado': emp['nombre'], 'tercero_id': tid,
           'salario': float(emp['salario_base'] or 0),
           'devengado': round(dev, 2), 'deducciones': round(ded, 2),
           'neto': round(dev - ded, 2)}
    return cab, rubros


def _pdf_limpio(t):
    return str(t if t is not None else '').encode('latin-1', 'replace').decode('latin-1')


def _pdf_desprendible(cab, rubros):
    pdf = FPDF(format='letter', unit='mm')
    pdf.set_auto_page_break(True, 20)
    pdf.add_page()
    pdf.set_font('Helvetica', 'B', 14)
    pdf.cell(0, 8, _pdf_limpio(cab['negocio']), ln=True, align='C')
    pdf.set_font('Helvetica', '', 11)
    pdf.cell(0, 6, 'Desprendible de pago', ln=True, align='C')
    pdf.set_font('Helvetica', '', 9)
    pdf.cell(0, 5, 'Periodo: %s -> %s' % (cab['desde'], cab['hasta']), ln=True)
    pdf.cell(0, 5, 'Empleado: %s (T-%s)  Salario: $%s' % (
        _pdf_limpio(cab['empleado']), cab['tercero_id'],
        '{:,.0f}'.format(cab['salario'])), ln=True)
    pdf.ln(3)
    for titulo, claves in (('DEVENGOS', _DEVENGOS), ('DEDUCCIONES', _DEDUC)):
        pdf.set_font('Helvetica', 'B', 10)
        pdf.cell(0, 6, titulo, ln=True)
        pdf.set_font('Helvetica', '', 9)
        for k in claves:
            pdf.cell(120, 5, '  ' + _pdf_limpio(RUBRO_NOMBRES.get(k, k)))
            pdf.cell(0, 5, '$%s' % '{:,.2f}'.format(rubros.get(k, 0)), ln=True, align='R')
        pdf.ln(1)
    pdf.set_font('Helvetica', 'B', 11)
    pdf.cell(120, 7, 'NETO A PAGAR')
    pdf.cell(0, 7, '$%s' % '{:,.2f}'.format(cab['neto']), ln=True, align='R')
    pdf.ln(12)
    pdf.set_font('Helvetica', '', 9)
    pdf.cell(90, 5, '__________________________', align='C')
    pdf.cell(0, 5, '__________________________', ln=True, align='C')
    pdf.cell(90, 5, 'Firma empleado', align='C')
    pdf.cell(0, 5, 'Elaboro', ln=True, align='C')
    return bytes(pdf.output())


def _pdf_total(liq, empleados):
    pdf = FPDF(format='letter', unit='mm')
    pdf.set_auto_page_break(True, 20)
    pdf.add_page()
    pdf.set_font('Helvetica', 'B', 14)
    pdf.cell(0, 8, _pdf_limpio(liq['negocio']), ln=True, align='C')
    pdf.set_font('Helvetica', '', 11)
    pdf.cell(0, 6, 'Nomina total liq #%s (%s -> %s)' % (liq['id'], liq['desde'], liq['hasta']),
             ln=True, align='C')
    pdf.ln(3)
    pdf.set_font('Helvetica', 'B', 9)
    pdf.cell(80, 6, 'Empleado')
    pdf.cell(35, 6, 'Devengado', align='R')
    pdf.cell(35, 6, 'Deducciones', align='R')
    pdf.cell(0, 6, 'Neto', ln=True, align='R')
    pdf.set_font('Helvetica', '', 9)
    td = tm = tn = 0.0
    for e in empleados:
        pdf.cell(80, 5, '  ' + _pdf_limpio(e['nombre'])[:45])
        pdf.cell(35, 5, '$%s' % '{:,.0f}'.format(e['devengado']), align='R')
        pdf.cell(35, 5, '$%s' % '{:,.0f}'.format(e['deducciones']), align='R')
        pdf.cell(0, 5, '$%s' % '{:,.0f}'.format(e['neto']), ln=True, align='R')
        td += e['devengado']
        tm += e['deducciones']
        tn += e['neto']
    pdf.set_font('Helvetica', 'B', 9)
    pdf.cell(80, 6, 'TOTALES')
    pdf.cell(35, 6, '$%s' % '{:,.0f}'.format(td), align='R')
    pdf.cell(35, 6, '$%s' % '{:,.0f}'.format(tm), align='R')
    pdf.cell(0, 6, '$%s' % '{:,.0f}'.format(tn), ln=True, align='R')
    pdf.ln(12)
    pdf.set_font('Helvetica', '', 9)
    pdf.cell(90, 5, '__________________________', align='C')
    pdf.cell(0, 5, '__________________________', ln=True, align='C')
    pdf.cell(90, 5, 'Elaboro', align='C')
    pdf.cell(0, 5, 'Reviso', ln=True, align='C')
    return bytes(pdf.output())


@bp.route('/nomina/liquidaciones/<int:lid>/pdf/empleado/<int:tid>')
def pdf_nomina_empleado(lid, tid):
    fallo = _sin_login()
    if fallo:
        return fallo
    if FPDF is None:
        return jsonify({'ok': False, 'error': 'fpdf no disponible'}), 500
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        liq, _nb, err = _liq_acceso(conn, lid)
        if err:
            return err
        dat = _datos_desprendible(conn, lid, tid)
        if dat is None:
            return jsonify({'ok': False, 'error': 'sin valores para el empleado'}), 400
        cab, rubros = dat
        resp = Response(_pdf_desprendible(cab, rubros), mimetype='application/pdf')
        resp.headers['Content-Disposition'] = 'inline; filename=desprendible-%d-%d.pdf' % (lid, tid)
        return resp
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/nomina/liquidaciones/<int:lid>/pdf/total')
def pdf_nomina_total(lid):
    fallo = _sin_login()
    if fallo:
        return fallo
    if FPDF is None:
        return jsonify({'ok': False, 'error': 'fpdf no disponible'}), 500
    try:
        conn = get_db_connection()
    except Exception as e:
        return jsonify({'ok': False, 'error': 'BD no disponible: %s' % e}), 500
    try:
        _asegurar_nomina(conn)
        liq, _nb, err = _liq_acceso(conn, lid)
        if err:
            return err
        rows = conn.execute(
            "SELECT v.tercero_id, t.nombre, v.rubro, v.valor FROM nomina_liquidacion_valores v"
            " JOIN terceros t ON t.id = v.tercero_id WHERE v.liquidacion_id = %s", (lid,)).fetchall() or []
        if not rows:
            return jsonify({'ok': False, 'error': 'liquidacion sin valores'}), 400
        neg = conn.execute("SELECT nombre FROM terceros WHERE id = %s",
                           (liq['negocio_id'],)).fetchone()
        emp = {}
        for r in rows:
            e = emp.setdefault(r['tercero_id'], {'nombre': r['nombre'], 'rubros': {}})
            e['rubros'][r['rubro']] = float(r['valor'])
        out = []
        for e in emp.values():
            dv = sum(e['rubros'].get(k, 0) for k in _DEVENGOS)
            dd = sum(e['rubros'].get(k, 0) for k in _DEDUC)
            out.append({'nombre': e['nombre'], 'devengado': round(dv, 2),
                        'deducciones': round(dd, 2), 'neto': round(dv - dd, 2)})
        out.sort(key=lambda x: x['nombre'])
        cab = {'id': lid, 'negocio': neg['nombre'] if neg else '', 'desde': liq['desde'],
               'hasta': liq['hasta']}
        resp = Response(_pdf_total(cab, out), mimetype='application/pdf')
        resp.headers['Content-Disposition'] = 'inline; filename=nomina-total-%d.pdf' % lid
        return resp
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/nomina/prestaciones')
def pagina_prestaciones():
    if 'usuario_id' not in session and 'rol' not in session:
        return redirect(url_for('auth.entrar'))
    return render_template('nomina_prestaciones.html')


@bp.route('/api/nomina/prestaciones', methods=['GET'])
def api_nomina_prestaciones():
    fallo = _sin_login()
    if fallo:
        return fallo
    desde, hasta = request.args.get('desde'), request.args.get('hasta')
    if not desde or not hasta:
        return jsonify({'ok': False, 'error': 'desde/hasta requeridos'}), 400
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
        rows = conn.execute(
            "SELECT v.tercero_id, t.nombre, v.rubro, SUM(v.valor) AS total,"
            " MAX(ar.nombre) AS area_nom"
            " FROM nomina_liquidacion_valores v"
            " JOIN nomina_liquidaciones l ON l.id = v.liquidacion_id"
            " JOIN terceros t ON t.id = v.tercero_id"
            " LEFT JOIN nomina_empleados e ON e.tercero_id = v.tercero_id"
            " AND e.negocio_id = l.negocio_id"
            " LEFT JOIN nomina_areas ar ON ar.id = e.area_id"
            " WHERE l.negocio_id = %s AND l.desde >= %s AND l.hasta <= %s"
            " AND v.rubro IN ('pres_cesantias', 'pres_intereses', 'pres_prima', 'pres_vacaciones')"
            " GROUP BY v.tercero_id, t.nombre, v.rubro ORDER BY t.nombre",
            (neg, desde, hasta)).fetchall() or []
        emp, tot = {}, {k: 0.0 for k in _PREST}
        for r in rows:
            e = emp.setdefault(r['tercero_id'], {'tercero_id': r['tercero_id'],
                                                 'nombre': r['nombre'],
                                                 'area': r['area_nom'],
                                                 'rubros': {k: 0.0 for k in _PREST},
                                                 'total': 0.0})
            e['rubros'][r['rubro']] = float(r['total'])
        for e in emp.values():
            e['total'] = round(sum(e['rubros'].values()), 2)
            for k in _PREST:
                tot[k] += e['rubros'][k]
        return jsonify({'ok': True, 'empleados': list(emp.values()),
                        'totales': {k: round(v, 2) for k, v in tot.items()}})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()
