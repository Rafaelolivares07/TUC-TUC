import io
import json
import secrets
from datetime import datetime, timezone

from flask import Blueprint, jsonify, redirect, render_template, request, send_file, session, url_for

from ..db import get_db_connection
from .auth import admin_required, solo_admin

bp = Blueprint('admin_agent', __name__)


def _sin_nuls(obj):
    """Quita NULs de strings (recursivo): PG rechaza \\x00 hasta escapado."""
    if isinstance(obj, str):
        return obj.replace('\x00', '')
    if isinstance(obj, dict):
        return {k: _sin_nuls(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sin_nuls(v) for v in obj]
    return obj

_tablas_listas = False


def _crear_tablas(conn):
    from app.asegurar import asegurar_una_vez
    return asegurar_una_vez('admin_agent.tablas', lambda: _crear_tablas_impl(conn))


def _crear_tablas_impl(conn):
    global _tablas_listas
    if _tablas_listas:
        return
    sqls = [
        """CREATE TABLE IF NOT EXISTS admin_agent_sesiones (
            id SERIAL PRIMARY KEY,
            cliente_id VARCHAR(100) NOT NULL,
            token VARCHAR(100) NOT NULL UNIQUE,
            activo BOOLEAN DEFAULT TRUE,
            nombre VARCHAR(200),
            ip_local VARCHAR(50),
            ruta_bd VARCHAR(500),
            ultimo_ping TIMESTAMPTZ DEFAULT NOW(),
            created_at TIMESTAMPTZ DEFAULT NOW()
        )""",
        """CREATE TABLE IF NOT EXISTS admin_agent_consultas (
            id SERIAL PRIMARY KEY,
            sesion_id INTEGER REFERENCES admin_agent_sesiones(id),
            tipo VARCHAR(50) NOT NULL,
            parametros JSONB DEFAULT '{}',
            respuesta JSONB,
            estado VARCHAR(20) DEFAULT 'pendiente',
            created_at TIMESTAMPTZ DEFAULT NOW(),
            respondida_at TIMESTAMPTZ
        )""",
        """CREATE TABLE IF NOT EXISTS admin_agent_permisos (
            id SERIAL PRIMARY KEY,
            usuario_id INTEGER NOT NULL,
            cliente_id VARCHAR(100) NOT NULL,
            UNIQUE(usuario_id, cliente_id)
        )""",
        """CREATE TABLE IF NOT EXISTS admin_agent_reportes (
            id SERIAL PRIMARY KEY,
            cliente_id VARCHAR(100),
            tipo VARCHAR(50),
            estado VARCHAR(20),
            detalle TEXT,
            ip VARCHAR(50),
            created_at TIMESTAMPTZ DEFAULT NOW()
        )""",
        """CREATE TABLE IF NOT EXISTS admin_agent_forzados (
            id SERIAL PRIMARY KEY,
            cliente_id VARCHAR(100) NOT NULL,
            rama VARCHAR(20) NOT NULL,
            consulta_id INTEGER,
            estado VARCHAR(20) DEFAULT 'enviado',
            detalle TEXT,
            usuario_id INTEGER,
            created_at TIMESTAMPTZ DEFAULT NOW(),
            respondida_at TIMESTAMPTZ
        )""",
        """CREATE TABLE IF NOT EXISTS reporte_permisos (
            id SERIAL PRIMARY KEY,
            reporte_id VARCHAR(100) NOT NULL,
            cliente_id VARCHAR(100) NOT NULL,
            fuente VARCHAR(10) NOT NULL DEFAULT 'local',
            UNIQUE(reporte_id, cliente_id, fuente)
        )""",
    ]
    for sql in sqls:
        conn.execute(sql)
    conn.commit()
    for alter in [
        'ALTER TABLE admin_agent_sesiones ADD COLUMN IF NOT EXISTS nombre VARCHAR(200)',
        'ALTER TABLE admin_agent_sesiones ADD COLUMN IF NOT EXISTS alias VARCHAR(200)',
        'ALTER TABLE admin_agent_sesiones ADD COLUMN IF NOT EXISTS ip_local VARCHAR(50)',
        'ALTER TABLE admin_agent_sesiones ADD COLUMN IF NOT EXISTS ruta_bd VARCHAR(500)',
        'ALTER TABLE admin_agent_sesiones ADD COLUMN IF NOT EXISTS version VARCHAR(50)',
        'ALTER TABLE admin_agent_sesiones ADD COLUMN IF NOT EXISTS db_version VARCHAR(50)',
        'ALTER TABLE admin_agent_sesiones ADD COLUMN IF NOT EXISTS empresas_cache JSONB',
        'ALTER TABLE admin_agent_sesiones ADD COLUMN IF NOT EXISTS cuentas_cache JSONB',
        'ALTER TABLE admin_agent_sesiones ADD COLUMN IF NOT EXISTS ruta_modificada_at TIMESTAMPTZ',
        'ALTER TABLE admin_agent_sesiones ADD COLUMN IF NOT EXISTS auto_interfases BOOLEAN',
        'ALTER TABLE admin_agent_sesiones ADD COLUMN IF NOT EXISTS auto_agentes BOOLEAN',
        'ALTER TABLE admin_agent_sesiones ADD COLUMN IF NOT EXISTS daemon_version VARCHAR(50)',
        'ALTER TABLE reporte_permisos ADD COLUMN IF NOT EXISTS usuario_id INTEGER',
        'ALTER TABLE reporte_permisos ALTER COLUMN cliente_id DROP NOT NULL',
    ]:
        try:
            conn.execute(alter)
            conn.commit()
        except Exception:
            pass
    _tablas_listas = True


def _puede_ver(usuario_id, rol, cliente_id, conn):
    if rol == 'Administrador':
        return True
    row = conn.execute(
        "SELECT 1 FROM admin_agent_permisos WHERE usuario_id=%s AND cliente_id=%s",
        (usuario_id, cliente_id)
    ).fetchone()
    return bool(row)


# ── API agente (llamada desde admin_agent.py en PC cliente) ───────────────────

@bp.route('/api/admin-agent/checkin', methods=['POST'])
def checkin():
    data = request.get_json() or {}
    cliente_id = data.get('cliente_id', '').strip()
    if not cliente_id:
        return jsonify({'ok': False, 'error': 'cliente_id requerido'}), 400
    nombre     = (data.get('nombre') or cliente_id).strip()
    ip_local   = (data.get('ip_local') or '').strip()
    ruta_bd    = (data.get('ruta_bd') or '').strip()
    version    = (data.get('version') or '').strip() or None
    db_version = (data.get('db_version') or '').strip() or None
    _ai = data.get('auto_interfases')
    _aa = data.get('auto_agentes')
    auto_interfases = None if _ai is None else bool(_ai)
    auto_agentes    = None if _aa is None else bool(_aa)
    daemon_version  = (data.get('daemon_version') or '').strip() or None
    empresas   = data.get('empresas')
    cuentas    = data.get('cuentas')
    empresas_json = json.dumps(empresas) if isinstance(empresas, list) else None
    cuentas_json  = json.dumps(cuentas) if isinstance(cuentas, list) else None

    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        # Si ya existe un registro para este agente → actualizar, nunca insertar de nuevo
        existing = conn.execute(
            "SELECT id, token, ruta_bd, db_version FROM admin_agent_sesiones WHERE cliente_id=%s ORDER BY ultimo_ping DESC, id DESC LIMIT 1",
            (cliente_id,)
        ).fetchone()
        if existing:
            token = existing['token']
            ruta_cambiada = bool(ruta_bd and existing['ruta_bd'] and existing['ruta_bd'].lower() != ruta_bd.lower())
            final_db_ver = db_version or (datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S') if ruta_cambiada else existing['db_version'])
            conn.execute(
                "UPDATE admin_agent_sesiones SET nombre=%s, ip_local=%s, ruta_bd=%s, version=COALESCE(%s, version), "
                "db_version=COALESCE(%s, db_version), "
                "auto_interfases=COALESCE(%s, auto_interfases), "
                "auto_agentes=COALESCE(%s, auto_agentes), "
                "daemon_version=COALESCE(%s, daemon_version), "
                "empresas_cache=COALESCE(%s::jsonb, empresas_cache), "
                "cuentas_cache=COALESCE(%s::jsonb, cuentas_cache), "
                "ruta_modificada_at=CASE WHEN %s::boolean THEN NOW() ELSE ruta_modificada_at END, "
                "activo=TRUE, ultimo_ping=NOW() WHERE id=%s",
                (nombre, ip_local, ruta_bd, version, final_db_ver, auto_interfases, auto_agentes,
                 daemon_version, empresas_json, cuentas_json, ruta_cambiada, existing['id'])
            )
            conn.commit()
            return jsonify({'ok': True, 'token': token, 'reused': True, 'db_version': final_db_ver})
        # Agente nuevo — primera vez que se conecta
        token = secrets.token_hex(24)
        final_db_ver = db_version or datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')
        conn.execute(
            "INSERT INTO admin_agent_sesiones (cliente_id, token, nombre, ip_local, ruta_bd, version, db_version, empresas_cache, cuentas_cache, ruta_modificada_at, auto_interfases, auto_agentes, daemon_version) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb, NOW(),%s,%s,%s)",
            (cliente_id, token, nombre, ip_local, ruta_bd, version, final_db_ver, empresas_json, cuentas_json,
             auto_interfases, auto_agentes, daemon_version)
        )
        conn.commit()
        return jsonify({'ok': True, 'token': token, 'db_version': final_db_ver})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/reporte', methods=['POST'])
def reporte():
    """Recibe reportes de instalación y arranque desde PCs clientes."""
    data = request.get_json() or {}
    cliente_id = data.get('cliente_id', '')
    tipo       = data.get('tipo', '')
    estado     = data.get('estado', '')
    detalle    = data.get('detalle', '')
    ip         = data.get('ip', '')
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        conn.execute(
            "INSERT INTO admin_agent_reportes (cliente_id, tipo, estado, detalle, ip) VALUES (%s,%s,%s,%s,%s)",
            (cliente_id, tipo, estado, detalle, ip)
        )
        # Notificar a Merlin via chat_mensajes canal='captura':
        # - instalacion: siempre (primera vez es crítico saberlo)
        # - arranque_*: solo si hay error (arranques ok son rutinarios)
        _notificar = tipo == 'instalacion' or (tipo.startswith('arranque') and estado != 'ok')
        if _notificar:
            resumen_detalle = detalle[-1500:] if len(detalle) > 1500 else detalle
            texto = (
                f"[REPORTE {cliente_id.upper()}] tipo={tipo} estado={estado} ip={ip}\n"
                f"{resumen_detalle}"
            )
            try:
                conn.execute(
                    "INSERT INTO chat_mensajes (rol, contenido, canal) VALUES ('user',%s,'captura')",
                    (texto,)
                )
            except Exception:
                pass  # Si chat_mensajes no existe en este entorno, no bloquear
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/reportes', methods=['GET'])
@admin_required
def ver_reportes():
    """Lista los últimos reportes para que Merlin pueda consultarlos."""
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        rows = conn.execute(
            "SELECT cliente_id, tipo, estado, detalle, ip, created_at FROM admin_agent_reportes ORDER BY created_at DESC LIMIT 50"
        ).fetchall()
        return jsonify({'ok': True, 'reportes': [dict(r) for r in rows]})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/checkout', methods=['POST'])
def checkout():
    token = (request.get_json() or {}).get('token', '')
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        conn.execute("UPDATE admin_agent_sesiones SET activo=FALSE WHERE token=%s", (token,))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/ping', methods=['POST'])
def ping():
    data          = request.get_json() or {}
    token         = data.get('token', '')
    ruta_bd       = (data.get('ruta_bd') or '').strip() or None
    nombre        = (data.get('nombre') or '').strip() or None
    version       = (data.get('version') or '').strip() or None
    db_version    = (data.get('db_version') or '').strip() or None
    empresas      = data.get('empresas')
    cuentas       = data.get('cuentas')
    ruta_cambiada = bool(data.get('ruta_cambiada'))
    _pai = data.get('auto_interfases')
    _paa = data.get('auto_agentes')
    ping_auto_interfases = None if _pai is None else bool(_pai)
    ping_auto_agentes    = None if _paa is None else bool(_paa)
    ping_daemon_version  = (data.get('daemon_version') or '').strip() or None
    empresas_json = json.dumps(empresas) if isinstance(empresas, list) else None
    cuentas_json  = json.dumps(cuentas) if isinstance(cuentas, list) else None

    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        sesion = conn.execute(
            "UPDATE admin_agent_sesiones SET ultimo_ping=NOW(), "
            "ruta_bd=COALESCE(%s, ruta_bd), "
            "nombre=COALESCE(%s, nombre), "
            "version=COALESCE(%s, version), "
            "db_version=CASE WHEN %s::boolean OR %s IS NOT NULL THEN COALESCE(%s, TO_CHAR(NOW(), 'YYYYMMDDHH24MISS')) ELSE db_version END, "
            "auto_interfases=COALESCE(%s, auto_interfases), "
            "auto_agentes=COALESCE(%s, auto_agentes), "
            "daemon_version=COALESCE(%s, daemon_version), "
            "empresas_cache=COALESCE(%s::jsonb, empresas_cache), "
            "cuentas_cache=COALESCE(%s::jsonb, cuentas_cache), "
            "ruta_modificada_at=CASE WHEN %s::boolean THEN NOW() ELSE ruta_modificada_at END "
            "WHERE token=%s AND activo=TRUE RETURNING id, db_version",
            (ruta_bd, nombre, version, ruta_cambiada, db_version, db_version, ping_auto_interfases,
             ping_auto_agentes, ping_daemon_version, empresas_json, cuentas_json, ruta_cambiada, token)
        ).fetchone()
        if not sesion:
            return jsonify({'ok': False, 'error': 'sesión inválida'}), 401
        consulta = conn.execute(
            "SELECT id, tipo, parametros FROM admin_agent_consultas "
            "WHERE sesion_id=%s AND estado='pendiente' ORDER BY id ASC LIMIT 1",
            (sesion['id'],)
        ).fetchone()
        if consulta:
            conn.execute("UPDATE admin_agent_consultas SET estado='procesando' WHERE id=%s", (consulta['id'],))
            conn.commit()
            return jsonify({'ok': True, 'db_version': sesion['db_version'], 'consulta': {
                'id': consulta['id'],
                'tipo': consulta['tipo'],
                'parametros': consulta['parametros'],
            }})
        conn.commit()
        return jsonify({'ok': True, 'db_version': sesion['db_version'], 'consulta': None})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/respuesta', methods=['POST'])
def respuesta():
    data = request.get_json() or {}
    token       = data.get('token', '')
    consulta_id = data.get('consulta_id') or data.get('id')
    resp_data   = _sin_nuls(data.get('respuesta'))
    error       = _sin_nuls(data.get('error'))
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        sesion = conn.execute(
            "SELECT id FROM admin_agent_sesiones WHERE token=%s AND activo=TRUE", (token,)
        ).fetchone()
        if not sesion:
            return jsonify({'ok': False, 'error': 'sesión inválida'}), 401
        from psycopg2.extras import Json as PgJson
        payload = PgJson(resp_data if resp_data is not None else {'error': error})
        estado  = 'error' if error else 'lista'
        con = conn.execute(
            "SELECT sesion_id, tipo FROM admin_agent_consultas WHERE id=%s AND sesion_id=%s",
            (consulta_id, sesion['id'])
        ).fetchone()
        if con and con['tipo'] == 'forzar_update':
            det = json.dumps(resp_data, ensure_ascii=False)[:2000] if resp_data is not None else (error or '')
            conn.execute(
                "UPDATE admin_agent_forzados SET estado=%s, detalle=%s, respondida_at=NOW() WHERE consulta_id=%s",
                (estado, det, consulta_id)
            )
        conn.execute(
            "UPDATE admin_agent_consultas SET respuesta=%s, estado=%s, respondida_at=NOW() "
            "WHERE id=%s AND sesion_id=%s",
            (payload, estado, consulta_id, sesion['id'])
        )
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        import traceback, logging
        logging.error(f"respuesta 500: {e}\n{traceback.format_exc()}")
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# ── API browser ───────────────────────────────────────────────────────────────

@bp.route('/api/admin-agent/consultar', methods=['POST'])
def consultar():
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data       = request.get_json() or {}
    cliente_id = data.get('cliente_id', '').strip()
    tipo       = data.get('tipo', '').strip()
    parametros = data.get('parametros', {})
    if not cliente_id or not tipo:
        return jsonify({'ok': False, 'error': 'cliente_id y tipo requeridos'}), 400
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        if not _puede_ver(session['usuario_id'], session.get('rol', ''), cliente_id, conn):
            return jsonify({'ok': False, 'error': 'No autorizado'}), 403
        sesion = conn.execute(
            "SELECT id FROM admin_agent_sesiones WHERE cliente_id=%s AND activo=TRUE ORDER BY ultimo_ping DESC, id DESC LIMIT 1",
            (cliente_id,)
        ).fetchone()
        if not sesion:
            return jsonify({'ok': False, 'error': 'Agente no conectado'}), 404
        row = conn.execute(
            "INSERT INTO admin_agent_consultas (sesion_id, tipo, parametros) VALUES (%s,%s,%s) RETURNING id",
            (sesion['id'], tipo, json.dumps(parametros))
        ).fetchone()
        conn.commit()
        return jsonify({'ok': True, 'consulta_id': row['id']})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/resultado/<int:consulta_id>', methods=['GET'])
def resultado(consulta_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        row = conn.execute(
            "SELECT estado, respuesta FROM admin_agent_consultas WHERE id=%s", (consulta_id,)
        ).fetchone()
        if not row:
            return jsonify({'ok': False, 'error': 'No encontrada'}), 404
        resp = {'ok': True, 'estado': row['estado'], 'respuesta': row['respuesta']}
        if row['estado'] == 'error':
            r = row['respuesta']
            if isinstance(r, dict):
                resp['error'] = r.get('error', str(r))
            else:
                try:
                    resp['error'] = json.loads(r).get('error', r)
                except Exception:
                    resp['error'] = str(r)
        if row['estado'] in ('lista', 'error'):
            try:
                conn.execute("DELETE FROM admin_agent_consultas WHERE id=%s", (consulta_id,))
                conn.commit()
            except Exception:
                pass
        return jsonify(resp)
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/excel', methods=['POST'])
def excel():
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    try:
        import openpyxl
        from openpyxl.styles import Font, PatternFill
    except ImportError:
        return jsonify({'ok': False, 'error': 'openpyxl no instalado'}), 500

    data    = request.get_json() or {}
    rows    = data.get('rows', [])
    titulo  = data.get('titulo', 'REG_CTAS')
    desde   = data.get('desde', '')
    hasta   = data.get('hasta', '')
    empresa = data.get('empresa', '')
    agente  = data.get('agente', '')

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'REG_CTAS'

    hdr_font = Font(bold=True, color='003F7F')
    hdr_fill = PatternFill('solid', fgColor='DDEEFF')
    tot_font = Font(bold=True)

    ws.append([titulo])
    ws['A1'].font = Font(bold=True, size=13)
    filtro = f'Desde: {desde}    Hasta: {hasta}'
    if empresa:
        filtro += f'    Empresa: {empresa}'
    if agente:
        filtro += f'    Agente: {agente}'
    ws.append([filtro])
    ws.append([])

    cabecera = ['CONSEC', 'FECHA', 'LAPSO', 'TIPO', 'DOCUMENTO',
                'CUENTA', 'NIT', 'TERCERO', 'DÉBITO', 'CRÉDITO', 'DETALLE', 'ANULADO']
    ws.append(cabecera)
    hdr_row = ws.max_row
    for cell in ws[hdr_row]:
        cell.font = hdr_font
        cell.fill = hdr_fill

    for r in rows:
        tipo_txt = str(r.get('tipo') or '')
        if r.get('tipo_nom'):
            tipo_txt += ' ' + r['tipo_nom']
        ws.append([
            r.get('consecutivo', ''),
            (r.get('fecha') or '')[:10],
            r.get('lapso', ''),
            tipo_txt.strip(),
            r.get('documento', ''),
            r.get('cuenta', ''),
            r.get('nit', ''),
            r.get('tercero_nom') or r.get('tercero', ''),
            r.get('debito') or 0,
            r.get('credito') or 0,
            r.get('detalle', ''),
            'Sí' if r.get('anulado') else '',
        ])

    tot_deb = sum((r.get('debito') or 0) for r in rows)
    tot_cre = sum((r.get('credito') or 0) for r in rows)
    ws.append([f'TOTAL ({len(rows)} registros)', '', '', '', '', '', '', '', tot_deb, tot_cre, '', ''])
    for cell in ws[ws.max_row]:
        cell.font = tot_font

    for col, width in zip('ABCDEFGHIJKL', [10, 12, 10, 16, 14, 16, 14, 32, 14, 14, 32, 7]):
        ws.column_dimensions[col].width = width

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    import datetime as _dt
    fname = f'REG_CTAS_{_dt.date.today().isoformat()}.xlsx'
    return send_file(buf, as_attachment=True, download_name=fname,
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@bp.route('/api/admin-agent/estado/<cliente_id>', methods=['GET'])
def estado(cliente_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        if not _puede_ver(session['usuario_id'], session.get('rol', ''), cliente_id, conn):
            return jsonify({'ok': False, 'error': 'No autorizado'}), 403
        sesion = conn.execute(
            "SELECT ultimo_ping FROM admin_agent_sesiones "
            "WHERE cliente_id=%s AND activo=TRUE ORDER BY ultimo_ping DESC, id DESC LIMIT 1",
            (cliente_id,)
        ).fetchone()
        if not sesion:
            return jsonify({'ok': True, 'conectado': False})
        ping = sesion['ultimo_ping']
        if ping.tzinfo is None:
            ping = ping.replace(tzinfo=timezone.utc)
        lag = (datetime.now(timezone.utc) - ping).total_seconds()
        return jsonify({'ok': True, 'conectado': lag < 30})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/agentes', methods=['GET'])
def agentes():
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        if session.get('rol') == 'Administrador':
            rows = conn.execute("""
                SELECT DISTINCT ON (cliente_id)
                    cliente_id, nombre, alias, ip_local, ruta_bd, activo, ultimo_ping,
                    version, daemon_version, auto_interfases, auto_agentes
                FROM admin_agent_sesiones
                WHERE ultimo_ping > NOW() - INTERVAL '24 hours'
                ORDER BY cliente_id, ultimo_ping DESC, id DESC
            """).fetchall()
        else:
            rows = conn.execute("""
                SELECT DISTINCT ON (s.cliente_id)
                    s.cliente_id, s.nombre, s.alias, s.ip_local, s.ruta_bd, s.activo, s.ultimo_ping,
                    s.version, s.daemon_version, s.auto_interfases, s.auto_agentes
                FROM admin_agent_sesiones s
                JOIN admin_agent_permisos p ON p.cliente_id = s.cliente_id
                WHERE p.usuario_id = %s
                  AND s.ultimo_ping > NOW() - INTERVAL '24 hours'
                ORDER BY s.cliente_id, s.ultimo_ping DESC, s.id DESC
            """, (session['usuario_id'],)).fetchall()
        now = datetime.now(timezone.utc)
        result = []
        for r in rows:
            ping = r['ultimo_ping']
            if ping and ping.tzinfo is None:
                ping = ping.replace(tzinfo=timezone.utc)
            lag = int((now - ping).total_seconds()) if ping else 9999
            nombre_display = r['alias'] or r['nombre'] or r['cliente_id']
            result.append({
                'cliente_id': r['cliente_id'],
                'nombre':     nombre_display,
                'alias':      r['alias'] or '',
                'ip_local':   r['ip_local'] or '',
                'ruta_bd':    r['ruta_bd'] or '',
                'version':    r['version'] or '',
                'daemon_version': r['daemon_version'] or '',
                'auto_interfases': r['auto_interfases'],
                'auto_agentes': r['auto_agentes'],
                'conectado':  bool(r['activo']) and lag < 30,
                'lag':        lag,
            })
        return jsonify({'ok': True, 'agentes': result})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/permisos/usuario/<int:uid>', methods=['GET'])
@solo_admin
def permisos_get(uid):
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        rows = conn.execute(
            "SELECT cliente_id FROM admin_agent_permisos WHERE usuario_id=%s ORDER BY cliente_id", (uid,)
        ).fetchall()
        return jsonify({'ok': True, 'clientes': [r['cliente_id'] for r in rows]})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/permisos/usuario/<int:uid>', methods=['POST'])
@solo_admin
def permisos_set(uid):
    clientes = (request.get_json() or {}).get('clientes', [])
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        conn.execute("DELETE FROM admin_agent_permisos WHERE usuario_id=%s", (uid,))
        for cid in clientes:
            conn.execute(
                "INSERT INTO admin_agent_permisos (usuario_id, cliente_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                (uid, cid.strip())
            )
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# ── Páginas HTML ──────────────────────────────────────────────────────────────

@bp.route('/admin/agentes')
@solo_admin
def agentes_page():
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        rows = conn.execute(
            "SELECT id, nombre, usuario FROM usuarios WHERE rol='ClienteVFP' ORDER BY nombre"
        ).fetchall()
        usuarios = [{'id': r['id'], 'nombre': r['nombre'], 'usuario': r['usuario']} for r in rows]
        return render_template('admin_agentes.html', usuarios=usuarios)
    except Exception as e:
        return str(e), 500
    finally:
        conn.close()


# ── Permisos de reportes SAR por cliente ──────────────────────────────────────

REPORTES_CATALOGO = [
    {'id': 'inventario',        'nombre': 'Rotación de Inventario', 'categoria': 'Inventario'},
    {'id': 'ventas_clientes',   'nombre': 'Ventas por Clientes',    'categoria': 'Ventas'},
    {'id': 'consulta_cuentas',  'nombre': 'Consulta de Cuentas',    'categoria': 'Contabilidad'},
    {'id': 'consulta_tercero',  'nombre': 'Consulta por Tercero',   'categoria': 'Contabilidad'},
    {'id': 'matriz_terceros_cuentas', 'nombre': 'Matriz Terceros por Cuentas', 'categoria': 'Contabilidad'},
    {'id': 'reg_ctas',          'nombre': 'Movimientos REG_CTAS',   'categoria': 'Contabilidad'},
]


# ── Login SAR (llamado desde SarReportes.exe) ────────────────────────────────

@bp.route('/api/sar/login', methods=['POST'])
def sar_login():
    """Valida credenciales SAR — sin autenticación previa requerida."""
    data     = request.get_json() or {}
    usuario  = str(data.get('usuario',  '')).strip()
    password = str(data.get('password', '')).strip()
    if not usuario or not password:
        return jsonify({'ok': False, 'error': 'Credenciales requeridas'}), 400
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT id, nombre, rol FROM usuarios "
            "WHERE usuario=%s AND password=%s AND rol IN ('Administrador','ClienteVFP')",
            (usuario, password)
        ).fetchone()
        if not row:
            return jsonify({'ok': False, 'error': 'Usuario o contraseña incorrectos'}), 401
        return jsonify({'ok': True, 'usuario_id': row['id'], 'nombre': row['nombre'], 'rol': row['rol']})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# ── Permisos de reportes — por usuario ───────────────────────────────────────

@bp.route('/api/admin-agent/mis-reportes-permisos', methods=['GET'])
def mis_reportes_permisos():
    """SarReportes llama este endpoint — usa la sesión autenticada."""
    uid = session.get('usuario_id')
    if not uid:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        rows = conn.execute(
            "SELECT reporte_id, fuente FROM reporte_permisos WHERE usuario_id=%s",
            (uid,)
        ).fetchall()
        return jsonify({'ok': True, 'permisos': [{'reporte_id': r['reporte_id'], 'fuente': r['fuente']} for r in rows]})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/reportes-permisos-u/<int:uid>', methods=['GET'])
@solo_admin
def reportes_permisos_get_u(uid):
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        rows = conn.execute(
            "SELECT reporte_id, fuente FROM reporte_permisos WHERE usuario_id=%s",
            (uid,)
        ).fetchall()
        return jsonify({'ok': True, 'permisos': [{'reporte_id': r['reporte_id'], 'fuente': r['fuente']} for r in rows]})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/reportes-permisos-u/<int:uid>', methods=['POST'])
@solo_admin
def reportes_permisos_set_u(uid):
    permisos = (request.get_json() or {}).get('permisos', [])
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        conn.execute("DELETE FROM reporte_permisos WHERE usuario_id=%s", (uid,))
        for p in permisos:
            rid    = str(p.get('reporte_id', '')).strip()
            fuente = str(p.get('fuente', 'local')).strip()
            if rid and fuente in ('local', 'remoto'):
                conn.execute(
                    "INSERT INTO reporte_permisos (reporte_id, usuario_id, fuente) VALUES (%s,%s,%s) "
                    "ON CONFLICT DO NOTHING",
                    (rid, uid, fuente)
                )
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# ── Agentes por usuario ───────────────────────────────────────────────────────

@bp.route('/api/admin-agent/usuario-agentes/<int:uid>', methods=['GET'])
@solo_admin
def usuario_agentes_get(uid):
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        rows = conn.execute(
            "SELECT cliente_id FROM admin_agent_permisos WHERE usuario_id=%s",
            (uid,)
        ).fetchall()
        return jsonify({'ok': True, 'agentes': [r['cliente_id'] for r in rows]})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/usuario-agentes/<int:uid>', methods=['POST'])
@solo_admin
def usuario_agentes_set(uid):
    agentes = (request.get_json() or {}).get('agentes', [])
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        conn.execute("DELETE FROM admin_agent_permisos WHERE usuario_id=%s", (uid,))
        for aid in agentes:
            aid = str(aid).strip()
            if aid:
                conn.execute(
                    "INSERT INTO admin_agent_permisos (usuario_id, cliente_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                    (uid, aid)
                )
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/agentes-activos', methods=['GET'])
@solo_admin
def agentes_activos():
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        rows = conn.execute("""
            SELECT DISTINCT ON (cliente_id) cliente_id, nombre, alias, ultimo_ping
            FROM admin_agent_sesiones
            WHERE ultimo_ping > NOW() - INTERVAL '30 days'
            ORDER BY cliente_id, ultimo_ping DESC, id DESC
        """).fetchall()
        now = datetime.now(timezone.utc)
        agentes = []
        for r in rows:
            up = r['ultimo_ping']
            if up:
                if up.tzinfo is None:
                    up = up.replace(tzinfo=timezone.utc)
                diff = (now - up).total_seconds()
                online = diff < 300
                mins = int(diff / 60)
                if mins < 60:
                    ultimo = f'hace {mins}min'
                elif mins < 1440:
                    ultimo = f'hace {mins // 60}h'
                else:
                    ultimo = f'hace {mins // 1440}d'
            else:
                online = False
                ultimo = 'desconocido'
            agentes.append({
                'id':       r['cliente_id'],
                'nombre':   r['alias'] or r['nombre'] or r['cliente_id'],
                'alias':    r['alias'] or '',
                'online':   online,
                'ultimo':   ultimo,
            })
        return jsonify({'ok': True, 'agentes': agentes})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/agente/<cliente_id>/alias', methods=['POST'])
@solo_admin
def agente_alias(cliente_id):
    data  = request.get_json(force=True)
    alias = str(data.get('alias', '')).strip()
    conn  = get_db_connection()
    try:
        conn.execute(
            "UPDATE admin_agent_sesiones SET alias=%s WHERE cliente_id=%s",
            (alias or None, cliente_id)
        )
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# ── CRUD usuarios SAR ─────────────────────────────────────────────────────────

@bp.route('/api/admin-agent/sar-usuarios', methods=['GET'])
@solo_admin
def sar_usuarios_list():
    conn = get_db_connection()
    try:
        rows = conn.execute(
            "SELECT id, usuario, nombre, rol FROM usuarios "
            "WHERE rol IN ('Administrador','ClienteVFP') ORDER BY nombre"
        ).fetchall()
        return jsonify({'ok': True, 'usuarios': [dict(r) for r in rows]})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/sar-usuarios', methods=['POST'])
@solo_admin
def sar_usuarios_crear():
    data    = request.get_json() or {}
    usuario = str(data.get('usuario',  '')).strip()
    password = str(data.get('password', '')).strip()
    nombre  = str(data.get('nombre',   '')).strip()
    rol     = str(data.get('rol', 'ClienteVFP')).strip()
    if not usuario or not password or not nombre:
        return jsonify({'ok': False, 'error': 'usuario, password y nombre son requeridos'}), 400
    if rol not in ('Administrador', 'ClienteVFP'):
        return jsonify({'ok': False, 'error': 'rol inválido'}), 400
    conn = get_db_connection()
    try:
        if conn.execute("SELECT 1 FROM usuarios WHERE usuario=%s", (usuario,)).fetchone():
            return jsonify({'ok': False, 'error': 'Usuario ya existe'}), 409
        row = conn.execute(
            "INSERT INTO usuarios (usuario, password, nombre, rol) VALUES (%s,%s,%s,%s) RETURNING id",
            (usuario, password, nombre, rol)
        ).fetchone()
        conn.commit()
        return jsonify({'ok': True, 'id': row['id']})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/sar-usuarios/<int:uid>', methods=['PATCH'])
@solo_admin
def sar_usuarios_update(uid):
    data = request.get_json() or {}
    conn = get_db_connection()
    try:
        if data.get('password'):
            conn.execute("UPDATE usuarios SET password=%s WHERE id=%s", (data['password'], uid))
        if data.get('nombre'):
            conn.execute("UPDATE usuarios SET nombre=%s WHERE id=%s", (data['nombre'], uid))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/sar-usuarios/<int:uid>', methods=['DELETE'])
@solo_admin
def sar_usuarios_delete(uid):
    if uid == session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No puedes eliminarte a ti mismo'}), 400
    conn = get_db_connection()
    try:
        conn.execute("DELETE FROM reporte_permisos WHERE usuario_id=%s", (uid,))
        conn.execute("DELETE FROM admin_agent_permisos WHERE usuario_id=%s", (uid,))
        conn.execute("DELETE FROM usuarios WHERE id=%s AND rol != 'Administrador'", (uid,))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# ── Página de permisos ────────────────────────────────────────────────────────

@bp.route('/admin/agentes/versiones')
@solo_admin
def versiones_page():
    return render_template('admin_agentes_versiones.html',
                           agentes=VERSIONES_AGENTES, interfases=VERSIONES_INTERFASES)


@bp.route('/admin/agentes/forzados')
@solo_admin
def forzados_page():
    return render_template('admin_agentes_forzados.html')


@bp.route('/admin/permisos-reportes')
@solo_admin
def permisos_reportes_page():
    return render_template('admin_permisos_reportes.html', reportes=REPORTES_CATALOGO)


# ── Forzado de updates (consola Flota → consulta estructurada + auditoría) ────

@bp.route('/api/admin-agent/forzar', methods=['POST'])
@solo_admin
def forzar():
    data       = request.get_json() or {}
    cliente_id = (data.get('cliente_id') or '').strip()
    rama       = (data.get('rama') or '').strip().lower()
    if not cliente_id or rama not in ('agentes', 'interfases'):
        return jsonify({'ok': False, 'error': 'cliente_id y rama (agentes|interfases) requeridos'}), 400
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        sesion = conn.execute(
            "SELECT id FROM admin_agent_sesiones WHERE cliente_id=%s AND activo=TRUE ORDER BY ultimo_ping DESC, id DESC LIMIT 1",
            (cliente_id,)
        ).fetchone()
        if not sesion:
            return jsonify({'ok': False, 'error': 'Agente no conectado'}), 404
        row = conn.execute(
            "INSERT INTO admin_agent_consultas (sesion_id, tipo, parametros) VALUES (%s,%s,%s) RETURNING id",
            (sesion['id'], 'forzar_update', json.dumps({'rama': rama}))
        ).fetchone()
        frow = conn.execute(
            "INSERT INTO admin_agent_forzados (cliente_id, rama, consulta_id, usuario_id) VALUES (%s,%s,%s,%s) RETURNING id",
            (cliente_id, rama, row['id'], session.get('usuario_id'))
        ).fetchone()
        conn.commit()
        return jsonify({'ok': True, 'consulta_id': row['id'], 'forzado_id': frow['id']})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/forzados', methods=['GET'])
@solo_admin
def forzados():
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        rows = conn.execute(
            "SELECT id, cliente_id, rama, consulta_id, estado, detalle, usuario_id, created_at, respondida_at "
            "FROM admin_agent_forzados ORDER BY id DESC LIMIT 100"
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            for k in ('created_at', 'respondida_at'):
                v = d.get(k)
                if v is not None and hasattr(v, 'isoformat'):
                    d[k] = v.replace(tzinfo=timezone.utc).isoformat() if v.tzinfo is None else v.isoformat()
            out.append(d)
        return jsonify({'ok': True, 'forzados': out})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/admin-agent/versiones', methods=['GET'])
@solo_admin
def versiones():
    return jsonify({'ok': True, 'agentes': VERSIONES_AGENTES, 'interfases': VERSIONES_INTERFASES})


# ── Versiones de agentes — auto-update ────────────────────────────────────────
# Para publicar nueva versión: actualizar aquí + subir EXE al release de GitHub.
# La URL base apunta al release tag correspondiente.

VERSIONES_AGENTES = {
    'sar_reportes': {
        'version': '1.2.3',
        'url': 'https://github.com/Rafaelolivares07/TUC-TUC/releases/download/agentes/SarReportes.exe',
    },
    'admin_agent': {
        'version': '1.4.0',
        'url': 'https://github.com/Rafaelolivares07/TUC-TUC/releases/download/agentes/AdminAgent.exe',
    },
}


VERSIONES_INTERFASES = {
    # Declaración de lo publicado en el release tag "interfases".
    # Publicado 2026-12-04: daemon/config 3.9 (Punto 2: detalle payments + nada a la fuerza); staging/saneamiento 3.6 (oct, sin cambios).
    'base_url': 'https://github.com/Rafaelolivares07/TUC-TUC/releases/download/interfases',
    'daemon':      {'version': '3.9', 'exe': 'AlegraDaemon.exe'},
    'config':      {'version': '3.9', 'exe': 'ConfigurarAlegra.exe'},
    'staging':     {'version': '3.6', 'exe': 'PROCESADOR_STAGING.EXE'},
    'saneamiento': {'version': '3.6', 'exe': 'AsistenteSaneamiento.exe'},
}


@bp.route('/api/version/interfases', methods=['GET'])
def api_version_interfases():
    """Público — sin auth. El AdminAgent lo consulta para forzar rama interfases."""
    return jsonify({'ok': True, **VERSIONES_INTERFASES})


@bp.route('/api/version/agentes', methods=['GET'])
def api_version_agentes():
    """Público — sin auth. Los EXEs locales lo consultan al arrancar."""
    return jsonify({'ok': True, **VERSIONES_AGENTES})


@bp.route('/api/admin-agent/upload-zip', methods=['POST'])
def upload_zip():
    f = request.files.get('file')
    if not f:
        return jsonify({'ok': False, 'error': 'No file'}), 400
    dest = '/tmp/BASEDATOSEMPRESAS_2026-09-08.zip'
    f.save(dest)
    import os
    return jsonify({'ok': True, 'bytes': os.path.getsize(dest)})


@bp.route('/api/admin-agent/download-zip', methods=['GET'])
def download_zip():
    dest = '/tmp/BASEDATOSEMPRESAS_2026-09-08.zip'
    import os
    if not os.path.exists(dest):
        return jsonify({'ok': False, 'error': 'No existe'}), 404
    return send_file(dest, as_attachment=True, download_name='BASEDATOSEMPRESAS_2026-09-08.zip')


@bp.route('/api/admin-agent/cleanup-zip', methods=['POST'])
def cleanup_zip():
    dest = '/tmp/BASEDATOSEMPRESAS_2026-09-08.zip'
    import os
    if os.path.exists(dest):
        os.remove(dest)
    return jsonify({'ok': True})

