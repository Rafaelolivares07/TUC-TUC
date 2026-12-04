import re
import uuid
import unicodedata
import secrets
from datetime import datetime, timedelta

from flask import (Blueprint, abort, current_app, jsonify, make_response, redirect,
                   render_template, render_template_string, request, session, url_for)

from ..db import get_db_connection

bp = Blueprint('vendedor', __name__)

_COOKIE_DISPOSITIVO = 'tuctuc_device'


def _slug(nombre):
    n = unicodedata.normalize('NFD', nombre)
    n = ''.join(c for c in n if unicodedata.category(c) != 'Mn')
    n = n.lower().strip()
    n = re.sub(r'[^a-z0-9\s-]', '', n)
    n = re.sub(r'[\s-]+', '-', n).strip('-')
    return n[:60] or 'negocio'


def _tercero_id_por_tel(tel):
    try:
        conn = get_db_connection()
        row = conn.execute("SELECT id FROM terceros WHERE telefono = %s LIMIT 1", (tel,)).fetchone()
        conn.close()
        return row['id'] if row else None
    except Exception:
        return None


def _migrar_contactos_alias_vendedor(conn, nombre, vendedor_id):
    if not nombre or not vendedor_id:
        return
    origen = conn.execute(
        """
        SELECT id FROM terceros
        WHERE id <> %s
          AND nombre ILIKE %s
          AND (telefono IS NULL OR telefono = '')
        ORDER BY id DESC LIMIT 1
        """,
        (vendedor_id, nombre)
    ).fetchone()
    if not origen:
        return
    conn.execute(
        "UPDATE contactos SET tercero_id = %s, negocio_id = %s WHERE tercero_id = %s",
        (vendedor_id, vendedor_id, origen['id'])
    )


def _asegurar_tablas(conn):
    from app.asegurar import asegurar_una_vez
    return asegurar_una_vez('vendedor.tablas', lambda: _asegurar_tablas_impl(conn))


def _asegurar_tablas_impl(conn):
    for sql in [
        """CREATE TABLE IF NOT EXISTS citas_vendedor (
            id SERIAL PRIMARY KEY, vendedor_cod VARCHAR(50), tipo_negocio VARCHAR(20),
            subtipo VARCHAR(20) DEFAULT 'menu_dia', negocio_slug VARCHAR(100),
            nombre_negocio VARCHAR(200), nombre_dueno VARCHAR(200), telefono VARCHAR(20),
            fecha_hora TIMESTAMP, estado VARCHAR(20) DEFAULT 'pendiente',
            notas TEXT, negocio_id INTEGER, created_at TIMESTAMP DEFAULT NOW())""",
        """CREATE TABLE IF NOT EXISTS plantillas_crm (
            id SERIAL PRIMARY KEY, tercero_id INTEGER NOT NULL,
            titulo VARCHAR(80) NOT NULL, cuerpo TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT NOW())""",
        """CREATE TABLE IF NOT EXISTS plantillas_crm_envios (
            id SERIAL PRIMARY KEY, plantilla_id INTEGER, contacto_id INTEGER NOT NULL,
            vendedor_id INTEGER NOT NULL, medio VARCHAR(20) DEFAULT 'whatsapp',
            mensaje_enviado TEXT, negocio_id INTEGER, created_at TIMESTAMP DEFAULT NOW())""",
        """CREATE TABLE IF NOT EXISTS vendedor_negocios (
            id SERIAL PRIMARY KEY, vendedor_id INTEGER NOT NULL, negocio_id INTEGER NOT NULL,
            activo BOOLEAN DEFAULT TRUE, created_at TIMESTAMP DEFAULT NOW(),
            UNIQUE(vendedor_id, negocio_id))""",
        """CREATE TABLE IF NOT EXISTS contactos (
            id SERIAL PRIMARY KEY, negocio_id INTEGER, tercero_id INTEGER,
            nombre VARCHAR(200), telefono VARCHAR(20), chat_token TEXT,
            created_at TIMESTAMP DEFAULT NOW())""",
        """CREATE TABLE IF NOT EXISTS terceros_telefonos (
            id SERIAL PRIMARY KEY, tercero_id INTEGER NOT NULL REFERENCES terceros(id) ON DELETE CASCADE,
            telefono VARCHAR(50) NOT NULL, created_at TIMESTAMP DEFAULT NOW())""",
        """CREATE TABLE IF NOT EXISTS terceros_dispositivos (
            dispositivo_id VARCHAR(64) PRIMARY KEY,
            tercero_id INTEGER NOT NULL REFERENCES terceros(id) ON DELETE CASCADE,
            last_seen TIMESTAMP DEFAULT NOW())""",
        """CREATE TABLE IF NOT EXISTS vendedor_invitaciones (
            token VARCHAR(64) PRIMARY KEY,
            tercero_id INTEGER NOT NULL,
            negocio_id INTEGER NOT NULL,
            invitador_id INTEGER NOT NULL,
            usado BOOLEAN DEFAULT FALSE,
            creado_en TIMESTAMP DEFAULT NOW())""",
    ]:
        try:
            conn.execute(sql)
        except Exception:
            pass
    for sql in [
        "ALTER TABLE plantillas_crm_envios ALTER COLUMN plantilla_id DROP NOT NULL",
        "ALTER TABLE plantillas_crm_envios ADD COLUMN IF NOT EXISTS medio VARCHAR(20) DEFAULT 'whatsapp'",
        "ALTER TABLE plantillas_crm_envios ADD COLUMN IF NOT EXISTS mensaje_enviado TEXT",
        "ALTER TABLE plantillas_crm_envios ADD COLUMN IF NOT EXISTS negocio_id INTEGER",
        "ALTER TABLE citas_vendedor ADD COLUMN IF NOT EXISTS negocio_id INTEGER",
        "ALTER TABLE contactos ADD COLUMN IF NOT EXISTS chat_token TEXT",
        "ALTER TABLE contactos ADD COLUMN IF NOT EXISTS tercero_id INTEGER",
        "ALTER TABLE contactos ADD COLUMN IF NOT EXISTS direccion TEXT",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS cartera_estado VARCHAR(20) DEFAULT 'pendiente'",
    ]:
        try:
            conn.execute(sql)
        except Exception:
            pass
    conn.commit()


def _get_device_id():
    dev = request.cookies.get(_COOKIE_DISPOSITIVO, '')
    if len(dev) < 8:
        dev = uuid.uuid4().hex
    return dev


def _set_device_cookie(resp, dev):
    resp.set_cookie(_COOKIE_DISPOSITIVO, dev, max_age=365 * 24 * 3600,
                    httponly=True, samesite='Lax')


def _vincular_dispositivo(conn, dev, tercero_id):
    conn.execute("""
        INSERT INTO terceros_dispositivos (dispositivo_id, tercero_id, last_seen)
        VALUES (%s, %s, NOW())
        ON CONFLICT (dispositivo_id) DO UPDATE
        SET tercero_id = EXCLUDED.tercero_id, last_seen = NOW()
    """, (dev, tercero_id))


def _enviar_telegram_vendedor(chat_id, texto):
    try:
        import requests
        token = current_app.config.get('TELEGRAM_BOT_TOKEN')
        if not token or not chat_id:
            return False
        r = requests.post(
            f'https://api.telegram.org/bot{token}/sendMessage',
            json={'chat_id': chat_id, 'text': texto}, timeout=8)
        return r.ok
    except Exception:
        return False


@bp.before_request
def _reconocer_dispositivo():
    if session.get('usuario_id'):
        return
    dev = request.cookies.get(_COOKIE_DISPOSITIVO, '')
    if len(dev) < 8:
        return
    try:
        conn = get_db_connection()
        row = conn.execute("""
            SELECT d.tercero_id, t.nombre
            FROM terceros_dispositivos d JOIN terceros t ON t.id = d.tercero_id
            WHERE d.dispositivo_id = %s AND d.last_seen >= NOW() - INTERVAL '90 days'
            LIMIT 1
        """, (dev,)).fetchone()
        if row:
            conn.execute("UPDATE terceros_dispositivos SET last_seen = NOW() WHERE dispositivo_id = %s", (dev,))
            conn.commit()
            session['usuario_id'] = row['tercero_id']
            session['chat_tercero_id'] = row['tercero_id']
            session['nombre'] = row['nombre'] or ''
            session['rol'] = 'Vendedor'
            session['dispositivo_id'] = dev
            session.permanent = True
        conn.close()
    except Exception:
        try: conn.close()
        except: pass


# ── API ───────────────────────────────────────────────────────────────────────

@bp.route('/api/vendedor/identificar', methods=['POST'])
def api_vendedor_identificar():
    data     = request.get_json()
    nombre   = data.get('nombre', '').strip()
    telefono = ''.join(filter(str.isdigit, data.get('telefono', '')))
    if not nombre:
        return jsonify({'ok': False, 'error': 'Nombre requerido'}), 400
    if len(telefono) < 10:
        return jsonify({'ok': False, 'error': 'Celular debe tener al menos 10 dígitos'}), 400

    # Si el usuario ya está logueado como Admin/Restaurante/Tienda, evitamos sobreescribir su sesión
    if session.get('rol') in ('Administrador', 'ClienteVFP', 'Restaurante', 'Tienda'):
        try:
            conn = get_db_connection()
            t = conn.execute("SELECT id, nombre FROM terceros WHERE telefono = %s LIMIT 1", (telefono,)).fetchone()
            conn.close()
            tid = t['id'] if t else None
            return jsonify({'ok': True, 'tercero_id': tid, 'nombre': nombre, 'telefono': telefono})
        except Exception as e:
            try: conn.close()
            except: pass
            return jsonify({'ok': False, 'error': str(e)}), 500

    dev = _get_device_id()
    try:
        conn = get_db_connection()
        t = conn.execute("SELECT id, nombre, telefono, telegram_chat_id FROM terceros WHERE telefono = %s LIMIT 1", (telefono,)).fetchone()
        if t:
            tid = t['id']
            ligado = conn.execute(
                "SELECT 1 FROM terceros_dispositivos WHERE dispositivo_id = %s AND tercero_id = %s",
                (dev, tid)).fetchone()
            if not ligado and t['telegram_chat_id']:
                codigo = data.get('token_codigo', '').strip()
                if not codigo:
                    cod = str(secrets.randbelow(900000) + 100000)
                    session['login_token'] = cod
                    session['login_tel'] = telefono
                    session['login_exp'] = (datetime.utcnow() + timedelta(minutes=10)).isoformat()
                    session.modified = True
                    _enviar_telegram_vendedor(t['telegram_chat_id'],
                                              f"Código de acceso TUC TUC: {cod}")
                    conn.close()
                    return jsonify({'ok': True, 'necesita_token': True, 'telefono': telefono})
                if (session.get('login_token') != codigo or
                        session.get('login_tel') != telefono or
                        session.get('login_exp', '') < datetime.utcnow().isoformat()):
                    conn.close()
                    return jsonify({'ok': False, 'error': 'Código inválido o vencido'}), 400
                session.pop('login_token', None); session.pop('login_tel', None); session.pop('login_exp', None)
            conn.execute("UPDATE terceros SET nombre=%s WHERE id=%s", (nombre, tid))
            nom = t['nombre']
        else:
            cur = conn.execute("INSERT INTO terceros (nombre, telefono) VALUES (%s, %s) RETURNING id", (nombre, telefono))
            tid = cur.fetchone()[0]
            nom = nombre
        _asegurar_tablas(conn)
        _vincular_dispositivo(conn, dev, tid)
        _migrar_contactos_alias_vendedor(conn, nombre, tid)
        conn.commit()
        conn.close()

        # Guardar en sesión para permitir acceso a la captura de ventas sin rol admin
        session['usuario_id'] = tid
        session['chat_tercero_id'] = tid
        session['nombre'] = nom
        session['rol'] = 'Vendedor'
        session['dispositivo_id'] = dev
        session.permanent = True
        session.modified = True

        resp = jsonify({'ok': True, 'tercero_id': tid, 'nombre': nom, 'telefono': telefono})
        _set_device_cookie(resp, dev)
        return resp
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/logout', methods=['POST'])
def api_vendedor_logout():
    dev = request.cookies.get(_COOKIE_DISPOSITIVO, '')
    try:
        if len(dev) >= 8:
            conn = get_db_connection()
            conn.execute("DELETE FROM terceros_dispositivos WHERE dispositivo_id = %s", (dev,))
            conn.commit()
            conn.close()
    except Exception:
        try: conn.close()
        except: pass
    session.clear()
    resp = jsonify({'ok': True})
    if len(dev) >= 8:
        resp.delete_cookie(_COOKIE_DISPOSITIVO)
    return resp


@bp.route('/api/vendedor/invitar', methods=['POST'])
def api_vendedor_invitar():
    uid = session.get('usuario_id')
    if not uid:
        return jsonify({'ok': False, 'error': 'Debes estar identificado para invitar'}), 401
    data       = request.get_json()
    negocio_id = data.get('negocio_id')
    tercero_id = data.get('tercero_id')
    nombre     = (data.get('nombre') or '').strip()
    telefono   = ''.join(filter(str.isdigit, data.get('telefono') or ''))
    rol        = session.get('rol', '')
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)

        # Resolver negocio por slug (paneles admin) si no viene negocio_id
        if not negocio_id and data.get('negocio_slug'):
            slug = (data.get('negocio_slug') or '').strip()
            if data.get('tipo_negocio') == 'tienda':
                r = conn.execute("SELECT tercero_id FROM tiendas WHERE slug = %s", (slug,)).fetchone()
                negocio_id = r['tercero_id'] if r else None
            else:
                r = conn.execute("SELECT tercero_id, admin_id FROM restaurantes WHERE slug = %s", (slug,)).fetchone()
                negocio_id = (r['tercero_id'] or r['admin_id']) if r else None

        if not negocio_id:
            conn.close()
            return jsonify({'ok': False, 'error': 'Negocio requerido'}), 400

        # Solo vendedores deben estar vinculados al negocio; admins ya controlan el panel.
        # Un tercero tipo 'admin' (como el dueño de la plataforma) puede invitar a cualquier
        # negocio, igual que en api_vendedor_mis_negocios donde ve todos los negocios.
        es_admin_tercero = conn.execute(
            "SELECT 1 FROM terceros WHERE id = %s AND tipo_tercero = 'admin'",
            (uid,)).fetchone()
        if rol != 'Administrador' and rol != 'ClienteVFP' and not es_admin_tercero:
            vinculo = conn.execute(
                "SELECT 1 FROM vendedor_negocios WHERE vendedor_id = %s AND negocio_id = %s AND activo = TRUE",
                (uid, negocio_id)).fetchone()
            if not vinculo:
                conn.close()
                return jsonify({'ok': False, 'error': 'No estás vinculado a ese negocio'}), 403

        if tercero_id:
            t = conn.execute("SELECT id, nombre, telefono FROM terceros WHERE id = %s", (tercero_id,)).fetchone()
            if not t:
                conn.close()
                return jsonify({'ok': False, 'error': 'El tercero no existe'}), 404
            tid, nombre, telefono = t['id'], t['nombre'] or '', t['telefono'] or ''
        else:
            if not nombre or len(telefono) < 10:
                conn.close()
                return jsonify({'ok': False, 'error': 'Nombre y celular (mín. 10 dígitos) requeridos'}), 400
            existente = conn.execute("SELECT id FROM terceros WHERE telefono = %s LIMIT 1", (telefono,)).fetchone()
            if existente:
                tid = existente['id']
                conn.execute("UPDATE terceros SET nombre = %s WHERE id = %s", (nombre, tid))
            else:
                cur = conn.execute("INSERT INTO terceros (nombre, telefono) VALUES (%s, %s) RETURNING id", (nombre, telefono))
                tid = cur.fetchone()['id']

        conn.execute("""
            INSERT INTO vendedor_negocios (vendedor_id, negocio_id, activo)
            VALUES (%s, %s, TRUE)
            ON CONFLICT (vendedor_id, negocio_id) DO UPDATE SET activo = TRUE
        """, (tid, negocio_id))

        token = secrets.token_urlsafe(24)
        conn.execute(
            "INSERT INTO vendedor_invitaciones (token, tercero_id, negocio_id, invitador_id) VALUES (%s, %s, %s, %s)",
            (token, tid, negocio_id, uid))
        conn.commit()
        conn.close()
        enlace = request.host_url.rstrip('/') + '/vendedor?invite=' + token
        return jsonify({'ok': True, 'enlace': enlace, 'tercero_id': tid,
                        'nombre': nombre, 'telefono': telefono})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


def _procesar_invitacion(token):
    dev = _get_device_id()
    try:
        with get_db_connection() as conn:
            invitacion = conn.execute("""
                UPDATE vendedor_invitaciones SET usado = TRUE
                WHERE token = %s AND usado IS FALSE
                RETURNING tercero_id, negocio_id
            """, (token,)).fetchone()
            if not invitacion:
                return False
            tercero = conn.execute(
                "SELECT id, nombre FROM terceros WHERE id = %s",
                (invitacion['tercero_id'],),
            ).fetchone()
            if not tercero:
                return False
            conn.execute("""
                INSERT INTO vendedor_negocios (vendedor_id, negocio_id, activo)
                VALUES (%s, %s, TRUE)
                ON CONFLICT (vendedor_id, negocio_id) DO UPDATE SET activo = TRUE
            """, (tercero['id'], invitacion['negocio_id']))
            _vincular_dispositivo(conn, dev, tercero['id'])
            conn.commit()
    except Exception:
        current_app.logger.exception('Error al confirmar una invitación de Vendedor')
        return False
    session.clear()
    session.update(usuario_id=tercero['id'], chat_tercero_id=tercero['id'],
                   nombre=tercero['nombre'] or '', rol='Vendedor', dispositivo_id=dev)
    session.permanent = True
    return True


@bp.route('/api/vendedor/citas', methods=['GET'])
def api_vendedor_citas_get():
    cod = request.args.get('cod', '').strip()
    if not cod:
        return jsonify({'ok': False, 'error': 'cod requerido'}), 400
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        rows = conn.execute("""
            SELECT id, tipo_negocio, subtipo, negocio_slug, nombre_negocio,
                   nombre_dueno, telefono, fecha_hora, estado, notas
            FROM citas_vendedor
            WHERE vendedor_cod = %s AND fecha_hora >= NOW() - INTERVAL '2 hours'
            ORDER BY fecha_hora ASC LIMIT 30
        """, (cod,)).fetchall()
        conn.close()
        result = []
        for r in rows:
            d = dict(r)
            if d['fecha_hora']:
                d['fecha_hora'] = d['fecha_hora'].strftime('%Y-%m-%dT%H:%M')
            result.append(d)
        return jsonify({'ok': True, 'citas': result})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/cita', methods=['POST'])
def api_vendedor_cita_post():
    data           = request.get_json()
    vendedor_cod   = data.get('vendedor_cod', '').strip()
    tipo           = data.get('tipo', '').strip()
    subtipo        = data.get('subtipo', 'menu_dia').strip()
    nombre_neg     = data.get('nombre_negocio', '').strip()
    nombre_due     = data.get('nombre_dueno', '').strip()
    telefono       = ''.join(filter(str.isdigit, data.get('telefono', '')))
    fecha_hora_str = data.get('fecha_hora', '').strip()
    negocio_id_crm = data.get('negocio_id')

    if not vendedor_cod:
        return jsonify({'ok': False, 'error': 'Código de vendedor requerido'}), 400
    if tipo not in ('restaurante', 'tienda', 'taller'):
        return jsonify({'ok': False, 'error': 'Tipo de negocio inválido'}), 400
    if not nombre_neg or not nombre_due:
        return jsonify({'ok': False, 'error': 'Nombre del negocio y del dueño requeridos'}), 400
    if len(telefono) < 10:
        return jsonify({'ok': False, 'error': 'Celular debe tener al menos 10 dígitos'}), 400
    if not fecha_hora_str:
        return jsonify({'ok': False, 'error': 'Fecha y hora requeridas'}), 400
    try:
        fecha_hora = datetime.fromisoformat(fecha_hora_str)
    except Exception:
        return jsonify({'ok': False, 'error': 'Formato de fecha inválido'}), 400

    negocio_slug = _slug(nombre_neg)
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)

        franja_ini = fecha_hora - timedelta(minutes=90)
        franja_fin = fecha_hora + timedelta(minutes=90)
        choque = conn.execute("""
            SELECT nombre_negocio, fecha_hora FROM citas_vendedor
            WHERE vendedor_cod = %s AND estado NOT IN ('descartada','cerrada')
              AND fecha_hora BETWEEN %s AND %s
        """, (vendedor_cod, franja_ini, franja_fin)).fetchone()
        if choque:
            hora_ocup = choque['fecha_hora'].strftime('%H:%M')
            conn.close()
            return jsonify({'ok': False, 'error': f'Horario ocupado: tienes cita con {choque["nombre_negocio"]} a las {hora_ocup}. Deja al menos 1h 30min.'}), 400

        token_acceso = uuid.uuid4().hex
        # Tercero del dueño (persona)
        t = conn.execute("SELECT id FROM terceros WHERE telefono = %s LIMIT 1", (telefono,)).fetchone()
        if t:
            admin_id = t['id']
            conn.execute("UPDATE terceros SET nombre = %s WHERE id = %s", (nombre_due, admin_id))
        else:
            admin_id = conn.execute(
                "INSERT INTO terceros (nombre, telefono, tipo_tercero) VALUES (%s, %s, 'persona') RETURNING id",
                (nombre_due, telefono)
            ).fetchone()[0]
        conn.commit()

        if tipo == 'restaurante':
            existente = conn.execute("SELECT slug FROM restaurantes WHERE slug = %s", (negocio_slug,)).fetchone()
            if existente:
                negocio_slug = negocio_slug + '-' + uuid.uuid4().hex[:4]
            negocio_tercero_id = conn.execute(
                "INSERT INTO terceros (nombre, tipo_tercero) VALUES (%s, 'negocio') RETURNING id", (nombre_neg,)
            ).fetchone()[0]
            conn.execute("""
                INSERT INTO restaurantes (nombre, slug, tipo_restaurante, admin_id, admin_nombre,
                    admin_telefono, token_acceso, dias_pagados, activo, tercero_id, ref_vendedor)
                VALUES (%s, %s, %s, %s, %s, %s, %s, 0, TRUE, %s, %s)
            """, (nombre_neg, negocio_slug, subtipo, admin_id, nombre_due, telefono, token_acceso, negocio_tercero_id, vendedor_cod))
        elif tipo == 'tienda':
            from datetime import date
            existente = conn.execute("SELECT slug FROM tiendas WHERE slug = %s", (negocio_slug,)).fetchone()
            if existente:
                negocio_slug = negocio_slug + '-' + uuid.uuid4().hex[:4]
            negocio_tercero_id = conn.execute(
                "INSERT INTO terceros (nombre, tipo_tercero) VALUES (%s, 'negocio') RETURNING id", (nombre_neg,)
            ).fetchone()[0]
            conn.execute("""
                INSERT INTO tiendas (nombre, slug, admin_id, admin_nombre, admin_telefono,
                    token_acceso, dias_pagados, fecha_vence, activo, tercero_id, ref_vendedor)
                VALUES (%s, %s, %s, %s, %s, %s, 0, %s, TRUE, %s, %s)
            """, (nombre_neg, negocio_slug, admin_id, nombre_due, telefono, token_acceso, date.today(), negocio_tercero_id, vendedor_cod))
        conn.commit()

        conn.execute("""
            INSERT INTO citas_vendedor (vendedor_cod, tipo_negocio, subtipo, negocio_slug,
                nombre_negocio, nombre_dueno, telefono, fecha_hora, negocio_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (vendedor_cod, tipo, subtipo, negocio_slug, nombre_neg, nombre_due, telefono, fecha_hora, negocio_id_crm))
        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'slug': negocio_slug, 'tipo': tipo})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/cita/<int:cita_id>/estado', methods=['POST'])
def api_vendedor_cita_estado(cita_id):
    data   = request.get_json()
    estado = data.get('estado', '').strip()
    notas  = data.get('notas', '').strip()
    if estado not in ('pendiente', 'hecha', 'cerrada', 'descartada'):
        return jsonify({'ok': False, 'error': 'Estado inválido'}), 400
    try:
        conn = get_db_connection()
        conn.execute("UPDATE citas_vendedor SET estado=%s, notas=%s WHERE id=%s", (estado, notas or None, cita_id))
        conn.commit()
        conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/buscar-tercero')
def api_vendedor_buscar_tercero():
    tel = request.args.get('tel', '').strip().replace(' ', '')
    if not tel:
        return jsonify({'ok': False, 'encontrado': False})
    try:
        conn = get_db_connection()
        t = conn.execute(
            "SELECT id, nombre, telefono FROM terceros WHERE REGEXP_REPLACE(telefono,'[^0-9]','','g') ILIKE %s LIMIT 1",
            ('%' + tel[-7:] + '%',)
        ).fetchone()
        conn.close()
        if t:
            return jsonify({'ok': True, 'encontrado': True, 'id': t['id'], 'nombre': t['nombre'] or '', 'telefono': t['telefono'] or ''})
        return jsonify({'ok': True, 'encontrado': False})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'encontrado': False, 'error': str(e)})


@bp.route('/api/vendedor/buscar-terceros')
def api_vendedor_buscar_terceros():
    q = request.args.get('q', '').strip()
    if len(q) < 2:
        return jsonify([])
    q_digits = ''.join(filter(str.isdigit, q))
    try:
        conn = get_db_connection()
        if q_digits:
            rows = conn.execute("""
                SELECT id, nombre, telefono
                FROM terceros
                WHERE nombre ILIKE %s
                   OR REGEXP_REPLACE(COALESCE(telefono, ''), '[^0-9]', '', 'g') ILIKE %s
                ORDER BY nombre
                LIMIT 8
            """, ('%' + q + '%', '%' + q_digits + '%')).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, nombre, telefono FROM terceros WHERE nombre ILIKE %s ORDER BY nombre LIMIT 8",
                ('%' + q + '%',)
            ).fetchall()
        conn.close()
        return jsonify([{'id': r['id'], 'nombre': r['nombre'] or '', 'telefono': r['telefono'] or ''} for r in rows])
    except Exception:
        try: conn.close()
        except: pass
        return jsonify([])


@bp.route('/api/vendedor/buscar-negocios')
def api_vendedor_buscar_negocios():
    q = request.args.get('q', '').strip()
    if len(q) < 2:
        return jsonify([])
    resultados = []
    try:
        conn = get_db_connection()
        try:
            rows = conn.execute("SELECT id, nombre, 'restaurante' as tipo FROM restaurantes WHERE nombre ILIKE %s ORDER BY nombre LIMIT 5", ('%' + q + '%',)).fetchall()
            resultados.extend([{'id': r['id'], 'nombre': r['nombre'], 'tipo': r['tipo']} for r in rows])
        except Exception:
            pass
        try:
            rows = conn.execute("SELECT id, nombre, 'tienda' as tipo FROM tiendas WHERE nombre ILIKE %s ORDER BY nombre LIMIT 5", ('%' + q + '%',)).fetchall()
            resultados.extend([{'id': r['id'], 'nombre': r['nombre'], 'tipo': r['tipo']} for r in rows])
        except Exception:
            pass
        conn.close()
    except Exception:
        pass
    return jsonify(resultados[:10])


@bp.route('/api/vendedor/contactos')
def api_vendedor_contactos_lista():
    tel = request.args.get('tel', '').strip()
    if not tel:
        return jsonify({'ok': False, 'error': 'tel requerido'}), 400
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        tercero = conn.execute(
            "SELECT id, nombre FROM terceros WHERE telefono = %s LIMIT 1",
            (tel,)
        ).fetchone()
        if not tercero:
            conn.close()
            return jsonify({'ok': True, 'contactos': []})
        tid = tercero['id']
        _migrar_contactos_alias_vendedor(conn, tercero['nombre'], tid)
        conn.commit()
        rows = conn.execute("""
            SELECT c.id, c.nombre, c.telefono, c.created_at::text,
                   COALESCE(c.chat_token,
                       (SELECT conv.token FROM conversaciones conv
                        JOIN terceros t2 ON t2.id = conv.invitado_id
                        WHERE conv.activa = TRUE AND c.telefono IS NOT NULL
                          AND REGEXP_REPLACE(COALESCE(t2.telefono,''),'[^0-9]','','g')
                              = REGEXP_REPLACE(c.telefono,'[^0-9]','','g')
                        LIMIT 1)
                   ) AS chat_token
            FROM contactos c WHERE c.tercero_id = %s ORDER BY c.nombre NULLS LAST
        """, (tid,)).fetchall()
        conn.close()
        return jsonify({'ok': True, 'contactos': [dict(r) for r in rows]})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/contactos/importar', methods=['POST'])
def api_vendedor_contactos_importar():
    data = request.get_json()
    tel_vendedor = (data.get('tel') or '').strip()
    lista = data.get('contactos', [])
    if not tel_vendedor or not lista:
        return jsonify({'ok': False, 'error': 'tel y contactos requeridos'}), 400
    tid = _tercero_id_por_tel(tel_vendedor)
    if not tid:
        return jsonify({'ok': False, 'error': 'Vendedor no encontrado — registrate primero'}), 404
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        insertados = omitidos = 0
        for c in lista:
            nombre = (c.get('nombre') or '').strip()
            telefono = (c.get('telefono') or '').strip()
            if telefono.startswith('00'):
                telefono = '+' + telefono[2:]
            if not (nombre or telefono):
                continue
            if telefono:
                existe = conn.execute("SELECT 1 FROM contactos WHERE tercero_id = %s AND telefono = %s", (tid, telefono)).fetchone()
                if existe:
                    omitidos += 1
                    continue
            conn.execute("INSERT INTO contactos (negocio_id, nombre, telefono, tercero_id) VALUES (%s, %s, %s, %s)", (tid, nombre or None, telefono or None, tid))
            insertados += 1
        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'insertados': insertados, 'omitidos': omitidos})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/contactos/reclamar', methods=['POST'])
def api_vendedor_contactos_reclamar():
    data = request.get_json() or {}
    tel  = (data.get('tel') or '').strip()
    if not tel:
        return jsonify({'ok': False, 'error': 'tel requerido'}), 400
    tid = _tercero_id_por_tel(tel)
    if not tid:
        return jsonify({'ok': False, 'error': 'Vendedor no encontrado'}), 404
    try:
        conn = get_db_connection()
        result = conn.execute("UPDATE contactos SET tercero_id = %s WHERE tercero_id IS NULL", (tid,))
        actualizados = result.rowcount
        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'actualizados': actualizados})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/contactos/<int:cid>', methods=['DELETE'])
def api_vendedor_contactos_eliminar(cid):
    tel = request.args.get('tel', '').strip()
    tid = _tercero_id_por_tel(tel) if tel else None
    try:
        conn = get_db_connection()
        if tid:
            conn.execute("DELETE FROM contactos WHERE id = %s AND tercero_id = %s", (cid, tid))
        else:
            conn.execute("DELETE FROM contactos WHERE id = %s", (cid,))
        conn.commit()
        conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/contactos/<int:cid>/chat', methods=['POST'])
def api_vendedor_contacto_chat(cid):
    data = request.get_json() or {}
    tel_vendedor = (data.get('tel') or '').strip()
    if not tel_vendedor:
        return jsonify({'ok': False, 'error': 'tel requerido'}), 400
    vendedor_tid = _tercero_id_por_tel(tel_vendedor)
    if not vendedor_tid:
        return jsonify({'ok': False, 'error': 'Vendedor no encontrado'}), 404
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        contacto = conn.execute(
            "SELECT id, nombre, telefono, chat_token FROM contactos WHERE id = %s AND tercero_id = %s",
            (cid, vendedor_tid)
        ).fetchone()
        if not contacto:
            conn.close()
            return jsonify({'ok': False, 'error': 'Contacto no encontrado'}), 404

        if contacto['chat_token']:
            conv = conn.execute("SELECT token, activa FROM conversaciones WHERE token = %s", (contacto['chat_token'],)).fetchone()
            if conv and conv['activa']:
                conn.close()
                host = request.host_url.rstrip('/')
                return jsonify({'ok': True, 'token': conv['token'], 'link': f"{host}/chat/{conv['token']}", 'nuevo': False})

        invitado_id = None
        if contacto['telefono']:
            tel_limpio = ''.join(filter(str.isdigit, contacto['telefono']))
            t = conn.execute(
                "SELECT id FROM terceros WHERE REGEXP_REPLACE(COALESCE(telefono,''),'[^0-9]','','g') = %s LIMIT 1",
                (tel_limpio,)
            ).fetchone()
            if t:
                invitado_id = t['id']

        if not invitado_id:
            token_chat = secrets.token_urlsafe(12)
            inv = conn.execute(
                "INSERT INTO terceros (nombre, token_chat, tipo_tercero, telefono) VALUES (%s, %s, 'invitado', %s) RETURNING id",
                (contacto['nombre'] or 'Invitado', token_chat, contacto['telefono'])
            ).fetchone()
            invitado_id = inv['id']

        token_conv = secrets.token_urlsafe(12)
        conn.execute(
            "INSERT INTO conversaciones (creador_id, invitado_id, token, nombre_invitado, origen) VALUES (%s, %s, %s, %s, 'vendedor') RETURNING id",
            (vendedor_tid, invitado_id, token_conv, contacto['nombre'] or 'Invitado')
        )
        conn.execute("UPDATE contactos SET chat_token = %s WHERE id = %s", (token_conv, cid))
        conn.commit()
        conn.close()
        host = request.host_url.rstrip('/')
        return jsonify({'ok': True, 'token': token_conv, 'link': f"{host}/chat/{token_conv}", 'nuevo': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/plantillas')
def api_vendedor_plantillas_lista():
    tel = request.args.get('tel', '').strip()
    tid = _tercero_id_por_tel(tel) if tel else None
    if not tid:
        return jsonify({'ok': True, 'plantillas': []})
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        rows = conn.execute("SELECT id, titulo, cuerpo FROM plantillas_crm ORDER BY id").fetchall()
        conn.close()
        return jsonify({'ok': True, 'plantillas': [dict(r) for r in rows]})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/plantillas', methods=['POST'])
def api_vendedor_plantillas_crear():
    data   = request.get_json() or {}
    tel    = (data.get('tel') or '').strip()
    titulo = (data.get('titulo') or '').strip()[:80]
    cuerpo = (data.get('cuerpo') or '').strip()
    if not titulo or not cuerpo:
        return jsonify({'ok': False, 'error': 'titulo y cuerpo requeridos'}), 400
    tid = _tercero_id_por_tel(tel) if tel else None
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        existe = conn.execute("SELECT id FROM plantillas_crm WHERE LOWER(TRIM(cuerpo)) = LOWER(TRIM(%s)) LIMIT 1", (cuerpo,)).fetchone()
        if existe:
            conn.close()
            return jsonify({'ok': True, 'id': existe['id'], 'titulo': titulo, 'cuerpo': cuerpo, 'duplicado': True})
        nueva = conn.execute("INSERT INTO plantillas_crm (tercero_id, titulo, cuerpo) VALUES (%s,%s,%s) RETURNING id", (tid, titulo, cuerpo)).fetchone()
        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'id': nueva[0], 'titulo': titulo, 'cuerpo': cuerpo})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/plantillas/<int:pid>', methods=['DELETE'])
def api_vendedor_plantillas_eliminar(pid):
    try:
        conn = get_db_connection()
        conn.execute("DELETE FROM plantillas_crm WHERE id = %s", (pid,))
        conn.commit()
        conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/plantillas/<int:pid>', methods=['PUT'])
def api_vendedor_plantillas_editar(pid):
    data   = request.get_json() or {}
    titulo = (data.get('titulo') or '').strip()[:80]
    cuerpo = (data.get('cuerpo') or '').strip()
    if not titulo or not cuerpo:
        return jsonify({'ok': False, 'error': 'titulo y cuerpo requeridos'}), 400
    try:
        conn = get_db_connection()
        conn.execute("UPDATE plantillas_crm SET titulo=%s, cuerpo=%s WHERE id=%s", (titulo, cuerpo, pid))
        conn.commit()
        conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/plantillas/envio', methods=['POST'])
def api_vendedor_plantillas_envio():
    data            = request.get_json() or {}
    plantilla_id    = data.get('plantilla_id')
    contacto_id     = data.get('contacto_id')
    tel_vendedor    = (data.get('tel_vendedor') or '').strip()
    medio           = (data.get('medio') or 'whatsapp').strip()
    mensaje_enviado = (data.get('mensaje_enviado') or '').strip() or None
    negocio_id      = data.get('negocio_id')
    if not contacto_id:
        return jsonify({'ok': False, 'error': 'contacto_id requerido'}), 400
    vendedor_id = _tercero_id_por_tel(tel_vendedor) if tel_vendedor else None
    if not vendedor_id:
        return jsonify({'ok': False, 'error': 'vendedor no identificado'}), 400
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        conn.execute(
            "INSERT INTO plantillas_crm_envios (plantilla_id, contacto_id, vendedor_id, medio, mensaje_enviado, negocio_id) VALUES (%s,%s,%s,%s,%s,%s)",
            (plantilla_id, contacto_id, vendedor_id, medio, mensaje_enviado, negocio_id)
        )
        conn.commit()
        conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/envios')
def api_vendedor_envios_general():
    tel        = request.args.get('tel', '').strip()
    negocio_id = request.args.get('negocio_id', type=int)
    vendedor_id = _tercero_id_por_tel(tel) if tel else None
    if not vendedor_id:
        return jsonify({'ok': True, 'envios': []})
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        filtro = "WHERE e.vendedor_id = %s AND (e.negocio_id = %s OR e.negocio_id IS NULL)" if negocio_id else "WHERE e.vendedor_id = %s"
        params = (vendedor_id, negocio_id) if negocio_id else (vendedor_id,)
        rows = conn.execute(f"""
            SELECT e.id, e.medio, e.created_at::text, e.contacto_id,
                   c.nombre AS contacto_nombre, c.telefono AS contacto_tel,
                   p.titulo AS plantilla_titulo,
                   COALESCE(e.mensaje_enviado, p.cuerpo) AS texto_enviado
            FROM plantillas_crm_envios e
            JOIN contactos c ON c.id = e.contacto_id
            LEFT JOIN plantillas_crm p ON p.id = e.plantilla_id
            {filtro} ORDER BY e.created_at DESC LIMIT 100
        """, params).fetchall()
        conn.close()
        return jsonify({'ok': True, 'envios': [dict(r) for r in rows]})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/envios/<int:envio_id>', methods=['DELETE'])
def api_vendedor_envio_eliminar(envio_id):
    try:
        conn = get_db_connection()
        conn.execute("DELETE FROM plantillas_crm_envios WHERE id = %s", (envio_id,))
        conn.commit()
        conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/envios/contacto/<int:cid>')
def api_vendedor_envios_contacto(cid):
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        rows = conn.execute("""
            SELECT e.medio, e.created_at::text, tv.nombre AS vendedor_nombre,
                   p.titulo AS plantilla_titulo, p.cuerpo AS plantilla_cuerpo
            FROM plantillas_crm_envios e
            JOIN terceros tv ON tv.id = e.vendedor_id
            LEFT JOIN plantillas_crm p ON p.id = e.plantilla_id
            WHERE e.contacto_id = %s ORDER BY e.created_at DESC
        """, (cid,)).fetchall()
        conn.close()
        return jsonify({'ok': True, 'envios': [dict(r) for r in rows]})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/mis-negocios')
def api_vendedor_mis_negocios():
    tel = request.args.get('tel', '').strip()
    vendedor_id = _tercero_id_por_tel(tel) if tel else None
    if not vendedor_id:
        return jsonify({'ok': False, 'error': 'vendedor no identificado'}), 400
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)

        # Solo negocios vinculados explícitamente al vendedor
        negocios = []
        es_admin = conn.execute(
            "SELECT 1 FROM terceros WHERE id = %s AND tipo_tercero = 'admin'",
            (vendedor_id,)).fetchone()
        if es_admin:
            # Superadmin ve todos los negocios activos del sistema
            rows_rest = conn.execute(
                "SELECT tercero_id AS id, nombre, 'tercero' AS tipo FROM restaurantes WHERE activo = TRUE AND tercero_id IS NOT NULL"
            ).fetchall()
            rows_tie = conn.execute(
                "SELECT tercero_id AS id, nombre, 'tienda' AS tipo FROM tiendas WHERE activo = TRUE AND tercero_id IS NOT NULL"
            ).fetchall()
            negocios.extend([dict(r) for r in rows_rest] + [dict(r) for r in rows_tie])
        rows = conn.execute("""
            SELECT vn.negocio_id AS id, t.nombre, 'tercero' AS tipo
            FROM vendedor_negocios vn JOIN terceros t ON t.id = vn.negocio_id
            WHERE vn.vendedor_id = %s AND vn.activo = TRUE ORDER BY vn.created_at ASC
        """, (vendedor_id,)).fetchall()
        negocios += [dict(r) for r in rows]
        try:
            tienda_rows = conn.execute("""
                SELECT tv.tienda_id, ti.nombre, ti.tercero_id, ti.admin_id
                FROM tienda_vendedores tv JOIN tiendas ti ON ti.id = tv.tienda_id
                WHERE tv.vendedor_id = %s AND tv.activo = TRUE ORDER BY tv.created_at ASC
            """, (vendedor_id,)).fetchall()
            for row in tienda_rows:
                d = dict(row)
                tid = d['tercero_id']
                if not tid or tid == d['admin_id']:
                    existing = conn.execute("SELECT id FROM terceros WHERE nombre = %s AND telefono IS NULL LIMIT 1", (d['nombre'],)).fetchone()
                    if existing:
                        tid = existing['id']
                    else:
                        new_t = conn.execute("INSERT INTO terceros (nombre) VALUES (%s) RETURNING id", (d['nombre'],)).fetchone()
                        tid = new_t['id']
                    conn.execute("UPDATE tiendas SET tercero_id = %s WHERE id = %s", (tid, d['tienda_id']))
                negocios.append({'id': tid, 'nombre': d['nombre'], 'tipo': 'tienda'})
            conn.commit()
        except Exception:
            pass
        
        conn.close()
        vistos = set()
        unicos = []
        for n in negocios:
            if n['id'] not in vistos:
                vistos.add(n['id'])
                unicos.append(n)
        return jsonify({'ok': True, 'negocios': unicos})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


def _obtener_negocio_id_y_nombre(conn, ref):
    try:
        nid = int(ref)
        # Buscar por ID de fila en tiendas
        t = conn.execute("SELECT tercero_id, nombre FROM tiendas WHERE id = %s", (nid,)).fetchone()
        if t: return t['tercero_id'], t['nombre']
        
        # Buscar por ID de fila en restaurantes
        r = conn.execute("SELECT tercero_id, nombre FROM restaurantes WHERE id = %s", (nid,)).fetchone()
        if r: return r['tercero_id'], r['nombre']
        
        # Buscar por tercero_id en tiendas
        t = conn.execute("SELECT tercero_id, nombre FROM tiendas WHERE tercero_id = %s", (nid,)).fetchone()
        if t: return t['tercero_id'], t['nombre']
        
        # Buscar por tercero_id en restaurantes
        r = conn.execute("SELECT tercero_id, nombre FROM restaurantes WHERE tercero_id = %s", (nid,)).fetchone()
        if r: return r['tercero_id'], r['nombre']
    except ValueError:
        pass
    
    t = conn.execute("SELECT tercero_id, nombre FROM tiendas WHERE slug = %s AND activo = TRUE", (ref,)).fetchone()
    if t: return t['tercero_id'], t['nombre']
    
    r = conn.execute("SELECT tercero_id, nombre FROM restaurantes WHERE slug = %s AND activo = TRUE", (ref,)).fetchone()
    if r: return r['tercero_id'], r['nombre']
    
    return None, None


@bp.route('/vendedor/captura-ventas/<negocio_ref>')
def vendedor_captura_ventas(negocio_ref):
    from flask import render_template
    
    # Soporte para login directo por parámetro tel en la URL
    tel_param = request.args.get('tel', '').strip()
    if tel_param:
        if session.get('rol') not in ('Administrador', 'ClienteVFP', 'Restaurante', 'Tienda'):
            clean_tel = ''.join(filter(str.isdigit, tel_param))
            if len(clean_tel) >= 10:
                try:
                    conn = get_db_connection()
                    t = conn.execute("SELECT id, nombre, telefono FROM terceros WHERE telefono = %s LIMIT 1", (clean_tel,)).fetchone()
                    if t:
                        session['usuario_id'] = t['id']
                        session['chat_tercero_id'] = t['id']
                        session['nombre'] = t['nombre']
                        session['rol'] = 'Vendedor'
                    conn.close()
                except Exception:
                    pass

    conn = get_db_connection()
    negocio_id, negocio_nombre = _obtener_negocio_id_y_nombre(conn, negocio_ref)
    conn.close()
    
    if not negocio_id:
        return "Negocio no encontrado", 404
    
    return render_template('vendedor_pedido.html',
                           negocio_id=negocio_id,
                           negocio_nombre=negocio_nombre,
                           vendedor_nombre=session.get('nombre', ''),
                           vendedor_tercero_id=session.get('chat_tercero_id', ''))


@bp.route('/api/vendedor/buscar-mis-clientes')
def api_vendedor_buscar_mis_clientes():
    q = request.args.get('q', '').strip()
    vendedor_id = session.get('chat_tercero_id')
    if not vendedor_id:
        return jsonify([])
    
    q_digits = ''.join(filter(str.isdigit, q))
    try:
        conn = get_db_connection()
        if len(q) >= 2:
            if q_digits:
                rows = conn.execute("""
                    SELECT id, nombre, telefono 
                    FROM contactos 
                    WHERE tercero_id = %s 
                      AND (nombre ILIKE %s OR REGEXP_REPLACE(COALESCE(telefono, ''), '[^0-9]', '', 'g') ILIKE %s)
                    ORDER BY nombre 
                    LIMIT 15
                """, (vendedor_id, '%' + q + '%', '%' + q_digits + '%')).fetchall()
            else:
                rows = conn.execute("""
                    SELECT id, nombre, telefono 
                    FROM contactos 
                    WHERE tercero_id = %s 
                      AND nombre ILIKE %s 
                    ORDER BY nombre 
                    LIMIT 15
                """, (vendedor_id, '%' + q + '%')).fetchall()
        else:
            rows = conn.execute("""
                SELECT id, nombre, telefono 
                FROM contactos 
                WHERE tercero_id = %s 
                ORDER BY nombre 
                LIMIT 15
            """, (vendedor_id,)).fetchall()
        conn.close()
        return jsonify([{'id': r['id'], 'nombre': r['nombre'] or '', 'telefono': r['telefono'] or ''} for r in rows])
    except Exception:
        try: conn.close()
        except: pass
        return jsonify([])


@bp.route('/api/vendedor/<int:negocio_id>/pedido', methods=['POST'])
def api_vendedor_pedido_guardar(negocio_id):
    vendedor_id = session.get('chat_tercero_id')
    if not vendedor_id:
        return jsonify({'ok': False, 'error': 'sin_sesion'}), 401
    
    data = request.get_json() or {}
    pedido_id = data.get('pedido_id') # Opcional, para modificar
    nombre_cliente = (data.get('nombre_cliente') or '').strip()
    telefono_cliente = (data.get('telefono_cliente') or '').strip()
    notas = (data.get('notas') or '').strip()
    items = data.get('items', [])
    
    if not nombre_cliente:
        return jsonify({'ok': False, 'error': 'Nombre de cliente es requerido'}), 400
    if not items:
        return jsonify({'ok': False, 'error': 'El pedido no tiene productos'}), 400
        
    try:
        conn = get_db_connection()
        if session.get('rol') != 'Administrador':
            hab = conn.execute(
                """SELECT 1 FROM vendedor_negocios
                    WHERE vendedor_id=%s AND negocio_id=%s AND activo
                   UNION SELECT 1 FROM tienda_vendedores tv JOIN tiendas t ON t.id=tv.tienda_id
                    WHERE tv.vendedor_id=%s AND t.tercero_id=%s AND tv.activo LIMIT 1""",
                (vendedor_id, negocio_id, vendedor_id, negocio_id)).fetchone()
            if not hab:
                conn.close()
                return jsonify({'ok': False, 'error': 'No estás habilitado en este negocio.'}), 403
        # 1. Verificar si el contacto ya existe en contactos para el vendedor
        contact_row = None
        if telefono_cliente:
            contact_row = conn.execute("""
                SELECT id FROM contactos 
                WHERE tercero_id = %s AND (nombre = %s OR telefono = %s)
                LIMIT 1
            """, (vendedor_id, nombre_cliente, telefono_cliente)).fetchone()
        else:
            contact_row = conn.execute("""
                SELECT id FROM contactos 
                WHERE tercero_id = %s AND nombre = %s
                LIMIT 1
            """, (vendedor_id, nombre_cliente)).fetchone()
            
        if not contact_row:
            conn.execute("""
                INSERT INTO contactos (negocio_id, tercero_id, nombre, telefono) 
                VALUES (%s, %s, %s, %s)
            """, (negocio_id, vendedor_id, nombre_cliente, telefono_cliente or None))
            
        # 2. Buscar si tiene tercero_id asociado en terceros por telefono/nombre. Si no existe, crearlo!
        cliente_tercero_id = None
        if telefono_cliente:
            t_row = conn.execute("""
                SELECT id FROM terceros 
                WHERE telefono = %s LIMIT 1
            """, (telefono_cliente,)).fetchone()
            if t_row:
                cliente_tercero_id = t_row['id']
        if not cliente_tercero_id:
            t_row = conn.execute("""
                SELECT id FROM terceros 
                WHERE nombre = %s LIMIT 1
            """, (nombre_cliente,)).fetchone()
            if t_row:
                cliente_tercero_id = t_row['id']
                
        # Auto-crear como tercero en la tabla terceros si no existe para que aparezca en el POS
        if not cliente_tercero_id:
            cur_new = conn.execute("""
                INSERT INTO terceros (nombre, telefono, tipo_tercero) 
                VALUES (%s, %s, 'cliente') 
                RETURNING id
            """, (nombre_cliente, telefono_cliente or None))
            cliente_tercero_id = cur_new.fetchone()[0]
                 
        # 3. Calcular total
        total = 0.0
        for item in items:
            total += float(item.get('cantidad', 0)) * float(item.get('precio_unitario', 0))
            
        # 4. Insertar o actualizar en pedidos
        if pedido_id:
            # Verificar si existe y pertenece al vendedor y está pendiente
            ped = conn.execute("SELECT id, estado FROM pedidos WHERE id = %s AND id_tercero_cajero = %s", (pedido_id, vendedor_id)).fetchone()
            if not ped:
                conn.close()
                return jsonify({'ok': False, 'error': 'Pedido no encontrado'}), 404
            if ped['estado'] != 'premontado':
                conn.close()
                return jsonify({'ok': False, 'error': 'No se puede modificar un pedido que ya fue cobrado/entregado'}), 400
                
            conn.execute("""
                UPDATE pedidos 
                SET cliente_id = %s, nombre_cliente = %s, telefono_cliente = %s, 
                    total = %s, notas = %s, subtotal_productos = %s, fecha = CURRENT_TIMESTAMP
                WHERE id = %s
            """, (cliente_tercero_id, nombre_cliente, telefono_cliente or None, total, notas or None, total, pedido_id))
            
            # Eliminar items antiguos
            conn.execute("DELETE FROM pedido_items WHERE pedido_id = %s", (pedido_id,))
        else:
            # Insertar pedido nuevo
            cur_ped = conn.execute("""
                INSERT INTO pedidos (
                    negocio_id, cliente_id, nombre_cliente, telefono_cliente, 
                    estado, id_tercero_cajero, total, fecha, notas, subtotal_productos, tipo
                ) VALUES (%s, %s, %s, %s, 'premontado', %s, %s, CURRENT_TIMESTAMP, %s, %s, 'pedido_vendedor') 
                RETURNING id
            """, (negocio_id, cliente_tercero_id, nombre_cliente, telefono_cliente or None, vendedor_id, total, notas or None, total)).fetchone()
            pedido_id = cur_ped['id']
            
        # 5. Insertar en pedido_items
        for item in items:
            prod_id = item.get('producto_id')
            qty = float(item.get('cantidad', 0))
            price = float(item.get('precio_unitario', 0))
            
            p_row = conn.execute("SELECT nombre FROM productos WHERE id = %s", (prod_id,)).fetchone()
            prod_name = p_row['nombre'] if p_row else 'Producto desconocido'
            
            conn.execute("""
                INSERT INTO pedido_items (pedido_id, producto_id, nombre_producto, cantidad, precio_unitario) 
                VALUES (%s, %s, %s, %s, %s)
            """, (pedido_id, prod_id, prod_name, qty, price))
            
        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'pedido_id': pedido_id, 'documento_numero': f"PEDIDO-{pedido_id}"})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/<int:negocio_id>/productos')
def api_vendedor_productos(negocio_id):
    try:
        conn = get_db_connection()
        rows = conn.execute("""
            SELECT p.id, p.nombre, p.categoria, p.precio,
                   p.codigo_barra, p.iva_pct, p.disponible, p.orden,
                   COALESCE(s.stock, 0) AS stock
            FROM productos p
            LEFT JOIN (
                SELECT producto_id, SUM(stock) AS stock
                FROM saldos_inventario
                WHERE negocio_id = %s
                GROUP BY producto_id
            ) s ON s.producto_id = p.id
            WHERE p.negocio_id = %s AND p.disponible = TRUE AND p.precio > 0
            ORDER BY p.categoria, p.orden, p.nombre
        """, (negocio_id, negocio_id)).fetchall()
        conn.close()
        return jsonify({'ok': True, 'productos': [dict(r) for r in rows]})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500



@bp.route('/api/vendedor/<int:negocio_id>/pedidos-recientes')
def api_vendedor_pedidos_recientes(negocio_id):
    vendedor_id = session.get('chat_tercero_id')
    if not vendedor_id:
        return jsonify({'ok': False, 'error': 'sin_sesion'}), 401
        
    try:
        conn = get_db_connection()
        rows = conn.execute("""
            SELECT p.id, p.nombre_cliente, p.telefono_cliente, p.total, p.estado, p.fecha::text, p.notas,
                   COALESCE(p.cartera_estado, 'pendiente') AS cartera_estado,
                   p.id_tercero_cajero, t.nombre AS vendedor_nombre
            FROM pedidos p
            LEFT JOIN terceros t ON t.id = p.id_tercero_cajero
            WHERE p.negocio_id = %s AND p.tipo = 'pedido_vendedor'
            ORDER BY p.id DESC
            LIMIT 100
        """, (negocio_id,)).fetchall()
        
        pedidos_list = []
        for r in rows:
            pedidos_list.append({
                'id': r['id'],
                'nombre_cliente': r['nombre_cliente'] or '',
                'telefono_cliente': r['telefono_cliente'] or '',
                'total': float(r['total'] or 0),
                'estado': r['estado'],
                'fecha': r['fecha'],
                'notas': r['notas'] or '',
                'cartera_estado': r['cartera_estado'],
                'id_tercero_cajero': r['id_tercero_cajero'],
                'vendedor_nombre': r['vendedor_nombre'] or 'Vendedor',
                'items': []
            })
            
        if pedidos_list:
            pedido_ids = [p['id'] for p in pedidos_list]
            # Use tuple of list to support SQL IN operator
            items_rows = conn.execute("""
                SELECT pedido_id, cantidad, nombre_producto, precio_unitario
                FROM pedido_items 
                WHERE pedido_id IN %s
            """, (tuple(pedido_ids),)).fetchall()
            
            items_by_pedido = {}
            for it in items_rows:
                pid = it['pedido_id']
                if pid not in items_by_pedido:
                    items_by_pedido[pid] = []
                items_by_pedido[pid].append({
                    'cantidad': float(it['cantidad']),
                    'nombre_producto': it['nombre_producto'],
                    'precio_unitario': float(it['precio_unitario'] or 0)
                })
                
            for p in pedidos_list:
                p['items'] = items_by_pedido.get(p['id'], [])
                
        conn.close()
        return jsonify({'ok': True, 'pedidos': pedidos_list})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/pedido/<int:pedido_id>')
def api_vendedor_pedido_detalle(pedido_id):
    vendedor_id = session.get('chat_tercero_id')
    if not vendedor_id:
        return jsonify({'ok': False, 'error': 'sin_sesion'}), 401
    
    try:
        conn = get_db_connection()
        ped = conn.execute("""
            SELECT id, nombre_cliente, telefono_cliente, total, notas, estado
            FROM pedidos 
            WHERE id = %s AND id_tercero_cajero = %s
        """, (pedido_id, vendedor_id)).fetchone()
        
        if not ped:
            conn.close()
            return jsonify({'ok': False, 'error': 'Pedido no encontrado'}), 404
            
        items_rows = conn.execute("""
            SELECT pi.producto_id, pi.nombre_producto, pi.cantidad, pi.precio_unitario, COALESCE(p.stock, 0) AS stock
            FROM pedido_items pi
            LEFT JOIN (
                SELECT producto_id, COALESCE(stock, 0) AS stock 
                FROM saldos_inventario 
                WHERE bodega = 1
            ) p ON p.producto_id = pi.producto_id
            WHERE pi.pedido_id = %s
        """, (pedido_id,)).fetchall()
        
        items = []
        for it in items_rows:
            items.append({
                'producto_id': it['producto_id'],
                'nombre_producto': it['nombre_producto'],
                'cantidad': float(it['cantidad']),
                'precio_unitario': float(it['precio_unitario']),
                'stock': float(it['stock'] or 0)
            })
            
        conn.close()
        return jsonify({
            'ok': True,
            'id': ped['id'],
            'nombre_cliente': ped['nombre_cliente'] or '',
            'telefono_cliente': ped['telefono_cliente'] or '',
            'total': float(ped['total']),
            'notas': ped['notas'] or '',
            'estado': ped['estado'],
            'items': items
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/pedido/<int:pedido_id>/eliminar', methods=['POST'])
def api_vendedor_pedido_eliminar(pedido_id):
    vendedor_id = session.get('chat_tercero_id')
    if not vendedor_id:
        return jsonify({'ok': False, 'error': 'sin_sesion'}), 401
    
    try:
        conn = get_db_connection()
        ped = conn.execute("SELECT id, estado FROM pedidos WHERE id = %s AND id_tercero_cajero = %s", (pedido_id, vendedor_id)).fetchone()
        if not ped:
            conn.close()
            return jsonify({'ok': False, 'error': 'Pedido no encontrado'}), 404
        if ped['estado'] != 'premontado':
            conn.close()
            return jsonify({'ok': False, 'error': 'No se puede eliminar un pedido ya cobrado/entregado'}), 400
            
        conn.execute("DELETE FROM pedido_items WHERE pedido_id = %s", (pedido_id,))
        conn.execute("DELETE FROM pedidos WHERE id = %s", (pedido_id,))
        conn.commit()
        conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/vendedor/pedido/<int:pedido_id>/toggle-cartera', methods=['POST'])
def api_vendedor_pedido_toggle_cartera(pedido_id):
    vendedor_id = session.get('chat_tercero_id')
    if not vendedor_id:
        return jsonify({'ok': False, 'error': 'sin_sesion'}), 401
    
    try:
        conn = get_db_connection()
        ped = conn.execute("SELECT id, cartera_estado FROM pedidos WHERE id = %s AND id_tercero_cajero = %s", (pedido_id, vendedor_id)).fetchone()
        if not ped:
            conn.close()
            return jsonify({'ok': False, 'error': 'Pedido no encontrado'}), 404
        
        nuevo_estado = 'pagado' if ped['cartera_estado'] == 'pendiente' else 'pendiente'
        conn.execute("UPDATE pedidos SET cartera_estado = %s WHERE id = %s", (nuevo_estado, pedido_id))
        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'nuevo_estado': nuevo_estado})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── Dashboard ─────────────────────────────────────────────────────────────────

def _pantalla_invitacion(token=None, csrf=None, status=200):
    respuesta = make_response(render_template('vendedor_invitacion.html', token=token, csrf=csrf), status)
    respuesta.headers['Cache-Control'] = 'no-store'
    respuesta.headers['Referrer-Policy'] = 'no-referrer'
    return respuesta


@bp.post('/vendedor/invitacion')
def confirmar_invitacion():
    csrf = session.get('vendedor_invitacion_csrf')
    recibido = request.form.get('csrf', '')
    if not csrf or not secrets.compare_digest(csrf.encode(), recibido.encode()):
        abort(400, 'Abre otra vez el enlace de acceso y pulsa Continuar.')
    token = request.form.get('invite', '').strip()
    if not token or len(token) > 64 or not _procesar_invitacion(token):
        return _pantalla_invitacion(status=410)

    respuesta = redirect(url_for('vendedor.vendedor_dashboard'), code=303)
    _set_device_cookie(respuesta, session['dispositivo_id'])
    return respuesta


@bp.route('/vendedor')
def vendedor_dashboard():
    invite = request.args.get('invite', '').strip()
    if invite:
        if len(invite) > 64:
            return _pantalla_invitacion(status=410)
        csrf = session.get('vendedor_invitacion_csrf')
        if not csrf:
            csrf = session['vendedor_invitacion_csrf'] = secrets.token_urlsafe(24)
        return _pantalla_invitacion(invite, csrf)

    oferta = None
    if (request.args.get('oferta') or '').strip().isdigit():
        try:
            from .marketplace import _ficha_campana, _ganas_promotor, _oferta
            from ..marketplace_comisiones import asegurar_comisiones, importe_promotor, obtener_o_crear_campana
            asegurar_comisiones()
            promotor_id = _tv_vendedor()
            conn = get_db_connection()
            try:
                ficha = _ficha_campana(conn, int(request.args.get('oferta')))
                if ficha:
                    cond = conn.execute(
                        """SELECT comision_pct, parte_promotor_pct FROM marketplace_condiciones
                            WHERE producto_id=%s AND negocio_id=%s AND activa""",
                        (ficha["id"], ficha["negocio_id"])).fetchone()
                    enlace = ""
                    if cond and promotor_id and promotor_id != ficha["negocio_id"]:
                        codigo, _nuevo = obtener_o_crear_campana(
                            conn, ficha["id"], ficha["negocio_id"], "promotor", promotor_id)
                        conn.commit()
                        enlace = "https://tuc-tuc.co" + url_for("marketplace.portada", campana=codigo)
                    of = _oferta(ficha)
                    ganas_num = 0
                    try:
                        if cond:
                            ganas_num = importe_promotor(ficha["precio"], cond["comision_pct"], cond["parte_promotor_pct"])
                    except (TypeError, ValueError):
                        ganas_num = 0
                    oferta = dict(id=ficha["id"], nombre=of["nombre"], negocio=of["negocio"],
                                  precio=of["precio"], precio_num=of["precio_num"],
                                  imagen=of["imagen"], enlace=enlace, negocio_id=ficha["negocio_id"],
                                  ganas=_ganas_promotor(ficha["precio"], cond["comision_pct"],
                                                        cond["parte_promotor_pct"]) if cond else "",
                                  ganas_num=ganas_num)
            finally:
                conn.close()
        except Exception:
            oferta = None
    vendedor_pre = {'nombre': '', 'telefono': ''}
    uid = _tv_vendedor()
    if uid:
        with get_db_connection() as conn:
            t = conn.execute("SELECT nombre,telefono FROM terceros WHERE id=%s", (uid,)).fetchone()
        if t:
            vendedor_pre = {'nombre': t['nombre'] or '', 'telefono': t['telefono'] or ''}
    volver = request.args.get('volver', '')
    if not (volver == '/catalogo' or volver.startswith('/catalogo?')) or len(volver) > 600:
        volver = '/catalogo'
    return render_template_string(_HTML,
        volver_catalogo='https://tuc-tuc.co' + volver,
        vd_nombre=vendedor_pre['nombre'],
        vd_telefono=vendedor_pre['telefono'],
        oferta=oferta)


"""Backend pedido temporal vendedor. Se inserta en vendedor.py antes de _HTML. Revisar sintaxis con py_compile."""
# ---------------------------------------------------------------------------
# Pedido temporal del vendedor (multi-dispositivo, por confirmar)
# ---------------------------------------------------------------------------

def _asegurar_temporal(conn):
    from app.asegurar import asegurar_una_vez
    asegurar_una_vez('vendedor.temporal', lambda: _asegurar_temporal_impl(conn))
    asegurar_una_vez('vendedor.temporal2', lambda: _asegurar_temporal2_impl(conn))
    return asegurar_una_vez('vendedor.temporal3', lambda: _asegurar_temporal3_impl(conn))


def _asegurar_temporal_impl(conn):
    for sql in [
        """CREATE TABLE IF NOT EXISTS pedido_vendedor_temporal (
            id SERIAL PRIMARY KEY, vendedor_id INTEGER NOT NULL,
            estado VARCHAR(20) NOT NULL DEFAULT 'abierto',
            numero INTEGER UNIQUE,
            creado_en TIMESTAMP DEFAULT NOW(),
            confirmado_en TIMESTAMP, despachado_en TIMESTAMP,
            recibido_en TIMESTAMP, anulado_en TIMESTAMP)""",
        """CREATE TABLE IF NOT EXISTS pedido_vendedor_temporal_linea (
            id SERIAL PRIMARY KEY,
            pedido_id INTEGER NOT NULL REFERENCES pedido_vendedor_temporal(id) ON DELETE CASCADE,
            producto_id INTEGER NOT NULL, negocio_id INTEGER NOT NULL,
            nombre VARCHAR(200) NOT NULL, precio NUMERIC(14,2) NOT NULL DEFAULT 0,
            cantidad NUMERIC(12,2) NOT NULL DEFAULT 1,
            campana_codigo VARCHAR(32),
            contacto_id INTEGER, contacto_nombre VARCHAR(200), contacto_telefono VARCHAR(20),
            entregado BOOLEAN NOT NULL DEFAULT FALSE,
            pagado BOOLEAN NOT NULL DEFAULT FALSE,
            ganas NUMERIC(14,2) NOT NULL DEFAULT 0)""",
        """CREATE TABLE IF NOT EXISTS pedido_vendedor_temporal_reparto (
            id SERIAL PRIMARY KEY,
            pedido_id INTEGER NOT NULL REFERENCES pedido_vendedor_temporal(id) ON DELETE CASCADE,
            negocio_id INTEGER NOT NULL, pedido_real_id INTEGER NOT NULL UNIQUE,
            UNIQUE(pedido_id, negocio_id))""",
        "CREATE SEQUENCE IF NOT EXISTS pedido_vendedor_seq",
    ]:
        conn.execute(sql)
    conn.commit()


def _asegurar_temporal2_impl(conn):
    conn.execute("ALTER TABLE pedido_vendedor_temporal"
                 " ADD COLUMN IF NOT EXISTS solicitud_estado VARCHAR(20)")
    conn.execute("ALTER TABLE pedido_vendedor_temporal"
                 " ADD COLUMN IF NOT EXISTS solicitud_en TIMESTAMP")
    conn.execute("ALTER TABLE pedido_vendedor_temporal_linea ADD COLUMN IF NOT EXISTS pagado_en TIMESTAMPTZ")
    conn.execute("ALTER TABLE pedido_vendedor_temporal_linea ADD COLUMN IF NOT EXISTS para_mi BOOLEAN NOT NULL DEFAULT FALSE")
    conn.commit()


def _asegurar_temporal3_impl(conn):
    conn.execute("ALTER TABLE pedido_vendedor_temporal ADD COLUMN IF NOT EXISTS promotor_lat NUMERIC(10,7)")
    conn.execute("ALTER TABLE pedido_vendedor_temporal ADD COLUMN IF NOT EXISTS promotor_lon NUMERIC(10,7)")
    conn.execute("ALTER TABLE pedido_vendedor_temporal_linea ADD COLUMN IF NOT EXISTS contacto_direccion TEXT")
    conn.execute("ALTER TABLE contactos ADD COLUMN IF NOT EXISTS direccion TEXT")
    conn.commit()


_TV_CANCEL_H = 12
_TV_DESPACHO_H = 48


def _tv_limites(conn, ped):
    # Ventanas evaluadas con NOW() de BD. Abierto: libre. Confirmado: 12h o
    # reactivado si el negocio incumplio las 48h de despacho.
    lim = {'cancela_hasta': None, 'despacho_hasta': None,
           'cancelable': False, 'motivo': None}
    if ped['estado'] == 'abierto':
        lim['cancelable'] = True
        lim['motivo'] = 'abierto'
        return lim
    if ped['estado'] != 'confirmado' or not ped.get('confirmado_en'):
        return lim
    r = conn.execute(
        """SELECT (confirmado_en + INTERVAL '1 hour' * %s) AS cancela_hasta,
                  (confirmado_en + INTERVAL '1 hour' * %s) AS despacho_hasta,
                  (NOW() < confirmado_en + INTERVAL '1 hour' * %s) AS en_ventana,
                  EXTRACT(EPOCH FROM (confirmado_en + INTERVAL '1 hour' * %s - NOW())) / 3600 AS horas_cancelacion,
                  EXTRACT(EPOCH FROM (confirmado_en + INTERVAL '1 hour' * %s - NOW())) / 3600 AS horas_despacho,
                  (NOW() > confirmado_en + INTERVAL '1 hour' * %s) AS vencido
             FROM pedido_vendedor_temporal WHERE id=%s""",
        (_TV_CANCEL_H, _TV_DESPACHO_H, _TV_CANCEL_H, _TV_CANCEL_H, _TV_DESPACHO_H, _TV_DESPACHO_H, ped['id'])).fetchone()
    lim['cancela_hasta'] = r['cancela_hasta'].isoformat()
    lim['despacho_hasta'] = r['despacho_hasta'].isoformat()
    lim['horas_cancelacion'] = float(r['horas_cancelacion'])
    lim['horas_despacho'] = float(r['horas_despacho'])
    if r['en_ventana']:
        lim['cancelable'] = True
        lim['motivo'] = 'ventana'
    elif r['vencido']:
        lim['cancelable'] = True
        lim['motivo'] = 'reactivado'
    return lim


def _tv_cascada_anular(conn, pedido_id):
    reales = conn.execute(
        "SELECT pedido_real_id FROM pedido_vendedor_temporal_reparto WHERE pedido_id=%s",
        (pedido_id,)).fetchall()
    for x in reales:
        conn.execute("UPDATE pedidos SET estado='anulado' WHERE id=%s", (x['pedido_real_id'],))
        conn.execute("UPDATE marketplace_comisiones_pedido SET anulada=TRUE WHERE pedido_id=%s",
                     (x['pedido_real_id'],))


def _tv_vendedor():
    verificado = session.get('marketplace_pin_id')
    if verificado and verificado == session.get('usuario_id') and session.get('rol') == 'Cliente':
        return verificado
    return session.get('chat_tercero_id')


def _tv_fila(r):
    from decimal import Decimal
    from datetime import datetime, date
    sal = {}
    for k, v in dict(r).items():
        if isinstance(v, Decimal):
            v = float(v)
        elif isinstance(v, (datetime, date)):
            v = v.isoformat()
        sal[k] = v
    return sal


def _tv_abierto(conn, vendedor_id, *, bloquear=False):
    return conn.execute(
        "SELECT * FROM pedido_vendedor_temporal WHERE vendedor_id=%s AND estado='abierto'"
        " ORDER BY id DESC LIMIT 1" + (" FOR UPDATE" if bloquear else ""),
        (vendedor_id,)).fetchone()


def _tv_lineas(conn, pedido_id):
    return conn.execute(
        "SELECT * FROM pedido_vendedor_temporal_linea WHERE pedido_id=%s ORDER BY id",
        (pedido_id,)).fetchall()


def _tv_pedido_json(conn, ped):
    sal = _tv_fila(ped)
    lineas = [_tv_fila(r) for r in _tv_lineas(conn, ped['id'])]
    sal['lineas'] = lineas
    sal['total'] = sum(float(l['precio'] or 0) * float(l['cantidad'] or 0) for l in lineas)
    sal['n'] = len(lineas)
    grupos = {}
    for linea in lineas:
        negocio_id = linea['negocio_id']
        grupos[negocio_id] = grupos.get(negocio_id, 0) + linea['precio'] * linea['cantidad']
    sal['subtotales'] = []
    if grupos:
        nombres = {r['id']: r['nombre'] for r in conn.execute(
            """SELECT x.id,COALESCE(
                      (SELECT MIN(nombre) FROM tiendas WHERE tercero_id=x.id),
                      (SELECT MIN(nombre) FROM restaurantes WHERE tercero_id=x.id),
                      x.nombre) AS nombre
                 FROM terceros x WHERE x.id=ANY(%s)
            """, (list(grupos),)).fetchall()}
        sal['subtotales'] = [
            {'nombre': nombres.get(negocio_id) or 'Negocio', 'subtotal': subtotal}
            for negocio_id, subtotal in grupos.items()
        ]
    return sal


@bp.get('/api/vendedor/temporal/contactos')
def api_temporal_contactos():
    vendedor_id = _tv_vendedor()
    if not vendedor_id:
        return jsonify(ok=False, error='sin_sesion'), 401
    with get_db_connection() as conn:
        _asegurar_tablas(conn)
        filas = conn.execute("""
            SELECT id,nombre,telefono,direccion FROM contactos WHERE tercero_id=%s ORDER BY nombre,id
        """, (vendedor_id,)).fetchall()
    return jsonify(ok=True, contactos=[dict(r) for r in filas])


@bp.get('/api/vendedor/temporal/actual')
def api_temporal_actual():
    vendedor_id = _tv_vendedor()
    if not vendedor_id:
        return jsonify({'ok': False, 'error': 'sin_sesion'}), 401
    conn = get_db_connection()
    try:
        _asegurar_temporal(conn)
        ped = _tv_abierto(conn, vendedor_id)
        return jsonify({'ok': True, 'pedido': _tv_pedido_json(conn, ped) if ped else None})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.post('/api/vendedor/temporal/agregar')
def api_temporal_agregar():
    vendedor_id = _tv_vendedor()
    if not vendedor_id:
        return jsonify({'ok': False, 'error': 'sin_sesion'}), 401
    data = request.get_json() or {}
    try:
        producto_id = int(data.get('producto_id') or 0)
        cantidad = float(data.get('cantidad') or 1)
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'error': 'Oferta inválida.'}), 400
    if not producto_id or not 0 < cantidad <= 9999999999:
        return jsonify({'ok': False, 'error': 'Oferta inválida.'}), 400
    from .marketplace import _ficha_campana, _oferta
    from ..marketplace_comisiones import asegurar_comisiones, importe_promotor, obtener_o_crear_campana
    asegurar_comisiones()
    conn = get_db_connection()
    try:
        _asegurar_temporal(conn)
        ficha = _ficha_campana(conn, producto_id)
        if not ficha:
            return jsonify({'ok': False, 'error': 'La oferta ya no está disponible.'}), 404
        if ficha['negocio_id'] == vendedor_id:
            return jsonify({'ok': False, 'error': 'Esa oferta es de tu propio negocio.'}), 400
        cond = conn.execute(
            """SELECT comision_pct, parte_promotor_pct FROM marketplace_condiciones
                WHERE producto_id=%s AND negocio_id=%s AND activa""",
            (producto_id, ficha['negocio_id'])).fetchone()
        if not cond:
            return jsonify({'ok': False, 'error': 'La oferta ya no tiene comisión.'}), 400
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"vendedor.pedido:{vendedor_id}",))
        ped = _tv_abierto(conn, vendedor_id, bloquear=True)
        if not ped:
            ped = conn.execute(
                "INSERT INTO pedido_vendedor_temporal (vendedor_id, estado)"
                " VALUES (%s,'abierto') RETURNING *",
                (vendedor_id,)).fetchone()
        codigo, _nuevo = obtener_o_crear_campana(
            conn, producto_id, ficha['negocio_id'], 'promotor', vendedor_id)
        of = _oferta(ficha)
        _g = importe_promotor(ficha['precio'], cond['comision_pct'], cond['parte_promotor_pct'])
        misma = conn.execute(
            """SELECT * FROM pedido_vendedor_temporal_linea
                WHERE pedido_id=%s AND producto_id=%s AND negocio_id=%s
                  AND contacto_id IS NULL AND NOT para_mi LIMIT 1""",
            (ped['id'], producto_id, ficha['negocio_id'])).fetchone()
        if misma:
            conn.execute(
                "UPDATE pedido_vendedor_temporal_linea SET cantidad=cantidad+%s WHERE id=%s",
                (cantidad, misma['id']))
        else:
            conn.execute(
                """INSERT INTO pedido_vendedor_temporal_linea
                   (pedido_id, producto_id, negocio_id, nombre, precio, cantidad, campana_codigo, ganas)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                (ped['id'], producto_id, ficha['negocio_id'], of['nombre'],
                 ficha['precio'], cantidad, codigo, _g))
        conn.commit()
        ped = conn.execute(
            "SELECT * FROM pedido_vendedor_temporal WHERE id=%s", (ped['id'],)).fetchone()
        return jsonify({'ok': True, 'pedido': _tv_pedido_json(conn, ped)})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def _tv_linea_de(conn, vendedor_id, linea_id, estados=('abierto',)):
    return conn.execute(
        """SELECT l.* FROM pedido_vendedor_temporal_linea l
             JOIN pedido_vendedor_temporal p ON p.id=l.pedido_id
           WHERE l.id=%s AND p.vendedor_id=%s AND p.estado = ANY(%s) FOR UPDATE OF p""",
        (linea_id, vendedor_id, list(estados))).fetchone()


@bp.post('/api/vendedor/temporal/linea/<int:linea_id>/cantidad')
def api_temporal_cantidad(linea_id):
    vendedor_id = _tv_vendedor()
    if not vendedor_id:
        return jsonify({'ok': False, 'error': 'sin_sesion'}), 401
    try:
        cantidad = float((request.get_json() or {}).get('cantidad') or 0)
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'error': 'Cantidad inválida.'}), 400
    if cantidad <= 0:
        return jsonify({'ok': False, 'error': 'Cantidad inválida.'}), 400
    conn = get_db_connection()
    try:
        _asegurar_temporal(conn)
        lin = _tv_linea_de(conn, vendedor_id, linea_id)
        if not lin:
            return jsonify({'ok': False, 'error': 'Línea no encontrada.'}), 404
        conn.execute(
            "UPDATE pedido_vendedor_temporal_linea SET cantidad=%s WHERE id=%s",
            (cantidad, linea_id))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.post('/api/vendedor/temporal/linea/<int:linea_id>/contacto')
def api_temporal_contacto(linea_id):
    vendedor_id = _tv_vendedor()
    if not vendedor_id:
        return jsonify({'ok': False, 'error': 'sin_sesion'}), 401
    datos = request.get_json() or {}
    contacto_id = datos.get('contacto_id')
    nuevo = datos.get('nuevo')
    para_mi = datos.get('para_mi', False)
    if not isinstance(para_mi, bool) or (para_mi and (contacto_id or nuevo is not None)):
        return jsonify(ok=False, error='Selecciona un solo destinatario.'), 400
    try:
        contacto_id = int(contacto_id) if contacto_id else None
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'error': 'Contacto inválido.'}), 400
    conn = get_db_connection()
    try:
        _asegurar_temporal(conn)
        lin = _tv_linea_de(conn, vendedor_id, linea_id, ('abierto', 'confirmado'))
        if not lin:
            return jsonify({'ok': False, 'error': 'Línea no encontrada.'}), 404
        nombre, telefono = None, None
        if nuevo is not None:
            from .marketplace import _telefono, _texto
            nombre = _texto(nuevo.get('nombre'), 100) if isinstance(nuevo, dict) else ''
            telefono = _telefono(nuevo.get('telefono')) if nombre else ''
            direccion = _texto(nuevo.get('direccion'), 200) if isinstance(nuevo, dict) else ''
            if not nombre or not telefono:
                return jsonify(ok=False, error='Escribe el nombre y un celular colombiano válido.'), 400
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"vendedor.contacto:{vendedor_id}:{telefono}",))
            c = conn.execute("""
                SELECT id,nombre,telefono FROM contactos WHERE tercero_id=%s
                  AND regexp_replace(COALESCE(telefono,''),'[^0-9]','','g') IN (%s,%s) ORDER BY id LIMIT 1
            """, (vendedor_id, telefono, "57" + telefono)).fetchone()
            if not c:
                c = conn.execute("""
                    INSERT INTO contactos (negocio_id,nombre,telefono,tercero_id,direccion)
                    VALUES (%s,%s,%s,%s,%s) RETURNING id,nombre,telefono
                """, (vendedor_id, nombre, telefono, vendedor_id, direccion or None)).fetchone()
            contacto_id, nombre, telefono = c['id'], c['nombre'], c['telefono']
            if direccion:
                conn.execute("UPDATE contactos SET direccion=%s WHERE id=%s", (direccion, contacto_id))
        elif contacto_id:
            c = conn.execute(
                "SELECT id, nombre, telefono FROM contactos WHERE id=%s AND tercero_id=%s",
                (contacto_id, vendedor_id)).fetchone()
            if not c:
                return jsonify({'ok': False, 'error': 'Contacto inválido.'}), 400
            nombre, telefono = c['nombre'], c['telefono']
        conn.execute(
            """UPDATE pedido_vendedor_temporal_linea
                  SET contacto_id=%s, contacto_nombre=%s, contacto_telefono=%s, para_mi=%s,
                      pagado=CASE WHEN contacto_id IS NOT DISTINCT FROM %s AND para_mi=%s
                                  THEN pagado ELSE FALSE END,
                      pagado_en=CASE WHEN contacto_id IS NOT DISTINCT FROM %s AND para_mi=%s
                                     THEN pagado_en END
                WHERE id=%s""",
            (contacto_id, nombre, telefono, para_mi, contacto_id, para_mi, contacto_id, para_mi, linea_id))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.post('/api/vendedor/temporal/linea/<int:linea_id>/marca')
def api_temporal_marca(linea_id):
    vendedor_id = _tv_vendedor()
    if not vendedor_id:
        return jsonify({'ok': False, 'error': 'sin_sesion'}), 401
    data = request.get_json() or {}
    sets, params = [], []
    if 'entregado' in data:
        sets.append('entregado=%s')
        params.append(bool(data['entregado']))
    if 'pagado' in data:
        sets.append('pagado=%s')
        sets.append('pagado_en=CASE WHEN %s THEN COALESCE(pagado_en,NOW()) END')
        params.extend([bool(data['pagado'])] * 2)
    if not sets:
        return jsonify({'ok': False, 'error': 'Nada que marcar.'}), 400
    conn = get_db_connection()
    try:
        _asegurar_temporal(conn)
        lin = conn.execute(
            """SELECT l.* FROM pedido_vendedor_temporal_linea l
                 JOIN pedido_vendedor_temporal p ON p.id=l.pedido_id
               WHERE l.id=%s AND p.vendedor_id=%s AND p.estado <> 'anulado' FOR UPDATE OF p""",
            (linea_id, vendedor_id)).fetchone()
        if not lin:
            return jsonify({'ok': False, 'error': 'Línea no encontrada.'}), 404
        if data.get('pagado') and not lin.get('contacto_id'):
            return jsonify(ok=False, error='Asigna el contacto antes de marcar que pagó.'), 400
        params.append(linea_id)
        conn.execute(
            "UPDATE pedido_vendedor_temporal_linea SET %s WHERE id=%%s" % ",".join(sets),
            tuple(params))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.post('/api/vendedor/temporal/linea/<int:linea_id>/eliminar')
def api_temporal_eliminar(linea_id):
    vendedor_id = _tv_vendedor()
    if not vendedor_id:
        return jsonify({'ok': False, 'error': 'sin_sesion'}), 401
    conn = get_db_connection()
    try:
        _asegurar_temporal(conn)
        lin = conn.execute(
            """SELECT l.*, p.estado, p.confirmado_en, p.id AS pid
                 FROM pedido_vendedor_temporal_linea l
                 JOIN pedido_vendedor_temporal p ON p.id=l.pedido_id
               WHERE l.id=%s AND p.vendedor_id=%s FOR UPDATE OF p""",
            (linea_id, vendedor_id)).fetchone()
        if not lin:
            return jsonify({'ok': False, 'error': 'Línea no encontrada.'}), 404
        if lin['estado'] == 'abierto':
            ok = True
        elif lin['estado'] == 'confirmado':
            ok = _tv_limites(conn, {'id': lin['pid'], 'estado': 'confirmado',
                                    'confirmado_en': lin['confirmado_en']})['cancelable']
        else:
            ok = False
        if not ok:
            return jsonify({'ok': False, 'error': 'Ya no se puede modificar.'}), 400
        if lin['estado'] == 'confirmado':
            rep = conn.execute(
                "SELECT pedido_real_id FROM pedido_vendedor_temporal_reparto"
                " WHERE pedido_id=%s AND negocio_id=%s",
                (lin['pid'], lin['negocio_id'])).fetchone()
            if rep:
                pr = rep['pedido_real_id']
                conn.execute("DELETE FROM pedido_items WHERE pedido_id=%s AND producto_id=%s",
                             (pr, lin['producto_id']))
                conn.execute(
                    """UPDATE pedidos SET total=(SELECT COALESCE(SUM(cantidad*precio_unitario),0)
                       FROM pedido_items WHERE pedido_id=%s),
                       subtotal_productos=(SELECT COALESCE(SUM(cantidad*precio_unitario),0)
                       FROM pedido_items WHERE pedido_id=%s) WHERE id=%s""",
                    (pr, pr, pr))
                conn.execute("UPDATE marketplace_comisiones_pedido SET anulada=TRUE"
                             " WHERE pedido_id=%s AND producto_id=%s",
                             (pr, lin['producto_id']))
                n = conn.execute("SELECT COUNT(*) AS c FROM pedido_items WHERE pedido_id=%s",
                                 (pr,)).fetchone()['c']
                if not n:
                    conn.execute("UPDATE pedidos SET estado='anulado' WHERE id=%s", (pr,))
        conn.execute("DELETE FROM pedido_vendedor_temporal_linea WHERE id=%s", (linea_id,))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.post('/api/vendedor/temporal/<int:pedido_id>/vaciar')
def api_temporal_vaciar(pedido_id):
    vendedor_id = _tv_vendedor()
    if not vendedor_id:
        return jsonify({'ok': False, 'error': 'sin_sesion'}), 401
    conn = get_db_connection()
    try:
        _asegurar_temporal(conn)
        ped = conn.execute(
            "SELECT * FROM pedido_vendedor_temporal WHERE id=%s AND vendedor_id=%s AND estado='abierto' FOR UPDATE",
            (pedido_id, vendedor_id)).fetchone()
        if not ped:
            return jsonify({'ok': False, 'error': 'Pedido no encontrado.'}), 404
        conn.execute("DELETE FROM pedido_vendedor_temporal_linea WHERE pedido_id=%s", (pedido_id,))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def _tv_revalidar(conn, vendedor_id, lineas):
    from decimal import Decimal
    from .inventarios import _verificar_stock_pedido
    from .marketplace import _ficha_campana
    from ..marketplace_comisiones import importe_promotor

    productos = sorted({linea['producto_id'] for linea in lineas})
    conn.execute("SELECT id FROM productos WHERE id=ANY(%s) ORDER BY id FOR SHARE", (productos,)).fetchall()
    cambios = []
    por_negocio = {}
    for linea in lineas:
        ficha = _ficha_campana(conn, linea['producto_id'])
        if not ficha or ficha['negocio_id'] != linea['negocio_id']:
            return False, f"{linea['nombre']} ya no está disponible. Quita esa oferta para continuar."
        condicion = conn.execute("""
            SELECT t.comision_pct,t.parte_promotor_pct
              FROM marketplace_condiciones t JOIN marketplace_campanas c
                ON c.producto_id=t.producto_id AND c.negocio_id=t.negocio_id
             WHERE c.codigo=%s AND c.promotor_id=%s AND c.producto_id=%s
               AND c.negocio_id=%s AND c.activa AND t.activa
             FOR SHARE OF t,c
        """, (linea['campana_codigo'], vendedor_id, linea['producto_id'], linea['negocio_id'])).fetchone()
        if not condicion:
            return False, f"La promoción de {linea['nombre']} ya no está activa. Quita la oferta y vuelve al catálogo."
        por_negocio.setdefault(linea['negocio_id'], []).append(linea)
        precio = Decimal(str(ficha['precio']))
        ganas = importe_promotor(precio, condicion['comision_pct'], condicion['parte_promotor_pct'])
        if precio != linea['precio'] or ganas != linea['ganas']:
            cambios.append((precio, ganas, linea['id']))
    for negocio, items in por_negocio.items():
        inventariados = conn.execute("""
            SELECT DISTINCT producto_id FROM movimientos_inventario
             WHERE negocio_id=%s AND tipo='entrada' AND producto_id=ANY(%s)
        """, (negocio, [item['producto_id'] for item in items])).fetchall()
        if inventariados:
            controlados = {r['producto_id'] for r in inventariados}
            bodega = conn.execute("""
                SELECT id FROM centros_utilidad WHERE negocio_id=%s AND activo
                 ORDER BY CASE WHEN tipo IN ('movil','domicilio','principal') THEN 0 ELSE 1 END, id LIMIT 1
            """, (negocio,)).fetchone()
            con_stock = [item for item in items if item['producto_id'] in controlados]
            if _verificar_stock_pedido(conn, negocio, con_stock, bodega=bodega['id'] if bodega else 1):
                return False, "Un negocio no tiene existencias suficientes. Revisa las cantidades del pedido."
    for cambio in cambios:
        conn.execute("UPDATE pedido_vendedor_temporal_linea SET precio=%s,ganas=%s WHERE id=%s", cambio)
    return (True, "Actualizamos el precio o la comisión. Revisa los valores y vuelve a confirmar.") if cambios else (False, None)


def _tv_geo_float(valor, lo, hi):
    try:
        num = float(valor)
    except (TypeError, ValueError):
        return None
    if num != num or not (lo <= num <= hi):
        return None
    return num


def _tv_direccion_grupo(items):
    # Direccion representativa del grupo: la mas repetida (moda).
    dirs = []
    for it in items:
        try:
            txt = it['contacto_direccion'] or ''
        except (KeyError, TypeError, IndexError):
            txt = ''
        txt = txt.strip()
        if txt:
            dirs.append(txt)
    if not dirs:
        return None
    return max(set(dirs), key=dirs.count)


def _tv_guardar_ubicacion(conn, pedido_id, vendedor_id, plat, plon, direcciones):
    # Pin promotor + direcciones de contacto al confirmar (2026-12-04).
    # Todo opcional: lo que falte queda NULL, confirmar nunca se bloquea.
    conn.execute(
        "UPDATE pedido_vendedor_temporal SET promotor_lat=%s, promotor_lon=%s WHERE id=%s",
        (plat, plon, pedido_id))
    limpias = {}
    if isinstance(direcciones, dict):
        for cid, txt in direcciones.items():
            try:
                cid = int(cid)
            except (TypeError, ValueError):
                continue
            txt = (txt or '').strip()[:200]
            if txt:
                limpias[cid] = txt
    for cid, txt in limpias.items():
        conn.execute(
            "UPDATE contactos SET direccion=%s WHERE id=%s AND tercero_id=%s",
            (txt, cid, vendedor_id))
        conn.execute(
            """UPDATE pedido_vendedor_temporal_linea SET contacto_direccion=%s
               WHERE pedido_id=%s AND contacto_id=%s""",
            (txt, pedido_id, cid))


@bp.post('/api/vendedor/temporal/<int:pedido_id>/confirmar')
def api_temporal_confirmar(pedido_id):
    vendedor_id = _tv_vendedor()
    if not vendedor_id:
        return jsonify({'ok': False, 'error': 'sin_sesion'}), 401
    datos = request.get_json(silent=True) or {}
    plat = _tv_geo_float(datos.get('promotor_lat'), -90, 90)
    plon = _tv_geo_float(datos.get('promotor_lon'), -180, 180)
    from ..marketplace_comisiones import asegurar_comisiones, registrar_comisiones
    asegurar_comisiones()
    conn = get_db_connection()
    try:
        _asegurar_temporal(conn)
        ped = conn.execute(
            "SELECT * FROM pedido_vendedor_temporal WHERE id=%s AND vendedor_id=%s FOR UPDATE",
            (pedido_id, vendedor_id)).fetchone()
        if not ped:
            return jsonify({'ok': False, 'error': 'Pedido no encontrado.'}), 404
        if ped['estado'] != 'abierto':
            if ped['numero'] and ped['estado'] in ('confirmado', 'despachado', 'recibido'):
                reparto = conn.execute("""
                    SELECT pedido_real_id FROM pedido_vendedor_temporal_reparto WHERE pedido_id=%s ORDER BY id
                """, (pedido_id,)).fetchall()
                return jsonify(ok=True, numero=ped['numero'], pedidos=[r['pedido_real_id'] for r in reparto])
            return jsonify({'ok': False, 'error': 'El pedido ya fue procesado.'}), 400
        lineas = _tv_lineas(conn, pedido_id)
        if not lineas:
            return jsonify({'ok': False, 'error': 'El pedido no tiene productos.'}), 400
        actualizado, mensaje = _tv_revalidar(conn, vendedor_id, lineas)
        if mensaje:
            if actualizado:
                conn.commit()
            return jsonify(ok=False, error=mensaje), 409
        ven = conn.execute(
            "SELECT id, nombre, telefono FROM terceros WHERE id=%s", (vendedor_id,)).fetchone()
        numero = conn.execute("SELECT nextval('pedido_vendedor_seq') AS n").fetchone()['n']
        _tv_guardar_ubicacion(conn, pedido_id, vendedor_id, plat, plon, datos.get('direcciones'))
        lineas = _tv_lineas(conn, pedido_id)
        grupos = {}
        for lin in lineas:
            grupos.setdefault(lin['negocio_id'], []).append(lin)
        creados = []
        for negocio_id, items in grupos.items():
            total = sum(float(i['precio'] or 0) * float(i['cantidad'] or 0) for i in items)
            dir_cli = _tv_direccion_grupo(items)
            nuevo = conn.execute(
                """INSERT INTO pedidos (negocio_id, cliente_id, nombre_cliente, telefono_cliente,
                    direccion_cliente, estado, total, subtotal_productos, fecha, tipo)
                   VALUES (%s,%s,%s,%s,%s,'premontado',%s,%s,CURRENT_TIMESTAMP,'pedido_vendedor')
                   RETURNING id""",
                (negocio_id, vendedor_id, ven['nombre'], ven['telefono'], dir_cli, total, total)).fetchone()
            pid = nuevo['id']
            for it in items:
                conn.execute(
                    """INSERT INTO pedido_items (pedido_id, producto_id, nombre_producto, cantidad, precio_unitario)
                       VALUES (%s,%s,%s,%s,%s)""",
                    (pid, it['producto_id'], it['nombre'], it['cantidad'], it['precio']))
            conn.execute(
                """INSERT INTO pedido_vendedor_temporal_reparto (pedido_id, negocio_id, pedido_real_id)
                   VALUES (%s,%s,%s)""",
                (pedido_id, negocio_id, pid))
            origenes = {str(it['producto_id']): it['campana_codigo']
                        for it in items if it['campana_codigo']}
            if origenes:
                registrar_comisiones(conn, pid, origenes)
            creados.append(pid)
        conn.execute(
            """UPDATE pedido_vendedor_temporal SET estado='confirmado', numero=%s,
               confirmado_en=CURRENT_TIMESTAMP WHERE id=%s""",
            (numero, pedido_id))
        conn.commit()
        return jsonify({'ok': True, 'numero': numero, 'pedidos': creados})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.post('/api/vendedor/temporal/<int:pedido_id>/anular')
def api_temporal_anular(pedido_id):
    vendedor_id = _tv_vendedor()
    if not vendedor_id:
        return jsonify({'ok': False, 'error': 'sin_sesion'}), 401
    conn = get_db_connection()
    try:
        _asegurar_temporal(conn)
        ped = conn.execute(
            "SELECT * FROM pedido_vendedor_temporal WHERE id=%s AND vendedor_id=%s",
            (pedido_id, vendedor_id)).fetchone()
        if not ped:
            return jsonify({'ok': False, 'error': 'Pedido no encontrado.'}), 404
        lim = _tv_limites(conn, ped)
        if not lim['cancelable']:
            return jsonify({'ok': False, 'error': 'Ya no se puede anular.'}), 400
        conn.execute(
            "UPDATE pedido_vendedor_temporal SET estado='anulado', anulado_en=CURRENT_TIMESTAMP"
            " WHERE id=%s",
            (pedido_id,))
        _tv_cascada_anular(conn, pedido_id)
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def _tv_negocios_admin(conn, usuario_id):
    if not usuario_id:
        return set()
    filas = conn.execute(
        """SELECT tercero_id FROM tiendas WHERE admin_id=%s
           UNION SELECT tercero_id FROM restaurantes WHERE admin_id=%s""",
        (usuario_id, usuario_id)).fetchall()
    return {r['tercero_id'] for r in filas}


@bp.post('/api/vendedor/temporal/<int:pedido_id>/despachar')
def api_temporal_despachar(pedido_id):
    conn = get_db_connection()
    try:
        _asegurar_temporal(conn)
        ped = conn.execute(
            "SELECT * FROM pedido_vendedor_temporal WHERE id=%s", (pedido_id,)).fetchone()
        if not ped:
            return jsonify({'ok': False, 'error': 'Pedido no encontrado.'}), 404
        if ped['estado'] != 'confirmado':
            return jsonify({'ok': False, 'error': 'Solo se despacha lo confirmado.'}), 400
        if session.get('rol') != 'Administrador':
            mios = _tv_negocios_admin(conn, session.get('usuario_id'))
            reps = conn.execute(
                "SELECT negocio_id FROM pedido_vendedor_temporal_reparto WHERE pedido_id=%s",
                (pedido_id,)).fetchall()
            if not mios.intersection({r['negocio_id'] for r in reps}):
                return jsonify({'ok': False, 'error': 'Sin permiso.'}), 403
        conn.execute(
            "UPDATE pedido_vendedor_temporal SET estado='despachado', despachado_en=CURRENT_TIMESTAMP"
            " WHERE id=%s",
            (pedido_id,))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.post('/api/vendedor/temporal/<int:pedido_id>/recibir')
def api_temporal_recibir(pedido_id):
    vendedor_id = _tv_vendedor()
    if not vendedor_id:
        return jsonify({'ok': False, 'error': 'sin_sesion'}), 401
    conn = get_db_connection()
    try:
        _asegurar_temporal(conn)
        ped = conn.execute(
            "SELECT * FROM pedido_vendedor_temporal WHERE id=%s AND vendedor_id=%s",
            (pedido_id, vendedor_id)).fetchone()
        if not ped:
            return jsonify({'ok': False, 'error': 'Pedido no encontrado.'}), 404
        if ped['estado'] != 'despachado':
            return jsonify({'ok': False, 'error': 'Solo se recibe lo despachado.'}), 400
        conn.execute(
            "UPDATE pedido_vendedor_temporal SET estado='recibido', recibido_en=CURRENT_TIMESTAMP"
            " WHERE id=%s",
            (pedido_id,))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.get('/api/vendedor/temporales')
def api_temporales_historial():
    vendedor_id = _tv_vendedor()
    if not vendedor_id:
        return jsonify({'ok': False, 'error': 'sin_sesion'}), 401
    conn = get_db_connection()
    try:
        _asegurar_temporal(conn)
        filas = conn.execute(
            """SELECT p.id, p.numero, p.estado, p.creado_en, p.confirmado_en, p.solicitud_estado,
                      (p.confirmado_en + INTERVAL '1 hour' * 12) AS cancela_hasta,
                      (p.confirmado_en + INTERVAL '1 hour' * 48) AS despacho_hasta,
                      (p.estado='abierto' OR (p.estado='confirmado'
                        AND (NOW() < p.confirmado_en + INTERVAL '1 hour' * 12
                             OR NOW() > p.confirmado_en + INTERVAL '1 hour' * 48))) AS cancelable,
                      (SELECT COUNT(*) FROM pedido_vendedor_temporal_linea l WHERE l.pedido_id=p.id) AS n,
                      (SELECT COALESCE(SUM(precio*cantidad),0)
                         FROM pedido_vendedor_temporal_linea l WHERE l.pedido_id=p.id) AS total
                 FROM pedido_vendedor_temporal p
                WHERE p.vendedor_id=%s AND p.estado <> 'abierto'
                ORDER BY p.creado_en DESC""",
            (vendedor_id,)).fetchall()
        return jsonify({'ok': True, 'pedidos': [dict(_tv_fila(r), limites=_tv_limites(conn, r)) for r in filas]})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.get('/api/vendedor/temporal/<int:pedido_id>')
def api_temporal_detalle(pedido_id):
    conn = get_db_connection()
    try:
        _asegurar_temporal(conn)
        ped = conn.execute(
            "SELECT * FROM pedido_vendedor_temporal WHERE id=%s", (pedido_id,)).fetchone()
        if not ped:
            return jsonify({'ok': False, 'error': 'Pedido no encontrado.'}), 404
        if ped['vendedor_id'] != _tv_vendedor() and session.get('rol') != 'Administrador':
            mios = _tv_negocios_admin(conn, session.get('usuario_id'))
            reps = conn.execute(
                "SELECT negocio_id FROM pedido_vendedor_temporal_reparto WHERE pedido_id=%s",
                (pedido_id,)).fetchall()
            if not mios.intersection({r['negocio_id'] for r in reps}):
                return jsonify({'ok': False, 'error': 'Sin permiso.'}), 403
        sal = _tv_pedido_json(conn, ped)
        sal['limites'] = _tv_limites(conn, ped)
        sal['solicitud'] = ped.get('solicitud_estado')
        sal['reparto'] = [_tv_fila(r) for r in conn.execute(
            """SELECT r.pedido_real_id, r.negocio_id, COALESCE(t.nombre,'Negocio') AS negocio
                 FROM pedido_vendedor_temporal_reparto r
                 LEFT JOIN terceros t ON t.id=r.negocio_id WHERE r.pedido_id=%s""",
            (pedido_id,)).fetchall()]
        return jsonify({'ok': True, 'pedido': sal})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.post('/api/vendedor/temporal/<int:pedido_id>/solicitar')
def api_temporal_solicitar(pedido_id):
    vendedor_id = _tv_vendedor()
    if not vendedor_id:
        return jsonify({'ok': False, 'error': 'sin_sesion'}), 401
    conn = get_db_connection()
    try:
        _asegurar_temporal(conn)
        ped = conn.execute(
            "SELECT * FROM pedido_vendedor_temporal WHERE id=%s AND vendedor_id=%s",
            (pedido_id, vendedor_id)).fetchone()
        if not ped:
            return jsonify({'ok': False, 'error': 'Pedido no encontrado.'}), 404
        if ped['estado'] != 'despachado':
            return jsonify({'ok': False, 'error': 'Solo se solicita sobre lo despachado.'}), 400
        if ped.get('solicitud_estado'):
            return jsonify({'ok': False, 'error': 'Ya hay una solicitud en curso.'}), 400
        conn.execute(
            "UPDATE pedido_vendedor_temporal SET solicitud_estado='pendiente',"
            " solicitud_en=CURRENT_TIMESTAMP WHERE id=%s",
            (pedido_id,))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.post('/api/vendedor/temporal/<int:pedido_id>/resolver')
def api_temporal_resolver(pedido_id):
    data = request.get_json() or {}
    conn = get_db_connection()
    try:
        _asegurar_temporal(conn)
        ped = conn.execute(
            "SELECT * FROM pedido_vendedor_temporal WHERE id=%s", (pedido_id,)).fetchone()
        if not ped:
            return jsonify({'ok': False, 'error': 'Pedido no encontrado.'}), 404
        if ped.get('solicitud_estado') != 'pendiente':
            return jsonify({'ok': False, 'error': 'Sin solicitud pendiente.'}), 400
        if session.get('rol') != 'Administrador':
            mios = _tv_negocios_admin(conn, session.get('usuario_id'))
            reps = conn.execute(
                "SELECT negocio_id FROM pedido_vendedor_temporal_reparto WHERE pedido_id=%s",
                (pedido_id,)).fetchall()
            if not mios.intersection({r['negocio_id'] for r in reps}):
                return jsonify({'ok': False, 'error': 'Sin permiso.'}), 403
        if data.get('aprueba'):
            conn.execute(
                "UPDATE pedido_vendedor_temporal SET estado='anulado', anulado_en=CURRENT_TIMESTAMP,"
                " solicitud_estado=NULL WHERE id=%s",
                (pedido_id,))
            _tv_cascada_anular(conn, pedido_id)
        else:
            conn.execute(
                "UPDATE pedido_vendedor_temporal SET solicitud_estado=NULL, solicitud_en=NULL"
                " WHERE id=%s",
                (pedido_id,))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.post('/api/vendedor/temporales-por-pedidos')
def api_temporales_por_pedidos():
    data = request.get_json() or {}
    try:
        ids = [int(i) for i in (data.get('ids') or [])][:50]
    except (TypeError, ValueError):
        return jsonify({'ok': False, 'error': 'Pedidos inválidos.'}), 400
    if not ids:
        return jsonify({'ok': True, 'mapa': {}})
    conn = get_db_connection()
    try:
        _asegurar_temporal(conn)
        filas = conn.execute(
            """SELECT r.pedido_real_id, r.pedido_id, r.negocio_id, p.numero, p.estado,
                      p.solicitud_estado,
                      (p.confirmado_en + INTERVAL '1 hour' * 48) AS despacho_hasta
                 FROM pedido_vendedor_temporal_reparto r
                 JOIN pedido_vendedor_temporal p ON p.id=r.pedido_id
                WHERE r.pedido_real_id = ANY(%s)""",
            (ids,)).fetchall()
        mapa = {}
        if session.get('rol') == 'Administrador':
            mios = None
        else:
            mios = _tv_negocios_admin(conn, session.get('usuario_id'))
        for r in filas:
            if mios is not None and r['negocio_id'] not in mios:
                continue
            mapa[str(r['pedido_real_id'])] = {
                'temporal_id': r['pedido_id'], 'numero': r['numero'], 'estado': r['estado'],
                'solicitud': r.get('solicitud_estado'),
                'despacho_hasta': str(r['despacho_hasta']) if r.get('despacho_hasta') else None}
        return jsonify({'ok': True, 'mapa': mapa})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


_HTML = r"""<!DOCTYPE html>
<html lang="es"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Vendedor TUC TUC</title>
<script src="/static/js/tailwind.js"></script>
<script>tailwind.config={theme:{extend:{colors:{indigo:{50:'#f2f7ee',100:'#e3edda',200:'#c9dcbd',300:'#a4c795',400:'#7fae6d',500:'#5c8f4c',600:'#3f6b34',700:'#2c4f27',800:'#1d3a20',900:'#123324'}}}}}</script>
<style>
@font-face{font-family:Inter;src:url("{{ url_for('static',filename='fonts/Inter-400.woff2') }}") format("woff2");font-weight:400;font-display:swap}
@font-face{font-family:Inter;src:url("{{ url_for('static',filename='fonts/Inter-700.woff2') }}") format("woff2");font-weight:600 700;font-display:swap}
@font-face{font-family:Inter;src:url("{{ url_for('static',filename='fonts/Inter-800.woff2') }}") format("woff2");font-weight:800;font-display:swap}
body{font-family:Inter,Arial,sans-serif}
.vd-logo{display:inline-flex;align-items:center;gap:10px;font:800 22px/1 Inter,Arial,sans-serif;letter-spacing:-.06em;color:#fff}
.vd-logo-mark{display:grid;flex:none;width:34px;height:34px;place-items:center;background:#16372c;border-radius:10px;color:#d6f45f}
.vd-logo-mark svg{display:block;width:74%;height:auto}
.vd-logo em{color:#d6f45f;font-style:normal}
#sec-oferta img{width:100%;height:150px;object-fit:contain;background:#fff;border-radius:8px}
</style>
</head>
<body class="min-h-screen" style="background:#f8f8f0">

<div style="background:#123c2e" class="text-white px-4 py-4">
  <div class="max-w-2xl mx-auto flex items-center justify-between">
    <div class="flex items-center gap-3">
      <a class="vd-logo" href="/vendedor"><span class="vd-logo-mark" aria-hidden="true"><svg viewBox="0 0 88 69" focusable="false" fill="currentColor"><path d="M19 0H35.5Q38.5 0 37.5 3L33.7 15.5H39.5Q42.3 15.5 42.3 18.3V25.5Q42.3 28.3 39.5 28.3H30.2L25.6 44.2 C23.5 51.5 26 54.1 34.5 54.1C40.4 54.1 42.8 51.7 44.5 46.4L49.5 28.3H47.4Q44.5 28.3 44.8 25.5L45.5 18.5Q45.8 15.5 49 15.5H51.3 L55.3 3.3Q56.5 0 60 0H73.9Q77 0 75.8 3.3L72 15.5H84.4Q88 15.5 87.4 19L85.5 25.2Q84.6 28.3 81.6 28.3H69.6 L62.2 55.8C59.6 65.2 52.7 69 43 69H24.7C11.1 69 3.8 62.3 3.8 52.1C3.8 48.3 4.7 45 5.8 41.4L9.2 28.3H3.2Q0 28.3 .6 25L2.9 18.2Q3.7 15.5 6.8 15.5H12.7L16.1 3.2Q17.1 0 19 0Z"/></svg></span><span><strong>tuc-tuc</strong> <em>Vendedor</em></span></a>
      <span class="bg-indigo-900/60 text-indigo-100 text-[10px] font-mono font-bold px-2 py-0.5 rounded-full border border-indigo-400/40">{{ APP_VERSION|default('v2.4.2') }}</span>
    </div>
    <div class="text-right">
      <p class="text-xs" style="color:#d6e7d8" id="txt-vendedor-nombre">Cargando...</p>
      <button onclick="cambiarCodigo()" class="text-xs underline" style="color:#d6e7d8">Cerrar sesión</button>
    </div>
  </div>
  <div class="max-w-2xl mx-auto mt-3 space-y-2" id="bloque-negocio" style="display:none">
    <div class="bg-indigo-800 rounded-xl px-3 py-2 flex items-center gap-2">
      <span class="text-indigo-300 text-xs font-bold uppercase tracking-wide">Vendiendo para:</span>
      <div class="relative flex-1">
        <select id="sel-negocio" onchange="cambiarNegocioActivo()"
                style="background:#123324;color:white;height:28px"
                class="w-full text-sm font-bold cursor-pointer focus:outline-none pr-4 rounded"></select>
        <span class="pointer-events-none absolute right-0 top-0 text-indigo-300 text-xs">▾</span>
      </div>
    </div>
    
    <!-- Botón para ir a Tomar Pedidos -->
    <div id="bloque-tomar-pedidos">
      <button onclick="irACapturaVentas()" 
              class="w-full bg-emerald-600 hover:bg-emerald-700 active:bg-emerald-700 text-white text-sm font-bold py-3 px-4 rounded-xl shadow-md flex items-center justify-center gap-2 transition active:scale-95">
        <span>🛒</span>
        <span>Tomar Pedidos (Captura de Ventas)</span>
      </button>
    </div>

    <!-- Botón para invitar vendedores -->
    <div>
      <button onclick="abrirModalInvitacion()"
              class="w-full bg-indigo-500 hover:bg-indigo-600 active:bg-indigo-600 text-white text-sm font-bold py-3 px-4 rounded-xl shadow-md flex items-center justify-center gap-2 transition active:scale-95">
        <span>➕</span>
        <span>Invitar vendedor</span>
      </button>
    </div>
  </div>
</div>

<div class="max-w-2xl mx-auto px-4 py-4 space-y-4">

{% if oferta %}
  <p class="text-sm"><a class="text-indigo-700 underline" href="{{ volver_catalogo }}">Volver al catálogo</a></p>
  <div id="sec-oferta" class="bg-white rounded-2xl shadow border p-4" data-oferta="{{ oferta.id }}" data-nombre="{{ oferta.nombre|e }}" data-precio="{{ oferta.precio_num if oferta.precio_num is not none else '' }}" data-ganasnum="{{ oferta.ganas_num }}" data-enlace="{{ oferta.enlace|e }}" data-negocio="{{ oferta.negocio_id }}">
    {% if oferta.imagen %}<img src="{{ oferta.imagen|e }}" alt="">{% endif %}
    <p class="font-bold text-gray-800 text-sm mt-2">{{ oferta.nombre|e }}</p>
    <p class="text-xs text-gray-500">{{ oferta.negocio|e }}</p>
    <p class="font-bold text-gray-800">{{ oferta.precio|e }}{% if oferta.ganas %} · <span style="color:#2e7d32">Te ganas {{ oferta.ganas|e }}</span>{% endif %}</p>
    <div class="flex gap-2 mt-2">
      <button onclick="agregarOfertaAlPedido()" class="flex-1 bg-indigo-600 text-white text-sm font-bold py-2.5 rounded-xl">Agregar al pedido</button>
      <button onclick="copiarEnlaceOferta(this)" class="bg-gray-100 text-gray-700 text-sm font-bold py-2.5 px-3 rounded-xl">Copiar enlace</button>
    </div>
    <div class="flex gap-4 mt-2 text-xs">
      {% if oferta.enlace %}<a href="https://wa.me/?text=Mira%20esta%20oferta%3A%20{{ oferta.enlace|urlencode }}" target="_blank" rel="noopener" class="text-indigo-600 underline">WhatsApp</a>{% endif %}
      <a id="oferta-captura" href="/vendedor/captura-ventas/{{ oferta.negocio_id }}" class="text-indigo-600 underline">Capturar venta</a>
    </div>
  </div>
{% endif %}
  <div id="sec-pedido" class="bg-white rounded-2xl shadow border p-4">
    <div class="flex items-center justify-between mb-2 px-1">
      <p class="text-xs font-bold text-gray-500 uppercase tracking-wide">Mi pedido (<span id="pedido-n">0</span>)</p>
      <button onclick="tvVaciar()" class="text-xs text-gray-400 underline">Vaciar</button>
    </div>
    <div id="pedido-lineas" class="space-y-2"></div>
    <p id="pedido-vacio" class="text-xs text-gray-400 text-center py-2">Aún no sumas nada. Sin cliente todavía.</p>
    <div id="pedido-totales" class="hidden border-t border-gray-100 pt-2 mt-2">
      <div id="pedido-subtotales" class="text-xs text-gray-600 space-y-1"></div>
      <p class="font-bold text-gray-800 text-sm">Total de productos <span id="pedido-total"></span></p>
      <p class="text-xs text-gray-500">Envíos urbanos y entre ciudades se confirman aparte.</p>
      <p class="text-xs font-bold" style="color:#2e7d32">Te ganas <span id="pedido-ganas"></span></p>
      <div id="pedido-geo" class="mt-2 space-y-2 border-t border-gray-100 pt-2">
        <div class="flex items-center gap-2">
          <button type="button" onclick="tvGeoPedir()" id="btn-geo-promotor" class="text-xs font-bold px-2 py-1 rounded-full bg-gray-100 text-gray-600">📍 Mi ubicación</button>
          <span id="txt-geo" class="text-xs text-gray-400"></span>
        </div>
        <div id="geo-direcciones" class="space-y-1"></div>
      </div>
      <button onclick="tvConfirmar()" id="btn-confirmar-pedido" class="mt-2 w-full bg-indigo-600 text-white text-sm font-bold py-2.5 rounded-xl">Confirmar pedido</button>
    </div>
  </div>
  <dialog id="tv-nuevo-contacto" class="rounded-xl p-5 shadow-xl max-w-sm w-full">
    <form id="tv-form-contacto" class="space-y-3">
      <h2 class="font-bold">Nuevo contacto</h2>
      <label class="block text-sm">Nombre <input class="block w-full border rounded p-2" name="nombre" required maxlength="100" autocomplete="name"></label>
      <label class="block text-sm">Celular <input class="block w-full border rounded p-2" name="telefono" type="tel" required autocomplete="tel"></label>
      <label class="block text-sm">Dirección <input class="block w-full border rounded p-2" name="direccion" maxlength="200" autocomplete="street-address" placeholder="Opcional"></label>
      <p id="tv-error-contacto" role="alert" class="text-xs text-red-700"></p>
      <button type="button" onclick="this.closest('dialog').close()" class="underline mr-3">Cancelar</button>
      <button type="submit" class="rounded bg-indigo-600 px-3 py-2 text-white">Guardar contacto</button>
    </form>
  </dialog>
  <div id="sec-historial-pedidos" class="bg-white rounded-2xl shadow border p-4">
    <p class="text-xs font-bold text-gray-500 uppercase tracking-wide mb-2 px-1">Mis pedidos</p>
    <div id="historial-lista" class="space-y-2"></div>
    <p id="historial-vacio" class="text-xs text-gray-400 text-center py-2">Sin pedidos confirmados todavía.</p>
  </div>

  <div>
    <div class="flex items-center justify-between mb-2 px-1">
      <p class="text-xs font-bold text-gray-500 uppercase tracking-wide">Mis citas</p>
      <button onclick="abrirModalCita()" class="bg-indigo-600 text-white text-xs font-bold px-3 py-1.5 rounded-full shadow hover:bg-indigo-700 transition active:scale-95">+ Nueva cita</button>
    </div>
    <div id="lista-citas" class="space-y-2">
      <p class="text-xs text-gray-400 text-center py-4" id="txt-citas-vacio">Cargando agenda...</p>
    </div>
  </div>

  <div id="sec-demo" class="hidden">
    <div class="bg-indigo-50 border border-indigo-200 rounded-2xl px-4 py-3 mb-2 flex items-center justify-between">
      <div>
        <p class="text-xs text-indigo-500 font-bold uppercase">Demo en curso</p>
        <p class="font-bold text-indigo-800 text-sm" id="txt-demo-nombre">—</p>
      </div>
      <button onclick="verNegocio()" class="text-xs text-indigo-600 underline">Ver página →</button>
    </div>
    <p class="text-xs font-bold text-gray-500 uppercase tracking-wide mb-2 px-1">¿Cuál es la situación del negocio?</p>
    <div class="space-y-2">
      <div class="bg-white rounded-2xl shadow border border-transparent transition-all" id="sit-1">
        <button class="w-full text-left p-4 flex items-center gap-3" onclick="abrirSituacion(1)">
          <span class="text-2xl">🧍</span>
          <div class="flex-1">
            <p class="font-bold text-gray-800 text-sm">El mesero viaja a cocina</p>
            <p class="text-xs text-gray-400">El pedido llega solo — el mesero no tiene que ir a entregarlo</p>
          </div>
          <span class="text-gray-300 text-lg" id="arr-1">›</span>
        </button>
        <div id="panel-1" class="hidden px-4 pb-4 border-t border-gray-100">
          <div class="pt-3 pb-2 space-y-2">
            <div class="flex gap-2 items-start"><span class="bg-indigo-100 text-indigo-700 font-bold text-xs rounded-full w-6 h-6 flex items-center justify-center shrink-0 mt-0.5">1</span><p class="text-xs text-gray-600"><strong>No abras el celular.</strong> Pregunta: <em>"¿Cuántas veces al día va un mesero a cocina solo a dejar la comanda?"</em></p></div>
            <div class="flex gap-2 items-start"><span class="bg-indigo-100 text-indigo-700 font-bold text-xs rounded-full w-6 h-6 flex items-center justify-center shrink-0 mt-0.5">2</span><p class="text-xs text-gray-600">Pregunta: <em>"¿Quiere jugar de mesero o de cocinero?"</em></p></div>
            <div class="flex gap-2 items-start"><span class="bg-indigo-100 text-indigo-700 font-bold text-xs rounded-full w-6 h-6 flex items-center justify-center shrink-0 mt-0.5">3</span><p class="text-xs text-gray-600">Tocá el botón del rol → WhatsApp se abre con el link listo → el cliente lo abre en su celular.</p></div>
            <div class="flex gap-2 items-start"><span class="bg-indigo-100 text-indigo-700 font-bold text-xs rounded-full w-6 h-6 flex items-center justify-center shrink-0 mt-0.5">4</span><p class="text-xs text-gray-600">Vos tomás el rol contrario. Hacés un pedido. <strong>El cliente lo ve llegar en su celular.</strong></p></div>
          </div>
          <p class="text-xs font-bold text-gray-500 uppercase tracking-wide mt-3 mb-2">¿Quiere jugar de...?</p>
          <div class="grid grid-cols-2 gap-3">
            <button onclick="enviarRol('mesero')" class="bg-blue-50 border-2 border-blue-200 hover:border-blue-500 rounded-xl p-3 text-center transition active:scale-95"><div class="text-2xl mb-1">🙋</div><p class="font-bold text-blue-800 text-sm">Mesero</p><p class="text-xs text-blue-500">Toma la orden</p></button>
            <button onclick="enviarRol('cocina')" class="bg-orange-50 border-2 border-orange-200 hover:border-orange-500 rounded-xl p-3 text-center transition active:scale-95"><div class="text-2xl mb-1">👨‍🍳</div><p class="font-bold text-orange-800 text-sm">Cocinero</p><p class="text-xs text-orange-500">Ve llegar el pedido</p></button>
          </div>
          <p class="text-xs text-center text-gray-400 mt-2" id="txt-rol-aviso">El link se envía por WhatsApp al celular del cliente</p>
        </div>
      </div>
      <div class="bg-white rounded-2xl shadow border border-transparent" id="sit-2">
        <button class="w-full text-left p-4 flex items-center gap-3" onclick="abrirSituacion(2)">
          <span class="text-2xl">📱</span>
          <div class="flex-1">
            <p class="font-bold text-gray-800 text-sm">Me preguntan por WhatsApp todo el día</p>
            <p class="text-xs text-gray-400">El cliente ve el menú y pide solo — sin mensajes manuales</p>
          </div>
          <span class="text-gray-300 text-lg" id="arr-2">›</span>
        </button>
        <div id="panel-2" class="hidden px-4 pb-4 border-t border-gray-100">
          <div class="pt-3 space-y-2">
            <div class="flex gap-2 items-start"><span class="bg-indigo-100 text-indigo-700 font-bold text-xs rounded-full w-6 h-6 flex items-center justify-center shrink-0 mt-0.5">1</span><p class="text-xs text-gray-600">Pregunta: <em>"¿Cuántos mensajes de WhatsApp responde al día?"</em></p></div>
            <div class="flex gap-2 items-start"><span class="bg-indigo-100 text-indigo-700 font-bold text-xs rounded-full w-6 h-6 flex items-center justify-center shrink-0 mt-0.5">2</span><p class="text-xs text-gray-600">Mostrá la página pública. El cliente navega la carta y hace su pedido. Sin un solo mensaje.</p></div>
          </div>
          <button onclick="verNegocio()" class="mt-3 w-full bg-indigo-600 text-white rounded-xl py-2.5 text-sm font-bold hover:bg-indigo-700 transition active:scale-95">Abrir página del restaurante →</button>
        </div>
      </div>
    </div>
  </div>

  <div>
    <button onclick="toggleHistorialGeneral()" class="w-full flex items-center justify-between px-1 mb-2">
      <p class="text-xs font-bold text-gray-500 uppercase tracking-wide">Mis envíos recientes</p>
      <span id="ico-historial-toggle" class="text-gray-400 text-sm">▼</span>
    </button>
    <div id="sec-historial-general" class="hidden space-y-1 mb-4">
      <div id="lista-historial-general" class="text-xs text-gray-400 text-center py-2">Cargando...</div>
    </div>
  </div>

  <div>
    <div class="flex items-center justify-between px-1 mb-0">
      <button onclick="toggleContactos()" class="flex items-center gap-2 flex-1 py-2 text-left">
        <p class="text-xs font-bold text-gray-500 uppercase tracking-wide">Mis contactos</p>
        <span id="ico-contactos-toggle" class="text-gray-400 text-sm ml-2">▼</span>
      </button>
      <div class="flex gap-2">
        <button onclick="abrirImportarContactos()" class="bg-gray-100 text-gray-700 text-xs font-bold px-3 py-1.5 rounded-full hover:bg-gray-200 transition">Importar</button>
        <button onclick="abrirAgregarContacto()" class="bg-indigo-600 text-white text-xs font-bold px-3 py-1.5 rounded-full shadow hover:bg-indigo-700 transition active:scale-95">+ Agregar</button>
      </div>
    </div>
    <div id="sec-contactos" class="hidden space-y-2">
      <div class="relative">
        <input id="inp-buscar-contacto" type="search" placeholder="Buscar en mis contactos..."
               oninput="filtrarContactos(this.value)"
               class="w-full border border-gray-200 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-indigo-400 bg-white">
      </div>
      <p class="text-xs text-gray-400 text-center py-4" id="txt-contactos-vacio">Cargando...</p>
      <div id="lista-contactos" class="space-y-2"></div>
      <div id="sec-reclamar" class="hidden text-center pt-1">
        <button onclick="reclamarContactos()" class="text-xs text-indigo-600 underline">¿Tenés contactos importados que no aparecen? Vincularlos a tu cuenta</button>
      </div>
    </div>
  </div>

  <details class="bg-white rounded-2xl shadow">
    <summary class="p-4 font-extrabold text-gray-800 text-sm cursor-pointer select-none">🛡️ Objeciones frecuentes</summary>
    <div class="px-4 pb-4 space-y-2 border-t border-gray-100 pt-3">
      <div class="bg-gray-50 rounded-xl p-3"><p class="text-xs text-gray-500 font-bold uppercase">Dice</p><p class="text-sm text-gray-800 font-semibold">"No tengo tiempo para aprender eso"</p><p class="text-xs text-indigo-600 font-bold uppercase mt-1">Respondés</p><p class="text-sm text-gray-600">"Son 2 minutos al día. Se lo muestro ahora mismo."</p></div>
      <div class="bg-gray-50 rounded-xl p-3"><p class="text-xs text-gray-500 font-bold uppercase">Dice</p><p class="text-sm text-gray-800 font-semibold">"Ya tengo Instagram"</p><p class="text-xs text-indigo-600 font-bold uppercase mt-1">Respondés</p><p class="text-sm text-gray-600">"Instagram no recibe pedidos. Aquí el cliente pide directo desde su celular."</p></div>
      <div class="bg-gray-50 rounded-xl p-3"><p class="text-xs text-gray-500 font-bold uppercase">Dice</p><p class="text-sm text-gray-800 font-semibold">"¿Cuánto vale?"</p><p class="text-xs text-indigo-600 font-bold uppercase mt-1">Respondés</p><p class="text-sm text-gray-600">"Primero que lo pruebe — si no funciona no paga nada. ¿Arrancamos?"</p></div>
      <div class="bg-gray-50 rounded-xl p-3"><p class="text-xs text-gray-500 font-bold uppercase">Dice</p><p class="text-sm text-gray-800 font-semibold">"Déjeme pensarlo"</p><p class="text-xs text-indigo-600 font-bold uppercase mt-1">Respondés</p><p class="text-sm text-gray-600">"Claro. ¿Lo dejamos activo gratis mientras lo piensa? No hay compromiso."</p></div>
    </div>
  </details>

  <details class="bg-amber-50 border border-amber-200 rounded-2xl">
    <summary class="p-4 font-extrabold text-amber-800 text-sm cursor-pointer select-none">✅ Antes de entrar al local</summary>
    <div class="px-4 pb-4 space-y-2 text-sm text-amber-900 border-t border-amber-100 pt-3">
      <label class="flex items-center gap-2 cursor-pointer"><input type="checkbox" class="rounded"> Cita agendada (no en hora de servicio)</label>
      <label class="flex items-center gap-2 cursor-pointer"><input type="checkbox" class="rounded"> Celular cargado y con datos</label>
      <label class="flex items-center gap-2 cursor-pointer"><input type="checkbox" class="rounded"> Negocio creado con nombre y al menos 1 producto real</label>
      <label class="flex items-center gap-2 cursor-pointer"><input type="checkbox" class="rounded"> Nombre del dueño confirmado</label>
    </div>
  </details>

</div>
<p class="text-center text-xs text-gray-400 py-4">TUC TUC · Kit del Vendedor · 2026</p>

<!-- MODAL NUEVA CITA -->
<div id="modal-cita" class="fixed inset-0 bg-black/50 z-50 hidden flex items-end justify-center">
  <div class="bg-white rounded-t-3xl w-full max-w-lg p-5 pb-8 space-y-4 max-h-[90vh] overflow-y-auto">
    <div class="flex items-center justify-between">
      <h2 class="font-extrabold text-gray-800 text-base">Nueva cita</h2>
      <button onclick="cerrarModalCita()" class="text-gray-400 text-2xl leading-none">&times;</button>
    </div>
    <div>
      <p class="text-xs font-bold text-gray-500 uppercase tracking-wide mb-2">Tipo de negocio</p>
      <div class="grid grid-cols-3 gap-2" id="sel-tipo">
        <button onclick="selTipo('restaurante','menu_dia')" data-t="restaurante-menu_dia" class="tipo-btn border-2 border-gray-200 rounded-xl p-3 text-center transition"><div class="text-xl mb-1">🍽️</div><p class="text-xs font-bold text-gray-700">Restaurante</p><p class="text-xs text-gray-400">Menú del día</p></button>
        <button onclick="selTipo('restaurante','carta')" data-t="restaurante-carta" class="tipo-btn border-2 border-gray-200 rounded-xl p-3 text-center transition"><div class="text-xl mb-1">📄</div><p class="text-xs font-bold text-gray-700">Restaurante</p><p class="text-xs text-gray-400">Carta</p></button>
        <button onclick="selTipo('tienda','')" data-t="tienda-" class="tipo-btn border-2 border-gray-200 rounded-xl p-3 text-center transition"><div class="text-xl mb-1">🛒</div><p class="text-xs font-bold text-gray-700">Tienda</p><p class="text-xs text-gray-400">Minimercado</p></button>
      </div>
    </div>
    <div class="space-y-3">
      <div class="relative">
        <label class="text-xs font-bold text-gray-500 uppercase tracking-wide block mb-1">Teléfono del dueño</label>
        <input id="cita-telefono" type="tel" placeholder="3001234567" class="w-full border border-gray-300 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-indigo-400">
        <div id="badge-tercero" class="hidden mt-1 text-xs text-green-700 bg-green-50 border border-green-200 rounded-lg px-2 py-1.5"></div>
      </div>
      <div class="relative">
        <label class="text-xs font-bold text-gray-500 uppercase tracking-wide block mb-1">Nombre del dueño</label>
        <input id="cita-nombre-due" type="text" placeholder="Don Carlos" class="w-full border border-gray-300 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-indigo-400">
      </div>
      <div class="relative">
        <label class="text-xs font-bold text-gray-500 uppercase tracking-wide block mb-1">Nombre del negocio</label>
        <input id="cita-nombre-neg" type="text" placeholder="Restaurante El Fogón" class="w-full border border-gray-300 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-indigo-400">
      </div>
      <div class="grid grid-cols-2 gap-2">
        <div><label class="text-xs font-bold text-gray-500 uppercase tracking-wide block mb-1">Fecha</label><input id="cita-fecha" type="date" class="w-full border border-gray-300 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-indigo-400"></div>
        <div><label class="text-xs font-bold text-gray-500 uppercase tracking-wide block mb-1">Hora</label><input id="cita-hora" type="time" class="w-full border border-gray-300 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-indigo-400"></div>
      </div>
    </div>
    <p id="txt-cita-error" class="text-xs text-red-500 hidden"></p>
    <button onclick="guardarCita()" class="w-full bg-indigo-600 text-white rounded-xl py-3 font-bold text-sm hover:bg-indigo-700 transition active:scale-95">Agendar cita y crear negocio</button>
  </div>
</div>

<!-- MODAL IMPORTAR CONTACTOS -->
<div id="modal-importar-contactos" class="fixed inset-0 bg-black/60 z-50 hidden flex items-end justify-center">
  <div class="bg-white rounded-t-3xl w-full max-w-lg p-5 pb-8 space-y-4 max-h-[90vh] overflow-y-auto">
    <div class="flex items-center justify-between">
      <h2 class="font-extrabold text-gray-800 text-base">Importar contactos</h2>
      <button onclick="document.getElementById('modal-importar-contactos').classList.add('hidden')" class="text-gray-400 text-2xl leading-none">&times;</button>
    </div>
    <div class="grid grid-cols-2 gap-3">
      <button onclick="importarVcf()" class="flex flex-col items-center gap-1 border-2 border-gray-200 rounded-2xl p-3 hover:border-indigo-400 transition"><span class="text-2xl">📇</span><span class="text-xs font-bold text-gray-700">Archivo VCF</span><span class="text-xs text-gray-400">Contactos del celular</span></button>
      <button onclick="importarTelegram()" class="flex flex-col items-center gap-1 border-2 border-gray-200 rounded-2xl p-3 hover:border-indigo-400 transition"><span class="text-2xl">✈️</span><span class="text-xs font-bold text-gray-700">Telegram</span><span class="text-xs text-gray-400">HTML o JSON export</span></button>
      <button id="btn-contact-picker" onclick="importarContactPicker()" class="flex flex-col items-center gap-1 border-2 border-gray-200 rounded-2xl p-3 hover:border-indigo-400 transition"><span class="text-2xl">📱</span><span class="text-xs font-bold text-gray-700">Seleccionar</span><span class="text-xs text-gray-400">Android Chrome</span></button>
      <button onclick="document.getElementById('modal-importar-contactos').classList.add('hidden'); abrirAgregarContacto()" class="flex flex-col items-center gap-1 border-2 border-gray-200 rounded-2xl p-3 hover:border-indigo-400 transition"><span class="text-2xl">✏️</span><span class="text-xs font-bold text-gray-700">Manual</span><span class="text-xs text-gray-400">Uno a la vez</span></button>
    </div>
    <input id="inp-vcf" type="file" accept=".vcf" class="hidden" onchange="procesarVcf(this)">
    <input id="inp-telegram" type="file" accept=".html,.json" class="hidden" onchange="procesarTelegram(this)">
    <div id="txt-importar-resultado" class="hidden text-xs text-center font-bold rounded-xl px-3 py-2"></div>
  </div>
</div>

<!-- MODAL AGREGAR CONTACTO -->
<div id="modal-agregar-contacto" class="fixed inset-0 bg-black/60 z-50 hidden flex items-end justify-center">
  <div class="bg-white rounded-t-3xl w-full max-w-lg p-5 pb-8 space-y-4">
    <div class="flex items-center justify-between">
      <h2 class="font-extrabold text-gray-800 text-base">Agregar contacto</h2>
      <button onclick="document.getElementById('modal-agregar-contacto').classList.add('hidden')" class="text-gray-400 text-2xl leading-none">&times;</button>
    </div>
    <input id="inp-ac-nombre" type="text" placeholder="Nombre completo" class="w-full border border-gray-300 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-indigo-400">
    <input id="inp-ac-tel" type="tel" placeholder="Celular (ej: 3001234567)" class="w-full border border-gray-300 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-indigo-400">
    <div id="txt-ac-error" class="hidden text-xs text-red-500 font-bold"></div>
    <button onclick="guardarContacto()" class="w-full bg-indigo-600 text-white font-bold py-3 rounded-2xl hover:bg-indigo-700 transition">Guardar</button>
  </div>
</div>

<!-- MODAL CONTACTO -->
<div id="modal-wa-contacto" class="fixed inset-0 bg-black/60 z-50 hidden flex items-end justify-center px-2 pb-2">
  <div class="bg-white rounded-3xl w-full max-w-sm shadow-2xl overflow-hidden flex flex-col max-h-[90vh]">
    <div class="flex items-center justify-between px-5 pt-5 pb-3 shrink-0">
      <div><p class="font-extrabold text-gray-800 text-base" id="txt-wa-destinatario">—</p><p class="text-xs text-gray-400">Contacto</p></div>
      <button onclick="cerrarModalContacto()" class="text-gray-400 text-2xl leading-none">&times;</button>
    </div>
    <div class="px-5 pb-2 shrink-0"><p class="text-xs font-bold text-gray-400 uppercase tracking-wide mb-1">Mensajes anteriores</p></div>
    <div id="lista-historial-modal" class="px-5 overflow-y-auto space-y-1.5 shrink-1 min-h-[40px] max-h-40"><p class="text-xs text-gray-400 text-center py-2">Cargando...</p></div>
    <div class="px-5 pt-3 pb-2 shrink-0 border-t border-gray-100 mt-2">
      <p class="text-xs font-bold text-gray-400 uppercase tracking-wide mb-2">Enviar por</p>
      <div class="flex gap-2">
        <button id="btn-canal-wa" onclick="seleccionarCanal('whatsapp')" class="flex items-center gap-1.5 px-3 py-1.5 rounded-full text-xs font-bold border-2 transition" style="border-color:#25D366;background:#25D366;color:white">
          <svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor"><path d="M17.472 14.382c-.297-.149-1.758-.867-2.03-.967-.273-.099-.471-.148-.67.15-.197.297-.767.966-.94 1.164-.173.199-.347.223-.644.075-.297-.15-1.255-.463-2.39-1.475-.883-.788-1.48-1.761-1.653-2.059-.173-.297-.018-.458.13-.606.134-.133.298-.347.446-.52.149-.174.198-.298.298-.497.099-.198.05-.371-.025-.52-.075-.149-.669-1.612-.916-2.207-.242-.579-.487-.5-.669-.51-.173-.008-.371-.01-.57-.01-.198 0-.52.074-.792.372-.272.297-1.04 1.016-1.04 2.479 0 1.462 1.065 2.875 1.213 3.074.149.198 2.096 3.2 5.077 4.487.709.306 1.262.489 1.694.625.712.227 1.36.195 1.871.118.571-.085 1.758-.719 2.006-1.413.248-.694.248-1.289.173-1.413-.074-.124-.272-.198-.57-.347m-5.421 7.403h-.004a9.87 9.87 0 01-5.031-1.378l-.361-.214-3.741.982.998-3.648-.235-.374a9.86 9.86 0 01-1.51-5.26c.001-5.45 4.436-9.884 9.888-9.884 2.64 0 5.122 1.03 6.988 2.898a9.825 9.825 0 012.893 6.994c-.003 5.45-4.437 9.884-9.885 9.884m8.413-18.297A11.815 11.815 0 0012.05 0C5.495 0 .16 5.335.157 11.892c0 2.096.547 4.142 1.588 5.945L.057 24l6.305-1.654a11.882 11.882 0 005.683 1.448h.005c6.554 0 11.89-5.335 11.893-11.893a11.821 11.821 0 00-3.48-8.413z"/></svg>
          WhatsApp
        </button>
        <button id="btn-canal-tg" onclick="seleccionarCanal('telegram')" class="flex items-center gap-1.5 px-3 py-1.5 rounded-full text-xs font-bold border-2 transition" style="border-color:#2AABEE;color:#2AABEE;background:white">
          <svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor"><path d="M11.944 0A12 12 0 000 12a12 12 0 0012 12 12 12 0 0012-12A12 12 0 0012 0a12 12 0 00-.056 0zm4.962 7.224c.1-.002.321.023.465.14a.506.506 0 01.171.325c.016.093.036.306.02.472-.18 1.898-.962 6.502-1.36 8.627-.168.9-.499 1.201-.82 1.23-.696.065-1.225-.46-1.9-.902-1.056-.693-1.653-1.124-2.678-1.8-1.185-.78-.417-1.21.258-1.91.177-.184 3.247-2.977 3.307-3.23.007-.032.014-.15-.056-.212s-.174-.041-.249-.024c-.106.024-1.793 1.14-5.061 3.345-.48.33-.913.49-1.302.48-.428-.008-1.252-.241-1.865-.44-.752-.245-1.349-.374-1.297-.789.027-.216.325-.437.893-.663 3.498-1.524 5.83-2.529 6.998-3.014 3.332-1.386 4.025-1.627 4.476-1.635z"/></svg>
          Telegram
        </button>
      </div>
    </div>
    <div id="zona-envio-wa" class="px-5 pb-5 pt-2 space-y-2 shrink-0">
      <div id="plantillas-wa" class="flex flex-wrap gap-1.5 min-h-[28px]"><span class="text-xs text-gray-400 italic">Cargando...</span></div>
      <div id="form-nueva-plt" class="hidden space-y-2 bg-gray-50 border border-gray-200 rounded-xl p-3">
        <input id="inp-plt-titulo" type="text" placeholder="Nombre del mensaje (ej: Seguimiento)" class="w-full border border-gray-300 rounded-lg px-3 py-1.5 text-sm focus:outline-none focus:border-indigo-400">
        <textarea id="inp-plt-cuerpo" rows="2" placeholder="Texto del mensaje..." class="w-full border border-gray-300 rounded-lg px-3 py-1.5 text-sm resize-none focus:outline-none focus:border-indigo-400"></textarea>
        <div class="flex gap-2">
          <button id="btn-guardar-plt" onclick="guardarPlantilla()" class="flex-1 bg-indigo-600 text-white text-xs font-bold py-1.5 rounded-lg hover:bg-indigo-700 transition">Guardar</button>
          <button onclick="cancelarNuevaPlantilla()" class="text-xs text-gray-400 underline px-2">Cancelar</button>
        </div>
      </div>
      <textarea id="inp-wa-mensaje" rows="3" placeholder="Escribe el mensaje o elige uno arriba..." class="w-full border border-gray-300 rounded-xl px-3 py-2 text-sm resize-none focus:outline-none focus:border-green-400" onkeydown="if(event.ctrlKey&&event.key==='Enter') enviarPorCanal()"></textarea>
    </div>
    <div class="px-5 pb-5 shrink-0">
      <button onclick="enviarPorCanal()" id="btn-enviar-canal" class="w-full bg-green-600 text-white font-bold py-3 rounded-2xl hover:bg-green-700 transition active:scale-95">Abrir en WhatsApp →</button>
    </div>
  </div>
</div>

<!-- MODAL IDENTIFICACIÓN -->
<div id="modal-codigo" class="fixed inset-0 bg-black/60 z-50 flex items-center justify-center">
  <div class="bg-white rounded-3xl w-80 p-6 space-y-4 shadow-2xl">
    <h2 class="font-extrabold text-gray-800 text-base text-center">¿Quién eres?</h2>
    <p class="text-xs text-gray-500 text-center">Tu nombre y celular se guardan en este dispositivo.</p>
    <div class="space-y-3">
      <input id="inp-nombre-v" type="text" placeholder="Nombre completo" class="w-full border border-gray-300 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-indigo-400">
      <input id="inp-tel-v" type="tel" placeholder="Celular (ej: 3001234567)" class="w-full border border-gray-300 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-indigo-400" onkeydown="if(event.key==='Enter') confirmarIdentidad()">
    </div>
    <div id="zona-token" class="hidden space-y-2">
      <p class="text-xs text-gray-500 text-center" id="txt-token-aviso">Te enviamos un código a tu Telegram. Escríbelo:</p>
      <input id="inp-token-v" type="text" inputmode="numeric" maxlength="6" placeholder="000000" class="w-full border border-gray-300 rounded-xl px-3 py-2 text-sm text-center tracking-[0.5em] font-bold focus:outline-none focus:border-indigo-400" onkeydown="if(event.key==='Enter') confirmarIdentidad()">
    </div>
    <p id="txt-id-error" class="text-xs text-red-500 hidden text-center"></p>
    <button onclick="confirmarIdentidad()" class="w-full bg-indigo-600 text-white rounded-xl py-2.5 font-bold text-sm hover:bg-indigo-700 transition">Entrar</button>
    <button id="btn-cancelar-modal" onclick="cerrarModalCodigo()" class="hidden w-full text-gray-400 text-xs py-1 hover:text-gray-600 transition">Cancelar</button>
  </div>
</div>

<!-- MODAL INVITAR VENDEDOR -->
<div id="modal-invitar" class="fixed inset-0 bg-black/60 z-50 hidden flex items-end justify-center">
  <div class="bg-white rounded-t-3xl w-full max-w-lg p-5 pb-8 space-y-4 max-h-[90vh] overflow-y-auto">
    <div class="flex items-center justify-between">
      <h2 class="font-extrabold text-gray-800 text-base">Invitar vendedor</h2>
      <button onclick="cerrarModalInvitacion()" class="text-gray-400 text-2xl leading-none">&times;</button>
    </div>
    <div>
      <p class="text-xs font-bold text-gray-500 uppercase tracking-wide mb-1">Para el negocio</p>
      <p class="text-sm font-bold text-indigo-700" id="txt-inv-negocio">—</p>
    </div>
    <div class="relative">
      <label class="text-xs font-bold text-gray-500 uppercase tracking-wide block mb-1">¿Ya existe como tercero?</label>
      <input id="inv-buscar" type="search" placeholder="Buscar por nombre o teléfono..." autocomplete="off" class="w-full border border-gray-300 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-indigo-400">
    </div>
    <div class="grid grid-cols-1 gap-3">
      <div class="relative">
        <label class="text-xs font-bold text-gray-500 uppercase tracking-wide block mb-1">Nombre</label>
        <input id="inv-nombre" type="text" placeholder="Nombre completo" class="w-full border border-gray-300 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-indigo-400">
        <input type="hidden" id="inv-tercero-id">
      </div>
      <div>
        <label class="text-xs font-bold text-gray-500 uppercase tracking-wide block mb-1">Celular</label>
        <input id="inv-tel" type="tel" placeholder="3001234567" class="w-full border border-gray-300 rounded-xl px-3 py-2 text-sm focus:outline-none focus:border-indigo-400">
      </div>
    </div>
    <p id="txt-inv-error" class="text-xs text-red-500 hidden text-center"></p>
    <button onclick="generarEnlaceInvitacion()" class="w-full bg-indigo-600 text-white rounded-xl py-3 font-bold text-sm hover:bg-indigo-700 transition active:scale-95">Generar enlace</button>
    <div id="zona-inv-resultado" class="hidden space-y-2 bg-green-50 border border-green-200 rounded-xl p-3">
      <p class="text-xs font-bold text-green-800">Enlace de invitación (1 solo uso):</p>
      <input id="inv-enlace" type="text" readonly onclick="this.select()" class="w-full text-xs bg-white border border-green-200 rounded-lg px-2 py-2">
      <div class="flex gap-2">
        <button onclick="copiarEnlaceInv()" class="flex-1 bg-green-600 text-white text-xs font-bold py-2 rounded-lg hover:bg-green-700 transition">Copiar</button>
        <button onclick="enviarEnlaceInv()" class="flex-1 bg-green-700 text-white text-xs font-bold py-2 rounded-lg hover:bg-green-800 transition">Enviar por WhatsApp</button>
      </div>
    </div>
  </div>
</div>

<script>
let _slug = '', _tipo = 'restaurante', _subtipo = 'menu_dia', _demoCita = null;
let _negocioActivo = { id: null, nombre: '' };
let _todosContactos = [], _todasPlantillas = [], _plantillaSeleccionadaId = null, _canalActivo = 'whatsapp';
let _wappWin = null;
const _medioLabel = { whatsapp: '💬 WhatsApp', telegram: '✈️ Telegram', otro: '📨 Otro' };

function telVendedor()    { return localStorage.getItem('vd_tel') || ''; }
function nombreVendedor() { return localStorage.getItem('vd_nombre') || ''; }

const LLEGO_CATALOGO = {{ 1 if oferta else 0 }};
async function cargarNegocios() {
  const tel = telVendedor(); if (!tel) return;
  try {
    const r = await fetch('/api/vendedor/mis-negocios?tel=' + encodeURIComponent(tel));
    const d = await r.json();
    if (!d.ok) return;
    const vistos = new Set();
    const unicos = (d.negocios || []).filter(n => { if (vistos.has(n.id)) return false; vistos.add(n.id); return true; });
    unicos.unshift({id: 0, nombre: 'MARKETPLACE'});
    const sel = document.getElementById('sel-negocio');
    sel.innerHTML = unicos.map(n => `<option value="${n.id}" style="background:#123324;color:white">${n.nombre}</option>`).join('');
    const guardado = parseInt(localStorage.getItem('vd_negocio_id') || 'NaN');
    _negocioActivo = LLEGO_CATALOGO
      ? unicos[0]
      : (unicos.find(n => n.id === guardado) || unicos.find(n => n.id !== 0) || unicos[0]);
    sel.value = _negocioActivo.id;
    document.getElementById('bloque-negocio').style.display = '';
    document.getElementById('bloque-tomar-pedidos').style.display = unicos.length > 1 ? '' : 'none';
    var cap = document.getElementById('oferta-captura');
    var ofc = document.getElementById('sec-oferta');
    if (cap && ofc) {
      var ids = unicos.map(function(n){ return String(n.id); });
      cap.style.display = ids.indexOf(ofc.getAttribute('data-negocio')) >= 0 ? '' : 'none';
    }
  } catch {}
}

function cambiarNegocioActivo() {
  const sel = document.getElementById('sel-negocio');
  _negocioActivo = { id: parseInt(sel.value), nombre: sel.options[sel.selectedIndex].text };
  localStorage.setItem('vd_negocio_id', _negocioActivo.id);
  const sec = document.getElementById('sec-historial-general');
  if (sec && !sec.classList.contains('hidden')) cargarHistorialGeneral();
}

function irACapturaVentas() {
  if (!_negocioActivo || !_negocioActivo.id) {
    const of = document.getElementById('sec-oferta');
    const nb = of && of.getAttribute('data-negocio');
    if (_negocioActivo && _negocioActivo.id === 0 && nb) {
      window.location.href = '/vendedor/captura-ventas/' + nb;
      return;
    }
    alert('Por favor, selecciona un negocio primero.');
    return;
  }
  window.location.href = '/vendedor/captura-ventas/' + _negocioActivo.id;
}

async function confirmarIdentidad() {
  const nombre = document.getElementById('inp-nombre-v').value.trim();
  const telefono = document.getElementById('inp-tel-v').value.trim();
  const token = document.getElementById('inp-token-v').value.trim();
  const err = document.getElementById('txt-id-error');
  const zona = document.getElementById('zona-token');
  if (!nombre || telefono.replace(/\D/g,'').length < 10) {
    err.textContent = 'Completá nombre y celular (mín. 10 dígitos).'; err.classList.remove('hidden'); return;
  }
  try {
    const payload = {nombre, telefono};
    if (token) payload.token_codigo = token;
    const r = await fetch('/api/vendedor/identificar', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify(payload)});
    const d = await r.json();
    if (!d.ok) { err.textContent = d.error; err.classList.remove('hidden'); return; }
    if (d.necesita_token) {
      zona.classList.remove('hidden');
      err.textContent = ''; err.classList.add('hidden');
      document.getElementById('inp-token-v').focus();
      return;
    }
    localStorage.removeItem('vd_negocio_id');
    localStorage.setItem('vd_tel', d.telefono);
    localStorage.setItem('vd_nombre', d.nombre);
    document.getElementById('modal-codigo').classList.add('hidden');
    document.getElementById('txt-vendedor-nombre').textContent = 'Hola, ' + d.nombre.split(' ')[0];
    cargarNegocios(); cargarCitas(); cargarContactos();
  } catch { err.textContent = 'Error de red.'; err.classList.remove('hidden'); }
}

function abrirModalInvitacion() {
  document.getElementById('inv-nombre').value = '';
  document.getElementById('inv-tel').value = '';
  document.getElementById('inv-buscar').value = '';
  document.getElementById('inv-tercero-id').value = '';
  document.getElementById('txt-inv-error').classList.add('hidden');
  document.getElementById('zona-inv-resultado').classList.add('hidden');
  document.getElementById('txt-inv-negocio').textContent = _negocioActivo && _negocioActivo.nombre ? _negocioActivo.nombre : '—';
  document.getElementById('modal-invitar').classList.remove('hidden');
}

function cerrarModalInvitacion() { document.getElementById('modal-invitar').classList.add('hidden'); }

async function generarEnlaceInvitacion() {
  const nombre = document.getElementById('inv-nombre').value.trim();
  const telefono = document.getElementById('inv-tel').value.trim();
  const tercero_id = document.getElementById('inv-tercero-id').value || null;
  const err = document.getElementById('txt-inv-error');
  if (!_negocioActivo || !_negocioActivo.id) { err.textContent = 'Seleccioná un negocio primero.'; err.classList.remove('hidden'); return; }
  if (!tercero_id && (!nombre || telefono.replace(/\D/g,'').length < 10)) {
    err.textContent = 'Completá nombre y celular (mín. 10 dígitos) o seleccioná un tercero.'; err.classList.remove('hidden'); return;
  }
  try {
    const r = await fetch('/api/vendedor/invitar', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({tercero_id, nombre, telefono, negocio_id: _negocioActivo.id})});
    const d = await r.json();
    if (!d.ok) { err.textContent = d.error; err.classList.remove('hidden'); return; }
    document.getElementById('inv-enlace').value = d.enlace;
    document.getElementById('zona-inv-resultado').classList.remove('hidden');
    err.classList.add('hidden');
  } catch { err.textContent = 'Error de red.'; err.classList.remove('hidden'); }
}

function copiarEnlaceInv() {
  const i = document.getElementById('inv-enlace');
  i.select(); i.setSelectionRange(0, 99999);
  try { document.execCommand('copy'); } catch {}
}

function enviarEnlaceInv() {
  const url = document.getElementById('inv-enlace').value;
  const tel = document.getElementById('inv-tel').value.replace(/\D/g,'');
  window.open('https://wa.me/' + (tel || '') + '?text=' + encodeURIComponent('Te invité como vendedor de TUC TUC 🚗\n' + url), '_blank');
}

function montarInvAC() {
  const inp = document.getElementById('inv-buscar');
  montarAC(inp, fetchTerceros, (t) => {
    document.getElementById('inv-nombre').value = t.nombre || '';
    document.getElementById('inv-tel').value = t.telefono || '';
    document.getElementById('inv-tercero-id').value = t.id || '';
  });
}

async function cambiarCodigo() {
  try { await fetch('/api/vendedor/logout', {method:'POST'}); } catch {}
  localStorage.removeItem('vd_tel'); localStorage.removeItem('vd_nombre'); localStorage.removeItem('vd_negocio_id');
  document.getElementById('inp-nombre-v').value = '';
  document.getElementById('inp-tel-v').value = '';
  document.getElementById('inp-token-v').value = '';
  document.getElementById('zona-token').classList.add('hidden');
  document.getElementById('txt-id-error').classList.add('hidden');
  document.getElementById('btn-cancelar-modal').classList.remove('hidden');
  document.getElementById('modal-codigo').classList.remove('hidden');
}

function cerrarModalCodigo() { document.getElementById('modal-codigo').classList.add('hidden'); }

async function cargarCitas() {
  const cod = telVendedor(); if (!cod) return;
  try {
    const r = await fetch('/api/vendedor/citas?cod=' + encodeURIComponent(cod));
    const d = await r.json();
    renderCitas(d.citas || []);
  } catch { document.getElementById('txt-citas-vacio').textContent = 'Error cargando citas.'; }
}

function renderCitas(citas) {
  const c = document.getElementById('lista-citas');
  const v = document.getElementById('txt-citas-vacio');
  if (!citas.length) { v.textContent = 'Sin citas próximas — tocá + Nueva cita para agendar.'; v.classList.remove('hidden'); c.innerHTML = ''; c.appendChild(v); return; }
  v.classList.add('hidden'); c.innerHTML = '';
  citas.forEach(ct => {
    const dt = new Date(ct.fecha_hora);
    const esHoy = dt.toDateString() === new Date().toDateString();
    const hora = dt.toLocaleTimeString('es-CO', {hour:'2-digit', minute:'2-digit'});
    const fecha = esHoy ? 'Hoy ' + hora : dt.toLocaleDateString('es-CO',{weekday:'short',day:'numeric',month:'short'}) + ' ' + hora;
    const badge = {pendiente:'bg-amber-100 text-amber-700', hecha:'bg-green-100 text-green-700', cerrada:'bg-indigo-100 text-indigo-700', descartada:'bg-gray-100 text-gray-500'}[ct.estado] || '';
    const div = document.createElement('div');
    div.className = 'bg-white rounded-2xl shadow p-4 flex items-center gap-3 cursor-pointer hover:shadow-md transition';
    div.innerHTML = `<div class="flex-1" onclick="iniciarDemo(${JSON.stringify(ct).replace(/"/g,'&quot;')})"><div class="flex items-center gap-2 mb-0.5"><p class="font-bold text-gray-800 text-sm">${ct.nombre_negocio}</p><span class="text-xs px-2 py-0.5 rounded-full font-semibold ${badge}">${ct.estado}</span></div><p class="text-xs text-gray-500">${ct.nombre_dueno} · ${ct.telefono}</p><p class="text-xs text-indigo-600 font-semibold mt-0.5">${fecha}</p></div><button onclick="marcarHecha(${ct.id},event)" class="text-green-500 text-xl shrink-0 hover:scale-110 transition" title="Marcar hecha">✓</button>`;
    c.appendChild(div);
  });
}

async function marcarHecha(id, e) {
  e.stopPropagation();
  await fetch('/api/vendedor/cita/' + id + '/estado', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({estado:'hecha'})});
  cargarCitas();
}

function iniciarDemo(ct) {
  _slug = ct.negocio_slug; _demoCita = ct;
  document.getElementById('txt-demo-nombre').textContent = ct.nombre_negocio + ' — ' + ct.nombre_dueno;
  document.getElementById('sec-demo').classList.remove('hidden');
  document.getElementById('sec-demo').scrollIntoView({behavior:'smooth'});
}

function abrirModalCita() {
  const m = new Date(); m.setDate(m.getDate()+1); m.setHours(9,0,0,0);
  document.getElementById('cita-fecha').value = m.toISOString().slice(0,10);
  document.getElementById('cita-hora').value = '09:00';
  document.getElementById('txt-cita-error').classList.add('hidden');
  selTipo('restaurante','menu_dia');
  document.getElementById('modal-cita').classList.remove('hidden');
}

function cerrarModalCita() { document.getElementById('modal-cita').classList.add('hidden'); }

function selTipo(tipo, subtipo) {
  _tipo = tipo; _subtipo = subtipo;
  document.querySelectorAll('.tipo-btn').forEach(b => { b.classList.remove('border-indigo-500','bg-indigo-50'); b.classList.add('border-gray-200'); });
  const sel = document.querySelector('[data-t="' + tipo + '-' + subtipo + '"]');
  if (sel) { sel.classList.remove('border-gray-200'); sel.classList.add('border-indigo-500','bg-indigo-50'); }
}

async function guardarCita() {
  const err = document.getElementById('txt-cita-error');
  const payload = {
    vendedor_cod: telVendedor(), tipo: _tipo, subtipo: _subtipo,
    nombre_negocio: document.getElementById('cita-nombre-neg').value.trim(),
    nombre_dueno: document.getElementById('cita-nombre-due').value.trim(),
    telefono: document.getElementById('cita-telefono').value.trim(),
    fecha_hora: document.getElementById('cita-fecha').value + 'T' + document.getElementById('cita-hora').value,
    negocio_id: _negocioActivo.id || null
  };
  if (!payload.nombre_negocio || !payload.nombre_dueno || !payload.telefono) {
    err.textContent = 'Completá todos los campos.'; err.classList.remove('hidden'); return;
  }
  const btn = document.querySelector('#modal-cita button:last-child');
  btn.disabled = true; btn.textContent = 'Guardando...';
  try {
    const r = await fetch('/api/vendedor/cita', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
    const d = await r.json();
    if (!d.ok) { err.textContent = d.error; err.classList.remove('hidden'); btn.disabled=false; btn.textContent='Agendar cita y crear negocio'; return; }
    cerrarModalCita(); cargarCitas(); cargarContactos();
  } catch { err.textContent = 'Error de red.'; err.classList.remove('hidden'); btn.disabled=false; btn.textContent='Agendar cita y crear negocio'; }
}

function montarAC(inputEl, fetchFn, onSelect) {
  const list = document.createElement('div');
  list.className = 'absolute left-0 right-0 bg-white border border-gray-200 rounded-xl shadow-lg z-50 hidden overflow-hidden';
  list.style.cssText = 'top:calc(100% + 2px); max-height:200px; overflow-y:auto';
  inputEl.parentElement.appendChild(list);
  let items = [], idx = -1, tmr;
  function render() { list.innerHTML = ''; if (!items.length) { list.classList.add('hidden'); return; } list.classList.remove('hidden'); items.forEach((it, i) => { const d = document.createElement('div'); d.className = 'px-3 py-2 text-sm cursor-pointer border-b border-gray-100 last:border-0 hover:bg-indigo-50'; d.innerHTML = it._html; d.addEventListener('mousedown', e => { e.preventDefault(); pick(i); }); list.appendChild(d); }); hl(); }
  function hl() { list.querySelectorAll('div').forEach((r, i) => r.classList.toggle('bg-indigo-100', i === idx)); if (idx >= 0) list.querySelectorAll('div')[idx]?.scrollIntoView({block:'nearest'}); }
  function pick(i) { if (i >= 0 && i < items.length) { onSelect(items[i]); list.classList.add('hidden'); idx = -1; } }
  inputEl.addEventListener('input', () => { clearTimeout(tmr); idx = -1; const q = inputEl.value.trim(); if (q.length < 2) { items = []; list.classList.add('hidden'); return; } tmr = setTimeout(async () => { items = await fetchFn(q); render(); }, 280); });
  inputEl.addEventListener('keydown', e => { if (e.key==='ArrowDown'){e.preventDefault();if(!items.length)return;if(list.classList.contains('hidden'))render();idx=Math.min(idx+1,items.length-1);hl();}else if(e.key==='ArrowUp'){e.preventDefault();idx=Math.max(idx-1,-1);hl();}else if(e.key==='Enter'&&idx>=0){e.preventDefault();pick(idx);}else if(e.key==='Escape'){list.classList.add('hidden');idx=-1;} });
  inputEl.addEventListener('blur', () => setTimeout(() => list.classList.add('hidden'), 160));
  inputEl.addEventListener('focus', () => { if (items.length) list.classList.remove('hidden'); });
}

async function fetchTerceros(q) {
  try { const r = await fetch('/api/vendedor/buscar-terceros?q=' + encodeURIComponent(q)); const d = await r.json(); return d.map(t => ({ ...t, _html: '<span class="font-semibold">'+t.nombre+'</span>&nbsp;<span class="text-gray-400 text-xs">'+(t.telefono||'')+'</span>' })); } catch { return []; }
}

async function fetchNegocios(q) {
  try { const r = await fetch('/api/vendedor/buscar-negocios?q=' + encodeURIComponent(q)); const d = await r.json(); const ic={restaurante:'🍽️',tienda:'🛒'}; return d.map(n => ({ ...n, _html: (ic[n.tipo]||'🏪')+' <span class="font-semibold">'+n.nombre+'</span>&nbsp;<span class="text-gray-400 text-xs">'+n.tipo+'</span>' })); } catch { return []; }
}

let sitActiva = null;
function abrirSituacion(n) {
  if (sitActiva && sitActiva !== n) { document.getElementById('panel-'+sitActiva).classList.add('hidden'); document.getElementById('arr-'+sitActiva).textContent='›'; document.getElementById('sit-'+sitActiva).classList.remove('border-indigo-300','shadow-md'); }
  const panel=document.getElementById('panel-'+n), arr=document.getElementById('arr-'+n), card=document.getElementById('sit-'+n);
  if (panel.classList.contains('hidden')) { panel.classList.remove('hidden'); arr.textContent='⌄'; card.classList.add('border-indigo-300','shadow-md'); sitActiva=n; }
  else { panel.classList.add('hidden'); arr.textContent='›'; card.classList.remove('border-indigo-300','shadow-md'); sitActiva=null; }
}

function verNegocio() { if (_slug) window.open('/r/'+_slug,'_blank'); }

function enviarRol(rol) {
  if (!_slug) { alert('Seleccioná una cita primero.'); return; }
  const url = window.location.origin+'/r/'+_slug+'/'+rol;
  window.open('https://wa.me/?text='+encodeURIComponent('Abrí este link 🍽️\n'+url),'_blank');
  document.getElementById('txt-rol-aviso').textContent = '✓ Link de '+rol+' enviado por WhatsApp';
}

window.addEventListener('DOMContentLoaded', () => {
  const srvNombre = {{ vd_nombre | tojson }};
  const srvTel    = {{ vd_telefono | tojson }};
  if (srvTel && srvTel.length >= 10) {
    localStorage.setItem('vd_tel', srvTel); localStorage.setItem('vd_nombre', srvNombre);
  }
  const tel = telVendedor();
  if (tel) {
    document.getElementById('modal-codigo').classList.add('hidden');
    document.getElementById('txt-vendedor-nombre').textContent = 'Hola, ' + (nombreVendedor().split(' ')[0] || tel);
    cargarNegocios(); cargarCitas(); cargarContactos();
  } else {
    const urlTel = new URLSearchParams(window.location.search).get('tel');
    if (urlTel && urlTel.replace(/\D/g,'').length >= 10) document.getElementById('inp-tel-v').value = urlTel;
  }
  document.getElementById('cita-fecha') && (document.getElementById('cita-fecha').min = new Date().toISOString().slice(0,10));
  montarAC(document.getElementById('cita-nombre-due'), fetchTerceros, item => { document.getElementById('cita-nombre-due').value=item.nombre; if(!document.getElementById('cita-telefono').value.trim()&&item.telefono) document.getElementById('cita-telefono').value=item.telefono; });
  montarAC(document.getElementById('cita-nombre-neg'), fetchNegocios, item => { document.getElementById('cita-nombre-neg').value=item.nombre; });
  montarInvAC();
  document.getElementById('cita-telefono').addEventListener('blur', async () => {
    const tel = document.getElementById('cita-telefono').value.replace(/\D/g,'');
    const badge = document.getElementById('badge-tercero');
    if (tel.length < 7) { badge.classList.add('hidden'); return; }
    try { const r = await fetch('/api/vendedor/buscar-tercero?tel='+encodeURIComponent(tel)); const d=await r.json(); if(d.ok&&d.encontrado){badge.innerHTML='✓ Ya registrado: <strong>'+d.nombre+'</strong>';badge.classList.remove('hidden');const inp=document.getElementById('cita-nombre-due');if(!inp.value.trim())inp.value=d.nombre;}else{badge.classList.add('hidden');}} catch{badge.classList.add('hidden');}
  });
});

async function cargarContactos() {
  const tel = telVendedor(); if (!tel) return;
  try { const r=await fetch('/api/vendedor/contactos?tel='+encodeURIComponent(tel)); const d=await r.json(); if(!d.ok){document.getElementById('txt-contactos-vacio').textContent='Error al cargar contactos.';return;} _todosContactos=d.contactos||[]; renderContactos(_todosContactos); }
  catch { document.getElementById('txt-contactos-vacio').textContent='Error de red.'; }
}

function renderContactos(lista) {
  const el=document.getElementById('lista-contactos'), vacio=document.getElementById('txt-contactos-vacio');
  if (!lista.length) { el.innerHTML=''; vacio.textContent='Sin contactos todavía — importá o agregá uno.'; vacio.classList.remove('hidden'); document.getElementById('sec-reclamar').classList.remove('hidden'); return; }
  document.getElementById('sec-reclamar').classList.add('hidden'); vacio.classList.add('hidden');
  el.innerHTML = lista.map(c => `
    <div class="bg-white rounded-2xl shadow-sm border border-gray-100 px-4 py-3 flex items-start gap-3">
      <div class="relative shrink-0 mt-0.5">
        <div class="w-9 h-9 bg-indigo-100 rounded-full flex items-center justify-center text-indigo-600 font-extrabold text-sm">${(c.nombre||c.telefono||'?')[0].toUpperCase()}</div>
        ${c.chat_token ? `<span class="absolute -bottom-0.5 -right-0.5 w-3.5 h-3.5 bg-green-500 border-2 border-white rounded-full"></span>` : ''}
      </div>
      <div class="flex-1 min-w-0">
        <p class="font-bold text-gray-800 text-sm break-words">${c.nombre||'—'}</p>
        <p class="text-xs text-gray-400">${c.telefono||'Sin número'}</p>
        ${c.chat_token ? `<p class="text-xs text-green-600 font-medium mt-0.5">Chat TUC TUC activo</p>` : ''}
      </div>
      <div class="flex gap-1 shrink-0 mt-0.5">
        ${c.telefono ? `
        <button onclick="llamar('${c.telefono}')" class="w-8 h-8 rounded-full bg-gray-100 hover:bg-green-100 flex items-center justify-center text-base transition">📞</button>
        <button onclick="abrirWa('${(c.nombre||'').replace(/'/g,"\\'")}','${c.telefono}',${c.id})" class="w-8 h-8 rounded-full flex items-center justify-center text-white text-base transition" style="background:#25D366">💬</button>
        ` : ''}
        <button onclick="abrirChatContacto(${c.id},'${(c.nombre||'').replace(/'/g,"\\'")}',${c.chat_token ? `'${c.chat_token}'` : 'null'})" class="w-8 h-8 rounded-full flex items-center justify-center text-base transition ${c.chat_token ? 'bg-green-100 text-green-700' : 'bg-gray-100 hover:bg-green-100 text-gray-400'}">
          <svg xmlns="http://www.w3.org/2000/svg" class="w-4 h-4" viewBox="0 0 24 24" fill="currentColor"><path d="M12 2C6.477 2 2 6.253 2 11.5c0 2.304.88 4.41 2.325 6.032L3 21l3.75-1.268A10.054 10.054 0 0012 21c5.523 0 10-4.253 10-9.5S17.523 2 12 2z"/></svg>
        </button>
        <button onclick="agendarDesdeContacto('${(c.nombre||'').replace(/'/g,"\\'")}','${c.telefono||''}')" class="w-8 h-8 rounded-full bg-gray-100 hover:bg-indigo-100 flex items-center justify-center text-base transition">📅</button>
        <button onclick="eliminarContacto(${c.id})" class="w-8 h-8 rounded-full bg-gray-100 hover:bg-red-100 flex items-center justify-center text-base transition text-gray-400 hover:text-red-500">✕</button>
      </div>
    </div>
  `).join('');
}

function filtrarContactos(q) { if (!q.trim()) { renderContactos(_todosContactos); return; } const lo=q.toLowerCase(); renderContactos(_todosContactos.filter(c => (c.nombre||'').toLowerCase().includes(lo)||(c.telefono||'').includes(lo))); }

async function abrirChatContacto(cid, nombre, tokenExistente) {
  if (tokenExistente) { window.open('/chat/'+tokenExistente,'_blank'); return; }
  const tel=telVendedor(); if(!tel){alert('Identificate primero');return;}
  const btn=event.currentTarget; btn.disabled=true;
  try { const r=await fetch(`/api/vendedor/contactos/${cid}/chat`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({tel})}); const d=await r.json(); if(!d.ok)throw new Error(d.error); const idx=_todosContactos.findIndex(c=>c.id===cid); if(idx>=0)_todosContactos[idx].chat_token=d.token; renderContactos(_todosContactos); window.open(d.link,'_blank'); }
  catch(e){btn.disabled=false;alert('Error: '+e.message);}
}

function _fmtFecha(iso) { if(!iso)return'—'; const d=new Date(iso); return d.toLocaleDateString('es-CO',{day:'2-digit',month:'short',year:'numeric'})+' '+d.toLocaleTimeString('es-CO',{hour:'2-digit',minute:'2-digit'}); }
function toggleContactos() { const sec=document.getElementById('sec-contactos'),ico=document.getElementById('ico-contactos-toggle'),oculto=sec.classList.toggle('hidden'); ico.textContent=oculto?'▼':'▲'; }
function toggleHistorialGeneral() { const sec=document.getElementById('sec-historial-general'),ico=document.getElementById('ico-historial-toggle'),oculto=sec.classList.toggle('hidden'); ico.textContent=oculto?'▼':'▲'; if(!oculto&&document.getElementById('lista-historial-general').textContent==='Cargando...')cargarHistorialGeneral(); }

async function cargarHistorialGeneral() {
  const tel=telVendedor(), zona=document.getElementById('lista-historial-general');
  if(!tel){zona.innerHTML='<p class="text-center py-2">Ingresa tu teléfono primero.</p>';return;}
  try {
    const nid=_negocioActivo&&_negocioActivo.id?'&negocio_id='+_negocioActivo.id:'';
    const r=await fetch('/api/vendedor/envios?tel='+encodeURIComponent(tel)+nid); const d=await r.json();
    if(!d.ok||!d.envios.length){zona.innerHTML='<p class="text-center py-2 text-gray-400">Aún no hay envíos registrados.</p>';return;}
    zona.innerHTML=d.envios.map(e=>`<div class="bg-gray-50 rounded-xl px-3 py-2 flex items-start gap-2"><span class="text-base mt-0.5">${_medioLabel[e.medio]||'📨'}</span><div class="flex-1 min-w-0"><p class="font-semibold text-gray-800 text-xs truncate">${e.contacto_nombre||e.contacto_tel||'?'}</p>${e.texto_enviado?`<p class="text-xs text-gray-600 leading-snug mt-0.5">${e.texto_enviado}</p>`:''}<p class="text-xs text-gray-400 mt-0.5">${_fmtFecha(e.created_at)}</p></div><button onclick="borrarEnvio(${e.id},this)" class="w-8 h-8 flex items-center justify-center rounded-full bg-red-100 hover:bg-red-200 text-red-500 text-base transition">🗑</button></div>`).join('');
  } catch{zona.innerHTML='<p class="text-center py-2 text-red-400">Error de red.</p>';}
}

async function borrarEnvio(id, btn) { btn.disabled=true; btn.textContent='⏳'; const r=await fetch('/api/vendedor/envios/'+id,{method:'DELETE'}); const d=await r.json(); if(d.ok){btn.closest('.bg-gray-50').remove(); const z=document.getElementById('lista-historial-general'); if(!z.querySelector('.bg-gray-50'))z.innerHTML='<p class="text-center py-2 text-gray-400">Aún no hay envíos registrados.</p>';}else{btn.disabled=false;btn.textContent='🗑';} }

function llamar(tel) { window.location.href='tel:'+tel.replace(/\s/g,''); }

function seleccionarCanal(canal) {
  _canalActivo=canal;
  const bw=document.getElementById('btn-canal-wa'),bt=document.getElementById('btn-canal-tg'),ze=document.getElementById('zona-envio-wa'),be=document.getElementById('btn-enviar-canal');
  if(canal==='whatsapp'){bw.style.background='#25D366';bw.style.color='white';bt.style.background='white';bt.style.color='#2AABEE';ze.classList.remove('hidden');be.textContent='Abrir en WhatsApp →';be.style.background='#16a34a';}
  else{bt.style.background='#2AABEE';bt.style.color='white';bw.style.background='white';bw.style.color='#25D366';ze.classList.add('hidden');be.textContent='Abrir en Telegram →';be.style.background='#2AABEE';}
}

function cerrarModalContacto() { document.getElementById('modal-wa-contacto').classList.add('hidden'); }

async function abrirWa(nombre, tel, contactoId) {
  const modal=document.getElementById('modal-wa-contacto');
  document.getElementById('txt-wa-destinatario').textContent=nombre||tel;
  modal.dataset.tel=tel; modal.dataset.contactoId=contactoId||'';
  document.getElementById('inp-wa-mensaje').value='';
  document.getElementById('form-nueva-plt').classList.add('hidden');
  _plantillaSeleccionadaId=null; seleccionarCanal('whatsapp'); modal.classList.remove('hidden'); cargarPlantillas();
  if(contactoId){
    const zona=document.getElementById('lista-historial-modal');
    zona.innerHTML='<p class="text-xs text-gray-400 text-center py-1">Cargando...</p>';
    try{const r=await fetch('/api/vendedor/envios/contacto/'+contactoId);const d=await r.json();if(!d.ok||!d.envios.length){zona.innerHTML='<p class="text-xs text-gray-400 text-center py-1">Sin mensajes anteriores.</p>';}else{zona.innerHTML=d.envios.map(e=>`<div class="bg-gray-50 rounded-xl px-3 py-1.5 text-xs"><div class="flex items-center gap-1.5 mb-0.5"><span>${_medioLabel[e.medio]||'📨'}</span><span class="font-semibold text-gray-700">${e.vendedor_nombre||'?'}</span><span class="text-gray-400 ml-auto">${_fmtFecha(e.created_at)}</span></div><p class="text-gray-600 leading-snug">${e.plantilla_cuerpo||'(sin texto)'}</p></div>`).join('');}}
    catch{zona.innerHTML='<p class="text-xs text-red-400 text-center py-1">Error.</p>';}
  }
  setTimeout(()=>document.getElementById('inp-wa-mensaje').focus(),100);
}

function rellenarMsgWa(texto) { const inp=document.getElementById('inp-wa-mensaje'); inp.value=texto; inp.focus(); inp.setSelectionRange(texto.length,texto.length); }

async function cargarPlantillas() {
  const tel=telVendedor(), zona=document.getElementById('plantillas-wa');
  if(!tel){renderPlantillas([],zona);return;}
  try{const r=await fetch('/api/vendedor/plantillas?tel='+encodeURIComponent(tel));const d=await r.json();renderPlantillas(d.ok?d.plantillas:[],zona);}catch{renderPlantillas([],zona);}
}

function usarPlantilla(idx) { const p=_todasPlantillas[idx]; if(!p)return; _plantillaSeleccionadaId=p.id; rellenarMsgWa(p.cuerpo); }

function renderPlantillas(lista, zona) {
  _todasPlantillas=lista;
  zona.innerHTML=lista.map((p,i)=>`<span class="inline-flex items-center gap-1 bg-gray-100 hover:bg-green-50 text-gray-700 rounded-full pl-2.5 pr-1 py-1 text-xs transition"><button onclick="usarPlantilla(${i})" class="hover:text-green-700 font-medium">${p.titulo}</button><button onclick="editarPlantilla(${i})" class="text-gray-300 hover:text-indigo-500 px-0.5">✏</button><button onclick="eliminarPlantilla(${p.id})" class="text-gray-300 hover:text-red-500 font-bold px-0.5">✕</button></span>`).join('')+`<button onclick="abrirNuevaPlantilla()" class="text-xs bg-indigo-50 hover:bg-indigo-100 text-indigo-600 border border-indigo-200 rounded-full px-2.5 py-1 transition font-bold">＋ Nuevo</button>`;
}

function abrirNuevaPlantilla() { const f=document.getElementById('form-nueva-plt'); document.getElementById('inp-plt-titulo').value=''; document.getElementById('inp-plt-cuerpo').value=''; delete f.dataset.pid; document.getElementById('btn-guardar-plt').textContent='Guardar'; f.classList.remove('hidden'); document.getElementById('inp-plt-titulo').focus(); }
function editarPlantilla(idx) { const p=_todasPlantillas[idx]; if(!p)return; const f=document.getElementById('form-nueva-plt'); document.getElementById('inp-plt-titulo').value=p.titulo; document.getElementById('inp-plt-cuerpo').value=p.cuerpo; f.dataset.pid=p.id; document.getElementById('btn-guardar-plt').textContent='Actualizar'; f.classList.remove('hidden'); document.getElementById('inp-plt-cuerpo').focus(); }
function cancelarNuevaPlantilla() { const f=document.getElementById('form-nueva-plt'); delete f.dataset.pid; f.classList.add('hidden'); }

async function guardarPlantilla() {
  const tel=telVendedor(), titulo=document.getElementById('inp-plt-titulo').value.trim(), cuerpo=document.getElementById('inp-plt-cuerpo').value.trim();
  if(!titulo||!cuerpo)return;
  const f=document.getElementById('form-nueva-plt'), pid=f.dataset.pid;
  try{const r=await fetch(pid?'/api/vendedor/plantillas/'+pid:'/api/vendedor/plantillas',{method:pid?'PUT':'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({tel,titulo,cuerpo})});const d=await r.json();if(d.ok){delete f.dataset.pid;f.classList.add('hidden');cargarPlantillas();}}catch{}
}

async function eliminarPlantilla(id) { await fetch('/api/vendedor/plantillas/'+id,{method:'DELETE'}); cargarPlantillas(); }

function enviarPorCanal() {
  if(_canalActivo==='telegram'){
    const modal=document.getElementById('modal-wa-contacto'), tel=modal.dataset.tel||'', cid=modal.dataset.contactoId||'', num=tel.replace(/[^\d]/g,'');
    modal.classList.add('hidden'); window.open('https://t.me/+'+num,'_blank');
    if(cid)fetch('/api/vendedor/plantillas/envio',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({contacto_id:parseInt(cid),medio:'telegram',tel_vendedor:telVendedor(),mensaje_enviado:document.getElementById('inp-wa-mensaje').value.trim()||null,negocio_id:_negocioActivo.id||null})}).catch(()=>{});
    _plantillaSeleccionadaId=null;
  } else { enviarWaContacto(); }
}

function enviarWaContacto() {
  const modal=document.getElementById('modal-wa-contacto'), tel=modal.dataset.tel||'', cid=modal.dataset.contactoId||'', msg=document.getElementById('inp-wa-mensaje').value.trim(), num=tel.replace(/[^\d+]/g,'');
  modal.classList.add('hidden');
  const txtEnc=msg?encodeURIComponent(msg):'', movilUrl='https://wa.me/'+num+(msg?'?text='+txtEnc:''), appUrl='whatsapp://send?phone='+num+(msg?'&text='+txtEnc:''), webUrl='https://web.whatsapp.com/send?phone='+num+(msg?'&text='+txtEnc:'');
  if(/Android|iPhone|iPad|iPod/i.test(navigator.userAgent)){window.open(movilUrl,'_blank');}
  else{let app=false;const h=()=>{app=true;};document.addEventListener('visibilitychange',h,{once:true});window.location.href=appUrl;setTimeout(()=>{document.removeEventListener('visibilitychange',h);if(!app){if(_wappWin&&!_wappWin.closed){_wappWin.location.href=webUrl;_wappWin.focus();}else{_wappWin=window.open(webUrl,'_blank');}}},1500);}
  if(cid)fetch('/api/vendedor/plantillas/envio',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({plantilla_id:_plantillaSeleccionadaId||null,contacto_id:parseInt(cid),medio:'whatsapp',tel_vendedor:telVendedor(),mensaje_enviado:msg||null,negocio_id:_negocioActivo.id||null})}).catch(()=>{});
  _plantillaSeleccionadaId=null;
}

function agendarDesdeContacto(nombre, tel) { abrirModalCita(); if(nombre)document.getElementById('cita-nombre-due').value=nombre; if(tel){document.getElementById('cita-telefono').value=tel;document.getElementById('cita-telefono').dispatchEvent(new Event('blur'));} }
function abrirImportarContactos() { document.getElementById('txt-importar-resultado').classList.add('hidden'); const picker=document.getElementById('btn-contact-picker'); if(!('contacts' in navigator&&'ContactsManager' in window))picker.classList.add('opacity-40'); document.getElementById('modal-importar-contactos').classList.remove('hidden'); }
function abrirAgregarContacto() { document.getElementById('inp-ac-nombre').value=''; document.getElementById('inp-ac-tel').value=''; document.getElementById('txt-ac-error').classList.add('hidden'); document.getElementById('modal-agregar-contacto').classList.remove('hidden'); }

async function guardarContacto() {
  const nombre=document.getElementById('inp-ac-nombre').value.trim(), tel=document.getElementById('inp-ac-tel').value.trim(), err=document.getElementById('txt-ac-error');
  if(!nombre&&!tel){err.textContent='Completá al menos nombre o celular.';err.classList.remove('hidden');return;}
  const ok=await _subirContactos([{nombre,telefono:tel}]); if(ok){document.getElementById('modal-agregar-contacto').classList.add('hidden');await cargarContactos();}
}

async function eliminarContacto(id) { if(!confirm('¿Eliminar este contacto?'))return; const tel=telVendedor(); await fetch('/api/vendedor/contactos/'+id+'?tel='+encodeURIComponent(tel),{method:'DELETE'}); await cargarContactos(); }

async function _subirContactos(lista) {
  const tel=telVendedor(), res=document.getElementById('txt-importar-resultado');
  try{const r=await fetch('/api/vendedor/contactos/importar',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({tel,contactos:lista})});const d=await r.json();if(d.ok){res.textContent=d.insertados+' contacto(s) importado(s)'+(d.omitidos?' · '+d.omitidos+' ya existían':'')+'.';res.className='text-xs text-center font-bold rounded-xl px-3 py-2 bg-green-50 text-green-700';res.classList.remove('hidden');await cargarContactos();return true;}else{res.textContent=d.error||'Error al importar.';res.className='text-xs text-center font-bold rounded-xl px-3 py-2 bg-red-50 text-red-700';res.classList.remove('hidden');return false;}}catch{return false;}
}

async function reclamarContactos() {
  const tel=telVendedor(); if(!tel)return;
  const btn=document.querySelector('#sec-reclamar button'); btn.textContent='Vinculando...'; btn.disabled=true;
  try{const r=await fetch('/api/vendedor/contactos/reclamar',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({tel})});const d=await r.json();if(d.ok){btn.textContent=d.actualizados+' contacto(s) vinculados.';await cargarContactos();}else{btn.textContent=d.error||'Error.';btn.disabled=false;}}catch{btn.textContent='Error de red.';btn.disabled=false;}
}

function importarVcf() { document.getElementById('inp-vcf').click(); }
async function procesarVcf(input) { const file=input.files[0];if(!file)return; const texto=await file.text(); input.value=''; await _subirContactos(parseVcf(texto)); }
function parseVcf(texto) { const res=[]; const bloques=texto.split(/BEGIN:VCARD/i).filter(b=>b.trim()); for(const b of bloques){const nm=b.match(/FN[^:]*:(.+)/i)||b.match(/N[^:]*:(.+)/i); const tm=b.match(/TEL[^:]*:([\d\s+\-().]+)/i); const nombre=nm?nm[1].trim().replace(/;/g,' ').replace(/\s+/g,' '):''; const tel=tm?tm[1].trim().replace(/[\s\-().]/g,''):''; if(nombre||tel)res.push({nombre,telefono:tel});} return res; }

function importarTelegram() { document.getElementById('inp-telegram').click(); }
async function procesarTelegram(input) { const file=input.files[0];if(!file)return; const texto=await file.text(); input.value=''; await _subirContactos(file.name.endsWith('.json')?parseTelegramJson(texto):parseTelegramHtml(texto)); }
function parseTelegramJson(texto) { try{const data=JSON.parse(texto); const lista=data.contacts?.list||data.list||[]; return lista.map(c=>({nombre:(c.first_name||'')+' '+(c.last_name||''),telefono:c.phone_number||''})).filter(c=>c.nombre.trim()||c.telefono);}catch{return[];} }
function parseTelegramHtml(texto) { const contactos=[]; const doc=new DOMParser().parseFromString(texto,'text/html'); doc.querySelectorAll('.contact').forEach(el=>{const nombre=el.querySelector('.contact-name')?.textContent?.trim()||''; const tel=el.querySelector('.contact-phone')?.textContent?.trim()||''; if(nombre||tel)contactos.push({nombre,telefono:tel});}); return contactos; }

async function importarContactPicker() {
  if(!('contacts' in navigator&&'ContactsManager' in window)){alert('Solo disponible en Chrome para Android.');return;}
  try{const sel=await navigator.contacts.select(['name','tel'],{multiple:true}); await _subirContactos(sel.map(c=>({nombre:(c.name||[])[0]||'',telefono:(c.tel||[])[0]||''})).filter(c=>c.nombre||c.telefono));}catch(e){if(e.name!=='AbortError')alert('Error: '+e.message);}
}

function fmtCop(n){return '$'+Math.round(n||0).toString().replace(/\B(?=(\d{3})+(?!\d))/g,'.')}
function fmtFecha(iso){try{var p=iso.slice(0,10).split('-');return p[2]+'/'+p[1]}catch(e){return''}}function fmtFechaHora(iso){try{var a=String(iso).split('T');var f=a[0].split('-');return f[2]+'/'+f[1]+' '+(a[1]||'').slice(0,5)}catch(e){return''}}
var _tvPedido=null,_tvContactos=null;
async function tvApi(url,body){var o={headers:{'Content-Type':'application/json'}};if(body!==undefined){o.method='POST';o.body=JSON.stringify(body)}var r=await fetch(url,o);var d=await r.json().catch(function(){return{}});if(!r.ok||!d.ok)throw new Error((d&&d.error)||'Error');return d}
async function tvContactos(){if(_tvContactos)return _tvContactos;try{var d=await tvApi('/api/vendedor/temporal/contactos');_tvContactos=d.contactos||[]}catch(e){_tvContactos=[]}return _tvContactos}
function tvNuevoContacto(linea) {
  var dialog = document.getElementById('tv-nuevo-contacto');
  var form = document.getElementById('tv-form-contacto');
  var error = document.getElementById('tv-error-contacto');
  var guardar = form.querySelector('[type=submit]');
  form.reset();
  error.textContent = '';
  form.onsubmit = async function (ev) {
    ev.preventDefault();
    guardar.disabled = true;
    try {
      await tvApi('/api/vendedor/temporal/linea/' + linea.id + '/contacto', {nuevo: {
        nombre: form.elements.nombre.value, telefono: form.elements.telefono.value,
        direccion: form.elements.direccion.value
      }});
      _tvContactos = null;
      dialog.close();
      await tvCargar();
    } catch (e) {
      error.textContent = e.message;
    } finally {
      guardar.disabled = false;
    }
  };
  dialog.showModal();
}
function tvInputContacto(l,contacts){var w=document.createElement('div');w.className='relative flex-1 min-w-[140px]';var inp=document.createElement('input');inp.className='text-xs border border-gray-200 rounded-lg px-2 py-1 w-full';inp.placeholder=l.para_mi?'Cambiar a un contacto…':'Asignar contacto…';inp.autocomplete='off';inp.value=l.contacto_nombre||'';var box=document.createElement('div');box.className='hidden absolute z-20 left-0 right-0 bg-white border border-gray-200 rounded-lg shadow-lg mt-1 max-h-40 overflow-auto';box.setAttribute('role','listbox');w.appendChild(inp);w.appendChild(box);var items=[],sel=-1,timer=null;function norm(s){return (s||'').toLowerCase()}function filtrar(){var q=norm(inp.value.trim());box.replaceChildren();items=[];sel=-1;if(q.length<2){box.classList.add('hidden');return}var res=contacts.filter(function(c){return norm(c.nombre).indexOf(q)>=0||norm(c.telefono).indexOf(q)>=0}).slice(0,8);if(!res.length){var v=document.createElement('div');v.className='text-xs text-gray-400 px-2 py-1.5';v.textContent='Sin coincidencias';box.appendChild(v);box.classList.remove('hidden');return}res.forEach(function(c,i){var d=document.createElement('div');d.className='text-xs px-2 py-1.5 cursor-pointer';d.setAttribute('role','option');d.textContent=(c.nombre||'')+(c.telefono?' · '+c.telefono:'');d.onmouseenter=function(){pintar(i)};d.onmousedown=function(e){e.preventDefault();elegir(i)};box.appendChild(d);items.push({el:d,c:c})});box.classList.remove('hidden')}function pintar(i){sel=i;items.forEach(function(it,j){it.el.style.background=j===i?'#e3edda':''})}function elegir(i){if(i<0||i>=items.length)return;var c=items[i].c;inp.value=c.nombre||'';box.classList.add('hidden');tvContacto(l.id,c.id)}inp.addEventListener('input',function(){clearTimeout(timer);timer=setTimeout(filtrar,280)});inp.addEventListener('focus',function(){if(inp.value.trim().length>=2)filtrar()});inp.addEventListener('blur',function(){setTimeout(function(){box.classList.add('hidden');if(!inp.value.trim()){if(l.contacto_id)tvContacto(l.id,null)}else if(!l.contacto_id||inp.value.trim()!==l.contacto_nombre)inp.value=l.contacto_nombre||''},150)});inp.addEventListener('keydown',function(e){if(box.classList.contains('hidden'))return;if(e.key==='ArrowDown'){e.preventDefault();pintar(items.length?((sel+1)%items.length):-1)}else if(e.key==='ArrowUp'){e.preventDefault();pintar(items.length?((sel-1+items.length)%items.length):-1)}else if(e.key==='Enter'){e.preventDefault();elegir(sel)}else if(e.key==='Escape'){box.classList.add('hidden');inp.blur()}});return w}
function tvParaMi(linea) {
  var boton = document.createElement('button');
  boton.type = 'button';
  boton.className = linea.para_mi
    ? 'text-xs font-semibold rounded-full bg-indigo-100 text-indigo-800 px-2 py-1'
    : 'text-xs text-indigo-700 underline';
  boton.textContent = linea.para_mi ? 'Para mí' : 'Comprar para mí';
  boton.setAttribute('aria-pressed', String(linea.para_mi));
  if (linea.para_mi) boton.title = 'Quitar destino personal';
  boton.onclick = async function () {
    boton.disabled = true;
    try {
      await tvApi('/api/vendedor/temporal/linea/' + linea.id + '/contacto', {para_mi: !linea.para_mi});
      await tvCargar();
    } catch (e) {
      alert(e.message);
      boton.disabled = false;
    }
  };
  return boton;
}
function tvBtnMarca(l,campo,txt){var b=document.createElement('button');var on=!!l[campo];b.className='text-xs font-bold px-2 py-1 rounded-full '+(on?'text-white':'bg-gray-100 text-gray-500');if(on)b.style.background='#2e7d32';b.textContent=txt;b.onclick=function(){var p={};p[campo]=!on;tvApi('/api/vendedor/temporal/linea/'+l.id+'/marca',p).then(tvCargar).catch(function(e){alert(e.message)})};return b}
async function tvPintar(p){_tvPedido=p;var box=document.getElementById('pedido-lineas');box.replaceChildren();var it=(p&&p.lineas)||[];var n=0,gan=0;it.forEach(function(l){n+=parseFloat(l.cantidad)||0;gan+=(parseFloat(l.ganas)||0)*(parseFloat(l.cantidad)||0)});document.getElementById('pedido-n').textContent=n;var contacts=it.length?await tvContactos():[];if(_tvPedido!==p)return;it.forEach(function(l){var r=document.createElement('div');r.className='border border-gray-100 rounded-xl p-2 space-y-1';var top=document.createElement('div');top.className='flex items-center gap-2 text-sm';var nm=document.createElement('span');nm.className='flex-1 font-bold text-gray-800';nm.textContent=l.nombre;var menos=document.createElement('button');menos.className='bg-gray-100 rounded-full w-7 h-7 font-bold';menos.textContent='-';menos.onclick=function(){var v=(parseFloat(l.cantidad)||0)-1;if(v<=0){tvApi('/api/vendedor/temporal/linea/'+l.id+'/eliminar',{}).then(tvCargar).catch(function(e){alert(e.message)})}else{tvApi('/api/vendedor/temporal/linea/'+l.id+'/cantidad',{cantidad:v}).then(tvCargar).catch(function(e){alert(e.message)})}};var ct=document.createElement('span');ct.className='w-8 text-center font-bold';ct.textContent=l.cantidad;var mas=document.createElement('button');mas.className='bg-gray-100 rounded-full w-7 h-7 font-bold';mas.textContent='+';mas.onclick=function(){tvApi('/api/vendedor/temporal/linea/'+l.id+'/cantidad',{cantidad:(parseFloat(l.cantidad)||0)+1}).then(tvCargar).catch(function(e){alert(e.message)})};var sub=document.createElement('span');sub.className='font-bold';sub.textContent=fmtCop((parseFloat(l.precio)||0)*(parseFloat(l.cantidad)||0));top.appendChild(nm);top.appendChild(menos);top.appendChild(ct);top.appendChild(mas);top.appendChild(sub);r.appendChild(top);var row2=document.createElement('div');row2.className='flex items-center gap-2 flex-wrap';row2.appendChild(tvInputContacto(l,contacts));var nuevo=document.createElement('button');nuevo.type='button';nuevo.className='text-xs underline';nuevo.textContent='Nuevo contacto';nuevo.onclick=function(){tvNuevoContacto(l)};row2.appendChild(nuevo);row2.appendChild(tvParaMi(l));row2.appendChild(tvBtnMarca(l,'entregado','Entregado'));if(l.contacto_id)row2.appendChild(tvBtnMarca(l,'pagado','Pagó'));var del=document.createElement('button');del.className='text-xs text-gray-400 underline ml-auto';del.textContent='Quitar';del.onclick=function(){tvApi('/api/vendedor/temporal/linea/'+l.id+'/eliminar',{}).then(tvCargar).catch(function(e){alert(e.message)})};row2.appendChild(del);r.appendChild(row2);box.appendChild(r)});document.getElementById('pedido-vacio').style.display=it.length?'none':'';document.getElementById('pedido-totales').classList.toggle('hidden',!it.length);if(it.length){var subtotales=document.getElementById('pedido-subtotales');subtotales.replaceChildren();(p.subtotales||[]).forEach(function(g){var fila=document.createElement('p');fila.textContent=g.nombre+' · '+fmtCop(g.subtotal)+' · Envío por confirmar';subtotales.appendChild(fila)});document.getElementById('pedido-total').textContent=fmtCop(p.total||0);document.getElementById('pedido-ganas').textContent=fmtCop(gan);tvGeoPintar().catch(function(){})}}
async function tvCargar(){try{var d=await tvApi('/api/vendedor/temporal/actual');await tvPintar(d.pedido)}catch(e){await tvPintar(null)}}
async function tvContacto(id,v){try{await tvApi('/api/vendedor/temporal/linea/'+id+'/contacto',{contacto_id:v||null});await tvCargar()}catch(e){alert(e.message)}}
async function tvVaciar(){if(!_tvPedido)return;try{await tvApi('/api/vendedor/temporal/'+_tvPedido.id+'/vaciar',{});await tvCargar()}catch(e){alert(e.message)}}
var _tvGeo = {lat: null, lon: null};
function tvGeoPedir() {
  var txt = document.getElementById('txt-geo');
  if (!navigator.geolocation) { txt.textContent = 'GPS no disponible'; return; }
  txt.textContent = 'Localizando...';
  navigator.geolocation.getCurrentPosition(function (pos) {
    _tvGeo.lat = pos.coords.latitude; _tvGeo.lon = pos.coords.longitude;
    txt.textContent = 'Ubicación lista ✓';
  }, function () { txt.textContent = 'No se pudo obtener tu ubicación'; }, {enableHighAccuracy: true, timeout: 10000});
}
async function tvGeoPintar() {
  var box = document.getElementById('geo-direcciones');
  if (!box || !_tvPedido || !_tvPedido.lineas) return;
  var contactos = await tvContactos();
  var porId = {};
  contactos.forEach(function (c) { porId[c.id] = c; });
  var vistos = {};
  box.replaceChildren();
  _tvPedido.lineas.forEach(function (l) {
    if (!l.contacto_id || vistos[l.contacto_id]) return;
    vistos[l.contacto_id] = true;
    var c = porId[l.contacto_id] || {};
    if ((c.direccion || '').trim()) return;
    var lab = document.createElement('label');
    lab.className = 'block text-xs text-gray-500';
    lab.textContent = 'Dirección de ' + (l.contacto_nombre || c.nombre || 'contacto');
    var inp = document.createElement('input');
    inp.className = 'mt-0.5 w-full border border-gray-200 rounded-lg px-2 py-1 text-sm';
    inp.placeholder = 'Dirección de entrega';
    inp.dataset.contacto = l.contacto_id;
    lab.appendChild(inp);
    box.appendChild(lab);
  });
}
async function tvConfirmar() {
  var boton = document.getElementById('btn-confirmar-pedido');
  if (!_tvPedido || boton.disabled) return;
  boton.disabled = true;
  try {
    var dirs = {};
    document.querySelectorAll('#geo-direcciones input[data-contacto]').forEach(function (el) {
      if (el.value.trim()) dirs[el.dataset.contacto] = el.value.trim();
    });
    var d = await tvApi('/api/vendedor/temporal/' + _tvPedido.id + '/confirmar', {promotor_lat: _tvGeo.lat, promotor_lon: _tvGeo.lon, direcciones: dirs});
    alert('Pedido N° ' + d.numero + ' confirmado');
    await tvCargar();
    await tvHistorial();
  } catch (e) {
    await tvCargar();
    alert(e.message);
  } finally {
    boton.disabled = false;
  }
}
var _tvEst={abierto:'Abierto',confirmado:'Confirmado',despachado:'Despachado',recibido:'Recibido',anulado:'Anulado'};
async function tvHistorial(){var box=document.getElementById('historial-lista');if(!box)return;box.replaceChildren();try{var d=await tvApi('/api/vendedor/temporales');document.getElementById('historial-vacio').style.display=d.pedidos.length?'none':'';d.pedidos.forEach(function(p){var r=document.createElement('div');r.className='border border-gray-100 rounded-xl p-2';var t=document.createElement('button');t.className='w-full text-left text-sm';var tit=document.createElement('span');tit.className='font-bold';tit.textContent=(p.numero?('N° '+p.numero):'Sin número')+' · '+fmtFecha(p.creado_en||'')+' · '+(_tvEst[p.estado]||p.estado);var sub=document.createElement('span');sub.className='text-gray-500 text-xs ml-2';sub.textContent=(p.n||0)+' ítems · '+fmtCop(p.total||0);t.appendChild(tit);t.appendChild(sub);tvPlazos(p,t);var det=document.createElement('div');det.className='hidden mt-2 space-y-1';t.onclick=function(){if(det.classList.contains('hidden')){tvDetalle(p.id,det)}else{det.classList.add('hidden')}};r.appendChild(t);r.appendChild(det);box.appendChild(r)})}catch(e){}}
function tvPlazos(pedido, nodo) {
  var limites = pedido.limites || {};
  function plazo(texto, fecha, horas) {
    if (!fecha) return;
    var aviso = document.createElement('small');
    aviso.className = 'block ' + (horas <= 2 ? 'text-amber-700 font-semibold' : 'text-gray-500');
    aviso.textContent = texto + fmtFechaHora(fecha);
    nodo.appendChild(aviso);
  }
  if (limites.motivo === 'ventana') plazo('Anulación hasta ', limites.cancela_hasta, limites.horas_cancelacion);
  else if (limites.motivo === 'reactivado') {
    var aviso = document.createElement('small');
    aviso.className = 'block text-amber-700 font-semibold';
    aviso.textContent = 'Despacho vencido. Puedes anular el pedido.';
    nodo.appendChild(aviso);
  }
  if (limites.motivo !== 'reactivado') plazo('Despacho hasta ', limites.despacho_hasta, limites.horas_despacho);
}
async function tvDetalle(id,box){try{var d=await tvApi('/api/vendedor/temporal/'+id);box.replaceChildren();box.classList.remove('hidden');(d.pedido.lineas||[]).forEach(function(l){var p=document.createElement('p');p.className='text-xs text-gray-600';p.textContent=(parseFloat(l.cantidad)||0)+' × '+l.nombre+' = '+fmtCop((parseFloat(l.precio)||0)*(parseFloat(l.cantidad)||0))+(l.para_mi?' → Para mí':(l.contacto_nombre?' → '+l.contacto_nombre:''))+((l.entregado||l.pagado)?(' ['+(l.entregado?'entregado':'')+(l.entregado&&l.pagado?'/':'')+(l.pagado?'pagó':'')+']'):'');if (l.pagado_en) p.append(' · ' + fmtFechaHora(l.pagado_en));box.appendChild(p);
if (l.contacto_id && d.pedido.estado !== 'anulado') {
  var pago = document.createElement('button');
  pago.type = 'button';
  pago.className = 'text-xs text-indigo-700 underline';
  pago.textContent = l.pagado ? 'Desmarcar pago de ' + l.contacto_nombre : 'Marcar pago de ' + l.contacto_nombre;
  pago.onclick = async function () {
    pago.disabled = true;
    try {
      await tvApi('/api/vendedor/temporal/linea/' + l.id + '/marca', {pagado: !l.pagado});
      await tvDetalle(id, box);
    } catch (e) {
      alert(e.message);
      pago.disabled = false;
    }
  };
  box.appendChild(pago);
}
});(d.pedido.reparto||[]).forEach(function(x){var q=document.createElement('p');q.className='text-xs text-gray-400';q.textContent=x.negocio+' → pedido '+x.pedido_real_id;box.appendChild(q)});var lim=d.pedido.limites||{};var info=document.createElement('div');info.className='text-xs text-gray-500 space-y-0.5';function lin(t){var p=document.createElement('p');p.textContent=t;info.appendChild(p)}if(d.pedido.estado==='confirmado'){if(lim.motivo==='ventana'&&lim.cancela_hasta)lin('Puedes anular hasta '+fmtFechaHora(lim.cancela_hasta));else if(lim.motivo==='reactivado')lin('El negocio no despachó a tiempo: puedes anular');else lin('Ventana de anulación cerrada');if(lim.despacho_hasta)lin('Despacho límite: '+fmtFechaHora(lim.despacho_hasta))}if(d.pedido.solicitud==='pendiente')lin('Solicitud de eliminación pendiente');box.appendChild(info);var acc=document.createElement('div');acc.className='flex gap-3 mt-1';if(lim.cancelable){var an=document.createElement('button');an.className='text-xs underline';an.textContent='Anular';an.onclick=function(){tvApi('/api/vendedor/temporal/'+id+'/anular',{}).then(function(){tvCargar();tvHistorial()}).catch(function(e){alert(e.message)})};acc.appendChild(an)}if(d.pedido.estado==='despachado'){var rc=document.createElement('button');rc.className='text-xs font-bold underline';rc.textContent='Marcar recibido';rc.onclick=function(){tvApi('/api/vendedor/temporal/'+id+'/recibir',{}).then(function(){tvCargar();tvHistorial()}).catch(function(e){alert(e.message)})};acc.appendChild(rc);if(!d.pedido.solicitud){var so=document.createElement('button');so.className='text-xs underline';so.textContent='Solicitar eliminación';so.onclick=function(){tvApi('/api/vendedor/temporal/'+id+'/solicitar',{}).then(function(){tvCargar();tvHistorial()}).catch(function(e){alert(e.message)})};acc.appendChild(so)}}box.appendChild(acc)}catch(e){alert(e.message)}}
function agregarOfertaAlPedido(){var c=document.getElementById('sec-oferta');if(!c)return;tvApi('/api/vendedor/temporal/agregar',{producto_id:c.getAttribute('data-oferta'),cantidad:1}).then(function(){tvCargar()}).catch(function(e){alert(e.message)})}
function copiarEnlaceOferta(btn){var c=document.getElementById('sec-oferta');if(!c)return;var url=c.getAttribute('data-enlace')||'';if(!url)return;function listo(){btn.textContent='Copiado'}if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(url).then(listo,listo)}else{listo()}}
document.addEventListener('DOMContentLoaded',function(){tvCargar();tvHistorial()});
</script>
<!-- Botón flotante para regresar a Mi Menú (Tailwind) -->
<script>
  (function() {
    const urlParams = new URLSearchParams(window.location.search);
    if (urlParams.get('origin') === 'menu') {
      const btn = document.createElement('div');
      btn.style.position = 'fixed';
      btn.style.bottom = '24px';
      btn.style.right = '24px';
      btn.style.zIndex = '99999';
      btn.innerHTML = `
        <a href="/admin/mi-menu" class="flex items-center gap-2 bg-gray-900 hover:bg-gray-800 text-white font-bold px-4 py-2.5 rounded-full text-xs shadow-xl border border-gray-700 no-underline transition-all">
          <span class="text-yellow-400">🏠</span>
          <span class="text-[11px] text-white">Regresar a Mi Menú</span>
        </a>
      `;
      document.body.appendChild(btn);
    }
  })();
</script>
</body></html>"""
