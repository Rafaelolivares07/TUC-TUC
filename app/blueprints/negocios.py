import json
import re
import socket
from flask import Blueprint, jsonify, request, session, render_template, redirect, url_for
from ..db import get_db_connection
from ..dominios_negocio import (
    asegurar_tabla_dominios_negocio,
    normalizar_dominio_publico,
)

bp = Blueprint('negocios', __name__)

MODALIDADES_CATALOGO = [
    {'codigo': 'domicilio', 'nombre': 'Domicilio',    'icono': '🛵', 'desc': 'El pedido llega a la dirección del cliente'},
    {'codigo': 'recoger',   'nombre': 'Para recoger', 'icono': '🏪', 'desc': 'El cliente recoge en el local'},
]


_METODOS_PAGO_CATALOGO = [
    ('Efectivo',       'efectivo',       '💵', 1,  None),
    ('Nequi Celular',  'nequi_movil',    '📱', 22, 'nequi'),
    ('Nequi QR',       'nequi_qr',       '📲', 21, 'nequi'),
    ('Bancolombia',    'bancolombia',    '🏦', 3,  None),
    ('Daviplata',      'daviplata',      '📲', 4,  None),
    ('Tarjeta débito', 'tarjeta_debito', '💳', 5,  None),
    ('Tarjeta crédito','tarjeta_credito','💳', 6,  None),
    ('Transferencia',  'transferencia',  '🔄', 7,  None),
    ('Contraentrega',  'contraentrega',  '📦', 8,  None),
]


def _int_o_none(v):
    try:
        return int(v) if v is not None and str(v).strip() != '' else None
    except (ValueError, TypeError):
        return None


def _textos_entrega_default():
    return {
        'caja': {
            'texto': 'Entrega en el local / caja.',
            'incluir_cajero': True
        },
        'domicilio': {
            'texto': 'Domicilio. Llevar a:'
        },
        'recoger': {
            'texto': 'Cliente recoge en el local.'
        },
        'mesa': {
            'texto': 'Consumo en mesa:'
        }
    }


def _telegram_label_pago(codigo):
    labels = {
        'efectivo': 'Efectivo',
        'contraentrega': 'Contraentrega en efectivo',
        'llave': 'Llave bancaria',
        'qr_bancolombia': 'QR Bancolombia',
        'transferencia': 'Transferencia',
        'tarjeta_debito': 'Tarjeta debito',
        'tarjeta_credito': 'Tarjeta credito',
        'nequi': 'Nequi',
        'daviplata': 'Daviplata',
        'nequi_movil': 'Nequi celular',
        'nequi_qr': 'Nequi QR',
        'bancolombia': 'Bancolombia',
    }
    key = (codigo or '').strip().lower()
    return labels.get(key, codigo or 'Sin definir')


def _telegram_resumen_pagos(pagos, metodo_pago, total):
    pagos_validos = [
        p for p in (pagos or [])
        if isinstance(p, dict) and float(p.get('monto') or 0) > 0
    ]
    if not pagos_validos:
        pagos_validos = [{'codigo': metodo_pago or 'efectivo', 'nombre': metodo_pago or 'efectivo', 'monto': total}]
    partes = []
    contraentrega = False
    for pago in pagos_validos:
        codigo = (pago.get('codigo') or metodo_pago or '').strip()
        nombre = pago.get('nombre') or _telegram_label_pago(codigo)
        if codigo.lower() == 'contraentrega':
            contraentrega = True
            nombre = 'Contraentrega en efectivo'
        detalle = f"{nombre}: ${float(pago.get('monto') or 0):,.0f}"
        recibido = float(pago.get('recibido_con') or 0)
        devuelta = float(pago.get('devuelta') or max(0, recibido - float(pago.get('monto') or 0)))
        if codigo.lower() in ('efectivo', 'contraentrega') and recibido > 0:
            detalle += f" | recibe con ${recibido:,.0f}"
            if devuelta >= 0:
                detalle += f" | devuelta ${devuelta:,.0f}"
        partes.append(detalle)
    alerta = "\n⚠️ Contraentrega: cobrar efectivo al entregar." if contraentrega else ""
    return ' + '.join(partes) + alerta


def _telegram_entrega(tipo_entrega, direccion=None, mesa=None, nombre_cajero=None, textos_config=None, imprimir_entrega=True):
    if not imprimir_entrega:
        return ""
    cfg = textos_config or {}
    te = (tipo_entrega or 'caja').strip().lower()
    if te == 'domicilio':
        base = (cfg.get('domicilio') or {}).get('texto') or "Domicilio. Llevar a:"
        return f"{base} {direccion or 'direccion pendiente'}"
    if te == 'recoger':
        return (cfg.get('recoger') or {}).get('texto') or "Cliente recoge en el local."
    if te == 'caja':
        caja_cfg = cfg.get('caja') or {}
        base = caja_cfg.get('texto') or "Entrega en el local / caja."
        incluir_cajero = caja_cfg.get('incluir_cajero', True)
        if incluir_cajero and nombre_cajero:
            return f"{base}\nAtendio: {nombre_cajero}"
        return base
    if te == 'mesa':
        base = (cfg.get('mesa') or {}).get('texto') or "Consumo en mesa:"
        return f"{base} {mesa or 'mesa sin nombre'}"
    return f"{tipo_entrega or 'Pedido'}: {direccion or mesa or 'N/A'}"


def _float_pago(valor):
    try:
        return float(valor or 0)
    except (TypeError, ValueError):
        return 0.0


def _datos_cambio_pago(pago):
    codigo = (pago.get('codigo') or '').strip().lower() if isinstance(pago, dict) else ''
    if codigo not in ('efectivo', 'contraentrega'):
        return None, None
    monto = _float_pago(pago.get('monto'))
    recibido = _float_pago(pago.get('recibido_con'))
    if recibido <= 0:
        return None, None
    return recibido, max(0.0, recibido - monto)


def _restaurante_pedidos_para_pago(conn, pedido_id, ids_autorizados=None):
    pedido = conn.execute("""
        SELECT p.id, p.restaurante_id, p.cliente_id, p.mesa_nombre, p.tipo_entrega,
               r.tercero_id, r.nombre, r.slug
        FROM pedidos p
        JOIN restaurantes r ON r.id = p.restaurante_id
        WHERE p.id = %s
    """, (pedido_id,)).fetchone()
    if not pedido:
        return None, [], 0.0

    if ids_autorizados is not None:
        pedidos = conn.execute("""
            SELECT id, COALESCE(precio, 0) AS precio, COALESCE(valor_domicilio, 0) AS valor_domicilio
            FROM pedidos
            WHERE restaurante_id = %s AND id = ANY(%s)
            ORDER BY id
        """, (pedido['restaurante_id'], list(ids_autorizados))).fetchall()
    elif pedido['cliente_id'] and not (pedido['mesa_nombre'] or '').strip():
        pedidos = conn.execute("""
            SELECT id, COALESCE(precio, 0) AS precio, COALESCE(valor_domicilio, 0) AS valor_domicilio
            FROM pedidos
            WHERE restaurante_id = %s
              AND cliente_id = %s
              AND COALESCE(mesa_nombre, '') = ''
              AND estado != 'cobrado'
              AND created_at::date = CURRENT_DATE
            ORDER BY id
        """, (pedido['restaurante_id'], pedido['cliente_id'])).fetchall()
    else:
        pedidos = conn.execute("""
            SELECT id, COALESCE(precio, 0) AS precio, COALESCE(valor_domicilio, 0) AS valor_domicilio
            FROM pedidos
            WHERE id = %s
        """, (pedido_id,)).fetchall()

    total_productos = sum(float(p['precio'] or 0) for p in pedidos)
    domicilio = max((float(p['valor_domicilio'] or 0) for p in pedidos), default=0.0)
    return pedido, pedidos, total_productos + domicilio


def _enviar_telegram_negocio(conn, chat_id, texto):
    if not chat_id:
        return
    try:
        import os
        import requests as req
        token = ''
        try:
            config = conn.execute(
                'SELECT telegram_token FROM "CONFIGURACION_SISTEMA" WHERE id = 1'
            ).fetchone()
            if config:
                token = config['telegram_token'] or ''
        except Exception:
            pass
        token = token or os.environ.get('TELEGRAM_BOT_TOKEN', '')
        if not token:
            return
        req.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={'chat_id': chat_id, 'text': texto, 'parse_mode': 'HTML'},
            timeout=10
        )
    except Exception as exc:
        print(f'[telegram pago] envio fallido: {exc}')


def _chat_id_negocio(conn, chat_id=None, admin_id=None):
    if chat_id:
        return chat_id
    if admin_id:
        admin = conn.execute(
            "SELECT telegram_chat_id FROM terceros WHERE id = %s", (admin_id,)
        ).fetchone()
        if admin and admin['telegram_chat_id']:
            return admin['telegram_chat_id']
    try:
        config = conn.execute(
            'SELECT telegram_chat_id FROM "CONFIGURACION_SISTEMA" WHERE id = 1'
        ).fetchone()
        return config['telegram_chat_id'] if config else None
    except Exception:
        return None


def _notificar_pago_pedido(conn, tipo, pedido_id, pagos, metodo_pago):
    if tipo == 'tienda':
        row = conn.execute("""
            SELECT p.id, p.total, p.nombre_cliente, p.telefono_cliente, p.tipo_entrega,
                   p.direccion_cliente, p.centro_utilidad_id, p.numero_documento,
                   t.nombre AS negocio, t.telegram_chat_id, t.admin_id
            FROM pedidos p
            JOIN tiendas t ON t.id = p.tienda_id
            WHERE p.id = %s
        """, (pedido_id,)).fetchone()
        if not row:
            return
        total = float(row['total'] or 0)
        entrega = _telegram_entrega(row['tipo_entrega'], row['direccion_cliente'])
    else:
        row = conn.execute("""
            SELECT p.id, COALESCE(p.precio, 0) + COALESCE(p.valor_domicilio, 0) AS total,
                   p.nombre_cliente, p.telefono_cliente, p.tipo_entrega, p.direccion_cliente,
                   p.mesa_nombre, p.centro_utilidad_id, p.numero_documento,
                   r.nombre AS negocio, r.admin_id
            FROM pedidos p
            JOIN restaurantes r ON r.id = p.restaurante_id
            WHERE p.id = %s
        """, (pedido_id,)).fetchone()
        if not row:
            return
        _row_pago, pedidos_pago, total_grupo = _restaurante_pedidos_para_pago(conn, pedido_id)
        total = float(total_grupo or row['total'] or 0)
        entrega = _telegram_entrega(row['tipo_entrega'], row['direccion_cliente'], row['mesa_nombre'])
    try:
        chat_directo = row['telegram_chat_id']
    except Exception:
        chat_directo = None
    chat_id = _chat_id_negocio(conn, chat_directo, row['admin_id'])

    # Resolver Centro de Utilidad / Sede
    cu_info = None
    cu_chat_id = None
    cid_cu = None
    try:
        cid_cu = row['centro_utilidad_id']
    except Exception:
        pass
    if cid_cu:
        try:
            cu_row = conn.execute(
                "SELECT codigo, nombre, tipo, telegram_chat_id FROM centros_utilidad WHERE id = %s",
                (cid_cu,)
            ).fetchone()
        except Exception:
            try:
                cu_row = conn.execute(
                    "SELECT codigo, nombre, tipo FROM centros_utilidad WHERE id = %s",
                    (cid_cu,)
                ).fetchone()
            except Exception:
                cu_row = None
        if cu_row:
            tipo_icon = "🛵" if (cu_row.get('tipo') or '').lower() in ('domicilio', 'movil', 'bodega') else "🏪"
            cod = (cu_row['codigo'] or '').strip()
            nom = (cu_row['nombre'] or '').strip()
            if cod and nom:
                cu_info = f"{tipo_icon} {cod} — {nom}"
            elif nom or cod:
                cu_info = f"{tipo_icon} {nom or cod}"
            try:
                cu_chat_id = cu_row['telegram_chat_id']
            except Exception:
                cu_chat_id = None

    chats_a_notificar = set()
    if chat_id:
        chats_a_notificar.add(str(chat_id).strip())
    if cu_chat_id:
        chats_a_notificar.add(str(cu_chat_id).strip())

    if not chats_a_notificar:
        return

    cu_line = f"🏢 <b>Sede / Centro:</b> {cu_info}\n" if cu_info else ""
    doc_num = None
    try:
        doc_num = row['numero_documento']
    except Exception:
        pass
    doc_str = f" ({doc_num})" if doc_num else ""

    pagos_txt = _telegram_resumen_pagos(pagos, metodo_pago, total)
    msg = (
        f"💳 <b>Pago / forma de pago registrada</b>\n"
        f"🏪 {row['negocio']}\n"
        f"{cu_line}"
        f"🧾 Pedido #{pedido_id}{doc_str}\n"
        f"👤 {row['nombre_cliente'] or 'Cliente'} - {row['telefono_cliente'] or 'Sin telefono'}\n"
        f"📦 Entrega: {entrega}\n"
        f"💳 Pago elegido: {pagos_txt}\n"
        f"💰 Total: ${total:,.0f}"
    )
    for cid in chats_a_notificar:
        _enviar_telegram_negocio(conn, cid, msg)


def _asegurar_domicilio_restaurante(conn):
    from app.asegurar import asegurar_una_vez
    return asegurar_una_vez('negocios.domicilio', lambda: _asegurar_domicilio_restaurante_impl(conn))


def _asegurar_domicilio_restaurante_impl(conn):
    alters = [
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS valor_domicilio NUMERIC(12,2) DEFAULT 0",
        "ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS domicilio_estado VARCHAR(30) DEFAULT 'no_aplica'",
    ]
    for sql in alters:
        conn.execute(sql)


def init_config_negocio(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS config_negocio (
            tercero_id   INTEGER PRIMARY KEY REFERENCES terceros(id),
            modalidades  JSONB NOT NULL DEFAULT '["domicilio","recoger"]',
            metodos_pago JSONB NOT NULL DEFAULT '["efectivo"]',
            aviso_pedido TEXT,
            updated_at   TIMESTAMP DEFAULT NOW()
        )
    """)
    conn.execute("ALTER TABLE config_negocio ADD COLUMN IF NOT EXISTS metodos_info JSONB DEFAULT '{}'")
    conn.execute("ALTER TABLE config_negocio ADD COLUMN IF NOT EXISTS domicilio_tarifa NUMERIC(12,2) DEFAULT 0")
    conn.execute("ALTER TABLE config_negocio ADD COLUMN IF NOT EXISTS domicilio_modo_fuera VARCHAR(20) DEFAULT 'por_confirmar'")
    conn.execute("ALTER TABLE config_negocio ADD COLUMN IF NOT EXISTS domicilio_zona JSONB DEFAULT '[]'")
    conn.execute("ALTER TABLE config_negocio ADD COLUMN IF NOT EXISTS mapa_region VARCHAR(30)")
    conn.execute("ALTER TABLE config_negocio ADD COLUMN IF NOT EXISTS cambio_efectivo_modo CHAR(1) DEFAULT 'N'")
    conn.execute("ALTER TABLE config_negocio ADD COLUMN IF NOT EXISTS mensaje_sin_pedidos TEXT DEFAULT 'Aún no has pedido nada'")
    conn.execute("ALTER TABLE config_negocio ADD COLUMN IF NOT EXISTS facturacion_copias INTEGER DEFAULT 1")
    conn.execute("ALTER TABLE config_negocio ADD COLUMN IF NOT EXISTS mostrar_productos_precio_cero BOOLEAN DEFAULT TRUE")
    conn.execute("ALTER TABLE config_negocio ADD COLUMN IF NOT EXISTS permitir_inventario_negativo BOOLEAN DEFAULT TRUE")
    conn.execute("ALTER TABLE config_negocio ADD COLUMN IF NOT EXISTS textos_entrega JSONB DEFAULT '{}'")
    conn.execute("ALTER TABLE config_negocio ADD COLUMN IF NOT EXISTS costo_hora_mod NUMERIC(12,2) DEFAULT 0")
    conn.execute("ALTER TABLE config_negocio ADD COLUMN IF NOT EXISTS domicilio_propio BOOLEAN")
    # Backfill una sola via: tarifa>0 era domicilio de ellos; resto queda a cargo nuestro. Solo toca NULL.
    conn.execute("UPDATE config_negocio SET domicilio_propio=TRUE WHERE domicilio_propio IS NULL AND COALESCE(domicilio_tarifa,0) > 0")
    conn.execute("UPDATE config_negocio SET domicilio_propio=FALSE WHERE domicilio_propio IS NULL")
    conn.execute("ALTER TABLE centros_utilidad ADD COLUMN IF NOT EXISTS imprimir_tipo_entrega BOOLEAN DEFAULT TRUE")

    # Garantizar que el catálogo de métodos de pago esté completo en prod
    conn.execute("""
        CREATE TABLE IF NOT EXISTS metodos_pago_catalogo (
            id     SERIAL PRIMARY KEY,
            nombre VARCHAR(50) NOT NULL,
            codigo VARCHAR(30) UNIQUE NOT NULL,
            icono  VARCHAR(10) DEFAULT '💳',
            orden  INTEGER DEFAULT 99,
            activo BOOLEAN DEFAULT TRUE
        )
    """)
    conn.execute("ALTER TABLE metodos_pago_catalogo ADD COLUMN IF NOT EXISTS grupo VARCHAR(30)")
    for nombre, codigo, icono, orden, grupo in _METODOS_PAGO_CATALOGO:
        conn.execute("""
            INSERT INTO metodos_pago_catalogo (nombre, codigo, icono, orden, grupo)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (codigo) DO UPDATE SET
                nombre = EXCLUDED.nombre,
                icono  = EXCLUDED.icono,
                orden  = EXCLUDED.orden,
                grupo  = EXCLUDED.grupo
        """, (nombre, codigo, icono, orden, grupo))
    # 'nequi' legacy desactivado — reemplazado por nequi_movil y nequi_qr
    conn.execute("""
        INSERT INTO metodos_pago_catalogo (nombre, codigo, icono, orden, grupo)
        VALUES ('Bancolombia QR', 'bancolombia_qr', '🏦', 31, 'bancolombia')
        ON CONFLICT (codigo) DO UPDATE SET
            nombre = EXCLUDED.nombre,
            icono = EXCLUDED.icono,
            orden = EXCLUDED.orden,
            grupo = EXCLUDED.grupo,
            activo = TRUE
    """)
    conn.execute("""
        INSERT INTO metodos_pago_catalogo (nombre, codigo, icono, orden, grupo)
        VALUES ('Llave bancaria', 'llave', '🔑', 32, NULL)
        ON CONFLICT (codigo) DO UPDATE SET
            nombre = EXCLUDED.nombre,
            icono = EXCLUDED.icono,
            orden = EXCLUDED.orden,
            grupo = EXCLUDED.grupo,
            activo = TRUE
    """)
    conn.execute("""
        UPDATE metodos_pago_catalogo
        SET nombre = 'Contraentrega en efectivo'
        WHERE codigo = 'contraentrega'
    """)
    conn.execute("UPDATE metodos_pago_catalogo SET activo = FALSE WHERE codigo = 'nequi'")
    conn.commit()


def _get_config(conn, tercero_id):
    row = conn.execute(
        """SELECT modalidades, metodos_pago, aviso_pedido, metodos_info,
                  domicilio_tarifa, domicilio_modo_fuera, domicilio_zona, mapa_region,
                  cambio_efectivo_modo, mensaje_sin_pedidos,
                  COALESCE(facturacion_copias, 1) AS facturacion_copias,
                  COALESCE(mostrar_productos_precio_cero, TRUE) AS mostrar_productos_precio_cero,
                  COALESCE(permitir_inventario_negativo, TRUE) AS permitir_inventario_negativo,
                  COALESCE(textos_entrega, '{}'::jsonb) AS textos_entrega,
                  COALESCE(domicilio_propio, FALSE) AS domicilio_propio
           FROM config_negocio WHERE tercero_id=%s""",
        (tercero_id,)
    ).fetchone()
    centros_rows = []
    try:
        centros_rows = conn.execute("""
            SELECT id, codigo, nombre, tipo, activo, color_badge,
                   COALESCE(imprimir_tipo_entrega, TRUE) AS imprimir_tipo_entrega
            FROM centros_utilidad
            WHERE negocio_id = %s AND activo = TRUE
            ORDER BY CASE WHEN tipo IN ('principal', 'domicilio', 'movil') THEN 0 ELSE 1 END, id ASC
        """, (tercero_id,)).fetchall()
    except Exception:
        pass
    centros_list = [dict(c) for c in centros_rows]

    raw_textos = {}
    try:
        if row and 'textos_entrega' in row.keys() and row['textos_entrega']:
            raw_textos = row['textos_entrega'] if isinstance(row['textos_entrega'], dict) else json.loads(row['textos_entrega'])
    except Exception:
        raw_textos = {}
    defs = _textos_entrega_default()
    for k, v in defs.items():
        if k not in raw_textos or not isinstance(raw_textos[k], dict):
            raw_textos[k] = v
        else:
            for subk, subv in v.items():
                if subk not in raw_textos[k]:
                    raw_textos[k][subk] = subv

    if row:
        return {
            'modalidades':  row['modalidades'],
            'metodos_pago': row['metodos_pago'],
            'aviso_pedido': row['aviso_pedido'],
            'metodos_info': dict(row['metodos_info'] or {}),
            'domicilio_tarifa': float(row['domicilio_tarifa'] or 0),
            'domicilio_modo_fuera': row['domicilio_modo_fuera'] or 'por_confirmar',
            'domicilio_zona': row['domicilio_zona'] or [],
            'mapa_region': row['mapa_region'],
            'cambio_efectivo_modo': (row['cambio_efectivo_modo'] or 'N').strip().upper(),
            'mensaje_sin_pedidos': row['mensaje_sin_pedidos'] if row['mensaje_sin_pedidos'] is not None else 'Aún no has pedido nada',
            'facturacion_copias': int(row['facturacion_copias'] or 1),
            'mostrar_productos_precio_cero': bool(row['mostrar_productos_precio_cero'] if row['mostrar_productos_precio_cero'] is not None else True),
            'permitir_inventario_negativo': bool(row['permitir_inventario_negativo'] if row['permitir_inventario_negativo'] is not None else True),
            'textos_entrega': raw_textos,
            'centros_utilidad': centros_list,
            'domicilio_propio': bool(row['domicilio_propio']),
        }
    # Migrar datos existentes de metodos_pago_tienda si los hay
    try:
        existentes = conn.execute("""
            SELECT c.codigo FROM metodos_pago_tienda t
            JOIN metodos_pago_catalogo c ON c.id = t.catalogo_id
            JOIN tiendas ti ON ti.id = t.tienda_id
            WHERE ti.tercero_id = %s AND t.activo = TRUE AND c.activo = TRUE
        """, (tercero_id,)).fetchall()
        if existentes:
            return {
                'modalidades':  ['domicilio', 'recoger'],
                'metodos_pago': [m['codigo'] for m in existentes],
                'aviso_pedido': None,
                'metodos_info': {},
                'domicilio_tarifa': 0,
                'domicilio_modo_fuera': 'por_confirmar',
                'domicilio_zona': [],
                'mapa_region': None,
                'cambio_efectivo_modo': 'N',
                'mensaje_sin_pedidos': 'Aún no has pedido nada',
                'domicilio_propio': False,
            }
    except Exception:
        pass
    return {
        'modalidades': ['domicilio', 'recoger'], 'metodos_pago': ['efectivo'],
        'aviso_pedido': None, 'metodos_info': {}, 'domicilio_tarifa': 0,
        'domicilio_modo_fuera': 'por_confirmar', 'domicilio_zona': [],
        'mapa_region': None, 'cambio_efectivo_modo': 'N',
        'mensaje_sin_pedidos': 'Aún no has pedido nada',
        'domicilio_propio': False
    }


def _negocios_del_tercero(conn, tercero_id):
    negocios = []
    for tipo, tabla in (('tienda', 'tiendas'), ('restaurante', 'restaurantes')):
        try:
            rows = conn.execute(f"""
                SELECT id, nombre, slug
                FROM {tabla}
                WHERE tercero_id = %s AND COALESCE(activo, TRUE) = TRUE
                ORDER BY nombre
            """, (tercero_id,)).fetchall()
            for row in rows:
                negocios.append({
                    'tipo_negocio': tipo,
                    'negocio_id': row['id'],
                    'nombre': row['nombre'],
                    'slug': row['slug'],
                    'url_actual': f"https://{row['slug']}.tuc-tuc.co",
                })
        except Exception:
            pass
    return negocios


def _negocio_pertenece_tercero(conn, tercero_id, tipo_negocio, negocio_id):
    tabla = 'tiendas' if tipo_negocio == 'tienda' else 'restaurantes' if tipo_negocio == 'restaurante' else ''
    if not tabla:
        return False
    row = conn.execute(
        f"SELECT 1 FROM {tabla} WHERE id=%s AND tercero_id=%s LIMIT 1",
        (negocio_id, tercero_id)
    ).fetchone()
    return bool(row)


def _puede_administrar_negocio(conn, tercero_id):
    if session.get('rol') == 'Administrador':
        return True
    usuario_id = session.get('usuario_id')
    if not usuario_id:
        return False
    row = conn.execute("""
        SELECT 1 FROM tiendas
        WHERE tercero_id = %s AND admin_id = %s
        UNION ALL
        SELECT 1 FROM restaurantes
        WHERE tercero_id = %s AND admin_id = %s
        LIMIT 1
    """, (tercero_id, usuario_id, tercero_id, usuario_id)).fetchone()
    return bool(row)


def _estado_dns(dominio):
    try:
        ip = socket.gethostbyname(dominio)
        return {'ok': True, 'ip': ip, 'mensaje': f'DNS responde en {ip}'}
    except Exception:
        return {'ok': False, 'ip': None, 'mensaje': 'Aun no responde en DNS'}


@bp.route('/admin/negocio/<int:tercero_id>/config')
def admin_config_negocio(tercero_id):
    if 'usuario_id' not in session:
        return redirect(url_for('auth.admin_login'))
    conn = get_db_connection()
    try:
        negocio = conn.execute("SELECT nombre FROM terceros WHERE id=%s", (tercero_id,)).fetchone()
        nombre = negocio['nombre'] if negocio else f'Negocio #{tercero_id}'
    finally:
        conn.close()
    return render_template('negocio_config.html',
                           tercero_id=tercero_id,
                           nombre=nombre,
                           modalidades_catalogo=MODALIDADES_CATALOGO)


@bp.route('/api/negocio/<int:tercero_id>/config', methods=['GET'])
def api_config_get(tercero_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        init_config_negocio(conn)
        config = _get_config(conn, tercero_id)
        try:
            catalogo = conn.execute(
                "SELECT id, nombre, codigo, icono, grupo FROM metodos_pago_catalogo WHERE activo=TRUE ORDER BY orden, id"
            ).fetchall()
            catalogo = [dict(m) for m in catalogo]
        except Exception:
            catalogo = [{'id': 0, 'nombre': 'Efectivo', 'codigo': 'efectivo', 'icono': '💵'}]
        
        telegram_chat_id = None
        try:
            t_row = conn.execute("SELECT telegram_chat_id FROM terceros WHERE id = %s", (tercero_id,)).fetchone()
            if t_row and t_row['telegram_chat_id']:
                telegram_chat_id = t_row['telegram_chat_id']
        except Exception:
            pass
        if not telegram_chat_id:
            try:
                td_row = conn.execute("SELECT telegram_chat_id FROM tiendas WHERE tercero_id = %s OR admin_id = %s", (tercero_id, tercero_id)).fetchone()
                if td_row and td_row['telegram_chat_id']:
                    telegram_chat_id = td_row['telegram_chat_id']
            except Exception:
                pass
            if not telegram_chat_id:
                try:
                    rst_row = conn.execute("SELECT telegram_chat_id FROM restaurantes WHERE tercero_id = %s OR admin_id = %s", (tercero_id, tercero_id)).fetchone()
                    if rst_row and rst_row['telegram_chat_id']:
                        telegram_chat_id = rst_row['telegram_chat_id']
                except Exception:
                    pass
        config['telegram_chat_id'] = telegram_chat_id
        return jsonify({'ok': True, 'config': config, 'catalogo_metodos': catalogo, 'metodos_info': config.get('metodos_info', {})})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/negocio/<int:tercero_id>/dominios', methods=['GET'])
def api_dominios_get(tercero_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        asegurar_tabla_dominios_negocio(conn)
        negocios = _negocios_del_tercero(conn, tercero_id)
        rows = conn.execute("""
            SELECT id, tipo_negocio, negocio_id, dominio, activo, verificado,
                   principal, estado, updated_at
            FROM dominios_negocio
            WHERE (tipo_negocio, negocio_id) IN (
                SELECT 'tienda', id FROM tiendas WHERE tercero_id = %s
                UNION ALL
                SELECT 'restaurante', id FROM restaurantes WHERE tercero_id = %s
            )
            ORDER BY principal DESC, id DESC
        """, (tercero_id, tercero_id)).fetchall()
        dominios = []
        for row in rows:
            item = {k: row[k] for k in row.keys()}
            if item.get('updated_at'):
                item['updated_at'] = item['updated_at'].isoformat()
            dominios.append(item)
        return jsonify({
            'ok': True,
            'negocios': negocios,
            'dominios': dominios,
            'dns': {
                'cname': 'tuc-tuc.co',
                'nota': 'Crea un CNAME hacia tuc-tuc.co o apunta el dominio al proxy de Tuc Tuc.',
            }
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/negocio/<int:tercero_id>/dominios', methods=['POST'])
def api_dominios_save(tercero_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    tipo_negocio = (data.get('tipo_negocio') or '').strip().lower()
    negocio_id = int(data.get('negocio_id') or 0)
    dominio = normalizar_dominio_publico(data.get('dominio'))
    if tipo_negocio not in ('tienda', 'restaurante') or not negocio_id:
        return jsonify({'ok': False, 'error': 'Selecciona el negocio'}), 400
    if not dominio or not re.match(r'^[a-z0-9.-]+\.[a-z]{2,}$', dominio):
        return jsonify({'ok': False, 'error': 'Dominio no valido'}), 400
    if dominio.endswith('.tuc-tuc.co') or dominio in ('tuc-tuc.co', 'admin.tuc-tuc.co'):
        return jsonify({'ok': False, 'error': 'Usa esta opcion solo para dominios propios'}), 400
    conn = get_db_connection()
    try:
        asegurar_tabla_dominios_negocio(conn)
        if not _negocio_pertenece_tercero(conn, tercero_id, tipo_negocio, negocio_id):
            return jsonify({'ok': False, 'error': 'Ese negocio no pertenece a este usuario'}), 403
        dns = _estado_dns(dominio)
        row = conn.execute("SELECT id, tipo_negocio, negocio_id FROM dominios_negocio WHERE LOWER(dominio)=%s", (dominio,)).fetchone()
        if row and (row['tipo_negocio'] != tipo_negocio or int(row['negocio_id']) != negocio_id):
            return jsonify({'ok': False, 'error': 'Ese dominio ya esta asociado a otro negocio'}), 409
        if row:
            conn.execute("""
                UPDATE dominios_negocio
                SET activo=TRUE, verificado=%s, estado=%s, updated_at=NOW()
                WHERE id=%s
            """, (dns['ok'], 'verificado' if dns['ok'] else 'pendiente_dns', row['id']))
            dominio_id = row['id']
        else:
            inserted = conn.execute("""
                INSERT INTO dominios_negocio (
                    tipo_negocio, negocio_id, dominio, activo, verificado, principal, estado, updated_at
                )
                VALUES (%s, %s, %s, TRUE, %s, FALSE, %s, NOW())
                RETURNING id
            """, (tipo_negocio, negocio_id, dominio, dns['ok'], 'verificado' if dns['ok'] else 'pendiente_dns')).fetchone()
            dominio_id = inserted['id']
        conn.commit()
        return jsonify({'ok': True, 'id': dominio_id, 'dominio': dominio, 'dns': dns})
    except Exception as e:
        try: conn.rollback()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/negocio/<int:tercero_id>/dominios/<int:dominio_id>/verificar', methods=['POST'])
def api_dominios_verificar(tercero_id, dominio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        asegurar_tabla_dominios_negocio(conn)
        row = conn.execute("""
            SELECT d.*
            FROM dominios_negocio d
            WHERE d.id = %s AND (d.tipo_negocio, d.negocio_id) IN (
                SELECT 'tienda', id FROM tiendas WHERE tercero_id = %s
                UNION ALL
                SELECT 'restaurante', id FROM restaurantes WHERE tercero_id = %s
            )
        """, (dominio_id, tercero_id, tercero_id)).fetchone()
        if not row:
            return jsonify({'ok': False, 'error': 'Dominio no encontrado'}), 404
        dns = _estado_dns(row['dominio'])
        conn.execute("""
            UPDATE dominios_negocio
            SET verificado=%s, estado=%s, updated_at=NOW()
            WHERE id=%s
        """, (dns['ok'], 'verificado' if dns['ok'] else 'pendiente_dns', dominio_id))
        conn.commit()
        return jsonify({'ok': True, 'dns': dns})
    except Exception as e:
        try: conn.rollback()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/negocio/<int:tercero_id>/dominios/<int:dominio_id>', methods=['DELETE'])
def api_dominios_delete(tercero_id, dominio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        asegurar_tabla_dominios_negocio(conn)
        conn.execute("""
            UPDATE dominios_negocio
            SET activo=FALSE, principal=FALSE, updated_at=NOW()
            WHERE id = %s AND (tipo_negocio, negocio_id) IN (
                SELECT 'tienda', id FROM tiendas WHERE tercero_id = %s
                UNION ALL
                SELECT 'restaurante', id FROM restaurantes WHERE tercero_id = %s
            )
        """, (dominio_id, tercero_id, tercero_id))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/negocio/<int:tercero_id>/config', methods=['POST'])
def api_config_save(tercero_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    modalidades  = data.get('modalidades', ['domicilio', 'recoger'])
    metodos_pago = data.get('metodos_pago', ['efectivo'])
    aviso_pedido = (data.get('aviso_pedido') or '').strip() or None
    domicilio_tarifa = float(data.get('domicilio_tarifa') or 0)
    domicilio_propio = bool(data.get('domicilio_propio', False))
    domicilio_modo_fuera = (data.get('domicilio_modo_fuera') or 'por_confirmar').strip()
    if domicilio_modo_fuera not in ('por_confirmar', 'rechazar'):
        domicilio_modo_fuera = 'por_confirmar'
    domicilio_zona = data.get('domicilio_zona') or []
    cambio_efectivo_modo = (data.get('cambio_efectivo_modo') or 'N').strip().upper()
    if cambio_efectivo_modo not in ('N', 'O', 'R'):
        cambio_efectivo_modo = 'N'
    mensaje_sin_pedidos = data.get('mensaje_sin_pedidos')
    if mensaje_sin_pedidos is not None:
        mensaje_sin_pedidos = str(mensaje_sin_pedidos).strip()[:180]
    try:
        facturacion_copias = max(1, min(5, int(data.get('facturacion_copias') or 1)))
    except (ValueError, TypeError):
        facturacion_copias = 1
    mostrar_productos_precio_cero = bool(data.get('mostrar_productos_precio_cero', True))
    permitir_inventario_negativo = bool(data.get('permitir_inventario_negativo', True))

    conn = get_db_connection()
    try:
        init_config_negocio(conn)
        conn.execute("""
            INSERT INTO config_negocio (
                tercero_id, modalidades, metodos_pago, aviso_pedido,
                domicilio_tarifa, domicilio_propio, domicilio_modo_fuera, domicilio_zona,
                cambio_efectivo_modo, mensaje_sin_pedidos,
                facturacion_copias, mostrar_productos_precio_cero,
                permitir_inventario_negativo, updated_at
            )
            VALUES (%s, %s::jsonb, %s::jsonb, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, NOW())
            ON CONFLICT (tercero_id) DO UPDATE SET
                modalidades  = EXCLUDED.modalidades,
                metodos_pago = EXCLUDED.metodos_pago,
                aviso_pedido = EXCLUDED.aviso_pedido,
                domicilio_tarifa = EXCLUDED.domicilio_tarifa,
                domicilio_propio = EXCLUDED.domicilio_propio,
                domicilio_modo_fuera = EXCLUDED.domicilio_modo_fuera,
                domicilio_zona = EXCLUDED.domicilio_zona,
                cambio_efectivo_modo = EXCLUDED.cambio_efectivo_modo,
                mensaje_sin_pedidos = EXCLUDED.mensaje_sin_pedidos,
                facturacion_copias = EXCLUDED.facturacion_copias,
                mostrar_productos_precio_cero = EXCLUDED.mostrar_productos_precio_cero,
                permitir_inventario_negativo = EXCLUDED.permitir_inventario_negativo,
                updated_at   = NOW()
        """, (
            tercero_id, json.dumps(modalidades), json.dumps(metodos_pago), aviso_pedido,
            domicilio_tarifa, domicilio_propio, domicilio_modo_fuera, json.dumps(domicilio_zona),
            cambio_efectivo_modo, mensaje_sin_pedidos,
            facturacion_copias, mostrar_productos_precio_cero,
            permitir_inventario_negativo
        ))
        conn.commit()

        if 'centros_entrega' in data and isinstance(data['centros_entrega'], list):
            for item in data['centros_entrega']:
                try:
                    c_id = _int_o_none(item.get('id'))
                    if c_id:
                        val_imp = bool(item.get('imprimir_tipo_entrega', True))
                        conn.execute(
                            "UPDATE centros_utilidad SET imprimir_tipo_entrega = %s WHERE id = %s AND negocio_id = %s",
                            (val_imp, c_id, tercero_id)
                        )
                except Exception as _e_ce:
                    print(f"[api_config_save] error actualizando centro entrega: {_e_ce}")
            conn.commit()

        if 'textos_entrega' in data and isinstance(data['textos_entrega'], dict):
            try:
                conn.execute("""
                    UPDATE config_negocio
                    SET textos_entrega = %s::jsonb
                    WHERE tercero_id = %s
                """, (json.dumps(data['textos_entrega']), tercero_id))
                conn.commit()
            except Exception as _e_txt:
                print(f"[api_config_save] error actualizando textos_entrega: {_e_txt}")

        if 'telegram_chat_id' in data:
            tg_val = (data.get('telegram_chat_id') or '').strip() or None
            try:
                conn.execute("UPDATE terceros SET telegram_chat_id = %s WHERE id = %s", (tg_val, tercero_id))
            except Exception:
                pass
            try:
                conn.execute("UPDATE tiendas SET telegram_chat_id = %s WHERE tercero_id = %s OR admin_id = %s", (tg_val, tercero_id, tercero_id))
            except Exception:
                pass
            try:
                conn.execute("UPDATE restaurantes SET telegram_chat_id = %s WHERE tercero_id = %s OR admin_id = %s", (tg_val, tercero_id, tercero_id))
            except Exception:
                pass
            conn.commit()

        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/negocio/<int:tercero_id>/ubicacion-config', methods=['POST'])
def api_ubicacion_config_save(tercero_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    updates = []
    params = []

    if 'mapa_region' in data:
        mapa_region = (data.get('mapa_region') or '').strip().lower()
        if mapa_region not in ('cali', 'medellin'):
            return jsonify({'ok': False, 'error': 'Region de mapa no valida'}), 400
        updates.append('mapa_region = %s')
        params.append(mapa_region)

    if 'domicilio_zona' in data:
        zona = data.get('domicilio_zona')
        if not isinstance(zona, list) or len(zona) > 100:
            return jsonify({'ok': False, 'error': 'Zona de domicilio no valida'}), 400
        zona_limpia = []
        try:
            for punto in zona:
                lat = float(punto['lat'])
                lon = float(punto['lon'])
                if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                    raise ValueError
                zona_limpia.append({'lat': lat, 'lon': lon})
        except (KeyError, TypeError, ValueError):
            return jsonify({'ok': False, 'error': 'La zona contiene coordenadas no validas'}), 400
        updates.append('domicilio_zona = %s::jsonb')
        params.append(json.dumps(zona_limpia))

    if not updates:
        return jsonify({'ok': False, 'error': 'No hay cambios para guardar'}), 400

    conn = get_db_connection()
    try:
        init_config_negocio(conn)
        if not _puede_administrar_negocio(conn, tercero_id):
            return jsonify({'ok': False, 'error': 'No autorizado para este negocio'}), 403
        conn.execute(
            "INSERT INTO config_negocio (tercero_id) VALUES (%s) ON CONFLICT (tercero_id) DO NOTHING",
            (tercero_id,)
        )
        params.append(tercero_id)
        conn.execute(
            f"UPDATE config_negocio SET {', '.join(updates)}, updated_at = NOW() WHERE tercero_id = %s",
            tuple(params)
        )
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/negocio/<int:tercero_id>/config/publica')
def api_config_publica(tercero_id):
    conn = get_db_connection()
    try:
        init_config_negocio(conn)
        config = _get_config(conn, tercero_id)
        # 1. Intentar cargar métodos directamente desde parametros_metodos_pago_negocio
        params_rows = []
        try:
            params_rows = conn.execute("""
                SELECT pm.metodo_codigo, 
                       COALESCE(NULLIF(TRIM(pm.nombre), ''), c.nombre, INITCAP(REPLACE(pm.metodo_codigo, '_', ' '))) AS nombre,
                       COALESCE(NULLIF(TRIM(pm.icono), ''), c.icono, '💳') AS icono,
                       COALESCE(pm.cuenta_recaudo_id, pm.cuenta_id) AS cuenta_recaudo_id,
                       COALESCE(pm.activo_ventas, FALSE) AS activo_ventas,
                       COALESCE(pm.activo, TRUE) AS activo,
                       pm.orden
                FROM parametros_metodos_pago_negocio pm
                LEFT JOIN metodos_pago_catalogo c ON c.codigo = pm.metodo_codigo
                WHERE pm.negocio_id = %s
                ORDER BY pm.orden ASC, pm.id ASC
            """, (tercero_id,)).fetchall()
        except Exception:
            params_rows = []

        if params_rows:
            # Si existen métodos configurados para el negocio, respetamos la matriz de módulos (activo_ventas)
            activos_ventas = [r for r in params_rows if r['activo'] and r['activo_ventas']]
            # Si ninguno tiene activo_ventas=True explícito, usamos los activos generales como salvaguarda
            lista_usar = activos_ventas if activos_ventas else [r for r in params_rows if r['activo']]
            metodos = []
            for r in lista_usar:
                metodos.append({
                    'codigo': r['metodo_codigo'],
                    'nombre': r['nombre'],
                    'icono': r['icono'] if r['icono'] else ('📝' if r['metodo_codigo'] == 'credito' else '💳'),
                    'tiene_cuenta_contable': bool(r['cuenta_recaudo_id'])
                })
        else:
            # Fallback legacy si no hay registros en parametros_metodos_pago_negocio
            try:
                catalogo = conn.execute(
                    "SELECT nombre, codigo, icono FROM metodos_pago_catalogo WHERE activo=TRUE"
                ).fetchall()
                catalogo_dict = {m['codigo']: dict(m) for m in catalogo}
            except Exception:
                catalogo_dict = {'efectivo': {'nombre': 'Efectivo', 'codigo': 'efectivo', 'icono': '💵'}}
            metodos = [catalogo_dict[c] for c in config.get('metodos_pago', []) if c in catalogo_dict]
            if not metodos:
                metodos = [{'nombre': 'Efectivo', 'codigo': 'efectivo', 'icono': '💵', 'tiene_cuenta_contable': True}]
            for m in metodos:
                m['tiene_cuenta_contable'] = True
        metodos_info = config.get('metodos_info', {})
        # No exponer imágenes QR completas en la respuesta pública — sólo indicar si existe
        info_publica = {}
        for codigo, info in metodos_info.items():
            entrada = {}
            if 'imagen' in info:
                entrada['imagen'] = info['imagen']
            if 'numero' in info:
                entrada['numero'] = info['numero']
            if entrada:
                info_publica[codigo] = entrada
        return jsonify({
            'ok': True,
            'modalidades':  config['modalidades'],
            'metodos_pago': metodos,
            'aviso_pedido': config['aviso_pedido'],
            'metodos_info': info_publica,
            'domicilio_tarifa': config.get('domicilio_tarifa', 0),
            'domicilio_modo_fuera': config.get('domicilio_modo_fuera', 'por_confirmar'),
            'domicilio_zona': config.get('domicilio_zona', []),
            'cambio_efectivo_modo': config.get('cambio_efectivo_modo', 'N'),
            'mensaje_sin_pedidos': config.get('mensaje_sin_pedidos', 'Aún no has pedido nada'),
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/pagar/<int:pedido_id>')
@bp.route('/marketplace/pagar/<int:pedido_id>', endpoint='pagar_marketplace')
def pagar(pedido_id):
    tipo = request.args.get('tipo', '')
    marketplace = request.endpoint == 'negocios.pagar_marketplace'
    ids_autorizados = None
    if marketplace:
        from .marketplace import ids_pago
        ids_autorizados = ids_pago(pedido_id, tipo)
        if not ids_autorizados:
            return 'El enlace de este pedido no está disponible en este navegador.', 403
    conn = get_db_connection()
    try:
        total_pago = 0.0
        if tipo == 'tienda':
            row = conn.execute("""
                SELECT t.tercero_id, t.nombre, t.slug, p.total
                FROM pedidos p JOIN tiendas t ON t.id = p.tienda_id
                WHERE p.id = %s
            """, (pedido_id,)).fetchone()
            total_pago = float(row['total'] or 0) if row else 0.0
        else:
            _asegurar_domicilio_restaurante(conn)
            row, _pedidos_pago, total_pago = _restaurante_pedidos_para_pago(conn, pedido_id, ids_autorizados)
        if not row:
            return "Pedido no encontrado", 404
        opciones = {}
        if marketplace:
            opciones['api_url'] = url_for('negocios.api_pagar_marketplace', pedido_id=pedido_id)
            opciones['volver_url'] = f"https://{row['slug']}.tuc-tuc.co/?origen=marketplace"
        return render_template('pagar.html',
                               pedido_id=pedido_id,
                               tipo=tipo,
                               tercero_id=row['tercero_id'],
                               negocio_nombre=row['nombre'],
                               negocio_slug=row['slug'],
                               total=float(total_pago or 0), **opciones)
    except Exception as e:
        return f"Error: {e}", 500
    finally:
        conn.close()


@bp.route('/api/pagar/<int:pedido_id>', methods=['POST'])
@bp.route('/api/marketplace/pagar/<int:pedido_id>', methods=['POST'], endpoint='api_pagar_marketplace')
def api_pagar(pedido_id):
    data = request.get_json() or {}
    tipo        = data.get('tipo', '')
    ids_autorizados = None
    if request.endpoint == 'negocios.api_pagar_marketplace':
        from .marketplace import ids_pago
        ids_autorizados = ids_pago(pedido_id, tipo)
        if not ids_autorizados:
            return jsonify(ok=False, error='Este pedido no está disponible en este navegador.'), 403
    pagos       = data.get('pagos') or []
    comprobante = data.get('comprobante') or None
    metodo_pago = (pagos[0].get('codigo') if pagos and isinstance(pagos[0], dict) else None) or (data.get('metodo_pago') or '').strip() or None
    if not metodo_pago:
        return jsonify({'ok': False, 'error': 'Selecciona un método de pago'}), 400
    conn = get_db_connection()
    try:
        try:
            conn.execute("ALTER TABLE pedido_pagos ADD COLUMN IF NOT EXISTS recibido_con NUMERIC(12,2)")
            conn.execute("ALTER TABLE pedido_pagos ADD COLUMN IF NOT EXISTS devuelta NUMERIC(12,2)")
        except Exception:
            try: conn.rollback()
            except Exception: pass
        _asegurar_pagos_restaurante(conn)
        if tipo == 'tienda':
            total_row = conn.execute("SELECT total FROM pedidos WHERE id=%s", (pedido_id,)).fetchone()
            total_pedido = float(total_row['total'] or 0) if total_row else 0
            conn.execute(
                "UPDATE pedidos SET metodo_pago=%s, comprobante_pago=%s WHERE id=%s",
                (metodo_pago, comprobante, pedido_id)
            )
            conn.execute("DELETE FROM pedido_pagos WHERE pedido_id=%s", (pedido_id,))
            pagos_validos = [p for p in pagos if isinstance(p, dict) and float(p.get('monto') or 0) > 0]
            if pagos_validos:
                for pago in pagos_validos:
                    recibido_con, devuelta = _datos_cambio_pago(pago)
                    conn.execute("""
                        INSERT INTO pedido_pagos
                            (pedido_id, metodo_codigo, metodo_nombre, monto, recibido_con, devuelta)
                        VALUES (%s, %s, %s, %s, %s, %s)
                    """, (
                        pedido_id,
                        pago.get('codigo') or metodo_pago,
                        pago.get('nombre') or pago.get('codigo') or metodo_pago,
                        float(pago.get('monto') or 0),
                        recibido_con,
                        devuelta,
                    ))
            else:
                conn.execute("""
                    INSERT INTO pedido_pagos (pedido_id, metodo_codigo, metodo_nombre, monto)
                    VALUES (%s, %s, %s, %s)
                """, (pedido_id, metodo_pago, metodo_pago, total_pedido))
        else:
            _asegurar_pagos_restaurante(conn)
            _asegurar_domicilio_restaurante(conn)
            _row_pago, pedidos_pago, total_pedido = _restaurante_pedidos_para_pago(conn, pedido_id, ids_autorizados)
            if not pedidos_pago:
                return jsonify({'ok': False, 'error': 'Pedido no encontrado'}), 404
            pedido_ids = [p['id'] for p in pedidos_pago]
            placeholders = ','.join(['%s'] * len(pedido_ids))
            conn.execute(
                f"UPDATE pedidos SET metodo_pago=%s, comprobante_pago=%s WHERE id IN ({placeholders})",
                (metodo_pago, comprobante, *pedido_ids)
            )
            conn.execute(f"DELETE FROM pedido_pagos WHERE pedido_id IN ({placeholders})", tuple(pedido_ids))
            pagos_validos = [p for p in pagos if isinstance(p, dict) and float(p.get('monto') or 0) > 0]
            base_total = sum(float(p['precio'] or 0) for p in pedidos_pago) or total_pedido or 1
            for pedido in pedidos_pago:
                proporcion = float(pedido['precio'] or 0) / base_total if base_total else 1 / len(pedidos_pago)
                if pagos_validos:
                    for pago in pagos_validos:
                        recibido_con, devuelta = _datos_cambio_pago(pago)
                        conn.execute("""
                            INSERT INTO pedido_pagos
                                (pedido_id, metodo_codigo, metodo_nombre, monto, recibido_con, devuelta)
                            VALUES (%s, %s, %s, %s, %s, %s)
                        """, (
                            pedido['id'],
                            pago.get('codigo') or metodo_pago,
                            pago.get('nombre') or pago.get('codigo') or metodo_pago,
                            float(pago.get('monto') or 0) * proporcion,
                            recibido_con * proporcion if recibido_con else None,
                            devuelta * proporcion if devuelta else None,
                        ))
                else:
                    conn.execute("""
                        INSERT INTO pedido_pagos (pedido_id, metodo_codigo, metodo_nombre, monto)
                        VALUES (%s, %s, %s, %s)
                    """, (pedido['id'], metodo_pago, metodo_pago, float(pedido['precio'] or 0)))
        conn.commit()
        try:
            _notificar_pago_pedido(conn, tipo, pedido_id, pagos, metodo_pago)
        except Exception as exc:
            print(f'[telegram pago] no se pudo notificar pedido {pedido_id}: {exc}')
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def _asegurar_pagos_restaurante(conn):
    from app.asegurar import asegurar_una_vez
    return asegurar_una_vez('negocios.pagos', lambda: _asegurar_pagos_restaurante_impl(conn))


def _asegurar_pagos_restaurante_impl(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS pedido_pagos (
            id SERIAL PRIMARY KEY,
            pedido_id INTEGER NOT NULL REFERENCES pedidos(id) ON DELETE CASCADE,
            metodo_codigo VARCHAR(50) NOT NULL,
            metodo_nombre VARCHAR(100) NOT NULL,
            monto DECIMAL(12,2) NOT NULL,
            recibido_con DECIMAL(12,2),
            devuelta DECIMAL(12,2),
            created_at TIMESTAMP DEFAULT NOW()
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_pedido_pagos_pedido
        ON pedido_pagos(pedido_id)
    """)
    conn.execute("ALTER TABLE pedido_pagos ADD COLUMN IF NOT EXISTS recibido_con NUMERIC(12,2)")
    conn.execute("ALTER TABLE pedido_pagos ADD COLUMN IF NOT EXISTS devuelta NUMERIC(12,2)")


def _asegurar_registro(conn):
    from app.asegurar import asegurar_una_vez
    return asegurar_una_vez('negocios.registro', lambda: _asegurar_registro_impl(conn))


def _asegurar_registro_impl(conn):
    """Una sola tabla de negocios (orden Rafa 06-12): todos + activo + estado."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS negocios (
            tercero_id INTEGER PRIMARY KEY REFERENCES terceros(id),
            tipo TEXT NOT NULL,
            nombre TEXT,
            activo BOOLEAN NOT NULL DEFAULT TRUE,
            estado TEXT NOT NULL DEFAULT 'activo'
                CHECK (estado IN ('activo','inactivo','cerrado','renombrado',
                                  'prospecto','muerto','fuera_zona','prueba')),
            es_propio BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    for tabla, tipo in (('tiendas', 'tienda'), ('restaurantes', 'restaurante')):
        conn.execute("""
            INSERT INTO negocios (tercero_id, tipo, nombre, activo)
            SELECT tercero_id, '%s', nombre, COALESCE(activo, TRUE)
              FROM %s WHERE tercero_id IS NOT NULL
            ON CONFLICT (tercero_id) DO NOTHING
        """ % (tipo, tabla))

@bp.route('/api/negocio/<int:tercero_id>/metodo-info', methods=['POST'])
def api_metodo_info(tercero_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    codigo = (data.get('codigo') or '').strip()
    info   = data.get('info', {})
    if not codigo:
        return jsonify({'ok': False, 'error': 'Código requerido'}), 400
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT metodos_info FROM config_negocio WHERE tercero_id=%s", (tercero_id,)
        ).fetchone()
        actual = dict(row['metodos_info'] or {}) if row else {}
        if info:
            actual[codigo] = info
        else:
            actual.pop(codigo, None)
        conn.execute("""
            INSERT INTO config_negocio (tercero_id, metodos_info, updated_at)
            VALUES (%s, %s::jsonb, NOW())
            ON CONFLICT (tercero_id) DO UPDATE
            SET metodos_info = EXCLUDED.metodos_info, updated_at = NOW()
        """, (tercero_id, json.dumps(actual)))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()
