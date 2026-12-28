"""Domotica V2 — Fase 1: presencia desacoplada (2026-12-28).

Latido del PC (idle/mouse/audio/ventana) -> estado llego/se-fue + log de
eventos. Sin switches ni nube (Fase 2: control LAN + canal comando).
V1 (MiAppMedicamentos, solo referencia) tenia el sistema completo con
nube comercial, vencida 2026-03-31.
"""
import os
from zoneinfo import ZoneInfo

from flask import Blueprint, request, jsonify, session

from ..db import get_db_connection

bp = Blueprint('domotica', __name__)

_HB_TOKEN = os.environ.get('PRESENCIA_HB_TOKEN', 'tuctuc-hb-2026')
_BOGOTA = ZoneInfo('America/Bogota')


def _asegurar_domotica_presencia(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS presencia_eventos (
            id SERIAL PRIMARY KEY,
            registrado_en TIMESTAMP DEFAULT NOW(),
            idle_seg INTEGER,
            resultado VARCHAR(10),
            disparador VARCHAR(200),
            ventana_activa VARCHAR(100)
        )
    """)
    for _col in (
        "presencia_inactividad_seg INTEGER DEFAULT 300",
        "presencia_ventana_seg INTEGER DEFAULT 360",
        "laptop_last_seen TIMESTAMP NULL",
        "laptop_idle_seg INTEGER",
        "laptop_ventana VARCHAR(100)",
        "laptop_disparador VARCHAR(50)",
    ):
        try:
            conn.execute(f'ALTER TABLE "CONFIGURACION_SISTEMA" ADD COLUMN {_col}')
            conn.commit()
        except Exception:
            conn.rollback()
    conn.execute('INSERT INTO "CONFIGURACION_SISTEMA" (id) VALUES (1) ON CONFLICT (id) DO NOTHING')
    conn.commit()


def _hb_autorizado():
    return session.get('rol') == 'Administrador' or request.args.get('token') == _HB_TOKEN


@bp.route('/api/domotica/heartbeat', methods=['GET'])
def api_domotica_heartbeat():
    if request.args.get('token') != _HB_TOKEN:
        return jsonify({'ok': False, 'error': 'Token invalido'}), 403
    try:
        idle = max(0, int(request.args.get('idle', '99999')))
    except ValueError:
        idle = 99999
    mouse = request.args.get('mouse') == '1'
    audio = request.args.get('audio') == '1'
    ventana = (request.args.get('ventana') or '')[:100]
    with get_db_connection() as conn:
        _asegurar_domotica_presencia(conn)
        cfg = conn.execute(
            'SELECT presencia_ventana_seg, laptop_last_seen FROM "CONFIGURACION_SISTEMA" WHERE id = 1'
        ).fetchone()
        ventana_seg = (cfg['presencia_ventana_seg'] if cfg and cfg['presencia_ventana_seg'] else 360)
        prev_seen = cfg['laptop_last_seen'] if cfg else None
        if mouse:
            disparador = '🖱 Mouse'
        elif audio:
            disparador = '🔊 Audio'
        elif idle < ventana_seg:
            disparador = '⌨️ Teclado'
        else:
            disparador = 'Sin actividad'
        activo = idle < ventana_seg
        if activo and prev_seen is None:
            transicion = 'llego'
        elif (not activo) and prev_seen is not None:
            transicion = 'se-fue'
        else:
            transicion = None
        conn.execute(
            'UPDATE "CONFIGURACION_SISTEMA" SET laptop_last_seen = CASE WHEN %s THEN NOW() ELSE NULL END,'
            ' laptop_idle_seg = %s, laptop_ventana = %s, laptop_disparador = %s WHERE id = 1',
            (activo, idle, ventana, disparador),
        )
        conn.execute(
            'INSERT INTO presencia_eventos (idle_seg, resultado, disparador, ventana_activa)'
            ' VALUES (%s, %s, %s, %s)',
            (idle, 'activo' if activo else 'ausente', disparador, ventana),
        )
        conn.execute(
            'DELETE FROM presencia_eventos WHERE id NOT IN'
            ' (SELECT id FROM presencia_eventos ORDER BY id DESC LIMIT 30)'
        )
        conn.commit()
    # Fase 2: comando leido de pc_comando (switches LAN + pc/apagar)
    return jsonify({'ok': True, 'activo': activo, 'idle': idle,
                    'disparador': disparador, 'transicion': transicion, 'comando': None})


@bp.route('/api/domotica/presencia/estado', methods=['GET'])
def api_domotica_presencia_estado():
    if not _hb_autorizado():
        return jsonify({'ok': False, 'error': 'Sin acceso'}), 403
    with get_db_connection() as conn:
        _asegurar_domotica_presencia(conn)
        row = conn.execute(
            'SELECT presencia_ventana_seg, laptop_last_seen, laptop_idle_seg, laptop_ventana,'
            ' laptop_disparador, EXTRACT(EPOCH FROM (NOW() - laptop_last_seen)) AS hace_seg'
            ' FROM "CONFIGURACION_SISTEMA" WHERE id = 1'
        ).fetchone()
        ventana = (row['presencia_ventana_seg'] if row and row['presencia_ventana_seg'] else 360)
        last = row['laptop_last_seen'] if row else None
        hace = float(row['hace_seg']) if row and row['hace_seg'] is not None else None
        activo = last is not None and hace is not None and hace < ventana
        iso = last.replace(tzinfo=_BOGOTA).isoformat() if last else None
    return jsonify({'ok': True, 'activo': activo,
                    'idle_seg': row['laptop_idle_seg'] if row else None,
                    'ventana_seg': ventana,
                    'ventana_activa': row['laptop_ventana'] if row else None,
                    'disparador': row['laptop_disparador'] if row else None,
                    'last_seen': iso,
                    'hace_seg': int(hace) if hace is not None else None})


@bp.route('/api/domotica/presencia/eventos', methods=['GET'])
def api_domotica_presencia_eventos():
    if not _hb_autorizado():
        return jsonify({'ok': False, 'error': 'Sin acceso'}), 403
    with get_db_connection() as conn:
        _asegurar_domotica_presencia(conn)
        rows = conn.execute(
            'SELECT id, registrado_en, idle_seg, resultado, disparador, ventana_activa'
            ' FROM presencia_eventos ORDER BY id DESC LIMIT 30'
        ).fetchall()
    eventos = [{
        'id': r['id'],
        'registrado_en': r['registrado_en'].replace(tzinfo=_BOGOTA).isoformat() if r['registrado_en'] else None,
        'idle_seg': r['idle_seg'], 'resultado': r['resultado'],
        'disparador': r['disparador'], 'ventana_activa': r['ventana_activa'],
    } for r in rows]
    return jsonify({'ok': True, 'eventos': eventos})


@bp.route('/api/domotica/config/presencia', methods=['POST'])
def api_domotica_config_presencia():
    if session.get('rol') != 'Administrador':
        return jsonify({'ok': False, 'error': 'Sin acceso'}), 403
    data = request.get_json(silent=True) or {}
    sets, params = [], []
    for campo, clave in (('presencia_ventana_seg', 'ventana_seg'),
                         ('presencia_inactividad_seg', 'inactividad_seg')):
        try:
            val = int(data.get(clave, 0))
        except (TypeError, ValueError):
            continue
        if val > 0:
            sets.append(f'{campo} = %s')
            params.append(val)
    if not sets:
        return jsonify({'ok': False, 'error': 'Sin cambios validos'}), 400
    with get_db_connection() as conn:
        _asegurar_domotica_presencia(conn)
        conn.execute(f'UPDATE "CONFIGURACION_SISTEMA" SET {", ".join(sets)} WHERE id = 1', params)
        conn.commit()
        row = conn.execute(
            'SELECT presencia_ventana_seg, presencia_inactividad_seg'
            ' FROM "CONFIGURACION_SISTEMA" WHERE id = 1'
        ).fetchone()
    return jsonify({'ok': True, 'ventana_seg': row['presencia_ventana_seg'],
                    'inactividad_seg': row['presencia_inactividad_seg']})



def _asegurar_domotica_switches(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS domotica_switches (
            id SERIAL PRIMARY KEY,
            nombre TEXT NOT NULL,
            tuya_device_id TEXT UNIQUE NOT NULL,
            local_key TEXT DEFAULT '',
            ip TEXT DEFAULT '',
            estado_actual BOOLEAN DEFAULT FALSE,
            ultima_accion TIMESTAMP NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS domotica_ordenes (
            id SERIAL PRIMARY KEY,
            switch_id INTEGER REFERENCES domotica_switches(id),
            accion TEXT NOT NULL,
            estado TEXT DEFAULT 'pendiente',
            creada_en TIMESTAMP DEFAULT NOW(),
            entregada_en TIMESTAMP NULL
        )
    """)
    conn.commit()


@bp.route('/api/domotica/switch', methods=['POST'])
def api_domotica_switch_upsert():
    if session.get('rol') != 'Administrador':
        return jsonify({'ok': False, 'error': 'Sin acceso'}), 403
    data = request.get_json(silent=True) or {}
    nombre = (data.get('nombre') or '').strip()
    dev = (data.get('tuya_device_id') or '').strip()
    if not nombre or not dev:
        return jsonify({'ok': False, 'error': 'nombre + tuya_device_id exigidos'}), 400
    key = (data.get('local_key') or '').strip()
    ip = (data.get('ip') or '').strip()
    with get_db_connection() as conn:
        _asegurar_domotica_switches(conn)
        row = conn.execute(
            'INSERT INTO domotica_switches (nombre, tuya_device_id, local_key, ip)'
            ' VALUES (%s, %s, %s, %s)'
            ' ON CONFLICT (tuya_device_id) DO UPDATE SET nombre = EXCLUDED.nombre,'
            ' local_key = EXCLUDED.local_key, ip = EXCLUDED.ip RETURNING id',
            (nombre, dev, key, ip),
        ).fetchone()
        conn.commit()
    return jsonify({'ok': True, 'sid': row['id']})


@bp.route('/api/domotica/switches', methods=['GET'])
def api_domotica_switches():
    if not _hb_autorizado():
        return jsonify({'ok': False, 'error': 'Sin acceso'}), 403
    with get_db_connection() as conn:
        _asegurar_domotica_switches(conn)
        rows = conn.execute(
            'SELECT id, nombre, tuya_device_id, ip, estado_actual, ultima_accion'
            ' FROM domotica_switches ORDER BY id'
        ).fetchall()
    return jsonify({'ok': True, 'switches': [{
        'sid': r['id'], 'nombre': r['nombre'], 'tuya_device_id': r['tuya_device_id'],
        'ip': r['ip'], 'estado': bool(r['estado_actual']),
        'ultima_accion': r['ultima_accion'].replace(tzinfo=_BOGOTA).isoformat() if r['ultima_accion'] else None,
    } for r in rows]})


@bp.route('/api/domotica/switch/<int:sid>/toggle', methods=['POST'])
def api_domotica_switch_toggle(sid):
    if session.get('rol') != 'Administrador':
        return jsonify({'ok': False, 'error': 'Sin acceso'}), 403
    data = request.get_json(silent=True) or {}
    accion = (data.get('accion') or '').strip().lower()
    if accion not in ('on', 'off'):
        return jsonify({'ok': False, 'error': 'accion = on|off'}), 400
    with get_db_connection() as conn:
        _asegurar_domotica_switches(conn)
        sw = conn.execute('SELECT id FROM domotica_switches WHERE id = %s', (sid,)).fetchone()
        if not sw:
            return jsonify({'ok': False, 'error': 'Switch inexistente'}), 404
        row = conn.execute(
            "INSERT INTO domotica_ordenes (switch_id, accion) VALUES (%s, %s) RETURNING id",
            (sid, accion),
        ).fetchone()
        conn.execute(
            'DELETE FROM domotica_ordenes WHERE id NOT IN'
            ' (SELECT id FROM domotica_ordenes ORDER BY id DESC LIMIT 100)'
        )
        conn.commit()
    return jsonify({'ok': True, 'orden_id': row['id'], 'sid': sid, 'accion': accion})


@bp.route('/api/domotica/agente/config', methods=['GET'])
def api_domotica_agente_config():
    if request.args.get('token') != _HB_TOKEN:
        return jsonify({'ok': False, 'error': 'Token invalido'}), 403
    with get_db_connection() as conn:
        _asegurar_domotica_switches(conn)
        rows = conn.execute(
            'SELECT id, tuya_device_id, local_key, ip FROM domotica_switches ORDER BY id'
        ).fetchall()
    return jsonify({'ok': True, 'switches': [{
        'sid': r['id'], 'device_id': r['tuya_device_id'],
        'local_key': r['local_key'] or '', 'ip': r['ip'] or '',
    } for r in rows]})


@bp.route('/api/domotica/agente/ordenes', methods=['GET'])
def api_domotica_agente_ordenes():
    if request.args.get('token') != _HB_TOKEN:
        return jsonify({'ok': False, 'error': 'Token invalido'}), 403
    with get_db_connection() as conn:
        _asegurar_domotica_switches(conn)
        rows = conn.execute(
            "SELECT o.id, o.switch_id, o.accion, s.tuya_device_id, s.local_key, s.ip"
            " FROM domotica_ordenes o JOIN domotica_switches s ON s.id = o.switch_id"
            " WHERE o.estado = 'pendiente' ORDER BY o.id"
        ).fetchall()
        if rows:
            conn.execute(
                "UPDATE domotica_ordenes SET estado = 'entregada', entregada_en = NOW()"
                " WHERE id = ANY(%s)", ([r['id'] for r in rows],),
            )
            conn.commit()
    return jsonify({'ok': True, 'ordenes': [{
        'id': r['id'], 'sid': r['switch_id'], 'accion': r['accion'],
        'device_id': r['tuya_device_id'], 'local_key': r['local_key'] or '', 'ip': r['ip'] or '',
    } for r in rows]})


@bp.route('/api/domotica/agente/estados', methods=['POST'])
def api_domotica_agente_estados():
    if request.args.get('token') != _HB_TOKEN:
        return jsonify({'ok': False, 'error': 'Token invalido'}), 403
    data = request.get_json(silent=True) or {}
    estados = data.get('estados') or {}
    if not isinstance(estados, dict):
        return jsonify({'ok': False, 'error': 'estados = {sid: 0|1}'}), 400
    n = 0
    with get_db_connection() as conn:
        _asegurar_domotica_switches(conn)
        for sid, val in estados.items():
            try:
                sid_i = int(sid)
            except (TypeError, ValueError):
                continue
            if val not in (0, 1, True, False, '0', '1'):
                continue
            conn.execute(
                'UPDATE domotica_switches SET estado_actual = %s, ultima_accion = NOW() WHERE id = %s',
                (val in (1, True, '1'), sid_i),
            )
            n += 1
        conn.commit()
    return jsonify({'ok': True, 'actualizados': n})
def job_verificar_switches():
    """Tarea APScheduler — Reglas presencia->switches (pdte diseno)."""
    pass
