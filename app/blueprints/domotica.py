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


def job_verificar_switches():
    """Tarea APScheduler — Fase 2 (switches LAN)."""
    pass
