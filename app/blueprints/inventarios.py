from flask import Blueprint, Response, g, jsonify, redirect, render_template, request, session, url_for
from ..db import get_db_connection
from decimal import Decimal, ROUND_HALF_UP
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import re

try:
    from fpdf import FPDF
except ImportError:
    FPDF = None

try:
    from .contabilidad import _ejecutar_asiento_costo_mov as _asiento_costo_mov
    from .contabilidad import _ejecutar_asiento_produccion as _asiento_produccion
    from .contabilidad import _ejecutar_asiento_automatico as _asiento_auto
    from .contabilidad import obtener_siguiente_consecutivo
    from .contabilidad import _verificar_periodo_cerrado
    from .contabilidad import _aplicar_politica_categoria
except ImportError:
    _asiento_costo_mov = None
    _asiento_produccion = None
    _asiento_auto = None
    def _aplicar_politica_categoria(*args, **kwargs):
        return {'ok': True, 'advertencias': ['politica de grupos no disponible']}
    def obtener_siguiente_consecutivo(*args, **kwargs):
        return None, True
    def _verificar_periodo_cerrado(*args, **kwargs):
        pass

bp = Blueprint('inventarios', __name__)


@bp.before_request
def _check_programaciones_inventarios():
    if request.method == 'GET' and not request.path.startswith('/static/'):
        try:
            from .contabilidad import verificar_y_ejecutar_programaciones
            verificar_y_ejecutar_programaciones()
        except Exception:
            pass

_tablas_listas = False


def _crear_tablas(conn):
    from app.asegurar import asegurar_una_vez
    return asegurar_una_vez('inventarios.tablas', lambda: _crear_tablas_impl(conn))


def _crear_tablas_impl(conn):
    global _tablas_listas
    if _tablas_listas:
        return
    sqls = [
        """CREATE TABLE IF NOT EXISTS productos (
            id          SERIAL PRIMARY KEY,
            negocio_id  INTEGER NOT NULL,
            nombre      VARCHAR(255) NOT NULL,
            categoria   VARCHAR(100),
            precio      DECIMAL(10,2) DEFAULT 0,
            costo       DECIMAL(10,2) DEFAULT 0,
            imagen      TEXT,
            descripcion TEXT,
            codigo_barra VARCHAR(50),
            iva_pct     NUMERIC(5,2) DEFAULT 0,
            disponible  BOOLEAN DEFAULT TRUE,
            orden       INTEGER DEFAULT 0,
            created_at  TIMESTAMP DEFAULT NOW()
        )""",
        """CREATE TABLE IF NOT EXISTS tarjeta_estandar (
            id             SERIAL PRIMARY KEY,
            producto_id    INTEGER NOT NULL REFERENCES productos(id),
            componente_id  INTEGER NOT NULL REFERENCES productos(id),
            cantidad       NUMERIC(12,4) NOT NULL DEFAULT 1,
            creado_en      TIMESTAMP DEFAULT NOW(),
            actualizado_en TIMESTAMP DEFAULT NOW(),
            tercero_id     INTEGER REFERENCES terceros(id),
            UNIQUE(producto_id, componente_id)
        )""",
        """CREATE TABLE IF NOT EXISTS saldos_inventario (
            id                SERIAL PRIMARY KEY,
            negocio_id        INTEGER NOT NULL,
            producto_id       INTEGER NOT NULL REFERENCES productos(id),
            bodega            INTEGER NOT NULL DEFAULT 1,
            stock             NUMERIC(12,4) DEFAULT 0,
            costo_und         NUMERIC(12,4) DEFAULT 0,
            valor_existencia  NUMERIC(14,2) DEFAULT 0,
            updated_at        TIMESTAMP DEFAULT NOW(),
            UNIQUE(negocio_id, producto_id, bodega)
        )""",
        """CREATE TABLE IF NOT EXISTS movimientos_inventario (
            id               SERIAL PRIMARY KEY,
            negocio_id       INTEGER NOT NULL,
            producto_id      INTEGER NOT NULL,
            nombre_producto  VARCHAR(255),
            tipo             VARCHAR(20) NOT NULL,
            motivo           VARCHAR(50),
            cantidad         NUMERIC(12,4) NOT NULL,
            stock_anterior   NUMERIC(12,4),
            stock_nuevo      NUMERIC(12,4),
            registrado_por   INTEGER,
            notas            TEXT,
            valor_unitario   NUMERIC(14,4),
            valor_total      NUMERIC(14,4),
            costo_und        NUMERIC(12,4),
            referencia_id    INTEGER,
            referencia_tipo  VARCHAR(50),
            created_at       TIMESTAMP DEFAULT NOW()
        )""",
        """CREATE TABLE IF NOT EXISTS negocio_categorias_adiciones (
            id SERIAL PRIMARY KEY,
            negocio_id INTEGER NOT NULL,
            categoria VARCHAR(150) NOT NULL,
            created_at TIMESTAMP DEFAULT NOW(),
            UNIQUE(negocio_id, categoria)
        )""",
        """CREATE TABLE IF NOT EXISTS presentaciones (
            id           SERIAL PRIMARY KEY,
            nombre       VARCHAR(100) NOT NULL,
            equivalencia NUMERIC(14,4) NOT NULL DEFAULT 1.0,
            created_at   TIMESTAMP DEFAULT NOW()
        )""",
        """CREATE TABLE IF NOT EXISTS precios (
            id            SERIAL PRIMARY KEY,
            negocio_id    INTEGER NOT NULL,
            producto_id   INTEGER NOT NULL REFERENCES productos(id),
            precio_venta  DECIMAL(12,2) DEFAULT 0,
            costo         DECIMAL(12,2) DEFAULT 0,
            iva_pct       NUMERIC(5,2) DEFAULT 0,
            categoria     VARCHAR(100),
            created_at    TIMESTAMP DEFAULT NOW(),
            updated_at    TIMESTAMP DEFAULT NOW(),
            UNIQUE(negocio_id, producto_id)
        )""",
        """CREATE TABLE IF NOT EXISTS inventario_distribuido_estado (
            id              SERIAL PRIMARY KEY,
            negocio_id      INTEGER NOT NULL,
            producto_id     INTEGER NOT NULL REFERENCES productos(id),
            usuario_id      INTEGER,
            estado          VARCHAR(20) DEFAULT 'pendiente',
            fecha_ultimo_conteo TIMESTAMP,
            conteos_total   INTEGER DEFAULT 0,
            prioridad_score NUMERIC(14,4) DEFAULT 0,
            quién_contó     VARCHAR(255),
            ciclo_inicio    TIMESTAMP,
            ciclo_fin       TIMESTAMP,
            UNIQUE(negocio_id, producto_id, ciclo_inicio)
        )""",
        """CREATE TABLE IF NOT EXISTS unidades_medida (
            id SERIAL PRIMARY KEY,
            codigo VARCHAR(20) NOT NULL UNIQUE,
            nombre VARCHAR(50) NOT NULL,
            magnitud VARCHAR(30) NOT NULL,
            es_base_sistema BOOLEAN DEFAULT FALSE,
            created_at TIMESTAMP DEFAULT NOW()
        )""",
        """CREATE TABLE IF NOT EXISTS equivalencias_unidades (
            id SERIAL PRIMARY KEY,
            unidad_origen_id INTEGER NOT NULL REFERENCES unidades_medida(id),
            unidad_destino_id INTEGER NOT NULL REFERENCES unidades_medida(id),
            factor NUMERIC(18,8) NOT NULL,
            created_at TIMESTAMP DEFAULT NOW(),
            UNIQUE(unidad_origen_id, unidad_destino_id)
        )""",
    ]
    for sql in sqls:
        try:
            conn.execute(sql)
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass

    alters = [
        "CREATE INDEX IF NOT EXISTS idx_productos_negocio ON productos(negocio_id)",
        "CREATE INDEX IF NOT EXISTS idx_tarjeta_producto ON tarjeta_estandar(producto_id)",
        "ALTER TABLE tarjeta_estandar ADD COLUMN IF NOT EXISTS creado_en TIMESTAMP DEFAULT NOW()",
        "ALTER TABLE tarjeta_estandar ADD COLUMN IF NOT EXISTS actualizado_en TIMESTAMP DEFAULT NOW()",
        "ALTER TABLE tarjeta_estandar ADD COLUMN IF NOT EXISTS tercero_id INTEGER REFERENCES terceros(id)",
        "CREATE INDEX IF NOT EXISTS idx_saldos_negocio_producto ON saldos_inventario(negocio_id, producto_id)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_presentaciones_unique ON presentaciones(LOWER(nombre), equivalencia)",
        "CREATE INDEX IF NOT EXISTS idx_precios_negocio ON precios(negocio_id)",
        "CREATE INDEX IF NOT EXISTS idx_precios_producto ON precios(producto_id)",
        "ALTER TABLE movimientos_inventario ADD COLUMN IF NOT EXISTS presentacion_id INTEGER REFERENCES presentaciones(id)",
        "ALTER TABLE movimientos_inventario ADD COLUMN IF NOT EXISTS costo_und NUMERIC(12,4)",
        "ALTER TABLE movimientos_inventario ADD COLUMN IF NOT EXISTS tipo_documento VARCHAR(50)",
        "ALTER TABLE movimientos_inventario ADD COLUMN IF NOT EXISTS documento_numero VARCHAR(80)",
        "ALTER TABLE movimientos_inventario ADD COLUMN IF NOT EXISTS documento_fecha DATE",
        "ALTER TABLE movimientos_inventario ADD COLUMN IF NOT EXISTS proveedor_id INTEGER REFERENCES terceros(id)",
        "ALTER TABLE movimientos_inventario ADD COLUMN IF NOT EXISTS proveedor_nombre VARCHAR(255)",
        "ALTER TABLE movimientos_inventario ADD COLUMN IF NOT EXISTS producto_padre_id INTEGER REFERENCES productos(id)",
        "ALTER TABLE movimientos_inventario ADD COLUMN IF NOT EXISTS iva_total NUMERIC(14,2)",
        "ALTER TABLE movimientos_inventario ADD COLUMN IF NOT EXISTS documento_total NUMERIC(14,2)",
        "ALTER TABLE movimientos_inventario ADD COLUMN IF NOT EXISTS iva_pct NUMERIC(5,2) DEFAULT 0",
        "ALTER TABLE movimientos_inventario ADD COLUMN IF NOT EXISTS iva_valor NUMERIC(14,2) DEFAULT 0",
        "ALTER TABLE productos ADD COLUMN IF NOT EXISTS recargo DECIMAL(10,2) DEFAULT 0",
        "ALTER TABLE productos ADD COLUMN IF NOT EXISTS catalogo_id INTEGER",
        "ALTER TABLE productos ADD COLUMN IF NOT EXISTS medicamento_id INTEGER",
        "ALTER TABLE productos ADD COLUMN IF NOT EXISTS v1_precios_id INTEGER",
        "CREATE INDEX IF NOT EXISTS idx_productos_medicamento ON productos(medicamento_id)",
        "ALTER TABLE movimientos_inventario ADD COLUMN IF NOT EXISTS metodo_pago VARCHAR(50) DEFAULT NULL",
        "ALTER TABLE movimientos_inventario ALTER COLUMN valor_unitario TYPE NUMERIC(16,6)",
        "ALTER TABLE movimientos_inventario ALTER COLUMN costo_und TYPE NUMERIC(16,6)",
        "ALTER TABLE saldos_inventario ALTER COLUMN costo_und TYPE NUMERIC(16,6)",
        "ALTER TABLE productos ALTER COLUMN costo TYPE NUMERIC(16,6)",
        "CREATE INDEX IF NOT EXISTS idx_inv_dist_negocio ON inventario_distribuido_estado(negocio_id)",
        "CREATE INDEX IF NOT EXISTS idx_inv_dist_producto ON inventario_distribuido_estado(producto_id)",
        "CREATE INDEX IF NOT EXISTS idx_inv_dist_estado ON inventario_distribuido_estado(estado)",
        """CREATE TABLE IF NOT EXISTS traslados_inventario (
            id                SERIAL PRIMARY KEY,
            negocio_id        INTEGER NOT NULL,
            bodega_origen_id  INTEGER NOT NULL,
            bodega_destino_id INTEGER NOT NULL,
            producto_id       INTEGER NOT NULL REFERENCES productos(id),
            cantidad          NUMERIC(12,4) NOT NULL,
            costo_und         NUMERIC(14,4) NOT NULL,
            valor_total       NUMERIC(14,2) NOT NULL,
            estado            VARCHAR(20) DEFAULT 'completado',
            registrado_por    INTEGER,
            notas             TEXT,
            created_at        TIMESTAMP DEFAULT NOW()
        )""",
        "ALTER TABLE traslados_inventario ADD COLUMN IF NOT EXISTS tipo_documento_id INTEGER",
        "ALTER TABLE traslados_inventario ADD COLUMN IF NOT EXISTS tipo_documento VARCHAR(50)",
        "ALTER TABLE traslados_inventario ADD COLUMN IF NOT EXISTS documento_numero VARCHAR(50)",
        "ALTER TABLE movimientos_inventario ADD COLUMN IF NOT EXISTS bodega INTEGER DEFAULT 1",
        "ALTER TABLE inventario_distribuido_estado ADD COLUMN IF NOT EXISTS centro_utilidad_id INTEGER DEFAULT 1",
        "CREATE INDEX IF NOT EXISTS idx_inv_dist_centro ON inventario_distribuido_estado(negocio_id, centro_utilidad_id)",
        "ALTER TABLE productos ADD COLUMN IF NOT EXISTS dias_min_stock INTEGER",
        "ALTER TABLE productos ADD COLUMN IF NOT EXISTS stock_minimo NUMERIC(12,4)",
        "ALTER TABLE cotizaciones_compras ADD COLUMN IF NOT EXISTS promo_dia_semana VARCHAR(20) DEFAULT NULL",
        "ALTER TABLE cotizaciones_compras ADD COLUMN IF NOT EXISTS promo_dias_anticipacion INTEGER DEFAULT 1",
        "ALTER TABLE cotizaciones_compras ADD COLUMN IF NOT EXISTS promo_avisos_por_dia INTEGER DEFAULT 1",
        """CREATE TABLE IF NOT EXISTS inventario_alertas_agotados (
            id SERIAL PRIMARY KEY,
            negocio_id INTEGER NOT NULL,
            bodega INTEGER NOT NULL DEFAULT 1,
            producto_id INTEGER NOT NULL REFERENCES productos(id),
            estado VARCHAR(20) NOT NULL DEFAULT 'agotado',
            primer_aviso_at TIMESTAMP DEFAULT NOW(),
            ultimo_aviso_at TIMESTAMP DEFAULT NOW(),
            veces_avisado INTEGER DEFAULT 1,
            stock_alerta NUMERIC(12,4),
            stock_minimo NUMERIC(12,4),
            cobertura_dias NUMERIC(8,2),
            recuperado_at TIMESTAMP,
            created_at TIMESTAMP DEFAULT NOW()
        )""",
        "ALTER TABLE inventario_alertas_agotados ADD COLUMN IF NOT EXISTS avisos_promo_hoy INTEGER DEFAULT 0",
        "ALTER TABLE inventario_alertas_agotados ADD COLUMN IF NOT EXISTS fecha_ultimo_aviso_promo DATE DEFAULT NULL",
        "CREATE INDEX IF NOT EXISTS idx_inv_alertas_estado ON inventario_alertas_agotados(negocio_id, bodega, estado)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_inv_alertas_agotado_unique ON inventario_alertas_agotados(negocio_id, bodega, producto_id) WHERE estado = 'agotado'",
        """CREATE TABLE IF NOT EXISTS entradas_borradores (
            id SERIAL PRIMARY KEY,
            negocio_id INTEGER NOT NULL,
            usuario_id INTEGER,
            centro_utilidad_id INTEGER,
            tipo_documento_id INTEGER,
            documento_numero VARCHAR(100),
            documento_fecha VARCHAR(20),
            proveedor_id INTEGER,
            proveedor_nombre VARCHAR(255),
            metodo_pago VARCHAR(50),
            notas TEXT,
            lineas JSONB NOT NULL DEFAULT '[]'::jsonb,
            total_documento NUMERIC(14,2) DEFAULT 0,
            updated_at TIMESTAMP DEFAULT NOW()
        )""",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_entradas_borradores_neg_user ON entradas_borradores(negocio_id, COALESCE(usuario_id, 0))",
        """CREATE TABLE IF NOT EXISTS proveedores_productos_alias (
            id SERIAL PRIMARY KEY,
            negocio_id INT NOT NULL,
            proveedor_id INT,
            texto_origen VARCHAR(255) NOT NULL,
            codigo_origen VARCHAR(100),
            producto_id INT REFERENCES productos(id) ON DELETE CASCADE,
            presentacion_id INT REFERENCES presentaciones(id) ON DELETE SET NULL,
            tipo_destino VARCHAR(20) DEFAULT 'inventario',
            cuenta_id INT REFERENCES cuentas_puc(id) ON DELETE SET NULL,
            veces_usado INT DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )""",
        "ALTER TABLE proveedores_productos_alias ALTER COLUMN producto_id DROP NOT NULL",
        "ALTER TABLE proveedores_productos_alias ADD COLUMN IF NOT EXISTS tipo_destino VARCHAR(20) DEFAULT 'inventario'",
        "ALTER TABLE proveedores_productos_alias ADD COLUMN IF NOT EXISTS cuenta_id INTEGER REFERENCES cuentas_puc(id)",
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_ppa_neg_prov_txt ON proveedores_productos_alias(negocio_id, COALESCE(proveedor_id, 0), UPPER(TRIM(texto_origen)))",
        "CREATE INDEX IF NOT EXISTS idx_ppa_neg_prov_cod ON proveedores_productos_alias(negocio_id, COALESCE(proveedor_id, 0), UPPER(TRIM(codigo_origen)))",
        """CREATE TABLE IF NOT EXISTS auditoria_recosteos (
            id SERIAL PRIMARY KEY,
            negocio_id INTEGER NOT NULL REFERENCES terceros(id),
            producto_id INTEGER REFERENCES productos(id),
            producto_nombre VARCHAR(255),
            origen VARCHAR(80),
            documento_tipo VARCHAR(100),
            documento_numero VARCHAR(100),
            usuario_id INTEGER,
            usuario_nombre VARCHAR(150),
            costo_anterior NUMERIC(16, 4),
            costo_nuevo NUMERIC(16, 4),
            stock_final NUMERIC(16, 4),
            movimientos_afectados INTEGER DEFAULT 0,
            detalles JSONB,
            fecha_hora TIMESTAMP WITH TIME ZONE DEFAULT NOW()
        )""",
        "CREATE INDEX IF NOT EXISTS idx_auditoria_recosteos_negocio ON auditoria_recosteos(negocio_id, fecha_hora DESC)",
        "ALTER TABLE productos ADD COLUMN IF NOT EXISTS unidad_medida_id INTEGER REFERENCES unidades_medida(id)",
        "ALTER TABLE productos ADD COLUMN IF NOT EXISTS unidad_visual_id INTEGER REFERENCES unidades_medida(id)",
        """CREATE TABLE IF NOT EXISTS inventario_fisico_actas (
            id SERIAL PRIMARY KEY,
            negocio_id INTEGER NOT NULL REFERENCES terceros(id),
            centro_utilidad_id INTEGER DEFAULT 1,
            producto_id INTEGER NOT NULL REFERENCES productos(id),
            producto_nombre VARCHAR(255),
            fecha_hora TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
            usuario_id INTEGER,
            usuario_nombre VARCHAR(150),
            modulo_origen VARCHAR(60) NOT NULL,
            metodologia VARCHAR(60) NOT NULL,
            tipo_documento VARCHAR(50),
            documento_numero VARCHAR(100),
            cantidad_contada NUMERIC(16, 4) NOT NULL,
            stock_sistema NUMERIC(16, 4) NOT NULL,
            diferencia NUMERIC(16, 4) NOT NULL,
            costo_unitario NUMERIC(16, 6) DEFAULT 0,
            valor_diferencia NUMERIC(16, 2) DEFAULT 0,
            notas TEXT,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
        )""",
        "CREATE INDEX IF NOT EXISTS idx_ifa_neg_prod ON inventario_fisico_actas(negocio_id, producto_id)",
        "CREATE INDEX IF NOT EXISTS idx_ifa_neg_fecha ON inventario_fisico_actas(negocio_id, fecha_hora DESC)",
        "CREATE INDEX IF NOT EXISTS idx_ifa_doc ON inventario_fisico_actas(negocio_id, documento_numero)",
        "CREATE INDEX IF NOT EXISTS idx_ifa_modulo ON inventario_fisico_actas(negocio_id, modulo_origen)",
        "ALTER TABLE productos ADD COLUMN IF NOT EXISTS tolerancia_costo_pct NUMERIC(5,2) DEFAULT 15.0",
        "ALTER TABLE productos ADD COLUMN IF NOT EXISTS tolerancia_vigente_desde TIMESTAMP WITH TIME ZONE DEFAULT NOW()",
        "ALTER TABLE productos ADD COLUMN IF NOT EXISTS tiempo_preparacion_min NUMERIC(6,2) DEFAULT 0",
        "ALTER TABLE productos ADD COLUMN IF NOT EXISTS tiempo_ensamble_min NUMERIC(6,2) DEFAULT 0",
        "ALTER TABLE config_negocio ADD COLUMN IF NOT EXISTS costo_hora_mod NUMERIC(12,2) DEFAULT 0",
        "ALTER TABLE config_negocio ADD COLUMN IF NOT EXISTS horas_semana_mod NUMERIC(5,2) DEFAULT 42.0",
        "ALTER TABLE config_negocio ADD COLUMN IF NOT EXISTS dias_semana_mod NUMERIC(4,2) DEFAULT 6.0",
        "ALTER TABLE config_negocio ADD COLUMN IF NOT EXISTS personas_mod NUMERIC(4,1) DEFAULT 1.0",
        "ALTER TABLE config_negocio ADD COLUMN IF NOT EXISTS mod_activo_mod BOOLEAN DEFAULT TRUE",
        "ALTER TABLE movimientos_contables ADD COLUMN IF NOT EXISTS movimiento_inventario_id INTEGER",
        "CREATE INDEX IF NOT EXISTS idx_mov_contables_mov_inv_id ON movimientos_contables(movimiento_inventario_id)",
    ]
    for sql in alters:
        try:
            conn.execute(sql)
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass

    # Backfill: la tolerancia de productos existentes rige desde su creacion
    try:
        conn.execute("UPDATE productos SET tolerancia_vigente_desde = COALESCE(created_at, NOW()) WHERE tolerancia_vigente_desde IS NULL")
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass

    # Migrar productos_tienda → productos si la tabla origen existe y aún no se migró
    try:
        r_chk = conn.execute("SELECT to_regclass('productos_tienda')").fetchone()
        if r_chk and r_chk[0]:
            conn.execute("""
                INSERT INTO productos (id, negocio_id, nombre, categoria, precio, costo,
                                       imagen, descripcion, codigo_barra, iva_pct,
                                       disponible, orden, created_at)
                SELECT pt.id, t.tercero_id, pt.nombre, pt.categoria, pt.precio, 0,
                       pt.imagen, pt.descripcion, pt.codigo_barra, COALESCE(pt.iva_pct, 0),
                       pt.disponible, pt.orden, pt.created_at
                FROM productos_tienda pt
                JOIN tiendas t ON t.id = pt.tienda_id
                WHERE t.tercero_id IS NOT NULL
                ON CONFLICT DO NOTHING
            """)
            conn.commit()

            # Migrar stock actual a saldos_inventario
            conn.execute("""
                INSERT INTO saldos_inventario (negocio_id, producto_id, bodega, stock)
                SELECT t.tercero_id, pt.id, 1, COALESCE(pt.stock, 0)
                FROM productos_tienda pt
                JOIN tiendas t ON t.id = pt.tienda_id
                WHERE t.tercero_id IS NOT NULL AND COALESCE(pt.stock, 0) > 0
                ON CONFLICT DO NOTHING
            """)
            conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass

    _tablas_listas = True


def _txt(value):
    value = str(value or '').strip()
    return value or None


def _dec(value, default='0'):
    try:
        return Decimal(str(value if value not in (None, '') else default))
    except Exception:
        return Decimal(default)


def _int_o_none(value):
    try:
        return int(value) if value not in (None, '') else None
    except Exception:
        return None


def _fecha_o_none(value):
    value = _txt(value)
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except Exception:
        return None


def _hoy_bogota():
    try:
        return datetime.now(ZoneInfo('America/Bogota')).date()
    except Exception:
        return date.today()


def _negocio_id_tienda(conn, slug):
    row = conn.execute(
        "SELECT tercero_id FROM tiendas WHERE slug = %s AND activo = TRUE",
        (slug,)
    ).fetchone()
    if not row:
        return None, 'Tienda no encontrada'
    if not row['tercero_id']:
        return None, 'La tienda no tiene tercero_id asociado para inventario'
    return row['tercero_id'], None


def _contexto_negocio(conn, negocio_id):
    negocio = conn.execute(
        "SELECT nombre FROM terceros WHERE id = %s", (negocio_id,)
    ).fetchone()
    if not negocio:
        return None

    tienda = conn.execute(
        "SELECT slug, nombre, admin_id FROM tiendas WHERE tercero_id = %s AND activo = TRUE LIMIT 1",
        (negocio_id,)
    ).fetchone()
    restaurante = None
    if not tienda:
        restaurante = conn.execute(
            "SELECT slug, nombre, admin_id FROM restaurantes WHERE tercero_id = %s AND activo = TRUE LIMIT 1",
            (negocio_id,)
        ).fetchone()

    volver_url = '/admin'
    volver_label = 'Admin'
    admin_id = None
    if tienda:
        volver_url = f"/admin/tienda/{tienda['slug']}"
        volver_label = tienda['nombre'] or 'Tienda'
        admin_id = tienda['admin_id']
    elif restaurante:
        volver_url = f"/admin/restaurante/{restaurante['slug']}"
        volver_label = restaurante['nombre'] or 'Restaurante'
        admin_id = restaurante['admin_id']

    return {
        'negocio_nombre': negocio['nombre'],
        'volver_url': volver_url,
        'volver_label': volver_label,
        'admin_id': admin_id,
    }


def _get_max_centros_negocio(conn, negocio_id):
    try:
        row_r = conn.execute(
            "SELECT max_centros_utilidad FROM restaurantes WHERE tercero_id = %s AND activo = TRUE LIMIT 1",
            (negocio_id,)
        ).fetchone()
        if row_r and row_r['max_centros_utilidad'] is not None:
            return max(1, int(row_r['max_centros_utilidad']))

        row_t = conn.execute(
            "SELECT max_centros_utilidad FROM tiendas WHERE tercero_id = %s AND activo = TRUE LIMIT 1",
            (negocio_id,)
        ).fetchone()
        if row_t and row_t['max_centros_utilidad'] is not None:
            return max(1, int(row_t['max_centros_utilidad']))
    except Exception:
        pass
    return 1


def _mismo_id(a, b):
    try:
        return int(a) == int(b)
    except Exception:
        return False


def _puede_gestionar_negocio(contexto):
    usuario_id = session.get('usuario_id')
    rol = session.get('rol')
    nombre = session.get('nombre')
    return (
        rol == 'Administrador'
        or nombre == 'Rafael Olivares'
        or usuario_id == 1
        or (usuario_id and contexto.get('admin_id') and _mismo_id(usuario_id, contexto['admin_id']))
        or _flag_pantalla_ok()
    )


def _flag_pantalla_ok():
    """True si el guardian concedio esta pagina por grant (rollout)."""
    try:
        return bool(request.endpoint) and g.get('pantalla_concedida') == request.endpoint
    except Exception:
        return False


def _validar_negocio_json(conn, negocio_id):
    contexto = _contexto_negocio(conn, negocio_id)
    if not contexto:
        return None, (jsonify({'ok': False, 'error': 'Negocio no encontrado'}), 404)
    if _puede_gestionar_negocio(contexto):
        return contexto, None
    if _grant_por_mapa(conn, negocio_id):
        return contexto, None
    return None, (jsonify({'ok': False, 'error': 'No autorizado para este negocio'}), 403)


_MAESTRO_GRANT = 'inventarios.admin_inventario'


def _grant_por_mapa(conn, negocio_id, endpoint=None):
    """Grant via MAPA_API_PANTALLA (+comodin inventario). Fail-closed."""
    try:
        from .core import MAPA_API_PANTALLA, _sesion_tiene_pantalla
        ep = endpoint or request.endpoint or ''
        for pant in list(MAPA_API_PANTALLA.get(ep, ())) + [_MAESTRO_GRANT]:
            if _sesion_tiene_pantalla(conn, negocio_id, pant):
                return True
        return False
    except Exception:
        return False


def _negocio_id_de_producto(conn, producto_id):
    row = conn.execute(
        "SELECT negocio_id FROM productos WHERE id = %s",
        (producto_id,)
    ).fetchone()
    return row['negocio_id'] if row else None


def _sync_precio(conn, negocio_id, producto_id):
    """Sincroniza precio/costo/iva/categoría de productos → precios (solo si precio > 0)."""
    try:
        row = conn.execute(
            "SELECT precio, costo, iva_pct, categoria FROM productos WHERE id = %s",
            (producto_id,)
        ).fetchone()
        if not row:
            return
        precio_venta = float(row['precio'] or 0)
        if precio_venta <= 0:
            # Producto no se vende — eliminar de precios si existe
            conn.execute("DELETE FROM precios WHERE negocio_id = %s AND producto_id = %s",
                         (negocio_id, producto_id))
            return
        conn.execute("""
            INSERT INTO precios (negocio_id, producto_id, precio_venta, costo, iva_pct, categoria)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (negocio_id, producto_id) DO UPDATE SET
                precio_venta = EXCLUDED.precio_venta,
                costo = EXCLUDED.costo,
                iva_pct = EXCLUDED.iva_pct,
                categoria = EXCLUDED.categoria,
                updated_at = NOW()
        """, (negocio_id, producto_id, precio_venta, row['costo'], row['iva_pct'], row['categoria']))
    except Exception:
        pass


def _es_ensamble(conn, producto_id):
    """Retorna True si el producto tiene componentes distintos a sí mismo."""
    rows = conn.execute(
        "SELECT componente_id FROM tarjeta_estandar WHERE producto_id = %s",
        (producto_id,)
    ).fetchall()
    if not rows:
        return False
    return any(r['componente_id'] != producto_id for r in rows)


def _componentes_de(conn, producto_id):
    """Retorna lista de componentes con nombre, para mensajes al usuario."""
    return conn.execute("""
        SELECT p.id, p.nombre, te.cantidad
        FROM tarjeta_estandar te
        JOIN productos p ON p.id = te.componente_id
        WHERE te.producto_id = %s
    """, (producto_id,)).fetchall()


def _formatear_tiempo_transcurrido(dt):
    if not dt:
        return "reciente"
    from datetime import datetime
    try:
        if isinstance(dt, str):
            dt = datetime.fromisoformat(dt[:19])
        diff = datetime.now() - dt
        minutos = max(0, int(diff.total_seconds() / 60))
        if minutos < 60:
            return f"hace {minutos}m"
        horas = int(minutos / 60)
        if horas < 24:
            return f"hace {horas}h"
        dias = int(horas / 24)
        return f"hace {dias}d"
    except Exception:
        return "anteriormente"


# ── UNIMOTOR AGOTADOS (contrato FINAL 2026-11-18) ──
# Único que decide el veredicto de agotado. Invocadores (hook de movimientos,
# promos, Telegram-formato, pantalla Compras, sobre-stock, pronósticos):
# llaman y presentan, jamás deciden.


def _motor_param_int(conn, negocio_id, nombre, default, minimo=None, maximo=None):
    try:
        row = conn.execute(
            "SELECT valor_texto FROM parametros_sistema WHERE nombre = %s AND negocio_id = %s",
            (nombre, negocio_id)).fetchone()
        if row and row[0] not in (None, ''):
            val = int(float(row[0]))
            if minimo is not None:
                val = max(minimo, val)
            if maximo is not None:
                val = min(maximo, val)
            return val
    except Exception:
        pass
    return default


def _motor_param_float(conn, negocio_id, nombre, default):
    try:
        row = conn.execute(
            "SELECT valor_texto FROM parametros_sistema WHERE nombre = %s AND negocio_id = %s",
            (nombre, negocio_id)).fetchone()
        if row and row[0] not in (None, ''):
            return float(row[0])
    except Exception:
        pass
    return default


def _motor_params_demanda(conn, negocio_id):
    """Única fuente de params de demanda: BD. Retorna (historial, growth_win, max_frac, min_frac)."""
    dias_historial = _motor_param_int(conn, negocio_id, 'inventario_dias_historial', 30, 7, 365)
    gw = _motor_param_int(conn, negocio_id, 'inventario_growth_window', 7, 1, 90)
    maxg = _motor_param_float(conn, negocio_id, 'inventario_max_growth', 100.0) / 100.0
    ming = _motor_param_float(conn, negocio_id, 'inventario_min_growth', -50.0) / 100.0
    return dias_historial, gw, maxg, ming


def _motor_params_cobertura(conn, negocio_id, producto_id):
    """Retorna (dias_min, dias_max, dias_entrega). Fijo MUERTO: stock_minimo no se lee."""
    dias_min_global = _motor_param_int(conn, negocio_id, 'inventario_stock_min_dias', 8, 1, 365)
    dias_max_global = _motor_param_int(conn, negocio_id, 'inventario_stock_max_dias', 15, 1, 365)
    dias_entrega = _motor_param_int(conn, negocio_id, 'inventario_dias_entrega', 2, 0, 365)
    p = conn.execute(
        "SELECT dias_min_stock, dias_max_stock FROM productos WHERE id = %s",
        (producto_id,)).fetchone()
    dias_min = p['dias_min_stock'] if (p and p['dias_min_stock'] is not None) else dias_min_global
    dias_max = p['dias_max_stock'] if (p and p['dias_max_stock'] is not None) else dias_max_global
    dias_min = dias_min if (dias_min and dias_min > 0) else 8
    dias_max = dias_max if (dias_max and dias_max > 0) else 15
    return dias_min, dias_max, dias_entrega


def _motor_evaluar(conn, negocio_id, producto_id, stock_actual):
    """Veredicto binario + cantidades. Único decisor (contrato FINAL 2026-11-18).

    Retorna dict: veredicto ('agotado'|'sano'|'sin_historia'), demanda_diaria,
    demanda_proyectada, growth_rate, frecuencia_dias, cobertura_dias, dias_min,
    dias_max, dias_entrega, stock_min_unidades, cantidad_sugerida.
    """
    base = {
        'veredicto': 'sin_historia', 'demanda_diaria': 0.0, 'demanda_proyectada': 0.0,
        'growth_rate': 0.0, 'frecuencia_dias': 0, 'cobertura_dias': 0.0,
        'dias_min': 8, 'dias_max': 15, 'dias_entrega': 2,
        'stock_min_unidades': 0.0, 'cantidad_sugerida': 0.0,
    }
    dias_historial, gw, maxg, ming = _motor_params_demanda(conn, negocio_id)
    stock = float(stock_actual or 0.0)
    ddp, frecuencia, growth = _calcular_demanda_y_ciclo(
        conn, negocio_id, producto_id, stock, dias_historial, gw, maxg, ming)
    if ddp <= 0.0001:
        return base
    demanda_proy = ddp * (1.0 + growth)
    if demanda_proy <= 0.0001:
        return base
    dias_min, dias_max, dias_entrega = _motor_params_cobertura(conn, negocio_id, producto_id)
    cobertura = 0.0 if stock <= 0.0001 else stock / demanda_proy
    return {
        'veredicto': 'agotado' if cobertura < dias_min else 'sano',
        'demanda_diaria': ddp,
        'demanda_proyectada': demanda_proy,
        'growth_rate': growth,
        'frecuencia_dias': int(frecuencia),
        'cobertura_dias': round(cobertura, 1),
        'dias_min': dias_min,
        'dias_max': dias_max,
        'dias_entrega': dias_entrega,
        'stock_min_unidades': round(demanda_proy * dias_min, 2),
        'cantidad_sugerida': round(max(0.0, demanda_proy * dias_max - stock), 2),
    }


def _motor_depurar_sin_historia(conn, negocio_id, bodega, filas):
    """En lectura: banderas cuya ventana quedó sin historia se caen solas.
    Retorna set de producto_id depurados. Filas: dicts con id/producto_id/stock_actual."""
    caidos = set()
    for f in filas:
        try:
            v = _motor_evaluar(conn, negocio_id, f['producto_id'], float(f.get('stock_actual') or 0))
        except Exception:
            continue
        if v['veredicto'] == 'sin_historia':
            try:
                conn.execute(
                    "UPDATE inventario_alertas_agotados SET estado = 'recuperado', recuperado_at = NOW() WHERE id = %s",
                    (f['id'],))
                caidos.add(f['producto_id'])
            except Exception:
                pass
    return caidos


def _verificar_alerta_stock_agotado(conn, negocio_id, producto_id, nombre_producto,
                                    bodega, tipo, motivo, doc_ref,
                                    stock_ant, stock_nuevo):
    """
    Invocador del unimotor: re-evalúa el item en CADA movimiento (doctrina 2026-11-18).
    El motor decide; aquí solo persisten transiciones y se encolan despachos de ENTRADA.
    """
    try:
        st_nuevo = float(stock_nuevo)
        v = _motor_evaluar(conn, negocio_id, producto_id, st_nuevo)
        flag = conn.execute("""
            SELECT id FROM inventario_alertas_agotados
            WHERE negocio_id = %s AND bodega = %s AND producto_id = %s AND estado = 'agotado'
        """, (negocio_id, bodega, producto_id)).fetchone()
        if v['veredicto'] == 'agotado' and not flag:
            conn.execute("""
                INSERT INTO inventario_alertas_agotados
                    (negocio_id, bodega, producto_id, estado, primer_aviso_at, ultimo_aviso_at,
                     veces_avisado, stock_alerta, stock_minimo, cobertura_dias)
                VALUES (%s, %s, %s, 'agotado', NOW(), NOW(), 1, %s, %s, %s)
            """, (negocio_id, bodega, producto_id, st_nuevo, v['stock_min_unidades'], v['cobertura_dias']))
            item_info = {
                'negocio_id': negocio_id,
                'bodega': bodega,
                'producto_id': producto_id,
                'producto_nombre': nombre_producto or f"Producto #{producto_id}",
                'stock_actual': st_nuevo,
                'stock_minimo': v['stock_min_unidades'],
                'cobertura_dias': v['cobertura_dias'],
                'dias_min': v['dias_min'],
                'ddp': v['demanda_proyectada'],
                'motivo': motivo or ('entrada' if tipo == 'entrada' else 'salida'),
                'documento': doc_ref or ''
            }
            from flask import g, has_request_context
            if has_request_context():
                if not hasattr(g, '_nuevos_agotados_buffer'):
                    g._nuevos_agotados_buffer = []
                g._nuevos_agotados_buffer.append(item_info)
            else:
                _despachar_alerta_agotados(conn, negocio_id, bodega, [item_info])
        elif v['veredicto'] != 'agotado' and flag:
            conn.execute("""
                UPDATE inventario_alertas_agotados
                SET estado = 'recuperado', recuperado_at = NOW()
                WHERE id = %s
            """, (flag['id'],))
    except Exception as e:
        print(f"[alerta agotado] error verificando producto {producto_id}: {e}")


def _es_producto_preparado(conn, producto_id):
    """
    Regla canónica y unificada del sistema:
    Si un producto tiene componentes en tarjeta_estandar, se considera producto
    de preparación / producción interna en cocina.
    Si no tiene componentes, se considera insumo / materia prima que se compra a proveedores.
    """
    row = conn.execute("SELECT 1 FROM tarjeta_estandar WHERE producto_id = %s LIMIT 1", (producto_id,)).fetchone()
    return bool(row)


def _obtener_info_reabastecimiento_producto(conn, negocio_id, producto_id, stock_actual=0.0, stock_minimo=0.0, ddp=0.0):
    """
    Extrae la sugerencia de reabastecimiento usando el motor existente:
    - Clasifica si es PRODUCCIÓN (receta interna) o COMPRA (proveedor).
    - Para COMPRA: Busca el proveedor activo (mejor cotización o último historial de compra)
      y calcula la cantidad sugerida de compra.
    - Para PRODUCCIÓN: Calcula la cantidad sugerida a elaborar en cocina.
    """
    es_prod = _es_producto_preparado(conn, producto_id)
    
    # 1. Días objetivo de stock
    dias_obj = 7
    try:
        p_row = conn.execute("SELECT dias_max_stock FROM productos WHERE id = %s", (producto_id,)).fetchone()
        if p_row and p_row['dias_max_stock']:
            dias_obj = int(p_row['dias_max_stock'])
        else:
            p_glob = conn.execute("SELECT valor_texto FROM parametros_sistema WHERE nombre = 'inventario_stock_max_dias' AND negocio_id = %s", (negocio_id,)).fetchone()
            if p_glob and p_glob[0]:
                dias_obj = int(p_glob[0])
    except Exception:
        dias_obj = 7

    # 2. Si no viene ddp, calcular sobre los últimos 30 días
    if not ddp or ddp <= 0:
        try:
            row_dem = conn.execute("""
                SELECT COALESCE(SUM(cantidad), 0)
                FROM movimientos_inventario
                WHERE negocio_id = %s AND producto_id = %s AND tipo = 'salida'
                  AND created_at >= NOW() - INTERVAL '30 days'
            """, (negocio_id, producto_id)).fetchone()
            if row_dem and row_dem[0]:
                ddp = float(row_dem[0]) / 30.0
        except Exception:
            ddp = 0.0

    cant_sugerida = 0.0
    if ddp > 0:
        cant_sugerida = max(0.0, (ddp * float(dias_obj)) - float(stock_actual))
    elif stock_minimo > 0:
        cant_sugerida = max(0.0, (float(stock_minimo) * 1.5) - float(stock_actual))

    if es_prod:
        return {
            'es_produccion': True,
            'cant_sugerida': round(cant_sugerida, 2),
            'proveedor': None,
            'presentacion': None
        }

    # 3. Búsqueda de proveedor para compras
    proveedor = None
    presentacion = None
    unidades_pres = 1.0

    # A. Mejor cotización activa y evaluación de 1er vs 2do puesto con promoción
    promo_dia = None
    promo_anticipacion = 1
    promo_avisos = 1
    precio_promo = 0.0
    promo_segundo_lugar = None
    try:
        quotes = conn.execute("""
            SELECT t.nombre, c.descripcion_presentacion, COALESCE(c.unidades_item, 1) AS unidades_item,
                   c.promo_dia_semana, c.promo_dias_anticipacion, c.promo_avisos_por_dia, c.precio,
                   (c.precio / COALESCE(c.unidades_item, 1)) AS precio_unitario
            FROM cotizaciones_compras c 
            JOIN terceros t ON t.id = c.tercero_id 
            WHERE c.item_id = %s AND (c.fecha_vencimiento >= CURRENT_DATE OR c.fecha_vencimiento IS NULL)
            ORDER BY 
                CASE WHEN COALESCE(c.unidades_item, 1) > 1.0001 AND LOWER(COALESCE(c.descripcion_presentacion, '')) NOT IN ('unidad', 'unid') THEN 0 ELSE 1 END ASC,
                (c.precio / COALESCE(c.unidades_item, 1)) ASC,
                c.fecha_cotizacion DESC NULLS LAST,
                c.id DESC
            LIMIT 2
        """, (producto_id,)).fetchall()
        if quotes:
            q = quotes[0]
            proveedor = q['nombre']
            presentacion = q['descripcion_presentacion']
            unidades_pres = float(q['unidades_item'] or 1.0)
            promo_dia = q['promo_dia_semana']
            promo_anticipacion = q['promo_dias_anticipacion'] or 1
            promo_avisos = q['promo_avisos_por_dia'] or 1
            precio_promo = float(q['precio'] or 0.0)

            # Si la del 1er puesto no tiene promo, pero la del 2do puesto sí tiene promo:
            if not promo_dia and len(quotes) > 1 and quotes[1]['promo_dia_semana']:
                q2 = quotes[1]
                promo_segundo_lugar = {
                    'proveedor': q2['nombre'],
                    'dia': q2['promo_dia_semana'],
                    'precio': float(q2['precio'] or 0.0),
                    'precio_unitario': float(q2['precio_unitario'] or 0.0),
                    'presentacion': q2['descripcion_presentacion'] or 'Unidad'
                }
    except Exception:
        pass

    # B. Último proveedor histórico en movimientos de inventario
    if not proveedor:
        try:
            lp = conn.execute("""
                SELECT proveedor_nombre FROM movimientos_inventario 
                WHERE negocio_id = %s AND producto_id = %s AND tipo = 'entrada' AND proveedor_nombre IS NOT NULL 
                ORDER BY id DESC LIMIT 1
            """, (negocio_id, producto_id)).fetchone()
            if lp and lp['proveedor_nombre']:
                proveedor = lp['proveedor_nombre']
        except Exception:
            pass

    empaques_sug = 0
    if cant_sugerida > 0 and unidades_pres > 1.0001:
        import math
        empaques_sug = math.ceil(cant_sugerida / unidades_pres)
        cant_sugerida = empaques_sug * unidades_pres

    return {
        'es_produccion': False,
        'cant_sugerida': round(cant_sugerida, 2),
        'proveedor': proveedor,
        'presentacion': presentacion,
        'unidades_pres': unidades_pres,
        'empaques_sug': empaques_sug,
        'promo_dia_semana': promo_dia,
        'promo_dias_anticipacion': promo_anticipacion,
        'promo_avisos_por_dia': promo_avisos,
        'precio_promo': precio_promo,
        'promo_segundo_lugar': promo_segundo_lugar
    }


def _despachar_alerta_agotados(conn, negocio_id, bodega, nuevos_items):
    if not nuevos_items:
        return
    import os
    import requests as req

    ids_nuevos = [it['producto_id'] for it in nuevos_items]
    format_ids = ','.join(['%s'] * len(ids_nuevos))
    sql_pendientes = f"""
        SELECT a.id, a.producto_id, p.nombre AS producto_nombre,
               a.primer_aviso_at, a.veces_avisado, a.stock_minimo,
               COALESCE(s.stock, 0) AS stock_actual
        FROM inventario_alertas_agotados a
        JOIN productos p ON p.id = a.producto_id
        LEFT JOIN saldos_inventario s ON s.producto_id = a.producto_id AND s.negocio_id = a.negocio_id AND s.bodega = a.bodega
        WHERE a.negocio_id = %s AND a.bodega = %s AND a.estado = 'agotado'
          AND a.producto_id NOT IN ({format_ids})
        ORDER BY a.primer_aviso_at ASC
    """
    pendientes = conn.execute(sql_pendientes, [negocio_id, bodega] + ids_nuevos).fetchall()

    if pendientes:
        p_ids = [p['id'] for p in pendientes]
        format_p_ids = ','.join(['%s'] * len(p_ids))
        conn.execute(f"""
            UPDATE inventario_alertas_agotados
            SET ultimo_aviso_at = NOW(), veces_avisado = veces_avisado + 1
            WHERE id IN ({format_p_ids})
        """, p_ids)

    neg_nombre = "Tu Negocio"
    try:
        t_neg = conn.execute("SELECT nombre FROM terceros WHERE id = %s", (negocio_id,)).fetchone()
        if t_neg and t_neg['nombre']:
            neg_nombre = t_neg['nombre']
    except Exception:
        pass

    bodega_nombre = f"Bodega #{bodega}"
    cu_chat_id = None
    try:
        cu_row = conn.execute("SELECT codigo, nombre, tipo, telegram_chat_id FROM centros_utilidad WHERE id = %s", (bodega,)).fetchone()
        if cu_row:
            nom_c = (cu_row['nombre'] or '').strip()
            cod_c = (cu_row['codigo'] or '').strip()
            bodega_nombre = f"{cod_c} — {nom_c}" if (cod_c and nom_c) else (nom_c or cod_c or bodega_nombre)
            cu_chat_id = cu_row['telegram_chat_id']
    except Exception:
        pass

    motivo_ref = f"{nuevos_items[0].get('motivo', 'Salida')}"
    if nuevos_items[0].get('documento'):
        motivo_ref += f" ({nuevos_items[0]['documento']})"

    # ── Clasificar nuevos ítems en Compras vs Producción ──
    lineas_nuevos_comp = []
    lineas_nuevos_prod = []

    for it in nuevos_items:
        cobertura_str = f"~{it['cobertura_dias']} días restantes" if it.get('cobertura_dias', 0) > 0 else "Sin cobertura suficiente"
        info = _obtener_info_reabastecimiento_producto(
            conn, negocio_id, it['producto_id'],
            stock_actual=it.get('stock_actual', 0.0),
            stock_minimo=it.get('stock_minimo', 0.0),
            ddp=it.get('ddp', 0.0)
        )
        if info['es_produccion']:
            sug_txt = f"👉 <i>Mise en place / Preparar:</i> <b>~{info['cant_sugerida']:,.2f}</b>" if info['cant_sugerida'] > 0 else "👉 <i>Preparar en cocina</i>"
            lineas_nuevos_prod.append(
                f"• <b>{it['producto_nombre']}</b>\n"
                f"   Stock: <b>{it['stock_actual']:,.2f}</b> | Mínimo: <b>{it['stock_minimo']:,.2f}</b> <i>({cobertura_str})</i>\n"
                f"   {sug_txt}"
            )
        else:
            prov_txt = f" a <b>{info['proveedor']}</b>" if info['proveedor'] else ""
            if info.get('empaques_sug') and info['empaques_sug'] > 0:
                sug_txt = f"👉 <i>Comprar:</i> <b>{info['empaques_sug']} empaques de {info['presentacion']}</b>{prov_txt} (~{info['cant_sugerida']:,.2f} und)"
            elif info['cant_sugerida'] > 0:
                sug_txt = f"👉 <i>Comprar:</i> <b>~{info['cant_sugerida']:,.2f} und</b>{prov_txt}"
            elif info['proveedor']:
                sug_txt = f"👉 <i>Pedir a:</i> <b>{info['proveedor']}</b>"
            else:
                sug_txt = "👉 <i>Requiere orden de compra</i>"
            
            promo_tag = ""
            if info.get('promo_dia_semana'):
                dia_caps = str(info['promo_dia_semana']).strip().upper()
                promo_tag = f"\n   <b>🔥 PROMO VÁLIDA SOLO DESPACHOS {dia_caps}</b>"
            elif info.get('promo_segundo_lugar'):
                p2 = info['promo_segundo_lugar']
                dia_caps = str(p2['dia']).strip().upper()
                promo_tag = f"\n   🥈 <b>🔥 Promo despacho {dia_caps}:</b> ${p2['precio_unitario']:,.2f}/u con <b>{p2['proveedor']}</b> ({p2['presentacion']})"

            lineas_nuevos_comp.append(
                f"• <b>{it['producto_nombre']}</b>\n"
                f"   Stock: <b>{it['stock_actual']:,.2f}</b> | Mínimo: <b>{it['stock_minimo']:,.2f}</b> <i>({cobertura_str})</i>\n"
                f"   {sug_txt}{promo_tag}"
            )

    bloque_nuevos_partes = []
    if lineas_nuevos_comp:
        bloque_nuevos_partes.append("🛒 <b>POR COMPRAR (A Proveedores):</b>\n" + "\n".join(lineas_nuevos_comp))
    if lineas_nuevos_prod:
        bloque_nuevos_partes.append("👨‍🍳 <b>POR PRODUCIR (En Cocina):</b>\n" + "\n".join(lineas_nuevos_prod))
    bloque_nuevos = "\n\n".join(bloque_nuevos_partes) if bloque_nuevos_partes else "<i>Sin ítems</i>"

    # ── Clasificar pendientes en Compras vs Producción ──
    lineas_pend_comp = []
    lineas_pend_prod = []

    for p in pendientes:
        hace_str = _formatear_tiempo_transcurrido(p['primer_aviso_at'])
        try:
            _vp = _motor_evaluar(conn, negocio_id, p['producto_id'], float(p['stock_actual'] or 0))
        except Exception:
            _vp = None
        if _vp is not None and _vp['veredicto'] == 'sin_historia':
            conn.execute("UPDATE inventario_alertas_agotados SET estado = 'recuperado', recuperado_at = NOW() WHERE id = %s", (p['id'],))
            continue
        info_p = _obtener_info_reabastecimiento_producto(
            conn, negocio_id, p['producto_id'],
            stock_actual=float(p['stock_actual'] or 0),
            stock_minimo=float(p['stock_minimo'] or 0),
            ddp=(_vp['demanda_proyectada'] if _vp else 0.0)
        )
        st_val = float(p['stock_actual'] or 0)
        min_val = float(p['stock_minimo'] or 0)
        
        if info_p['es_produccion']:
            lineas_pend_prod.append(
                f"• <b>{p['producto_nombre']}</b>: Stock <b>{st_val:,.2f}</b> | Mín {min_val:,.2f} <i>({hace_str})</i> 👉 <i>Cocinar en sede</i>"
            )
        else:
            if info_p['proveedor']:
                if info_p.get('empaques_sug') and info_p['empaques_sug'] > 0:
                    prov_str = f" 👉 <i>Pedir {info_p['empaques_sug']} {info_p['presentacion']} a {info_p['proveedor']}</i>"
                else:
                    prov_str = f" 👉 <i>Pedir a {info_p['proveedor']}</i>"
            else:
                prov_str = ""
            promo_tag = ""
            if info_p.get('promo_dia_semana'):
                dia_caps = str(info_p['promo_dia_semana']).strip().upper()
                promo_tag = f" — <b>🔥 PROMO DESPACHO {dia_caps}</b>"
            elif info_p.get('promo_segundo_lugar'):
                p2 = info_p['promo_segundo_lugar']
                dia_caps = str(p2['dia']).strip().upper()
                promo_tag = f" — 🥈 <b>🔥 Promo {dia_caps}:</b> ${p2['precio_unitario']:,.2f}/u ({p2['proveedor']})"

            lineas_pend_comp.append(
                f"• <b>{p['producto_nombre']}</b>: Stock <b>{st_val:,.2f}</b> | Mín {min_val:,.2f} <i>({hace_str})</i>{prov_str}{promo_tag}"
            )

    bloque_pend_partes = []
    if lineas_pend_comp:
        bloque_pend_partes.append("🛒 <b>Insumos por comprar:</b>\n" + "\n".join(lineas_pend_comp))
    if lineas_pend_prod:
        bloque_pend_partes.append("👨‍🍳 <b>Preparaciones por cocinar:</b>\n" + "\n".join(lineas_pend_prod))
    bloque_pendientes = "\n\n".join(bloque_pend_partes) if bloque_pend_partes else "✨ <i>No hay otros ítems pendientes por reabastecer en esta sede.</i>"

    cant_pendientes_str = f" ({len(pendientes)} aún en lista)" if pendientes else ""

    msg = (
        f"🚨 <b>ALERTA DE REABASTECIMIENTO</b>\n"
        f"🏢 <b>Negocio:</b> {neg_nombre}\n"
        f"📍 <b>Sede / Bodega:</b> {bodega_nombre}\n"
        f"🧾 <b>Disparado por:</b> {motivo_ref}\n\n"
        f"🔴 <b>1. ACABAN DE ENTRAR EN ESTADO CRÍTICO:</b>\n"
        f"{bloque_nuevos}\n\n"
        f"⚠️ <b>2. PENDIENTES SIN REABASTECER{cant_pendientes_str}:</b>\n"
        f"{bloque_pendientes}\n\n"
        f"📋 <i>Ingresa a Compras / Producción Sugerida para gestionar órdenes y recetas.</i>"
    )

    chats = set()
    if cu_chat_id:
        chats.add(str(cu_chat_id).strip())

    try:
        t_row = conn.execute("SELECT telegram_chat_id, admin_id FROM tiendas WHERE tercero_id = %s", (negocio_id,)).fetchone()
        if not t_row:
            t_row = conn.execute("SELECT telegram_chat_id, admin_id FROM restaurantes WHERE tercero_id = %s", (negocio_id,)).fetchone()
        if t_row and t_row['telegram_chat_id']:
            chats.add(str(t_row['telegram_chat_id']).strip())
        if t_row and t_row['admin_id']:
            adm_row = conn.execute("SELECT telegram_chat_id FROM terceros WHERE id = %s", (t_row['admin_id'],)).fetchone()
            if adm_row and adm_row['telegram_chat_id']:
                chats.add(str(adm_row['telegram_chat_id']).strip())
    except Exception:
        pass

    # Chat de respaldo global: solo si el negocio, restaurante o sede no tiene ningún chat configurado
    if not chats:
        try:
            cfg = conn.execute('SELECT telegram_chat_id FROM "CONFIGURACION_SISTEMA" WHERE id = 1').fetchone()
            if cfg and cfg['telegram_chat_id']:
                chats.add(str(cfg['telegram_chat_id']).strip())
        except Exception:
            pass

    token = None
    try:
        cfg_tok = conn.execute('SELECT telegram_token FROM "CONFIGURACION_SISTEMA" WHERE id = 1').fetchone()
        if cfg_tok:
            try: token = cfg_tok['telegram_token']
            except Exception: token = cfg_tok[0]
    except Exception:
        pass
    token = token or os.environ.get('TELEGRAM_BOT_TOKEN', '')

    if not token or not chats:
        return

    for c_id in chats:
        try:
            req.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={'chat_id': c_id, 'text': msg, 'parse_mode': 'HTML'},
                timeout=5
            )
        except Exception as _e_envio:
            print(f"[telegram agotado] envio fallido a {c_id}: {_e_envio}")


def _despachar_alertas_agotados_batch(buffer):
    if not buffer:
        return
    from collections import defaultdict
    grupos = defaultdict(list)
    for it in buffer:
        grupos[(it['negocio_id'], it['bodega'])].append(it)
        
    conn = get_db_connection()
    try:
        for (neg_id, bod), items in grupos.items():
            _despachar_alerta_agotados(conn, neg_id, bod, items)
        conn.commit()
    except Exception as e:
        print(f"[alerta agotado batch] error: {e}")
    finally:
        try: conn.close()
        except: pass


@bp.after_app_request
def _despachar_buffer_agotados_request(response):
    from flask import g
    try:
        if response.status_code >= 400:
            g._nuevos_agotados_buffer = None
            return response
        buf = getattr(g, '_nuevos_agotados_buffer', None)
        if buf:
            g._nuevos_agotados_buffer = None
            _despachar_alertas_agotados_batch(buf)
    except Exception as _e:
        print(f"[alerta buffer request] error: {_e}")
    return response


def _evaluar_y_despachar_alertas_promociones(conn, negocio_id_param=None, forzar=False, negocio_id=None,
                                            solo_dev=False, chat_dev_destino=None,
                                            producto_id_simular=None, datos_form=None):
    """
    Motor proactivo de alertas para cotizaciones promocionales condicionadas por día de despacho.
    Revisa insumos en estado 'agotado' que tengan cotizaciones activas con promo_dia_semana.
    Si hoy está dentro del rango de anticipación (o es el día del despacho), y no ha superado
    el número máximo de avisos por día configurado, envía la alerta especial de oportunidad a Telegram.
    Si solo_dev=True, envía EXCLUSIVAMENTE al chat del desarrollador sin notificar sedes ni consumir cuota.
    """
    negocio_id_param = negocio_id or negocio_id_param
    from datetime import datetime, date
    import requests as req
    import os

    ahora_bog = datetime.now()
    dia_hoy_idx = ahora_bog.weekday()  # 0=Lunes .. 6=Domingo
    hoy_date = date.today()

    DIAS_SEMANA_MAP = {
        'lunes': 0, 'martes': 1, 'miercoles': 2, 'miércoles': 2,
        'jueves': 3, 'viernes': 4, 'sabado': 5, 'sábado': 5, 'domingo': 6
    }
    NOMBRES_DIAS = ['Lunes', 'Martes', 'Miércoles', 'Jueves', 'Viernes', 'Sábado', 'Domingo']

    # NOTA unimotor (2026-11-18): las banderas solo nacen en el hook de movimientos.
    # Este motor solo evalúa oportunidades promo sobre items YA flaggeados. Sin sync.

    sql = """
        SELECT a.id AS alerta_id, a.negocio_id, a.bodega, a.producto_id, p.nombre AS producto_nombre,
               COALESCE(s.stock, 0) AS stock_actual, a.stock_minimo,
               COALESCE(a.avisos_promo_hoy, 0) AS avisos_promo_hoy,
               a.fecha_ultimo_aviso_promo
        FROM inventario_alertas_agotados a
        JOIN productos p ON p.id = a.producto_id
        LEFT JOIN saldos_inventario s ON s.producto_id = a.producto_id AND s.negocio_id = a.negocio_id AND s.bodega = a.bodega
        WHERE a.estado = 'agotado'
    """
    params = []
    if negocio_id_param:
        sql += " AND a.negocio_id = %s"
        params.append(negocio_id_param)
        
    sql += " ORDER BY a.negocio_id, a.bodega, a.id ASC"
    
    alertas = [dict(a) for a in conn.execute(sql, params).fetchall()]

    # Si estamos en prueba de desarrollo para un producto específico y no está en la lista de agotados, simularlo
    if solo_dev and producto_id_simular:
        ya_esta = any(int(a['producto_id']) == int(producto_id_simular) for a in alertas)
        if not ya_esta:
            p_row = conn.execute("""
                SELECT p.id as producto_id, p.nombre as producto_nombre, p.negocio_id,
                       COALESCE(s.stock, 0) as stock_actual
                FROM productos p
                LEFT JOIN saldos_inventario s ON s.producto_id = p.id AND s.negocio_id = p.negocio_id
                WHERE p.id = %s
            """, (producto_id_simular,)).fetchone()
            if p_row:
                try:
                    _v_sim = _motor_evaluar(conn, p_row['negocio_id'], p_row['producto_id'], float(p_row['stock_actual']))
                    _min_sim = _v_sim['stock_min_unidades']
                except Exception:
                    _min_sim = 0.0
                alertas.append({
                    'alerta_id': -999,
                    'negocio_id': p_row['negocio_id'],
                    'bodega': 1,
                    'producto_id': p_row['producto_id'],
                    'producto_nombre': p_row['producto_nombre'],
                    'stock_actual': float(p_row['stock_actual']),
                    'stock_minimo': _min_sim,
                    'avisos_promo_hoy': 0,
                    'fecha_ultimo_aviso_promo': None
                })

    if not alertas:
        return {'ok': True, 'enviados': 0, 'motivo': 'No hay insumos agotados para evaluar'}

    agrupados = {}
    vistos_por_alerta = set()

    for r in alertas:
        al_id = r['alerta_id']
        if al_id in vistos_por_alerta:
            continue

        # Obtener todas las cotizaciones activas de este producto ordenadas por empaque y precio unitario
        quotes_rows = conn.execute("""
            SELECT c.id, c.tercero_id, t.nombre AS proveedor_nombre, t.telefono AS proveedor_telefono,
                   c.precio, COALESCE(c.unidades_item, 1) AS unidades_item,
                   (c.precio / COALESCE(c.unidades_item, 1)) AS precio_unitario,
                   c.descripcion_presentacion, c.promo_dia_semana,
                   COALESCE(c.promo_dias_anticipacion, 1) AS promo_dias_anticipacion,
                   COALESCE(c.promo_avisos_por_dia, 1) AS promo_avisos_por_dia
            FROM cotizaciones_compras c
            JOIN terceros t ON t.id = c.tercero_id
            WHERE c.item_id = %s AND (c.negocio_id = %s OR c.negocio_id IS NULL)
              AND (c.fecha_vencimiento >= CURRENT_DATE OR c.fecha_vencimiento IS NULL)
            ORDER BY 
                CASE WHEN COALESCE(c.unidades_item, 1) > 1.0001 AND LOWER(COALESCE(c.descripcion_presentacion, '')) NOT IN ('unidad', 'unid') THEN 0 ELSE 1 END ASC,
                (c.precio / COALESCE(c.unidades_item, 1)) ASC,
                c.fecha_cotizacion DESC NULLS LAST,
                c.id DESC
        """, (r['producto_id'], r['negocio_id'])).fetchall()

        quotes = [dict(q) for q in quotes_rows]

        # Si se envían datos temporales del formulario para simular en modo desarrollo
        if solo_dev and datos_form and int(r['producto_id']) == int(producto_id_simular or -1) and datos_form.get('promo_dia_semana'):
            form_q = {
                'id': -99,
                'tercero_id': 0,
                'proveedor_nombre': datos_form.get('proveedor_nombre') or 'Proveedor Demo',
                'proveedor_telefono': '',
                'precio': float(datos_form.get('precio') or 0),
                'unidades_item': float(datos_form.get('unidades_item') or 1),
                'precio_unitario': float(datos_form.get('precio') or 0) / max(1.0, float(datos_form.get('unidades_item') or 1)),
                'descripcion_presentacion': datos_form.get('descripcion_presentacion') or 'Unidad',
                'promo_dia_semana': datos_form.get('promo_dia_semana'),
                'promo_dias_anticipacion': int(datos_form.get('promo_dias_anticipacion') or 1),
                'promo_avisos_por_dia': int(datos_form.get('promo_avisos_por_dia') or 1)
            }
            quotes.insert(0, form_q)

        if not quotes:
            continue

        # Evaluar en qué puesto se encuentra la cotización promocional
        promo_candidata = None
        promo_candidata_dia_idx = None
        promo_candidata_dias_faltantes = None
        puesto_promo = None

        for idx, q in enumerate(quotes):
            if q['promo_dia_semana']:
                dia_promo_str = str(q['promo_dia_semana']).strip().lower()
                dia_promo_idx = DIAS_SEMANA_MAP.get(dia_promo_str)
                if dia_promo_idx is None:
                    continue
                dias_faltantes = (dia_promo_idx - dia_hoy_idx) % 7
                anticipacion = int(q['promo_dias_anticipacion'] or 1)
                
                # Ventana de días de aviso (en modo prueba dev simulado se acepta para permitir visualizar la plantilla)
                if dias_faltantes <= anticipacion or (solo_dev and producto_id_simular and int(r['producto_id']) == int(producto_id_simular)):
                    puesto = idx + 1
                    promo_candidata = q
                    promo_candidata_dia_idx = dia_promo_idx
                    promo_candidata_dias_faltantes = dias_faltantes
                    puesto_promo = puesto
                    break

        if not promo_candidata or not puesto_promo:
            continue

        # En producción verificar si superó los avisos permitidos para hoy (ignorado si forzar=True o solo_dev=True)
        f_ult = r['fecha_ultimo_aviso_promo']
        avisos_hoy = 0 if (not f_ult or str(f_ult)[:10] != str(hoy_date)) else int(r['avisos_promo_hoy'] or 0)
        max_avisos = int(promo_candidata['promo_avisos_por_dia'] or 1)
        if not forzar and not solo_dev and avisos_hoy >= max_avisos:
            continue

        vistos_por_alerta.add(al_id)
        key = (r['negocio_id'], r['bodega'])
        if key not in agrupados:
            agrupados[key] = []

        item_entry = {
            'alerta_id': al_id,
            'producto_id': r['producto_id'],
            'producto_nombre': r['producto_nombre'],
            'stock_actual': float(r['stock_actual']),
            'stock_minimo': float(r['stock_minimo'] or 0),
            'puesto_promo': puesto_promo,
            'precio_promo': float(promo_candidata['precio'] or 0),
            'precio_unit_promo': float(promo_candidata['precio_unitario'] or 0),
            'proveedor': promo_candidata['proveedor_nombre'],
            'proveedor_tel': promo_candidata['proveedor_telefono'],
            'dia_promo': NOMBRES_DIAS[promo_candidata_dia_idx],
            'dias_faltantes': promo_candidata_dias_faltantes,
            'avisos_hoy': avisos_hoy + 1,
            'presentacion': promo_candidata['descripcion_presentacion'] or 'Unidad',
            'unidades_item': float(promo_candidata['unidades_item'] or 1.0)
        }
        if puesto_promo >= 2:
            mejor_reg = quotes[0]
            item_entry['mejor_reg_proveedor'] = mejor_reg['proveedor_nombre']
            item_entry['mejor_reg_precio_unit'] = float(mejor_reg['precio_unitario'] or 0)
            item_entry['mejor_reg_presentacion'] = mejor_reg['descripcion_presentacion'] or 'Unidad'

        agrupados[key].append(item_entry)

    total_enviados = 0
    token = None
    try:
        cfg_tok = conn.execute('SELECT telegram_token FROM "CONFIGURACION_SISTEMA" WHERE id = 1').fetchone()
        if cfg_tok:
            try: token = cfg_tok['telegram_token']
            except: token = cfg_tok[0]
    except Exception:
        pass
    token = token or os.environ.get('TELEGRAM_BOT_TOKEN', '')

    ultimo_msg_enviado = ""
    chat_notificado_dev = None

    for (neg_id, bod_id), items in agrupados.items():
        if not items:
            continue

        chats = set()
        if solo_dev:
            # MODO PRUEBA DESARROLLO: Se envía ÚNICA Y EXCLUSIVAMENTE al celular del desarrollador
            dev_c = str(chat_dev_destino or '').strip()
            if not dev_c:
                try:
                    cfg_c = conn.execute('SELECT telegram_chat_id FROM "CONFIGURACION_SISTEMA" WHERE id = 1').fetchone()
                    if cfg_c and cfg_c['telegram_chat_id']:
                        dev_c = str(cfg_c['telegram_chat_id']).strip()
                except Exception:
                    pass
            dev_c = dev_c or '6055213826'
            chats.add(dev_c)
            chat_notificado_dev = dev_c
        else:
            # MODO PRODUCCIÓN: Sedes, tiendas y administradores del negocio
            cu_chat = conn.execute("SELECT telegram_chat_id, nombre, codigo FROM centros_utilidad WHERE id = %s", (bod_id,)).fetchone()
            if cu_chat and cu_chat['telegram_chat_id']:
                chats.add(str(cu_chat['telegram_chat_id']).strip())

            t_row = conn.execute("SELECT telegram_chat_id, admin_id FROM tiendas WHERE tercero_id = %s", (neg_id,)).fetchone()
            if not t_row:
                t_row = conn.execute("SELECT telegram_chat_id, admin_id FROM restaurantes WHERE tercero_id = %s", (neg_id,)).fetchone()
            if t_row and t_row['telegram_chat_id']:
                chats.add(str(t_row['telegram_chat_id']).strip())
            if t_row and t_row['admin_id']:
                adm_row = conn.execute("SELECT telegram_chat_id FROM terceros WHERE id = %s", (t_row['admin_id'],)).fetchone()
                if adm_row and adm_row['telegram_chat_id']:
                    chats.add(str(adm_row['telegram_chat_id']).strip())

            if not chats:
                try:
                    cfg = conn.execute('SELECT telegram_chat_id FROM "CONFIGURACION_SISTEMA" WHERE id = 1').fetchone()
                    if cfg and cfg['telegram_chat_id']:
                        chats.add(str(cfg['telegram_chat_id']).strip())
                except Exception:
                    pass

        if not chats or not token:
            continue

        neg_nom = "Tu Negocio"
        t_neg = conn.execute("SELECT nombre FROM terceros WHERE id = %s", (neg_id,)).fetchone()
        if t_neg and t_neg['nombre']:
            neg_nom = t_neg['nombre']
        bod_nom = f"Bodega #{bod_id}"
        cu_info = conn.execute("SELECT nombre FROM centros_utilidad WHERE id = %s", (bod_id,)).fetchone()
        if cu_info and cu_info['nombre']:
            bod_nom = cu_info['nombre']

        lineas_items = []
        for it in items:
            if it['dias_faltantes'] == 0:
                tiempo_str = "🔥 <b>¡HOY ES EL DÍA DE DESPACHO!</b>"
            elif it['dias_faltantes'] == 1:
                tiempo_str = f"⏳ <b>Despacha MAÑANA {it['dia_promo'].upper()}</b>"
            else:
                tiempo_str = f"⏳ <b>Faltan {it['dias_faltantes']} días (Despacho el {it['dia_promo']})</b>"

            if it['puesto_promo'] == 1:
                pres_str = f" ({it['presentacion']})" if it['unidades_item'] <= 1.0001 else f" ({it['presentacion']} x {it['unidades_item']:,.0f} und)"
                lineas_items.append(
                    f"• <b>{it['producto_nombre']}</b>\n"
                    f"   Stock: <b>{it['stock_actual']:,.2f}</b> | Mínimo: <b>{it['stock_minimo']:,.2f}</b>\n"
                    f"   🥇 <b>🔥 MEJOR PRECIO — PROMO DESPACHO {it['dia_promo'].upper()}</b>: ${it['precio_promo']:,.2f} con <b>{it['proveedor']}</b>{pres_str} (${it['precio_unit_promo']:,.2f}/u)\n"
                    f"   {tiempo_str} — Pasar pedido a tiempo para asegurar tarifa preferencial."
                )
            else:
                pres_str_promo = f" ({it['presentacion']})" if it['unidades_item'] <= 1.0001 else f" ({it['presentacion']} x {it['unidades_item']:,.0f} und)"
                lineas_items.append(
                    f"• <b>{it['producto_nombre']}</b>\n"
                    f"   Stock: <b>{it['stock_actual']:,.2f}</b> | Mínimo: <b>{it['stock_minimo']:,.2f}</b>\n"
                    f"   🥇 <i>Opción habitual más económica:</i> <b>{it['mejor_reg_proveedor']}</b> (${it['mejor_reg_precio_unit']:,.2f}/u - {it['mejor_reg_presentacion']})\n"
                    f"   🥈 <b>🔥 OPORTUNIDAD PROMO DESPACHO {it['dia_promo'].upper()}</b>: ${it['precio_promo']:,.2f} con <b>{it['proveedor']}</b>{pres_str_promo} (${it['precio_unit_promo']:,.2f}/u)\n"
                    f"   {tiempo_str} — Evaluar según conveniencia de despacho y presentación."
                )

        bloque = "\n\n".join(lineas_items)
        header_dev = "🛠️ <b>[PRUEBA DESARROLLO — NO ENVIADO A USUARIO FINAL]</b>\n👤 <i>Enviado a tu celular personal</i>\n\n" if solo_dev else ""
        msg_promo = (
            f"{header_dev}"
            f"🔔 <b>RECORDATORIO DE COMPRAS EN PROMOCIÓN</b>\n"
            f"🏢 <b>Negocio:</b> {neg_nom}\n"
            f"📍 <b>Sede:</b> {bod_nom}\n\n"
            f"Los siguientes insumos están en nivel crítico y se acerca su ventana de despacho promocional:\n\n"
            f"{bloque}\n\n"
            f"🛒 <i>Ingresa a Compras Sugeridas para emitir la orden al proveedor.</i>"
        )
        ultimo_msg_enviado = msg_promo

        for c_id in chats:
            try:
                req.post(
                    f"https://api.telegram.org/bot{token}/sendMessage",
                    json={'chat_id': c_id, 'text': msg_promo, 'parse_mode': 'HTML'},
                    timeout=5
                )
                total_enviados += 1
            except Exception as _e:
                print(f"[alerta promo] error enviando a {c_id}: {_e}")

        # Solo en producción registramos y consumimos cuotas diarias de avisos
        if not solo_dev:
            for it in items:
                conn.execute("""
                    UPDATE inventario_alertas_agotados
                    SET avisos_promo_hoy = %s, fecha_ultimo_aviso_promo = %s
                    WHERE id = %s
                """, (it['avisos_hoy'], hoy_date, it['alerta_id']))

    if not solo_dev:
        conn.commit()

    return {
        'ok': True,
        'enviados': total_enviados,
        'items_avisados': len(vistos_por_alerta),
        'modo_prueba': solo_dev,
        'destinatario': chat_notificado_dev if solo_dev else None,
        'mensaje': ultimo_msg_enviado
    }


@bp.route('/api/inventario/cron/alertas-promociones')
def api_cron_alertas_promociones():
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        neg_param = request.args.get('negocio_id', type=int)
        forzar = request.args.get('forzar', type=int) == 1
        res = _evaluar_y_despachar_alertas_promociones(conn, neg_param, forzar=forzar)
        return jsonify(res)
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/cotizaciones/probar-alerta-dev', methods=['GET', 'POST'])
def api_cotizaciones_probar_alerta_dev(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    conn = get_db_connection()
    try:
        # Validación estricta: Solo usuarios registrados en la tabla usuarios (usuarios de desarrollo/admin)
        u_row = conn.execute("SELECT id, rol, nombre FROM usuarios WHERE id = %s", (session['usuario_id'],)).fetchone()
        if not u_row:
            return jsonify({'ok': False, 'error': 'Acceso exclusivo para usuarios de desarrollo (tabla usuarios)'}), 403

        data = request.get_json(silent=True) or {}
        prod_id = _int_o_none(data.get('producto_id') or request.args.get('producto_id'))

        cfg = conn.execute('SELECT telegram_chat_id FROM "CONFIGURACION_SISTEMA" WHERE id = 1').fetchone()
        dev_chat = cfg['telegram_chat_id'] if cfg and cfg['telegram_chat_id'] else '6055213826'

        res = _evaluar_y_despachar_alertas_promociones(
            conn,
            negocio_id=negocio_id,
            forzar=True,
            solo_dev=True,
            chat_dev_destino=dev_chat,
            producto_id_simular=prod_id,
            datos_form=data if data else None
        )
        return jsonify(res)
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def _mov_directo(conn, negocio_id, producto_id, cantidad, tipo, motivo,
                 registrado_por, valor_unitario=None, notas=None, bodega=None,
                 referencia_id=None, referencia_tipo=None,
                 tipo_documento=None, documento_numero=None,
                 documento_fecha=None, proveedor_id=None,
                 proveedor_nombre=None, iva_total=None,
                 documento_total=None, iva_pct=None, iva_valor=None,
                 producto_padre_id=None, presentacion_id=None,
                 metodo_pago=None, tipo_documento_id=None, valor_total=None,
                 asiento_inventario_id=None, asiento_contrapartida_id=None):
    """Movimiento directo sobre un producto, sin pasar por tarjeta estándar."""
    signo  = Decimal('1') if tipo == 'entrada' else Decimal('-1')
    cantidad = Decimal(str(cantidad))

    if bodega is None:
        try:
            bodega = session.get('centro_utilidad_id') or 1
        except Exception:
            bodega = 1
    try:
        bodega = int(bodega)
    except Exception:
        bodega = 1

    saldo = conn.execute(
        "SELECT stock, costo_und, valor_existencia FROM saldos_inventario "
        "WHERE negocio_id=%s AND producto_id=%s AND bodega=%s",
        (negocio_id, producto_id, bodega)
    ).fetchone()

    stock_ant   = Decimal(str(saldo['stock']))            if saldo else Decimal('0')
    costo_ant   = Decimal(str(saldo['costo_und']))        if saldo else Decimal('0')
    val_exi_ant = Decimal(str(saldo['valor_existencia'])) if saldo else Decimal('0')

    stock_nuevo = stock_ant + cantidad * signo

    # Garantizar que el costo unitario nunca sea negativo
    if valor_unitario is not None:
        valor_unitario = abs(Decimal(str(valor_unitario)))

    if tipo == 'entrada' and valor_unitario is not None:
        vu = valor_unitario
        if valor_total is not None and valor_total > 0:
            vu = Decimal(str(valor_total)) / cantidad if cantidad > 0 else vu
        costo_nuevo   = (val_exi_ant + cantidad * vu) / stock_nuevo if stock_nuevo > 0 else vu
        val_exi_nuevo = stock_nuevo * costo_nuevo if stock_nuevo > 0 else Decimal('0')
    else:
        costo_nuevo   = costo_ant if stock_nuevo > 0 else Decimal('0')
        val_exi_nuevo = stock_nuevo * costo_nuevo if stock_nuevo > 0 else Decimal('0')

    # Guardar costo de valoración del movimiento (evitando costo cero cuando cae a stock 0)
    costo_registro = costo_nuevo if (tipo == 'entrada' or stock_nuevo > 0) else costo_ant
    if costo_registro < Decimal('0'):
        costo_registro = abs(costo_registro)

    nombre_prod = conn.execute("SELECT nombre FROM productos WHERE id=%s", (producto_id,)).fetchone()

    # Número de documento puro (sin el prefijo del código del tipo).
    # Estándar: tipo_documento_id + numero_documento (alfanumérico) identifica el documento en
    # movimientos_inventario y movimientos_contables. Nada de concatenaciones.
    num_puro = documento_numero
    if documento_numero:
        cod_row = None
        if tipo_documento_id:
            cod_row = conn.execute("SELECT codigo FROM tipos_documento_negocio WHERE id=%s", (tipo_documento_id,)).fetchone()
        cod = (cod_row['codigo'] if cod_row and cod_row['codigo'] else tipo_documento) or ''
        s = str(documento_numero).strip()
        if cod and s.upper().startswith(str(cod).strip().upper() + '-'):
            num_puro = s[len(str(cod).strip()) + 1:].strip()
        elif tipo_documento_id and s.upper().startswith('AJUSTE_INV-'):
            num_puro = s[len('AJUSTE_INV'):].lstrip('-').strip()

    mov_res = conn.execute("""
        INSERT INTO movimientos_inventario
            (negocio_id, producto_id, nombre_producto, tipo, motivo,
             cantidad, stock_anterior, stock_nuevo, registrado_por, notas,
             valor_unitario, valor_total, costo_und, referencia_id, referencia_tipo,
             tipo_documento, documento_numero, numero_documento, documento_fecha, proveedor_id,
             proveedor_nombre, iva_total, documento_total, iva_pct, iva_valor,
             producto_padre_id, presentacion_id, metodo_pago, tipo_documento_id, bodega,
             asiento_inventario_id, asiento_contrapartida_id)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        RETURNING id
    """, (
        negocio_id, producto_id,
        nombre_prod['nombre'] if nombre_prod else '',
        tipo, motivo,
        float(cantidad), float(stock_ant), float(stock_nuevo),
        registrado_por, notas,
        float(valor_unitario) if valor_unitario is not None else (float(costo_registro) if costo_registro is not None else None),
        abs(float(valor_total)) if valor_total is not None else (float(cantidad * (valor_unitario if valor_unitario is not None else costo_registro)) if (valor_unitario is not None or costo_registro is not None) else None),
        float(costo_registro),
        referencia_id, referencia_tipo,
        tipo_documento, num_puro, num_puro, documento_fecha, proveedor_id,
        proveedor_nombre,
        float(iva_total) if iva_total is not None else None,
        float(documento_total) if documento_total is not None else None,
        float(iva_pct) if iva_pct is not None else 0.0,
        float(iva_valor) if iva_valor is not None else 0.0,
        producto_padre_id, presentacion_id, metodo_pago, tipo_documento_id, bodega,
        asiento_inventario_id, asiento_contrapartida_id
    )).fetchone()
    mov_id = mov_res['id'] if mov_res else None

    if mov_id and asiento_inventario_id:
        try:
            conn.execute("UPDATE movimientos_contables SET movimiento_inventario_id = %s WHERE id = %s", (mov_id, asiento_inventario_id))
        except Exception:
            pass
    if mov_id and asiento_contrapartida_id:
        try:
            conn.execute("UPDATE movimientos_contables SET movimiento_inventario_id = %s WHERE id = %s AND movimiento_inventario_id IS NULL", (mov_id, asiento_contrapartida_id))
        except Exception:
            pass

    if saldo:
        conn.execute("""
            UPDATE saldos_inventario
            SET stock=%s, costo_und=%s, valor_existencia=%s, updated_at=NOW()
            WHERE negocio_id=%s AND producto_id=%s AND bodega=%s
        """, (float(stock_nuevo), float(costo_nuevo), float(val_exi_nuevo),
              negocio_id, producto_id, bodega))
    else:
        conn.execute("""
            INSERT INTO saldos_inventario (negocio_id, producto_id, bodega, stock, costo_und, valor_existencia)
            VALUES (%s,%s,%s,%s,%s,%s)
        """, (negocio_id, producto_id, bodega,
              float(stock_nuevo), float(costo_nuevo), float(val_exi_nuevo)))

    # Actualizar también el costo base del producto
    conn.execute("""
        UPDATE productos SET costo=%s WHERE id=%s AND negocio_id=%s
    """, (float(costo_nuevo), producto_id, negocio_id))
    _sync_precio(conn, negocio_id, producto_id)

    # Control y disparo de alertas de stock agotado / reorden
    try:
        _verificar_alerta_stock_agotado(
            conn, negocio_id, producto_id,
            nombre_prod['nombre'] if nombre_prod else '',
            bodega, tipo, motivo,
            num_puro or str(referencia_id or ''),
            stock_ant, stock_nuevo
        )
    except Exception as _e_alerta:
        print(f"[alerta agotado] error verificando alerta producto {producto_id}: {_e_alerta}")

    return mov_id




def _verificar_stock_pedido(conn, negocio_id, items, excluir_componentes=None, bodega=1):
    """
    Verifica si hay stock suficiente en la bodega especificada (por defecto bodega 1) para procesar los items del pedido.
    excluir_componentes: lista de diccionarios/objetos [{'producto_id': ID, 'componente_id': ID}] 
                         que representa las exclusiones de la opción 4.
    bodega: ID del Centro de Utilidad / Bodega a verificar.
    Retorna: lista de diccionarios con los insumos/productos faltantes.
    """
    from decimal import Decimal
    
    required_map = {}
    exclusions_set = {}
    if excluir_componentes:
        for exc in excluir_componentes:
            pid = int(exc.get('producto_id') or 0)
            cid = int(exc.get('componente_id') or 0)
            if pid and cid:
                if pid not in exclusions_set:
                    exclusions_set[pid] = set()
                exclusions_set[pid].add(cid)

    for item in items:
        prod_id = int(item.get('producto_id') or 0)
        cantidad = Decimal(str(item.get('cantidad') or 1))
        
        prod_row = conn.execute("SELECT nombre FROM productos WHERE id = %s AND negocio_id = %s", (prod_id, negocio_id)).fetchone()
        prod_name = prod_row['nombre'] if prod_row else f"Producto #{prod_id}"
        
        componentes = conn.execute(
            "SELECT componente_id, cantidad FROM tarjeta_estandar WHERE producto_id = %s",
            (prod_id,)
        ).fetchall()
        
        if not componentes:
            componentes = [{'componente_id': prod_id, 'cantidad': Decimal('1')}]
            
        item_exclusions = set(int(cid) for cid in (item.get('excluir_componentes_ids') or []) if cid)
        for comp in componentes:
            comp_id = comp['componente_id']
            if comp_id in item_exclusions:
                continue
            if prod_id in exclusions_set and comp_id in exclusions_set[prod_id]:
                continue
                
            qty_needed = Decimal(str(comp['cantidad'])) * cantidad
            
            if comp_id not in required_map:
                required_map[comp_id] = {'requerido': Decimal('0'), 'final_products': []}
            
            required_map[comp_id]['requerido'] += qty_needed
            if not any(fp['id'] == prod_id for fp in required_map[comp_id]['final_products']):
                required_map[comp_id]['final_products'].append({
                    'id': prod_id,
                    'nombre': prod_name if comp_id != prod_id else "Venta Directa"
                })

        for ad in (item.get('adiciones') or []):
            ad_id = int(ad.get('producto_id') or 0)
            ad_cant = Decimal(str(ad.get('cantidad') or 1)) * cantidad
            if not ad_id or ad_cant <= 0:
                continue
            ad_comps = conn.execute(
                "SELECT componente_id, cantidad FROM tarjeta_estandar WHERE producto_id = %s",
                (ad_id,)
            ).fetchall()
            if not ad_comps:
                ad_comps = [{'componente_id': ad_id, 'cantidad': Decimal('1')}]
            ad_name = ad.get('nombre') or f"Adición #{ad_id}"
            for comp in ad_comps:
                cid = comp['componente_id']
                needed = Decimal(str(comp['cantidad'])) * ad_cant
                if cid not in required_map:
                    required_map[cid] = {'requerido': Decimal('0'), 'final_products': []}
                required_map[cid]['requerido'] += needed
                if not any(fp['id'] == ad_id for fp in required_map[cid]['final_products']):
                    required_map[cid]['final_products'].append({
                        'id': ad_id,
                        'nombre': f"Adición ({ad_name})"
                    })

    shortages = []
    for comp_id, info in required_map.items():
        req_qty = info['requerido']
        if req_qty <= 0:
            continue
            
        saldo = conn.execute(
            "SELECT stock FROM saldos_inventario WHERE negocio_id = %s AND producto_id = %s AND bodega = %s",
            (negocio_id, comp_id, bodega or 1)
        ).fetchone()
        
        stock_disp = Decimal(str(saldo['stock'] if saldo else 0.0))
        
        if stock_disp < req_qty:
            comp_row = conn.execute("SELECT nombre, costo FROM productos WHERE id = %s AND negocio_id = %s", (comp_id, negocio_id)).fetchone()
            comp_name = comp_row['nombre'] if comp_row else f"Insumo #{comp_id}"
            
            last_mov = conn.execute("""
                SELECT valor_unitario FROM movimientos_inventario 
                WHERE negocio_id = %s AND producto_id = %s AND tipo = 'entrada' 
                ORDER BY id DESC LIMIT 1
            """, (negocio_id, comp_id)).fetchone()
            
            last_cost = float(last_mov['valor_unitario'] if last_mov and last_mov['valor_unitario'] is not None else (comp_row['costo'] if comp_row and comp_row['costo'] is not None else 0.0))
            
            shortages.append({
                'producto_id': comp_id,
                'nombre': comp_name,
                'requerido': float(req_qty),
                'disponible': float(stock_disp),
                'ultimo_costo': last_cost,
                'es_receta': any(fp['nombre'] != "Venta Directa" for fp in info['final_products']),
                'final_products': info['final_products'],
                'producto_final_nombre': ", ".join(fp['nombre'] for fp in info['final_products'])
            })
            
    return shortages


def _aplicar_tarjeta(conn, negocio_id, producto_id, cantidad, tipo, motivo,
                     registrado_por, valor_unitario=None, notas=None, bodega=None,
                     referencia_id=None, referencia_tipo=None,
                     tipo_documento=None, documento_numero=None,
                     documento_fecha=None, proveedor_id=None,
                     proveedor_nombre=None, iva_total=None,
                     documento_total=None, iva_pct=None, iva_valor=None,
                     presentacion_id=None, metodo_pago=None, tipo_documento_id=None,
                     excluir_componentes_ids=None, valor_total=None):
    """Aplica entrada o salida según tarjeta estándar. Sin tarjeta → 1:1 sobre sí mismo."""
    if bodega is None:
        try:
            bodega = session.get('centro_utilidad_id') or 1
        except Exception:
            bodega = 1
    try:
        bodega = int(bodega)
    except Exception:
        bodega = 1

    componentes = conn.execute(
        "SELECT componente_id, cantidad FROM tarjeta_estandar WHERE producto_id = %s",
        (producto_id,)
    ).fetchall()

    if not componentes:
        componentes = [{'componente_id': producto_id, 'cantidad': Decimal('1')}]

    cantidad = Decimal(str(cantidad))
    excluded_set = set(excluir_componentes_ids or [])

    for comp in componentes:
        comp_id = comp['componente_id']
        if comp_id in excluded_set:
            continue
            
        cant_comp = Decimal(str(comp['cantidad'])) * cantidad
        padre_id = producto_id if comp['componente_id'] != producto_id else None
        pres_id = presentacion_id if comp['componente_id'] == producto_id else None
        _mov_directo(conn, negocio_id, comp['componente_id'], cant_comp, tipo, motivo,
                     registrado_por, valor_unitario, notas, bodega,
                     referencia_id, referencia_tipo, tipo_documento,
                     documento_numero, documento_fecha, proveedor_id,
                     proveedor_nombre, iva_total, documento_total,
                     iva_pct, iva_valor, producto_padre_id=padre_id,
                     presentacion_id=pres_id, metodo_pago=metodo_pago,
                     tipo_documento_id=tipo_documento_id, valor_total=valor_total)


def _es_entrada_retroactiva(documento_fecha, hoy=None):
    """True si la fecha contable del documento es anterior a hoy (Bogotá)."""
    if not documento_fecha:
        return False
    try:
        return documento_fecha < (hoy if hoy is not None else _hoy_bogota())
    except Exception:
        return False


def _tiene_movimientos_posteriores(conn, negocio_id, producto_id, fecha, bodega=None):
    """True si hay movimientos con fecha contable posterior a `fecha` (misma bodega).

    Fecha contable = COALESCE(documento_fecha, created_at::date), igual que el
    orden cronológico del Kardex y del recosteo.
    """
    sql = """
        SELECT COUNT(*) AS total FROM movimientos_inventario
        WHERE negocio_id = %s AND producto_id = %s
          AND COALESCE(documento_fecha, created_at::date) > %s
    """
    params = [negocio_id, producto_id, fecha]
    if bodega is not None:
        try:
            b = int(bodega)
        except Exception:
            b = 1
        if b == 1:
            sql += " AND (bodega = 1 OR bodega IS NULL)"
        else:
            sql += " AND bodega = %s"
            params.append(b)
    try:
        row = conn.execute(sql, tuple(params)).fetchone()
        return (row['total'] if row else 0) > 0
    except Exception:
        return False


def _registrar_entrada_inventario(conn, negocio_id, data, usuario_id):
    from datetime import datetime
    lineas = data.get('lineas', [])
    motivo = data.get('motivo', 'compra')
    notas = _txt(data.get('notes') or data.get('notas'))
    if not lineas:
        return {'ok': False, 'error': 'Debe agregar al menos una linea'}, 400

    # Validación estricta de Sede / Bodega física receptora
    bodega_raw = data.get('bodega') or data.get('centro_utilidad_id')
    if not bodega_raw:
        try:
            bodega_raw = session.get('centro_utilidad_id')
        except Exception:
            bodega_raw = None

    if not bodega_raw or str(bodega_raw).strip().lower() in ('consolidado', 'todas', 'all', 'none', ''):
        return {
            'ok': False,
            'error': 'No es posible registrar una entrada de inventario en la vista Consolidada. Debe seleccionar una sede o bodega física específica (ej. Local Envigado o Sede Principal).'
        }, 400

    try:
        bodega_entrada = int(bodega_raw)
    except (ValueError, TypeError):
        return {'ok': False, 'error': 'Centro de utilidad / bodega de destino inválida.'}, 400

    cu_check = conn.execute("""
        SELECT id, nombre, codigo 
        FROM centros_utilidad 
        WHERE id = %s AND negocio_id = %s AND activo = TRUE
    """, (bodega_entrada, negocio_id)).fetchone()
    if not cu_check:
        return {
            'ok': False,
            'error': f'El centro de utilidad seleccionado (ID {bodega_entrada}) no existe o no pertenece a este negocio.'
        }, 400

    metodo_pago = (_txt(data.get('metodo_pago')) or 'efectivo').lower()

    # Resolve document type ID
    tipo_doc_id = _int_o_none(data.get('tipo_documento_id') or data.get('tipo_documento'))
    if not tipo_doc_id:
        tipo_str = (_txt(data.get('tipo_documento') or data.get('tipo_documento_id')) or 'otro').strip()
        td_row = conn.execute("""
            SELECT id FROM tipos_documento_negocio
            WHERE negocio_id = %s AND (UPPER(nombre) = %s OR UPPER(codigo) = %s)
            LIMIT 1
        """, (negocio_id, tipo_str.upper(), tipo_str.upper())).fetchone()
        if td_row:
            tipo_doc_id = td_row['id']

    td = None
    if tipo_doc_id:
        td = conn.execute("""
            SELECT id, nombre, es_interno 
            FROM tipos_documento_negocio
            WHERE negocio_id = %s AND id = %s
        """, (negocio_id, tipo_doc_id)).fetchone()

    es_interno = td['es_interno'] if (td and td['es_interno'] is not None) else True
    tipo_documento = td['nombre'] if td else 'OTRO'
    documento_numero = (_txt(data.get('documento_numero') or data.get('numero_documento')) or '').strip().upper()
    es_modificacion = bool(data.get('es_modificacion', False))

    if not es_modificacion:
        res_num, es_interno_actual = obtener_siguiente_consecutivo(conn, negocio_id, tipo_doc_id or tipo_documento)
        if es_interno:
            if res_num:
                documento_numero = res_num
            else:
                documento_numero = f"ENT-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        else:
            # Documento Externo: Número es obligatorio
            if not documento_numero:
                return {'ok': False, 'error': f'El número de documento es obligatorio para el tipo de documento externo {tipo_documento}.'}, 400
    else:
        if not documento_numero:
            return {'ok': False, 'error': 'El número de documento es requerido para realizar la modificación.'}, 400

    fecha_recibida = data.get('documento_fecha') or data.get('fecha_documento')
    documento_fecha = _fecha_o_none(fecha_recibida)
    if fecha_recibida and not documento_fecha:
        return {'ok': False, 'error': 'La fecha del documento no es válida.'}, 400
    if documento_fecha and documento_fecha > _hoy_bogota():
        return {'ok': False, 'error': f'La fecha del documento ({documento_fecha}) no puede ser futura respecto a hoy ({_hoy_bogota()}).'}, 400
    if documento_fecha:
        try:
            _verificar_periodo_cerrado(conn, negocio_id, documento_fecha)
        except Exception as exc:
            return {'ok': False, 'error': str(exc)}, 400
    proveedor_id = _int_o_none(data.get('proveedor_id') or data.get('tercero_id'))
    proveedor_nombre = _txt(data.get('proveedor_nombre'))
    subtotal_compra = Decimal('0')
    iva_total = Decimal('0')
    advertencias = []

    # Strict validation: provider ID is required and must exist
    if not proveedor_id:
        return {'ok': False, 'error': 'Debe seleccionar un proveedor de la lista o crearlo antes de continuar'}, 400

    prov = conn.execute(
        "SELECT nombre FROM terceros WHERE id = %s",
        (proveedor_id,)
    ).fetchone()
    if not prov:
        return {'ok': False, 'error': 'Proveedor no encontrado'}, 400
    proveedor_nombre = prov['nombre']
    # Validation check: if it is external, check for duplicates and prevent registration
    if not es_interno and tipo_doc_id and documento_numero and proveedor_id:
        num_variants = resolver_variantes_numero(documento_numero)
        
        tipo_names = [tipo_documento.lower()]
        if tipo_doc_id == 1:
            tipo_names.extend(['factura de proveedor', 'factura proveedor', 'factura', 'compra'])
        elif tipo_doc_id == 3:
            tipo_names.extend(['ajuste de inventario', 'ajuste entrada', 'ajuste'])

        existing_movs = conn.execute("""
            SELECT id, producto_id FROM movimientos_inventario
            WHERE negocio_id = %s AND tipo = 'entrada' 
              AND (
                  (tipo_documento_id IS NOT NULL AND tipo_documento_id = %s)
                  OR (tipo_documento_id IS NULL AND LOWER(COALESCE(tipo_documento, '')) IN %s)
                  OR %s IS NULL
              )
              AND (LOWER(documento_numero) IN %s OR LOWER(COALESCE(numero_documento, '')) IN %s)
              AND proveedor_id = %s
        """, (negocio_id, tipo_doc_id, tuple(tipo_names), tipo_doc_id, tuple(v.lower() for v in num_variants), tuple(v.lower() for v in num_variants), proveedor_id)).fetchall()
        
        existing_saldo = conn.execute("""
            SELECT 1 FROM saldo_por_documentos
            WHERE negocio_id = %s 
              AND tercero_id = %s 
              AND (
                  (tipo_documento_id IS NOT NULL AND tipo_documento_id = %s)
                  OR (LOWER(COALESCE(tipo_documento, '')) IN %s)
                  OR %s IS NULL
              )
              AND LOWER(numero_documento) IN %s
            LIMIT 1
        """, (negocio_id, proveedor_id, tipo_doc_id, tuple(tipo_names), tipo_doc_id, tuple(v.lower() for v in num_variants))).fetchone()
        
        if existing_movs or existing_saldo:
            if es_modificacion:
                # ── VOID/DELETE PREVIOUS ENTRIES BEFORE REGISTERING ──
                prod_ids_to_recost = list({m['producto_id'] for m in existing_movs})
                mov_ids = [m['id'] for m in existing_movs]
                
                # 1. Delete inventory movements (strictly for this provider and document)
                if mov_ids:
                    placeholders = ','.join(['%s'] * len(mov_ids))
                    conn.execute(f"DELETE FROM movimientos_inventario WHERE id IN ({placeholders})", tuple(mov_ids))
                    
                # 2. Delete pending balance record (strictly for this provider)
                conn.execute("""
                    DELETE FROM saldo_por_documentos
                    WHERE negocio_id = %s 
                      AND tercero_id = %s 
                      AND (
                          (tipo_documento_id IS NOT NULL AND tipo_documento_id = %s)
                          OR (LOWER(COALESCE(tipo_documento, '')) IN %s)
                          OR %s IS NULL
                      )
                      AND LOWER(numero_documento) IN %s
                """, (negocio_id, proveedor_id, tipo_doc_id, tuple(tipo_names), tipo_doc_id, tuple(v.lower() for v in num_variants)))
                
                # 3. Delete cotizaciones (strictly for this provider)
                conn.execute("""
                    DELETE FROM cotizaciones_compras
                    WHERE negocio_id = %s 
                      AND tercero_id = %s 
                      AND numero_cotizacion IN %s 
                      AND origen = 'compra'
                """, (negocio_id, proveedor_id, tuple(num_variants)))
                
                # 4. Delete accounting vouchers (strictly for this provider)
                origen_ids = [f"{tipo_documento}:{v}" for v in num_variants]
                if tipo_doc_id == 1:
                    for name in ['Factura de Proveedor', 'Factura Proveedor', 'Factura', 'FACTURA']:
                        for v in num_variants:
                            origen_ids.append(f"{name}:{v}")
                
                # Delete directly from movimientos_contables strictly for this provider
                conn.execute("""
                    DELETE FROM movimientos_contables
                    WHERE negocio_id = %s 
                      AND tercero_id = %s 
                      AND (
                          (origen_tipo IS NOT NULL AND LOWER(origen_id) IN %s)
                          OR (tipo_documento_id = %s AND numero_documento IN %s)
                          OR (numero_documento IN %s)
                      )
                """, (negocio_id, proveedor_id, tuple(o.lower() for o in origen_ids), tipo_doc_id, tuple(num_variants), tuple(num_variants)))
                
                # Save products to recostear at the end
                data['_prod_ids_to_recost'] = prod_ids_to_recost
            else:
                return {'ok': False, 'error': f'El documento {tipo_documento} N° {documento_numero} ya está registrado para este proveedor.'}, 400
    # Primer ciclo: validación y cálculo de subtotales e IVA acumulado
    lineas_procesadas = []
    for ln in lineas:
        prod_id = int(ln['producto_id'])
        prod = conn.execute(
            "SELECT nombre FROM productos WHERE id=%s AND negocio_id=%s",
            (prod_id, negocio_id)
        ).fetchone()
        if not prod:
            return {'ok': False, 'error': f'Producto {prod_id} no pertenece al negocio'}, 400
        if _es_ensamble(conn, prod_id):
            comps = _componentes_de(conn, prod_id)
            nombres = ', '.join(f"{c['nombre']} x{c['cantidad']}" for c in comps)
            return {
                'ok': False,
                'error': f'"{prod["nombre"]}" es un ensamble - no se puede comprar directamente. '
                         f'Compre sus componentes: {nombres}'
            }, 400

        pres_id = _int_o_none(ln.get('presentacion_id'))
        pres_nombre = _txt(ln.get('presentacion_nombre') or ln.get('presentacion') or ln.get('descripcion_presentacion'))
        try:
            pres_equiv = Decimal(str(ln.get('presentacion_equivalencia') or ln.get('unidades_item') or 1.0))
        except Exception:
            pres_equiv = Decimal('1.0')

        if not pres_id and pres_nombre:
            existente_pres = conn.execute("""
                SELECT id FROM presentaciones
                WHERE LOWER(nombre) = LOWER(%s) AND equivalencia = %s
                LIMIT 1
            """, (pres_nombre, float(pres_equiv))).fetchone()
            if existente_pres:
                pres_id = existente_pres['id']
            else:
                row_pres = conn.execute("""
                    INSERT INTO presentaciones (nombre, equivalencia)
                    VALUES (%s, %s)
                    RETURNING id
                """, (pres_nombre, float(pres_equiv))).fetchone()
                pres_id = row_pres['id']

        if not pres_id:
            existente_default = conn.execute("""
                SELECT id FROM presentaciones
                WHERE LOWER(nombre) = 'unidad' AND equivalencia = 1.0
                LIMIT 1
            """, ()).fetchone()
            if existente_default:
                pres_id = existente_default['id']
                pres_nombre = 'Unidad'
                pres_equiv = Decimal('1.0')
            else:
                row_pres = conn.execute("""
                    INSERT INTO presentaciones (nombre, equivalencia)
                    VALUES ('Unidad', 1.0)
                    RETURNING id
                """).fetchone()
                pres_id = row_pres['id']
                pres_nombre = 'Unidad'
                pres_equiv = Decimal('1.0')
        else:
            r_p = conn.execute("SELECT nombre, equivalencia FROM presentaciones WHERE id=%s", (pres_id,)).fetchone()
            if r_p:
                pres_nombre = r_p['nombre']
                pres_equiv = Decimal(str(r_p['equivalencia']))

        cant = _dec(ln.get('cantidad'))
        vu = _dec(ln.get('valor_unitario'))
        vt = _dec(ln.get('valor_total')) if ln.get('valor_total') is not None else None
        iva_pct = _dec(ln.get('iva_pct') or '0')

        if vt is not None and vt > 0:
            line_subtotal = vt
        else:
            line_subtotal = cant * vu
        line_iva_val = line_subtotal * (iva_pct / Decimal('100'))

        subtotal_compra += line_subtotal
        iva_total += line_iva_val

        lineas_procesadas.append({
            'producto_id': prod_id,
            'cantidad': cant,
            'valor_unitario': vu,
            'valor_total': line_subtotal,
            'iva_pct': iva_pct,
            'iva_valor': line_iva_val,
            'presentacion_id': pres_id,
            'presentacion_nombre': pres_nombre,
            'presentacion_equivalencia': pres_equiv
        })

    documento_total = subtotal_compra + iva_total

    for _ln in lineas_procesadas:
        _h = _auditar_linea_costo(conn, negocio_id, _ln.get('producto_id'), _ln.get('cantidad'), _ln.get('valor_total'))
        if _h:
            advertencias.append(
                f"Posible error de digitaci\u00f3n (prod #{_ln.get('producto_id')}): "
                f"{float(_ln.get('cantidad') or 0):,.0f} uds por ${float(_ln.get('valor_total') or 0):,.0f} \u2014 "
                f"el total corresponde a ~{_h['cantidad_sugerida']} uds (ref ${float(_h['ref_sana']):,.2f} c/u)."
            )

    # Segundo ciclo: registrar movimientos
    for ln in lineas_procesadas:
        _aplicar_tarjeta(
            conn, negocio_id,
            producto_id=ln['producto_id'],
            cantidad=float(ln['cantidad']),
            tipo='entrada',
            motivo=motivo,
            registrado_por=usuario_id,
            valor_unitario=float(ln['valor_unitario']) if ln['valor_unitario'] else None,
            notas=notas,
            bodega=bodega_entrada,
            referencia_id=data.get('referencia_id'),
            referencia_tipo=data.get('referencia_tipo'),
            tipo_documento=tipo_documento,
            documento_numero=documento_numero,
            documento_fecha=documento_fecha,
            proveedor_id=proveedor_id,
            proveedor_nombre=proveedor_nombre,
            iva_total=iva_total,
            documento_total=documento_total,
            iva_pct=ln['iva_pct'],
            iva_valor=ln['iva_valor'],
            presentacion_id=ln['presentacion_id'],
            metodo_pago=metodo_pago,
            tipo_documento_id=tipo_doc_id,
            valor_total=ln['valor_total']
        )

        # Feed/update quote (cotizacion) from this entry if it's a purchase/external entry and has a price
        if (motivo in ('compra', 'entrada') or not es_interno) and proveedor_id and ln['valor_unitario'] and float(ln['valor_unitario']) > 0:
            from datetime import timedelta
            vu = float(ln['valor_unitario'])
            f_cot = documento_fecha or date.today()
            f_vence = f_cot + timedelta(days=180)
            
            pres_id = ln['presentacion_id']
            pres_nombre = ln['presentacion_nombre']
            pres_equiv = float(ln['presentacion_equivalencia'])
            precio_cot = round(vu * pres_equiv, 4)
            
            # Check if a quote exists for this product, provider, and presentation
            cot_row = conn.execute("""
                SELECT id FROM cotizaciones_compras
                WHERE negocio_id = %s AND tercero_id = %s AND item_id = %s AND presentacion_id = %s
                LIMIT 1
            """, (negocio_id, proveedor_id, ln['producto_id'], pres_id)).fetchone()
            
            if cot_row:
                conn.execute("""
                    UPDATE cotizaciones_compras
                    SET numero_cotizacion = %s, fecha_cotizacion = %s, fecha_vencimiento = %s,
                        precio = %s, unidades_item = %s, descripcion_presentacion = %s,
                        validada_proveedor = TRUE, updated_at = NOW()
                    WHERE id = %s
                """, (documento_numero, f_cot, f_vence, precio_cot, pres_equiv, pres_nombre, cot_row['id']))
            else:
                conn.execute("""
                    INSERT INTO cotizaciones_compras
                        (negocio_id, numero_cotizacion, tercero_id, item_id, fecha_cotizacion,
                         fecha_vencimiento, descripcion_presentacion, unidades_item, precio,
                         origen, validada_proveedor, updated_at, presentacion_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'compra', TRUE, NOW(), %s)
                """, (negocio_id, documento_numero, proveedor_id, ln['producto_id'], f_cot, f_vence, pres_nombre, pres_equiv, precio_cot, pres_id))

        # Guardar / Actualizar memoria de aprendizaje de mapeo del proveedor (proveedores_productos_alias)
        txt_ocr = _txt(ln.get('texto_ocr') or ln.get('texto_detectado'))
        cod_ocr = _txt(ln.get('codigo_ocr') or ln.get('codigo_detectado') or ln.get('barcode'))
        if txt_ocr and len(txt_ocr) >= 2 and proveedor_id:
            try:
                conn.execute("""
                    INSERT INTO proveedores_productos_alias 
                        (negocio_id, proveedor_id, texto_origen, codigo_origen, producto_id, presentacion_id, veces_usado, updated_at)
                    VALUES 
                        (%s, %s, %s, %s, %s, %s, 1, NOW())
                    ON CONFLICT (negocio_id, COALESCE(proveedor_id, 0), UPPER(TRIM(texto_origen)))
                    DO UPDATE SET 
                        producto_id = EXCLUDED.producto_id,
                        presentacion_id = COALESCE(EXCLUDED.presentacion_id, proveedores_productos_alias.presentacion_id),
                        codigo_origen = COALESCE(EXCLUDED.codigo_origen, proveedores_productos_alias.codigo_origen),
                        veces_usado = proveedores_productos_alias.veces_usado + 1,
                        updated_at = NOW()
                """, (negocio_id, proveedor_id, txt_ocr.strip(), cod_ocr.strip() if cod_ocr else None, ln['producto_id'], ln.get('presentacion_id')))
            except Exception as ex_alias:
                print("Aviso al registrar alias de producto:", ex_alias)

    if _asiento_auto:
        try:
            if documento_total > 0:
                _asiento_auto(conn, negocio_id, tipo_doc_id or tipo_documento,
                              {'subtotal_compra': float(subtotal_compra),
                               'iva_compra': float(iva_total),
                               'total_compra': float(documento_total)},
                              registrado_por=usuario_id,
                              fecha=documento_fecha,
                              descripcion_override=f"{tipo_documento} N° {documento_numero}",
                              origen_tipo='inventario_entrada',
                              origen_id=f"{tipo_documento}:{documento_numero}",
                              metodo_pago=metodo_pago,
                              tercero_id=proveedor_id,
                              tipo_documento_fisico=tipo_documento,
                              documento_numero_fisico=documento_numero,
                              centro_utilidad_id=bodega_entrada)
        except Exception as _e:
            raise _e

    # Procesar líneas de gastos operativos / costos comerciales asignados desde la factura
    lineas_gastos = data.get('lineas_gastos', [])
    for lg in lineas_gastos:
        cta_id = _int_o_none(lg.get('cuenta_id'))
        monto_g = Decimal(str(lg.get('valor') or lg.get('total') or 0))
        concepto_g = _txt(lg.get('concepto') or lg.get('texto_ocr') or 'Gasto operativo factura')
        if cta_id and monto_g > 0:
            cta_row = conn.execute("SELECT codigo, nombre FROM cuentas_puc WHERE id = %s", (cta_id,)).fetchone()
            if cta_row:
                cta_cod = cta_row['codigo']
                try:
                    conn.execute("""
                        INSERT INTO movimientos_contables
                            (negocio_id, cuenta_id, cuenta, concepto, tipo, monto,
                             registrado_por, tercero_id, tipo_documento_id, numero_documento, fecha,
                             tipo_documento, origen_tipo, origen_id, centro_utilidad_id)
                        VALUES
                            (%s, %s, %s, %s, 'debito', %s, %s, %s, %s, %s, %s, %s, 'inventario_gasto', %s, %s)
                    """, (negocio_id, cta_id, cta_cod, f"{concepto_g} (Factura {documento_numero})",
                          monto_g, usuario_id, proveedor_id, tipo_doc_id, documento_numero, documento_fecha,
                          tipo_documento, f"{tipo_documento}:{documento_numero}", bodega_entrada))
                except Exception as ex_mc:
                    print("Aviso al asentar gasto de factura:", ex_mc)

        txt_ocr_gasto = _txt(lg.get('texto_ocr') or lg.get('concepto'))
        if txt_ocr_gasto and len(txt_ocr_gasto) >= 2 and proveedor_id and cta_id:
            try:
                conn.execute("""
                    INSERT INTO proveedores_productos_alias
                        (negocio_id, proveedor_id, texto_origen, tipo_destino, cuenta_id, veces_usado, updated_at)
                    VALUES
                        (%s, %s, %s, 'gasto', %s, 1, NOW())
                    ON CONFLICT (negocio_id, COALESCE(proveedor_id, 0), UPPER(TRIM(texto_origen)))
                    DO UPDATE SET
                        tipo_destino = 'gasto',
                        cuenta_id = EXCLUDED.cuenta_id,
                        producto_id = NULL,
                        presentacion_id = NULL,
                        veces_usado = proveedores_productos_alias.veces_usado + 1,
                        updated_at = NOW()
                """, (negocio_id, proveedor_id, txt_ocr_gasto.strip(), cta_id))
            except Exception as ex_ag:
                print("Aviso al guardar alias gasto:", ex_ag)

    descartados_rec = data.get('descartados_recordar', [])
    for d_rec in descartados_rec:
        txt_d = _txt(d_rec.get('texto_ocr') or d_rec.get('concepto'))
        if txt_d and len(txt_d) >= 2 and proveedor_id:
            try:
                conn.execute("""
                    INSERT INTO proveedores_productos_alias
                        (negocio_id, proveedor_id, texto_origen, tipo_destino, veces_usado, updated_at)
                    VALUES
                        (%s, %s, %s, 'descartar', 1, NOW())
                    ON CONFLICT (negocio_id, COALESCE(proveedor_id, 0), UPPER(TRIM(texto_origen)))
                    DO UPDATE SET
                        tipo_destino = 'descartar',
                        cuenta_id = NULL,
                        producto_id = NULL,
                        presentacion_id = NULL,
                        veces_usado = proveedores_productos_alias.veces_usado + 1,
                        updated_at = NOW()
                """, (negocio_id, proveedor_id, txt_d.strip()))
            except Exception:
                pass

    # Recosteo con el motor único (_recostear_producto):
    # - modificación: siempre (el documento se eliminó y re-registró)
    # - entrada nueva retroactiva (fecha < hoy) con posteriores: también
    prods_to_recost = set()
    if es_modificacion:
        prods_to_recost = set(data.get('_prod_ids_to_recost', []))
        for ln in lineas_procesadas:
            prods_to_recost.add(ln['producto_id'])
    elif _es_entrada_retroactiva(documento_fecha):
        for ln in lineas_procesadas:
            try:
                if _tiene_movimientos_posteriores(conn, negocio_id, ln['producto_id'], documento_fecha, bodega_entrada):
                    prods_to_recost.add(ln['producto_id'])
            except Exception:
                pass
    recosteo_auto = []
    for _pid in sorted(prods_to_recost if not es_modificacion else []):
        res_p = _recostear_producto(conn, negocio_id, _pid, origen='entrada_retroactiva', doc_tipo=tipo_documento, doc_num=documento_numero)
        recosteo_auto.append({
            'producto_id': _pid,
            'producto_nombre': res_p.get('producto_nombre'),
            'movimientos_procesados': res_p.get('movimientos_procesados', 0),
            'movimientos_ajustados': res_p.get('movimientos_ajustados', 0),
            'stock_final': res_p.get('stock_final'),
            'costo_final': res_p.get('costo_final'),
            'costo_anterior': res_p.get('costo_anterior'),
            'valor_existencia': res_p.get('valor_existencia'),
            'asientos_14_ajustados': res_p.get('asientos_14_ajustados', 0),
            'asientos_cp_ajustados': res_p.get('asientos_cp_ajustados', 0),
            'pedidos_ajustados': res_p.get('pedidos_ajustados', 0),
            'afectados': _productos_padre(conn, negocio_id, _pid),
        })
    for _pid in sorted(prods_to_recost if es_modificacion else []):
        res_p = _recostear_producto(conn, negocio_id, _pid, origen='entrada_modificacion', doc_tipo=tipo_documento, doc_num=documento_numero)
        if res_p:
            recosteo_auto.append({
                'producto_id': _pid,
                'producto_nombre': res_p.get('producto_nombre'),
                'movimientos_procesados': res_p.get('movimientos_procesados', 0),
                'movimientos_ajustados': res_p.get('movimientos_ajustados', 0),
                'stock_final': res_p.get('stock_final'),
                'costo_final': res_p.get('costo_final'),
                'costo_anterior': res_p.get('costo_anterior'),
                'valor_existencia': res_p.get('valor_existencia'),
                'asientos_14_ajustados': res_p.get('asientos_14_ajustados', 0),
                'asientos_cp_ajustados': res_p.get('asientos_cp_ajustados', 0),
                'pedidos_ajustados': res_p.get('pedidos_ajustados', 0),
                'afectados': _productos_padre(conn, negocio_id, _pid),
            })
    if recosteo_auto:
        tot_aj = sum(r['movimientos_ajustados'] for r in recosteo_auto)
        if es_modificacion:
            advertencias.append(
                f"Modificación {tipo_documento} {documento_numero}: recosteo automático en "
                f"{len(recosteo_auto)} producto(s), {tot_aj} movimiento(s) revalorizado(s)."
            )
        else:
            advertencias.append(
                f"Entrada retroactiva ({documento_fecha.isoformat()}): recosteo automático en "
                f"{len(recosteo_auto)} producto(s), {tot_aj} movimiento(s) revalorizado(s)."
            )

    return {
        'ok': True,
        'advertencias': advertencias,
        'recosteo_automatico': recosteo_auto,
        'lineas': len(lineas),
        'subtotal_compra': float(subtotal_compra),
        'iva_compra': float(iva_total),
        'total_compra': float(documento_total),
    }, 200


# ── Productos ──────────────────────────────────────────────────────────────────

@bp.route('/api/inventario/producto', methods=['POST'])
def api_inventario_producto_crear():
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    negocio_id = data.get('negocio_id')
    nombre     = (data.get('nombre') or '').strip()
    if not negocio_id or not nombre:
        return jsonify({'ok': False, 'error': 'negocio_id y nombre requeridos'}), 400
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        _contexto, error = _validar_negocio_json(conn, int(negocio_id))
        if error:
            return error

        dup = conn.execute(
            "SELECT id FROM productos WHERE negocio_id = %s AND LOWER(TRIM(nombre)) = LOWER(TRIM(%s)) LIMIT 1",
            (int(negocio_id), nombre)
        ).fetchone()
        if dup:
            return jsonify({'ok': False, 'error': f'Ya existe un producto con el nombre "{nombre}" en este negocio. Los nombres de productos deben ser únicos.'}), 400

        dias_min = data.get('dias_min_stock')
        dias_min = int(dias_min) if (dias_min is not None and str(dias_min).strip() != '') else None
        dias_max = data.get('dias_max_stock')
        dias_max = int(dias_max) if (dias_max is not None and str(dias_max).strip() != '') else None
        peso_variable = bool(data.get('peso_variable', False))
        tol_peso = float(data.get('tolerancia_peso_pct') or 10.0)
        unidad_medida_id = _int_o_none(data.get('unidad_medida_id'))
        unidad_visual_id = _int_o_none(data.get('unidad_visual_id'))

        tol_costo = float(data.get('tolerancia_costo_pct') or 15.0)

        row = conn.execute("""
            INSERT INTO productos (negocio_id, nombre, categoria, precio, costo,
                                   descripcion, codigo_barra, iva_pct, orden,
                                   dias_min_stock, dias_max_stock,
                                   peso_variable, tolerancia_peso_pct,
                                   unidad_medida_id, unidad_visual_id,
                                   tolerancia_costo_pct)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id
        """, (
            negocio_id, nombre,
            data.get('categoria') or None,
            float(data.get('precio') or 0),
            float(data.get('costo') or 0),
            data.get('descripcion') or None,
            data.get('codigo_barra') or None,
            float(data.get('iva_pct') or 0),
            int(data.get('orden') or 0),
            dias_min, dias_max,
            peso_variable, tol_peso,
            unidad_medida_id, unidad_visual_id,
            tol_costo
        )).fetchone()
        _sync_precio(conn, int(negocio_id), row[0])
        conn.commit()
        grupo_auto = None
        try:
            grupo_auto = _aplicar_politica_categoria(conn, int(negocio_id), data.get('categoria'))
            conn.commit()
        except Exception as _e:
            try: conn.rollback()
            except Exception: pass
            grupo_auto = {'ok': True, 'advertencias': [f"No se pudo autocrear el grupo: {_e}"]}
        return jsonify({'ok': True, 'id': row[0], 'grupo_auto': grupo_auto})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/producto/<int:producto_id>', methods=['DELETE'])
def api_inventario_producto_eliminar(producto_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        negocio_id = _negocio_id_de_producto(conn, producto_id)
        if not negocio_id:
            return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404

        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error

        # Check 1: Movimientos de inventario
        mov_cnt = conn.execute(
            "SELECT COUNT(*) FROM movimientos_inventario WHERE producto_id = %s",
            (producto_id,)
        ).fetchone()[0]
        if mov_cnt > 0:
            return jsonify({
                'ok': False,
                'error': f'No se puede eliminar el producto porque registra {mov_cnt} movimiento(s) de inventario.'
            }), 400

        # Check 2: Tarjeta estándar propia (receta configurada)
        receta_cnt = conn.execute(
            "SELECT COUNT(*) FROM tarjeta_estandar WHERE producto_id = %s",
            (producto_id,)
        ).fetchone()[0]
        if receta_cnt > 0:
            return jsonify({
                'ok': False,
                'error': 'No se puede eliminar el producto porque tiene una tarjeta estándar (receta) configurada. Elimine la receta primero.'
            }), 400

        # Check 3: Componente en tarjeta estándar de otros productos
        comp_rows = conn.execute("""
            SELECT DISTINCT p.nombre 
            FROM tarjeta_estandar te
            JOIN productos p ON te.producto_id = p.id
            WHERE te.componente_id = %s
        """, (producto_id,)).fetchall()
        if comp_rows:
            nombres = ", ".join([r['nombre'] for r in comp_rows])
            return jsonify({
                'ok': False,
                'error': f'No se puede eliminar el producto porque se utiliza como ingrediente en las recetas de: {nombres}. Retíralo de esas recetas antes de borrar el producto.'
            }), 400

        # Check 4: Historial de ventas / pedidos
        ventas_r = conn.execute(
            "SELECT COUNT(*) FROM pedido_items WHERE producto_id = %s",
            (producto_id,)
        ).fetchone()[0]
        ventas_t = conn.execute(
            "SELECT COUNT(*) FROM items_pedido_tienda WHERE producto_id = %s",
            (producto_id,)
        ).fetchone()[0]
        total_ventas = ventas_r + ventas_t
        if total_ventas > 0:
            return jsonify({
                'ok': False,
                'error': f'No se puede eliminar el producto porque registra un historial de {total_ventas} venta(s)/pedido(s).'
            }), 400

        # Check 5: Cotizaciones de compras
        cot_compras_cnt = conn.execute(
            "SELECT COUNT(*) FROM cotizaciones_compras WHERE item_id = %s",
            (producto_id,)
        ).fetchone()[0]
        if cot_compras_cnt > 0:
            return jsonify({
                'ok': False,
                'error': f'No se puede eliminar el producto porque tiene {cot_compras_cnt} cotización(es) de compra registrada(s). Por favor, elimina primero las cotizaciones correspondientes en la pestaña "Compras y agotados" antes de intentar borrar este producto.'
            }), 400

        # Check 6: Cotizaciones de tienda (ventas/POS)
        cot_tienda_cnt = conn.execute(
            "SELECT COUNT(*) FROM cotizacion_items_tienda WHERE producto_id = %s",
            (producto_id,)
        ).fetchone()[0]
        if cot_tienda_cnt > 0:
            return jsonify({
                'ok': False,
                'error': f'No se puede eliminar el producto porque está referenciado en {cot_tienda_cnt} cotización(es) de la tienda. Debes eliminar primero dichas cotizaciones de venta.'
            }), 400

        # Check 7: Fichas solares (módulo Home Solar)
        ficha_cnt = conn.execute(
            "SELECT COUNT(*) FROM producto_fichas_solares WHERE producto_id = %s",
            (producto_id,)
        ).fetchone()[0]
        if ficha_cnt > 0:
            return jsonify({
                'ok': False,
                'error': 'No se puede eliminar el producto porque tiene una ficha solar activa vinculada. Elimina la ficha solar primero.'
            }), 400

        # Check 8: Vinculado como producto obtenido en producción
        parent_cnt = conn.execute(
            "SELECT COUNT(*) FROM movimientos_inventario WHERE producto_padre_id = %s",
            (producto_id,)
        ).fetchone()[0]
        if parent_cnt > 0:
            return jsonify({
                'ok': False,
                'error': f'No se puede eliminar el producto porque figura como el producto obtenido en {parent_cnt} producción(es) del historial.'
            }), 400

        # All checks passed! Delete product dependent sub-records and product
        conn.execute("DELETE FROM precios WHERE producto_id = %s", (producto_id,))
        conn.execute("DELETE FROM inventario_distribuido_estado WHERE producto_id = %s", (producto_id,))
        conn.execute("DELETE FROM saldos_inventario WHERE producto_id = %s", (producto_id,))
        conn.execute("DELETE FROM producto_atributos WHERE producto_id = %s", (producto_id,))
        conn.execute("DELETE FROM producto_variantes WHERE producto_id = %s", (producto_id,))
        conn.execute("DELETE FROM producto_imagenes WHERE producto_id = %s", (producto_id,))
        conn.execute("DELETE FROM productos WHERE id = %s AND negocio_id = %s", (producto_id, negocio_id))
        conn.commit()

        return jsonify({'ok': True, 'mensaje': 'Producto eliminado correctamente'})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/productos')
def api_inventario_productos(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        solo_venta = request.args.get('solo_venta') == '1'
        extra_where = " AND p.disponible = TRUE AND p.precio > 0" if solo_venta else ""

        bodega_param = request.args.get('bodega')
        if not bodega_param:
            bodega_param = session.get('centro_utilidad_id') or 1
            
        sql_costo_fallback = """
            COALESCE(
                NULLIF(s.costo_und, 0),
                NULLIF(p.costo, 0),
                (
                    SELECT COALESCE(NULLIF(m.costo_und, 0), NULLIF(m.valor_unitario, 0))
                    FROM movimientos_inventario m
                    WHERE m.negocio_id = p.negocio_id AND m.producto_id = p.id
                      AND (m.costo_und > 0 OR m.valor_unitario > 0)
                    ORDER BY COALESCE(m.documento_fecha, m.created_at::date) DESC, m.id DESC
                    LIMIT 1
                ),
                (
                    SELECT CASE WHEN c.unidades_item > 0 THEN c.precio / c.unidades_item ELSE c.precio END
                    FROM cotizaciones_compras c
                    WHERE c.negocio_id = p.negocio_id AND c.item_id = p.id
                      AND c.precio > 0
                    ORDER BY COALESCE(c.fecha_cotizacion, c.created_at::date) DESC, c.id DESC
                    LIMIT 1
                ),
                0
            )
        """
        sql_costo_origen = """
            CASE
                WHEN COALESCE(s.costo_und, 0) > 0 OR COALESCE(p.costo, 0) > 0 THEN 'actual'
                WHEN (
                    SELECT 1 FROM movimientos_inventario m
                    WHERE m.negocio_id = p.negocio_id AND m.producto_id = p.id AND (m.costo_und > 0 OR m.valor_unitario > 0)
                    LIMIT 1
                ) IS NOT NULL THEN 'historico_inventario'
                WHEN (
                    SELECT 1 FROM cotizaciones_compras c
                    WHERE c.negocio_id = p.negocio_id AND c.item_id = p.id AND c.precio > 0
                    LIMIT 1
                ) IS NOT NULL THEN 'cotizacion'
                ELSE 'sin_costo'
            END
        """

        sql_rotacion = """
            COALESCE((
                SELECT COUNT(*)
                FROM movimientos_inventario m_rot
                WHERE m_rot.negocio_id = p.negocio_id
                  AND m_rot.producto_id = p.id
                  AND m_rot.created_at >= NOW() - INTERVAL '30 days'
            ), 0)
        """

        join_lateral_empaque = """
            LEFT JOIN LATERAL (
                SELECT pres.id AS ultimo_empaque_id, pres.nombre AS ultimo_empaque_nombre, pres.equivalencia AS ultimo_empaque_equiv
                FROM (
                    SELECT presentacion_id, COALESCE(documento_fecha, created_at::date) as f, id
                    FROM movimientos_inventario
                    WHERE negocio_id = p.negocio_id AND producto_id = p.id AND presentacion_id IS NOT NULL
                    UNION ALL
                    SELECT presentacion_id, COALESCE(fecha_cotizacion, created_at::date) as f, id
                    FROM cotizaciones_compras
                    WHERE negocio_id = p.negocio_id AND item_id = p.id AND presentacion_id IS NOT NULL
                    ORDER BY f DESC, id DESC
                    LIMIT 1
                ) u_emp
                JOIN presentaciones pres ON pres.id = u_emp.presentacion_id
            ) lat_emp ON TRUE
        """

        es_consolidado = str(bodega_param).lower() in ('consolidado', 'todas', 'all')
        if es_consolidado:
            rows = conn.execute(f"""
                SELECT p.id, p.nombre, p.categoria, p.precio,
                       {sql_costo_fallback} AS costo,
                       {sql_costo_origen} AS costo_origen,
                       p.codigo_barra, p.iva_pct, p.disponible, p.orden,
                       p.dias_min_stock, p.dias_max_stock, p.stock_minimo,
                       COALESCE(p.peso_variable, FALSE) AS peso_variable,
                       COALESCE(p.tolerancia_peso_pct, 10.0) AS tolerancia_peso_pct,
                       COALESCE(p.tolerancia_costo_pct, 15.0) AS tolerancia_costo_pct,
                       COALESCE(s.stock, 0) AS stock,
                       {sql_rotacion} AS rotacion_30d,
                       ROUND((COALESCE(s.stock, 0) * ({sql_costo_fallback}))::numeric, 2) AS valor_total,
                       lat_emp.ultimo_empaque_id,
                       lat_emp.ultimo_empaque_nombre,
                       COALESCE(lat_emp.ultimo_empaque_equiv, 1.0) AS ultimo_empaque_equiv,
                       p.unidad_medida_id, p.unidad_visual_id,
                       um_base.codigo AS unidad_base_codigo,
                       um_vis.codigo AS unidad_visual_codigo,
                       COALESCE(eq_vis.factor, 1.0) AS factor_visual
                FROM productos p
                {join_lateral_empaque}
                LEFT JOIN unidades_medida um_base ON um_base.id = p.unidad_medida_id
                LEFT JOIN unidades_medida um_vis ON um_vis.id = p.unidad_visual_id
                LEFT JOIN equivalencias_unidades eq_vis ON eq_vis.unidad_origen_id = p.unidad_medida_id AND eq_vis.unidad_destino_id = p.unidad_visual_id
                LEFT JOIN (
                    SELECT producto_id, negocio_id, SUM(stock) as stock, 
                           CASE WHEN SUM(stock) > 0 THEN SUM(valor_existencia)/SUM(stock) ELSE AVG(costo_und) END as costo_und
                    FROM saldos_inventario
                    WHERE negocio_id = %s
                    GROUP BY producto_id, negocio_id
                ) s ON s.producto_id = p.id AND s.negocio_id = p.negocio_id
                WHERE p.negocio_id = %s{extra_where}
                ORDER BY p.categoria, p.orden, p.nombre
            """, (negocio_id, negocio_id)).fetchall()
        else:
            try:
                bodega_id = int(bodega_param)
            except Exception:
                bodega_id = 1
            rows = conn.execute(f"""
                SELECT p.id, p.nombre, p.categoria, p.precio,
                       {sql_costo_fallback} AS costo,
                       {sql_costo_origen} AS costo_origen,
                       p.codigo_barra, p.iva_pct, p.disponible, p.orden,
                       p.dias_min_stock, p.dias_max_stock, p.stock_minimo,
                       COALESCE(p.peso_variable, FALSE) AS peso_variable,
                       COALESCE(p.tolerancia_peso_pct, 10.0) AS tolerancia_peso_pct,
                       COALESCE(p.tolerancia_costo_pct, 15.0) AS tolerancia_costo_pct,
                       COALESCE(s.stock, 0) AS stock,
                       {sql_rotacion} AS rotacion_30d,
                       ROUND((COALESCE(s.stock, 0) * ({sql_costo_fallback}))::numeric, 2) AS valor_total,
                       lat_emp.ultimo_empaque_id,
                       lat_emp.ultimo_empaque_nombre,
                       COALESCE(lat_emp.ultimo_empaque_equiv, 1.0) AS ultimo_empaque_equiv,
                       p.unidad_medida_id, p.unidad_visual_id,
                       um_base.codigo AS unidad_base_codigo,
                       um_vis.codigo AS unidad_visual_codigo,
                       COALESCE(eq_vis.factor, 1.0) AS factor_visual
                FROM productos p
                {join_lateral_empaque}
                LEFT JOIN unidades_medida um_base ON um_base.id = p.unidad_medida_id
                LEFT JOIN unidades_medida um_vis ON um_vis.id = p.unidad_visual_id
                LEFT JOIN equivalencias_unidades eq_vis ON eq_vis.unidad_origen_id = p.unidad_medida_id AND eq_vis.unidad_destino_id = p.unidad_visual_id
                LEFT JOIN saldos_inventario s ON s.producto_id = p.id
                    AND s.negocio_id = p.negocio_id AND s.bodega = %s
                WHERE p.negocio_id = %s{extra_where}
                ORDER BY p.categoria, p.orden, p.nombre
            """, (bodega_id, negocio_id)).fetchall()
        pres_rows = conn.execute("SELECT id, nombre, equivalencia FROM presentaciones ORDER BY nombre ASC").fetchall()
        return jsonify({
            'ok': True,
            'productos': [dict(r) for r in rows],
            'presentaciones': [dict(pr) for pr in pres_rows]
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/categorias-adiciones', methods=['GET', 'POST'])
def api_inventario_categorias_adiciones(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error

        if request.method == 'POST':
            data = request.get_json() or {}
            cats_adiciones = data.get('categorias_adiciones') or []
            
            conn.execute("DELETE FROM negocio_categorias_adiciones WHERE negocio_id = %s", (negocio_id,))
            for cat in cats_adiciones:
                cat_clean = (cat or '').strip()
                if cat_clean:
                    conn.execute("""
                        INSERT INTO negocio_categorias_adiciones (negocio_id, categoria)
                        VALUES (%s, %s)
                        ON CONFLICT (negocio_id, categoria) DO NOTHING
                    """, (negocio_id, cat_clean))
            return jsonify({'ok': True, 'mensaje': 'Categorías de adición guardadas correctamente'})

        # GET: obtener todas las categorías existentes y cuáles están marcadas como adición
        all_cats_rows = conn.execute("""
            SELECT DISTINCT categoria 
            FROM productos 
            WHERE negocio_id = %s AND categoria IS NOT NULL AND TRIM(categoria) != ''
            ORDER BY categoria ASC
        """, (negocio_id,)).fetchall()
        
        ad_rows = conn.execute("""
            SELECT categoria 
            FROM negocio_categorias_adiciones 
            WHERE negocio_id = %s
        """, (negocio_id,)).fetchall()
        ad_set = set(r['categoria'] for r in ad_rows)
        
        if not ad_rows:
            ad_set = set(
                r['categoria'] for r in all_cats_rows 
                if any(x in (r['categoria'] or '').upper() for x in ['ADICI', 'EXTRA', 'TOPPING', 'SALSA'])
            )

        res_cats = [
            {
                'categoria': r['categoria'],
                'es_adicion': r['categoria'] in ad_set
            }
            for r in all_cats_rows
        ]
        
        return jsonify({
            'ok': True,
            'categorias': res_cats,
            'categorias_adiciones': [r['categoria'] for r in res_cats if r['es_adicion']]
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()



# ── Tarjeta estándar ───────────────────────────────────────────────────────────

@bp.route('/api/inventario/producto/<int:producto_id>/tarjeta', methods=['GET'])
def api_inventario_tarjeta_ver(producto_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        negocio_id = _negocio_id_de_producto(conn, producto_id)
        if not negocio_id:
            return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        rows = conn.execute("""
            SELECT te.componente_id, te.cantidad, p.nombre,
                   COALESCE(s.costo_und, p.costo, 0) AS costo_und,
                   p.unidad_medida_id, p.unidad_visual_id,
                   um_base.codigo AS unidad_base_codigo,
                   um_vis.codigo AS unidad_visual_codigo,
                   COALESCE(eq.factor, 1.0) AS factor_visual
            FROM tarjeta_estandar te
            JOIN productos p ON p.id = te.componente_id
            LEFT JOIN unidades_medida um_base ON um_base.id = p.unidad_medida_id
            LEFT JOIN unidades_medida um_vis ON um_vis.id = p.unidad_visual_id
            LEFT JOIN equivalencias_unidades eq ON eq.unidad_origen_id = p.unidad_medida_id AND eq.unidad_destino_id = p.unidad_visual_id
            LEFT JOIN (
                SELECT DISTINCT ON (producto_id, negocio_id) producto_id, negocio_id, costo_und
                FROM saldos_inventario
                WHERE bodega = 1
                ORDER BY producto_id, negocio_id, id DESC
            ) s ON s.producto_id = p.id AND s.negocio_id = p.negocio_id
            WHERE te.producto_id = %s
            ORDER BY te.id ASC
        """, (producto_id,)).fetchall()
        return jsonify({'ok': True, 'componentes': [{
            'componente_id': r['componente_id'],
            'cantidad': float(r['cantidad']),
            'nombre': r['nombre'],
            'costo_und': float(r['costo_und'] or 0),
            'unidad_base': r['unidad_base_codigo'],
            'unidad_visual': r['unidad_visual_codigo'],
            'factor_visual': float(r['factor_visual'] or 1.0)
        } for r in rows]})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/producto/<int:producto_id>/tarjeta', methods=['POST'])
def api_inventario_tarjeta_guardar(producto_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    lineas = data.get('lineas', [])
    if not lineas:
        return jsonify({'ok': False, 'error': 'Debe agregar al menos un componente'}), 400
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        negocio_id = _negocio_id_de_producto(conn, producto_id)
        if not negocio_id:
            return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        usuario_tercero_id = session.get('chat_tercero_id') or session['usuario_id']
        linea_ids = []
        for ln in lineas:
            cid = int(ln['componente_id'])
            linea_ids.append(cid)
            conn.execute("""
                INSERT INTO tarjeta_estandar (producto_id, componente_id, cantidad, tercero_id, creado_en, actualizado_en)
                VALUES (%s,%s,%s,%s, NOW(), NOW())
                ON CONFLICT (producto_id, componente_id) DO UPDATE
                    SET cantidad = EXCLUDED.cantidad,
                        actualizado_en = NOW(),
                        tercero_id = EXCLUDED.tercero_id
            """, (producto_id, cid, float(ln['cantidad']), usuario_tercero_id))
        if linea_ids:
            conn.execute("""
                DELETE FROM tarjeta_estandar
                WHERE producto_id = %s AND componente_id NOT IN %s
            """, (producto_id, tuple(linea_ids)))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/producto/<int:producto_id>/tarjeta', methods=['DELETE'])
def api_inventario_tarjeta_eliminar(producto_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        negocio_id = _negocio_id_de_producto(conn, producto_id)
        if not negocio_id:
            return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        conn.execute("DELETE FROM tarjeta_estandar WHERE producto_id = %s", (producto_id,))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/producto/<int:producto_id>/tarjeta/update-proportions', methods=['POST'])
def api_inventario_tarjeta_update_proportions(producto_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    lineas = data.get('componentes', [])
    if not lineas:
        return jsonify({'ok': False, 'error': 'Debe agregar al menos un componente'}), 400
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        negocio_id = _negocio_id_de_producto(conn, producto_id)
        if not negocio_id:
            return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        usuario_tercero_id = session.get('chat_tercero_id') or session['usuario_id']
        linea_ids = []
        for ln in lineas:
            cid = int(ln['componente_id'])
            linea_ids.append(cid)
            conn.execute("""
                INSERT INTO tarjeta_estandar (producto_id, componente_id, cantidad, tercero_id, creado_en, actualizado_en)
                VALUES (%s,%s,%s,%s, NOW(), NOW())
                ON CONFLICT (producto_id, componente_id) DO UPDATE
                    SET cantidad = EXCLUDED.cantidad,
                        actualizado_en = NOW(),
                        tercero_id = EXCLUDED.tercero_id
            """, (producto_id, cid, float(ln['cantidad_unidad']), usuario_tercero_id))
        if linea_ids:
            conn.execute("""
                DELETE FROM tarjeta_estandar
                WHERE producto_id = %s AND componente_id NOT IN %s
            """, (producto_id, tuple(linea_ids)))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/tarjetas/reemplazar-componente', methods=['POST'])
def api_inventario_tarjetas_reemplazar_componente(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        data = request.get_json() or {}
        componente_origen_id = int(data.get('componente_origen_id') or 0)
        componente_destino_id = int(data.get('componente_destino_id') or 0)
        reemplazos = data.get('reemplazos') or []

        if not componente_origen_id:
            return jsonify({'ok': False, 'error': 'Debe seleccionar el insumo a modificar o reemplazar'}), 400
        
        # Si no se envía destino o es 0, se asume que se actualizan cantidades del mismo insumo
        if not componente_destino_id:
            componente_destino_id = componente_origen_id

        if not reemplazos:
            return jsonify({'ok': False, 'error': 'Debe seleccionar al menos una receta para actualizar'}), 400

        usuario_tercero_id = session.get('chat_tercero_id') or session['usuario_id']
        actualizados = 0

        es_mismo_insumo = (componente_origen_id == componente_destino_id)

        for r in reemplazos:
            prod_id = int(r.get('producto_id') or 0)
            nueva_cant = float(r.get('nueva_cantidad') or 0)
            if not prod_id or nueva_cant <= 0:
                continue

            if es_mismo_insumo:
                # Actualizar directamente la cantidad del componente en la tarjeta estándar
                conn.execute("""
                    UPDATE tarjeta_estandar
                    SET cantidad = %s, actualizado_en = NOW(), tercero_id = %s
                    WHERE producto_id = %s AND componente_id = %s
                """, (nueva_cant, usuario_tercero_id, prod_id, componente_origen_id))
                actualizados += 1
            else:
                # Reemplazo por otro insumo: eliminar viejo e insertar/actualizar nuevo
                conn.execute("""
                    DELETE FROM tarjeta_estandar
                    WHERE producto_id = %s AND componente_id = %s
                """, (prod_id, componente_origen_id))

                conn.execute("""
                    INSERT INTO tarjeta_estandar (producto_id, componente_id, cantidad, tercero_id, creado_en, actualizado_en)
                    VALUES (%s, %s, %s, %s, NOW(), NOW())
                    ON CONFLICT (producto_id, componente_id) DO UPDATE
                        SET cantidad = EXCLUDED.cantidad,
                            actualizado_en = NOW(),
                            tercero_id = EXCLUDED.tercero_id
                """, (prod_id, componente_destino_id, nueva_cant, usuario_tercero_id))
                actualizados += 1

        conn.commit()
        return jsonify({'ok': True, 'actualizados': actualizados, 'es_mismo_insumo': es_mismo_insumo})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# ── Entrada de mercancía ───────────────────────────────────────────────────────

@bp.route('/api/inventario/<int:negocio_id>/escanear-factura', methods=['POST'])
def api_inventario_escanear_factura(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    
    if 'imagen' not in request.files:
        return jsonify({'ok': False, 'error': 'No se recibió ninguna imagen'}), 400
        
    archivo = request.files['imagen']
    if not archivo.filename:
        return jsonify({'ok': False, 'error': 'Archivo vacío'}), 400
        
    import tempfile
    import os
    import gc
    from app.services.vision_facturas import extraer_datos_factura
    
    conn = get_db_connection()
    tmp_path = None
    try:
        suffix = os.path.splitext(archivo.filename)[1] or '.png'
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            archivo.save(tmp.name)
            tmp_path = tmp.name
            
        try:
            res = extraer_datos_factura(tmp_path, conn=conn, negocio_id=negocio_id)
            return jsonify(res)
        finally:
            if tmp_path:
                for f_tmp in [tmp_path, tmp_path + ".opt.png", tmp_path + ".opt.jpg"]:
                    if os.path.exists(f_tmp):
                        try: os.remove(f_tmp)
                        except Exception: pass
            gc.collect()
    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({'ok': False, 'error': f'Error procesando imagen: {str(e)}'}), 500
    finally:
        if tmp_path:
            for f_tmp in [tmp_path, tmp_path + ".opt.png", tmp_path + ".opt.jpg"]:
                if os.path.exists(f_tmp):
                    try: os.remove(f_tmp)
                    except Exception: pass
        conn.close()
        gc.collect()


@bp.route('/api/inventario/<int:negocio_id>/cuentas-gastos-costos', methods=['GET'])
def api_cuentas_gastos_costos(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        q = (request.args.get('q') or '').strip()
        where = [
            "LEFT(codigo, 1) IN ('5', '6')",
            "acepta_movimiento = TRUE",
            "activo = TRUE",
            "(creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL)"
        ]
        params = [negocio_id]
        if q:
            where.append("(LOWER(nombre) LIKE LOWER(%s) OR codigo LIKE %s)")
            params.extend([f"%{q}%", f"{q}%"])
        
        sql = f"""
            SELECT id, codigo, nombre, nivel, naturaleza
            FROM cuentas_puc
            WHERE {' AND '.join(where)}
            ORDER BY codigo ASC
            LIMIT 150
        """
        rows = conn.execute(sql, tuple(params)).fetchall()
        cuentas = [dict(r) for r in rows]
        return jsonify({'ok': True, 'cuentas': cuentas})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/alias', methods=['GET', 'POST'])
def api_inventario_alias(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        if request.method == 'GET':
            prov_id = request.args.get('proveedor_id')
            where = ["a.negocio_id = %s"]
            params = [negocio_id]
            if prov_id:
                where.append("(a.proveedor_id = %s OR a.proveedor_id IS NULL)")
                params.append(int(prov_id))
            
            sql = f"""
                SELECT a.id, a.negocio_id, a.proveedor_id, a.texto_origen, a.codigo_origen,
                       COALESCE(a.tipo_destino, 'inventario') as tipo_destino,
                       a.producto_id, a.presentacion_id, a.cuenta_id,
                       a.veces_usado, a.created_at, a.updated_at,
                       p.nombre as producto_nombre,
                       pr.nombre as pres_nombre,
                       c.codigo as cuenta_codigo, c.nombre as cuenta_nombre,
                       t.nombre as proveedor_nombre
                FROM proveedores_productos_alias a
                LEFT JOIN productos p ON p.id = a.producto_id
                LEFT JOIN presentaciones pr ON pr.id = a.presentacion_id
                LEFT JOIN cuentas_puc c ON c.id = a.cuenta_id
                LEFT JOIN terceros t ON t.id = a.proveedor_id
                WHERE {' AND '.join(where)}
                ORDER BY a.updated_at DESC, a.veces_usado DESC
            """
            rows = conn.execute(sql, tuple(params)).fetchall()
            return jsonify({'ok': True, 'alias': [dict(r) for r in rows]})
            
        elif request.method == 'POST':
            data = request.get_json() or {}
            texto_origen = (data.get('texto_origen') or '').strip()
            codigo_origen = (data.get('codigo_origen') or '').strip() or None
            prov_id = data.get('proveedor_id')
            prov_id = int(prov_id) if prov_id else None
            tipo_destino = data.get('tipo_destino') or 'inventario'
            producto_id = data.get('producto_id')
            producto_id = int(producto_id) if producto_id else None
            presentacion_id = data.get('presentacion_id')
            presentacion_id = int(presentacion_id) if presentacion_id else None
            cuenta_id = data.get('cuenta_id')
            cuenta_id = int(cuenta_id) if cuenta_id else None
            
            if not texto_origen:
                return jsonify({'ok': False, 'error': 'texto_origen requerido'}), 400
                
            conn.execute("""
                INSERT INTO proveedores_productos_alias
                    (negocio_id, proveedor_id, texto_origen, codigo_origen, tipo_destino,
                     producto_id, presentacion_id, cuenta_id, veces_usado, updated_at)
                VALUES
                    (%s, %s, %s, %s, %s, %s, %s, %s, 1, NOW())
                ON CONFLICT (negocio_id, COALESCE(proveedor_id, 0), UPPER(TRIM(texto_origen)))
                DO UPDATE SET
                    tipo_destino = EXCLUDED.tipo_destino,
                    producto_id = EXCLUDED.producto_id,
                    presentacion_id = EXCLUDED.presentacion_id,
                    cuenta_id = EXCLUDED.cuenta_id,
                    codigo_origen = COALESCE(EXCLUDED.codigo_origen, proveedores_productos_alias.codigo_origen),
                    veces_usado = proveedores_productos_alias.veces_usado + 1,
                    updated_at = NOW()
            """, (negocio_id, prov_id, texto_origen, codigo_origen, tipo_destino,
                  producto_id, presentacion_id, cuenta_id))
            conn.commit()
            return jsonify({'ok': True, 'mensaje': 'Mapeo guardado exitosamente'})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/alias/<int:alias_id>', methods=['DELETE'])
def api_inventario_alias_eliminar(negocio_id, alias_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        conn.execute("""
            DELETE FROM proveedores_productos_alias
            WHERE id = %s AND negocio_id = %s
        """, (alias_id, negocio_id))
        conn.commit()
        return jsonify({'ok': True, 'mensaje': 'Equivalencia eliminada'})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/entrada', methods=['POST'])
def api_inventario_entrada(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data   = request.get_json() or {}
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        resultado, status = _registrar_entrada_inventario(
            conn, negocio_id, data, session['usuario_id']
        )
        if not resultado.get('ok'):
            conn.rollback()
            return jsonify(resultado), status
        try:
            conn.execute("""
                DELETE FROM entradas_borradores
                WHERE negocio_id = %s AND COALESCE(usuario_id, 0) = %s
            """, (negocio_id, session.get('usuario_id', 0)))
        except Exception:
            pass
        conn.commit()
        return jsonify(resultado), status
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/entrada/borrador', methods=['GET', 'POST', 'DELETE'])
def api_inventario_entrada_borrador(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    import json
    usuario_id = session.get('usuario_id', 0)
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error

        if request.method == 'GET':
            row = conn.execute("""
                SELECT id, centro_utilidad_id, tipo_documento_id, documento_numero, documento_fecha,
                       proveedor_id, proveedor_nombre, metodo_pago, notas, lineas, total_documento,
                       to_char(updated_at, 'YYYY-MM-DD HH24:MI:SS') as updated_at
                FROM entradas_borradores
                WHERE negocio_id = %s AND COALESCE(usuario_id, 0) = %s
                LIMIT 1
            """, (negocio_id, usuario_id)).fetchone()
            if not row:
                return jsonify({'ok': True, 'tiene_borrador': False})

            raw_lineas = row['lineas']
            lineas_list = raw_lineas if isinstance(raw_lineas, list) else json.loads(raw_lineas or '[]')
            if not lineas_list:
                return jsonify({'ok': True, 'tiene_borrador': False})

            return jsonify({
                'ok': True,
                'tiene_borrador': True,
                'borrador': {
                    'centro_utilidad_id': row['centro_utilidad_id'],
                    'tipo_documento_id': row['tipo_documento_id'],
                    'documento_numero': row['documento_numero'],
                    'documento_fecha': row['documento_fecha'],
                    'proveedor_id': row['proveedor_id'],
                    'proveedor_nombre': row['proveedor_nombre'],
                    'metodo_pago': row['metodo_pago'],
                    'notas': row['notas'],
                    'lineas': lineas_list,
                    'total_documento': float(row['total_documento'] or 0),
                    'updated_at': row['updated_at']
                }
            })

        elif request.method == 'POST':
            data = request.get_json() or {}
            lineas = data.get('lineas', [])
            if not lineas:
                conn.execute("""
                    DELETE FROM entradas_borradores
                    WHERE negocio_id = %s AND COALESCE(usuario_id, 0) = %s
                """, (negocio_id, usuario_id))
                conn.commit()
                return jsonify({'ok': True, 'mensaje': 'Borrador limpiado'})

            lineas_json = json.dumps(lineas, ensure_ascii=False)
            total_doc = float(data.get('total_documento') or 0)
            cu_id = _int_o_none(data.get('centro_utilidad_id'))
            td_id = _int_o_none(data.get('tipo_documento_id'))
            num_doc = _txt(data.get('documento_numero'))
            fec_doc = _txt(data.get('documento_fecha'))
            prov_id = _int_o_none(data.get('proveedor_id'))
            prov_nom = _txt(data.get('proveedor_nombre'))
            mp = _txt(data.get('metodo_pago'))
            notas = _txt(data.get('notas'))

            conn.execute("""
                INSERT INTO entradas_borradores (
                    negocio_id, usuario_id, centro_utilidad_id, tipo_documento_id, documento_numero,
                    documento_fecha, proveedor_id, proveedor_nombre, metodo_pago, notas, lineas, total_documento, updated_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, NOW()
                )
                ON CONFLICT (negocio_id, COALESCE(usuario_id, 0))
                DO UPDATE SET
                    centro_utilidad_id = EXCLUDED.centro_utilidad_id,
                    tipo_documento_id = EXCLUDED.tipo_documento_id,
                    documento_numero = EXCLUDED.documento_numero,
                    documento_fecha = EXCLUDED.documento_fecha,
                    proveedor_id = EXCLUDED.proveedor_id,
                    proveedor_nombre = EXCLUDED.proveedor_nombre,
                    metodo_pago = EXCLUDED.metodo_pago,
                    notas = EXCLUDED.notas,
                    lineas = EXCLUDED.lineas,
                    total_documento = EXCLUDED.total_documento,
                    updated_at = NOW()
            """, (
                negocio_id, usuario_id, cu_id, td_id, num_doc,
                fec_doc, prov_id, prov_nom, mp, notas, lineas_json, total_doc
            ))
            conn.commit()
            return jsonify({'ok': True, 'mensaje': 'Borrador guardado en base de datos'})

        elif request.method == 'DELETE':
            conn.execute("""
                DELETE FROM entradas_borradores
                WHERE negocio_id = %s AND COALESCE(usuario_id, 0) = %s
            """, (negocio_id, usuario_id))
            conn.commit()
            return jsonify({'ok': True, 'mensaje': 'Borrador eliminado'})

    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()

    lineas = data.get('lineas', [])
    motivo = data.get('motivo', 'compra')
    notas  = data.get('notas') or None
    if not lineas:
        return jsonify({'ok': False, 'error': 'Debe agregar al menos una línea'}), 400
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        advertencias = []
        for ln in lineas:
            prod_id = int(ln['producto_id'])
            if _es_ensamble(conn, prod_id):
                comps = _componentes_de(conn, prod_id)
                nombres = ', '.join(f"{c['nombre']} x{c['cantidad']}" for c in comps)
                prod = conn.execute("SELECT nombre FROM productos WHERE id=%s", (prod_id,)).fetchone()
                return jsonify({
                    'ok': False,
                    'error': f'"{prod["nombre"]}" es un ensamble — no se puede comprar directamente. '
                             f'Compre sus componentes: {nombres}'
                }), 400

        for ln in lineas:
            _aplicar_tarjeta(
                conn, negocio_id,
                producto_id    = int(ln['producto_id']),
                cantidad       = float(ln['cantidad']),
                tipo           = 'entrada',
                motivo         = motivo,
                registrado_por = session['usuario_id'],
                valor_unitario = float(ln.get('valor_unitario') or 0) or None,
                notas          = notas,
                referencia_id  = data.get('referencia_id'),
                referencia_tipo= data.get('referencia_tipo'),
            )
        if _asiento_auto:
            try:
                total_compra = sum(
                    float(ln['cantidad']) * float(ln.get('valor_unitario') or 0)
                    for ln in lineas if ln.get('valor_unitario')
                )
                if total_compra > 0:
                    _asiento_auto(conn, negocio_id, 'COMPRA',
                                  {'subtotal_compra': total_compra,
                                   'iva_compra': 0,
                                   'total_compra': total_compra},
                                  registrado_por=session['usuario_id'])
            except Exception as _e:
                print(f'[cont] compra negocio={negocio_id}: {_e}')
        conn.commit()
        return jsonify({'ok': True, 'advertencias': advertencias})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# ── Stock y kardex ─────────────────────────────────────────────────────────────

@bp.route('/api/tienda/<slug>/inventario/entrada', methods=['POST'])
def api_tienda_inventario_entrada(slug):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        negocio_id, error = _negocio_id_tienda(conn, slug)
        if error:
            return jsonify({'ok': False, 'error': error}), 404
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        resultado, status = _registrar_entrada_inventario(
            conn, negocio_id, data, session['usuario_id']
        )
        if not resultado.get('ok'):
            conn.rollback()
            return jsonify(resultado), status
        conn.commit()
        return jsonify(resultado), status
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/stock')
def api_inventario_stock(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        bodega_param = request.args.get('bodega')
        if not bodega_param:
            bodega_param = session.get('centro_utilidad_id')

        filtro_bodega = ""
        params_stock = [negocio_id]
        if bodega_param and str(bodega_param).lower() not in ('consolidado', 'todas', 'all'):
            try:
                bod_int = int(bodega_param)
                filtro_bodega = " AND s.bodega = %s"
                params_stock.append(bod_int)
            except Exception:
                pass

        rows = conn.execute(f"""
            SELECT p.id, p.nombre, p.categoria, s.bodega,
                   s.stock, s.costo_und, s.valor_existencia, s.updated_at
            FROM saldos_inventario s
            JOIN productos p ON p.id = s.producto_id
            WHERE s.negocio_id = %s {filtro_bodega}
            ORDER BY p.categoria, p.nombre
        """, tuple(params_stock)).fetchall()
        return jsonify({'ok': True, 'saldos': [dict(r) for r in rows]})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/tienda/<slug>/inventario/stock')
def api_tienda_inventario_stock(slug):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        negocio_id, error = _negocio_id_tienda(conn, slug)
        if error:
            return jsonify({'ok': False, 'error': error}), 404
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        rows = conn.execute("""
            SELECT p.id, p.nombre, p.categoria, s.bodega,
                   s.stock, s.costo_und, s.valor_existencia, s.updated_at
            FROM saldos_inventario s
            JOIN productos p ON p.id = s.producto_id
            WHERE s.negocio_id = %s
            ORDER BY p.categoria, p.nombre
        """, (negocio_id,)).fetchall()
        return jsonify({'ok': True, 'saldos': [dict(r) for r in rows]})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def _auditar_linea_costo(conn, negocio_id, producto_id, cantidad_base, total_linea):
    """Posible error de digitaci\u00f3n en l\u00ednea de entrada. Ref sana: mediana \u00faltimas 5 compras."""
    try:
        cantidad = float(cantidad_base or 0)
        total = float(total_linea or 0)
    except (TypeError, ValueError):
        return None
    if cantidad <= 0 or total <= 0:
        return None
    try:
        tol_row = conn.execute(
            "SELECT COALESCE(tolerancia_costo_pct, 15.0) AS tol FROM productos WHERE id = %s",
            (producto_id,)).fetchone()
        tol = float((tol_row or {}).get('tol') or 15.0)
    except Exception:
        tol = 15.0
    try:
        rows = conn.execute("""
            SELECT valor_unitario FROM movimientos_inventario
            WHERE negocio_id = %s AND producto_id = %s AND tipo = 'entrada' AND motivo = 'entrada'
              AND valor_unitario IS NOT NULL AND valor_unitario > 0
            ORDER BY created_at DESC LIMIT 5
        """, (negocio_id, producto_id)).fetchall()
    except Exception:
        return None
    vus = sorted(float(r['valor_unitario']) for r in (rows or []) if r and r.get('valor_unitario'))
    if len(vus) < 2:
        return None
    n = len(vus)
    ref = vus[n // 2] if n % 2 else (vus[n // 2 - 1] + vus[n // 2]) / 2
    if ref <= 0:
        return None
    vu = total / cantidad
    variacion = abs(vu - ref) / ref
    esperada = total / ref
    if esperada <= 0:
        return None
    factor = cantidad / esperada
    if variacion <= tol / 100:
        return None
    if not (factor >= 10 or factor <= 0.1):
        return None
    sug = int(round(esperada)) if esperada >= 100 else round(esperada, 2)
    return {
        'ref_sana': ref,
        'compras_base': n,
        'vu_linea': vu,
        'variacion_pct': round(variacion * 100, 1),
        'factor': round(factor, 1),
        'cantidad_sugerida': sug,
        'costo_sugerido': ref,
        'mensaje': (
            f"Se digitaron {cantidad:,.0f} uds a ${vu:,.4f} c/u; referencia sana ${ref:,.4f} c/u "
            f"(mediana de {n} compras). El total ${total:,.0f} corresponde a ~{sug} uds."
        ),
    }


@bp.route('/api/inventario/producto/<int:producto_id>/validar-costo')
def api_validar_costo_linea(producto_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        negocio_id = _negocio_id_de_producto(conn, producto_id)
        if not negocio_id:
            return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        cantidad = request.args.get('cantidad_base', type=float)
        total = request.args.get('total', type=float)
        h = _auditar_linea_costo(conn, negocio_id, producto_id, cantidad, total)
        return jsonify({'ok': True, 'hallazgo': h})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.route('/api/inventario/producto/<int:producto_id>/kardex')
def api_inventario_kardex(producto_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        negocio_id = _negocio_id_de_producto(conn, producto_id)
        if not negocio_id:
            return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error

        # Siempre consultar una bodega específica (un centro de utilidad = una bodega física)
        # para garantizar la trazabilidad pura del inventario físico y exactitud de costos
        bodega_kardex = request.args.get('bodega')
        if not bodega_kardex or str(bodega_kardex).lower() in ('consolidado', 'todas', 'all', 'none'):
            bodega_kardex = session.get('centro_utilidad_id') or 1

        try:
            bod_int = int(bodega_kardex)
        except Exception:
            bod_int = 1

        filtro_bodega_sql = " AND (m.bodega = %s OR (m.bodega IS NULL AND %s = 1)) "
        params_kardex = [producto_id, bod_int, bod_int]

        rows = conn.execute(f"""
            SELECT m.id, m.producto_id, m.tipo, m.motivo, m.cantidad, m.stock_anterior, m.stock_nuevo,
                   m.valor_unitario, m.costo_und, m.valor_total, m.notas, m.created_at, m.tipo_documento,
                   tdn.nombre AS tipo_documento_nombre,
                   m.documento_numero, m.documento_fecha, m.tipo_documento_id, m.proveedor_id,
                   COALESCE(t.nombre, m.proveedor_nombre) AS proveedor_nombre, m.iva_total, m.documento_total,
                   COALESCE(TO_CHAR(m.documento_fecha, 'DD/MM/YY') || ' ' || TO_CHAR(m.created_at, 'HH24:MI'), TO_CHAR(m.created_at, 'DD/MM/YY HH24:MI')) AS fecha,
                   TO_CHAR(m.created_at, 'HH24:MI') AS hora_documento,
                   TO_CHAR(m.created_at, 'YYYY-MM-DD"T"HH24:MI:SS') AS created_at_iso,
                   TO_CHAR(m.documento_fecha, 'YYYY-MM-DD') AS documento_fecha_iso,
                   p_padre.nombre AS producto_padre_nombre,
                   m.bodega,
                   m.presentacion_id,
                   pres.nombre AS presentacion_nombre,
                   pres.equivalencia AS presentacion_equivalencia,
                   act.id AS acta_id,
                   act.cantidad_contada AS acta_cantidad_contada,
                   act.stock_sistema AS acta_stock_sistema,
                   act.diferencia AS acta_diferencia,
                   act.usuario_nombre AS acta_usuario_nombre,
                   act.modulo_origen AS acta_modulo_origen,
                   act.metodologia AS acta_metodologia,
                   act.notas AS acta_notas
            FROM movimientos_inventario m
            LEFT JOIN terceros t ON t.id = m.proveedor_id
            LEFT JOIN productos p_padre ON p_padre.id = m.producto_padre_id
            LEFT JOIN presentaciones pres ON pres.id = m.presentacion_id
            LEFT JOIN tipos_documento_negocio tdn ON tdn.id = m.tipo_documento_id AND tdn.negocio_id = m.negocio_id
            LEFT JOIN LATERAL (
                SELECT act.id, act.cantidad_contada, act.stock_sistema, act.diferencia,
                       act.usuario_nombre, act.modulo_origen, act.metodologia, act.notas
                FROM inventario_fisico_actas act
                WHERE act.producto_id = m.producto_id
                  AND act.negocio_id = m.negocio_id
                  AND (
                      (m.documento_numero IS NOT NULL AND act.documento_numero = m.documento_numero)
                      OR (m.motivo IN ('ajuste', 'conteo_conforme') AND DATE(act.fecha_hora) = COALESCE(m.documento_fecha, m.created_at::date))
                  )
                ORDER BY (CASE WHEN act.documento_numero = m.documento_numero THEN 0 ELSE 1 END), act.id DESC
                LIMIT 1
            ) act ON m.motivo IN ('ajuste', 'conteo_conforme')
            WHERE m.producto_id = %s {filtro_bodega_sql}
            ORDER BY COALESCE(m.documento_fecha, m.created_at::date) ASC, m.created_at ASC, m.id ASC
        """, tuple(params_kardex)).fetchall()

        movimientos_con_saldo = []
        saldo_acumulado = Decimal('0')
        costo_prom_acumulado = Decimal('0')
        val_existencia_acumulado = Decimal('0')
        
        # Obtener tolerancia_costo_pct del producto y desde cuando rige
        tol_costo_p = 15.0
        tol_vigencia = None
        try:
            prod_tol_row = conn.execute("SELECT COALESCE(tolerancia_costo_pct, 15.0) AS tol, tolerancia_vigente_desde AS vig FROM productos WHERE id = %s", (producto_id,)).fetchone()
            if prod_tol_row and prod_tol_row['tol'] is not None:
                tol_costo_p = float(prod_tol_row['tol'])
            if prod_tol_row:
                tol_vigencia = prod_tol_row['vig']
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass

        for r in rows:
            m_dict = dict(r)
            cant = Decimal(str(m_dict.get('cantidad') or 0))
            tipo_m = m_dict.get('tipo')
            vu_m = Decimal(str(m_dict.get('valor_unitario') or 0)) if m_dict.get('valor_unitario') is not None else None

            # Comparar costo de compra contra el costo promedio ponderado vigente
            # Timestamps y detección de registros retroactivos
            cr_at = m_dict.get('created_at')
            doc_f = m_dict.get('documento_fecha')
            if cr_at and hasattr(cr_at, 'strftime'):
                m_dict['created_at_fmt'] = cr_at.strftime('%d/%m/%Y %I:%M %p')
                m_dict['created_at_hora'] = cr_at.strftime('%I:%M %p')
            elif cr_at:
                m_dict['created_at_fmt'] = str(cr_at)[:16]
                m_dict['created_at_hora'] = str(cr_at)[11:16]

            if doc_f and cr_at and hasattr(cr_at, 'date'):
                diff_d = (cr_at.date() - doc_f).days
                if diff_d >= 2:
                    m_dict['desfase_dias'] = diff_d

            if tipo_m == 'entrada' and vu_m is not None and vu_m > Decimal('0') and costo_prom_acumulado > Decimal('0'):
                diff_pct = ((vu_m - costo_prom_acumulado) / costo_prom_acumulado) * Decimal('100')
                if abs(diff_pct) > Decimal(str(tol_costo_p)) and _movimiento_en_vigencia_tolerancia(m_dict.get('created_at'), tol_vigencia):
                    ratio = vu_m / costo_prom_acumulado
                    es_multiplo = any(abs(ratio - Decimal(str(f))) < Decimal('0.15') or abs(ratio - Decimal(str(1/f))) < Decimal('0.05') for f in (2, 3, 4, 6, 12, 24))
                    m_dict['alerta_variacion_costo'] = {
                        'diff_pct': round(float(diff_pct), 1),
                        'costo_promedio_anterior': round(float(costo_prom_acumulado), 2),
                        'costo_transaccion': round(float(vu_m), 2),
                        'tolerancia_pct': tol_costo_p,
                        'es_multiplo_empaque': es_multiplo
                    }

            if tipo_m == 'entrada':
                saldo_acumulado += cant
                if m_dict.get('costo_und') is not None and Decimal(str(m_dict.get('costo_und'))) > 0:
                    costo_prom_acumulado = Decimal(str(m_dict.get('costo_und')))
            elif tipo_m == 'salida':
                saldo_acumulado -= cant
                if m_dict.get('costo_und') is not None and Decimal(str(m_dict.get('costo_und'))) > 0:
                    costo_prom_acumulado = Decimal(str(m_dict.get('costo_und')))
            
            m_dict['saldo_calculado'] = float(saldo_acumulado)
            movimientos_con_saldo.append(m_dict)

        # Paginación interactiva del Kardex
        total_movimientos = len(movimientos_con_saldo)
        movimientos_ordenados = list(reversed(movimientos_con_saldo))

        pagina_param = request.args.get('pagina', default=1)
        por_pagina_param = request.args.get('por_pagina', default='todos')

        try:
            pagina = max(1, int(pagina_param))
        except (ValueError, TypeError):
            pagina = 1

        if not por_pagina_param or str(por_pagina_param).lower() in ('todos', 'all', '0', '-1'):
            por_pagina_val = 'todos'
            por_pagina = total_movimientos if total_movimientos > 0 else 1
            total_paginas = 1
            pagina = 1
            movimientos_ui = movimientos_ordenados
        else:
            try:
                por_pagina = max(1, int(por_pagina_param))
            except (ValueError, TypeError):
                por_pagina = 50
            por_pagina_val = por_pagina
            total_paginas = max(1, (total_movimientos + por_pagina - 1) // por_pagina) if total_movimientos > 0 else 1
            if pagina > total_paginas:
                pagina = total_paginas
            offset = (pagina - 1) * por_pagina
            movimientos_ui = movimientos_ordenados[offset:offset + por_pagina]

        # Obtener los saldos por cada centro de utilidad / bodega
        centros_rows = conn.execute("""
            SELECT cu.id, cu.codigo, cu.nombre, cu.tipo, cu.color_badge,
                   COALESCE(s.stock, 0.0) AS stock,
                   COALESCE(s.costo_und, 0.0) AS costo_und,
                   COALESCE(s.valor_existencia, 0.0) AS valor_existencia
            FROM centros_utilidad cu
            LEFT JOIN saldos_inventario s ON s.producto_id = %s AND s.bodega = cu.id AND s.negocio_id = cu.negocio_id
            WHERE cu.negocio_id = %s AND cu.activo = TRUE
            ORDER BY cu.id ASC
        """, (producto_id, negocio_id)).fetchall()

        total_empresa_stock = sum(float(c['stock'] or 0) for c in centros_rows)
        total_empresa_valor = sum(float(c['valor_existencia'] or 0) for c in centros_rows)
        total_empresa_costo = (total_empresa_valor / total_empresa_stock) if total_empresa_stock > 0 else 0.0

        prod_info = conn.execute("""
            SELECT COALESCE(s.costo_und, p.costo, 0.0) AS costo,
                   COALESCE(s.stock, 0.0) AS stock,
                   COALESCE(s.valor_existencia, 0.0) AS valor_existencia
            FROM productos p
            LEFT JOIN saldos_inventario s ON s.producto_id = p.id AND s.bodega = %s
            WHERE p.id = %s
        """, (bod_int, producto_id)).fetchone()

        totales = conn.execute("""
            SELECT
                COALESCE(SUM(CASE WHEN tipo = 'entrada' THEN cantidad ELSE 0 END), 0) AS entradas,
                COALESCE(SUM(CASE WHEN tipo = 'salida' THEN cantidad ELSE 0 END), 0) AS salidas
            FROM movimientos_inventario
            WHERE negocio_id = %s AND producto_id = %s AND (bodega = %s OR (bodega IS NULL AND %s = 1))
        """, (negocio_id, producto_id, bod_int, bod_int)).fetchone()
        
        costo_actual = float(prod_info['costo']) if prod_info and prod_info['costo'] is not None else 0.0
        stock_actual = float(prod_info['stock']) if prod_info and prod_info['stock'] is not None else 0.0
        valor_existencia = float(prod_info['valor_existencia']) if prod_info else 0.0
        auditoria = _auditar_producto_recosteo(conn, negocio_id, producto_id, bodega=bod_int)

        # Ultima acta del producto + aviso si su foto del sistema ya no rige.
        # El acta guarda stock_sistema del momento; el recosteo recalcula y
        # reemplaza stock_anterior/nuevo de la linea. Si difieren, hubo
        # recosteo despues del acta.
        ultima_acta = None
        try:
            acta_row = conn.execute("""
                SELECT id, fecha_hora, modulo_origen, metodologia,
                       tipo_documento, documento_numero,
                       cantidad_contada, stock_sistema, diferencia,
                       costo_unitario, valor_diferencia,
                       usuario_nombre, notas
                FROM inventario_fisico_actas
                WHERE negocio_id = %s AND producto_id = %s
                ORDER BY fecha_hora DESC, id DESC
                LIMIT 1
            """, (negocio_id, producto_id)).fetchone()
            if acta_row:
                acta_fh = acta_row['fecha_hora']
                ultima_acta = {
                    'id': acta_row['id'],
                    'fecha_hora': acta_fh.isoformat() if hasattr(acta_fh, 'isoformat') else str(acta_fh),
                    'origen': acta_row['modulo_origen'] or acta_row['metodologia'] or '',
                    'tipo_documento': acta_row['tipo_documento'],
                    'documento_numero': acta_row['documento_numero'],
                    'stock_sistema': float(acta_row['stock_sistema'] or 0),
                    'cantidad_contada': float(acta_row['cantidad_contada'] or 0),
                    'diferencia': float(acta_row['diferencia'] or 0),
                    'costo_unitario': float(acta_row['costo_unitario'] or 0),
                    'valor_diferencia': float(acta_row['valor_diferencia'] or 0),
                    'usuario_nombre': acta_row['usuario_nombre'],
                    'notas': acta_row['notas'],
                }
                mov_row = conn.execute("""
                    SELECT id, stock_anterior, stock_nuevo
                    FROM movimientos_inventario
                    WHERE negocio_id = %s AND producto_id = %s
                      AND motivo IN ('ajuste', 'conteo_conforme')
                      AND (
                          (documento_numero IS NOT NULL AND documento_numero = %s)
                          OR (DATE(COALESCE(documento_fecha, created_at::date)) = DATE(%s))
                      )
                    ORDER BY (CASE WHEN documento_numero = %s THEN 0 ELSE 1 END), id DESC
                    LIMIT 1
                """, (negocio_id, producto_id, acta_row['documento_numero'], acta_fh,
                      acta_row['documento_numero'])).fetchone()
                if mov_row:
                    sist_en_acta = float(acta_row['stock_sistema'] or 0)
                    ant_actual = float(mov_row['stock_anterior'] or 0)
                    ultima_acta['movimiento_id'] = mov_row['id']
                    ultima_acta['saldo_anterior_actual'] = ant_actual
                    ultima_acta['sistema_cambiado'] = abs(ant_actual - sist_en_acta) > 0.01
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            ultima_acta = None

        return jsonify({
            'ok': True, 
            'movimientos': movimientos_ui,
            'total_movimientos': total_movimientos,
            'pagina': pagina,
            'total_paginas': total_paginas,
            'por_pagina': por_pagina_val,
            'costo_actual': costo_actual,
            'stock_actual': stock_actual,
            'valor_existencia': valor_existencia,
            'tolerancia': {
                'pct': tol_costo_p,
                'vigente_desde': tol_vigencia.isoformat() if tol_vigencia is not None and hasattr(tol_vigencia, 'isoformat') else None,
            },
            'totales': {
                'entradas': float(totales['entradas'] or 0),
                'salidas': float(totales['salidas'] or 0)
            },
            'bodega_activa_id': bod_int,
            'centros_saldos': [
                {
                    'id': c['id'],
                    'codigo': c['codigo'],
                    'nombre': c['nombre'],
                    'tipo': c['tipo'],
                    'color_badge': c['color_badge'] or '#10b981',
                    'stock': float(c['stock'] or 0),
                    'costo_und': float(c['costo_und'] or 0),
                    'valor_existencia': float(c['valor_existencia'] or 0)
                } for c in centros_rows
            ],
            'total_empresa': {
                'stock': total_empresa_stock,
                'costo_prom': total_empresa_costo,
                'valor_existencia': total_empresa_valor
            },
            'auditoria': auditoria,
            'ultima_acta': ultima_acta
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/inventario/movimiento/<int:movimiento_id>/reclasificar_bodega', methods=['POST'])
def api_inventario_movimiento_reclasificar_bodega(movimiento_id):
    """
    Reclasifica un movimiento de inventario (o todos los de su documento) a otra bodega / centro de utilidad.
    Actualiza atómicamente:
    1. movimientos_inventario.bodega
    2. movimientos_contables.centro_utilidad_id
    3. Recostea ambas bodegas (origen y destino) para garantizar la exactitud de saldos y costos promedio.
    """
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    
    data = request.get_json(silent=True) or {}
    nueva_bodega_id = data.get('nueva_bodega_id')
    reclasificar_todo_documento = bool(data.get('reclasificar_todo_documento', False))

    if not nueva_bodega_id:
        return jsonify({'ok': False, 'error': 'Debe especificar la nueva bodega o centro de utilidad'}), 400

    try:
        nueva_bodega_id = int(nueva_bodega_id)
    except (ValueError, TypeError):
        return jsonify({'ok': False, 'error': 'ID de bodega inválido'}), 400

    conn = get_db_connection()
    try:
        mov = conn.execute("""
            SELECT id, negocio_id, producto_id, tipo, motivo, cantidad,
                   valor_unitario, valor_total, costo_und, COALESCE(bodega, 1) AS bodega,
                   tipo_documento, documento_numero, numero_documento
            FROM movimientos_inventario
            WHERE id = %s
        """, (movimiento_id,)).fetchone()

        if not mov:
            conn.close()
            return jsonify({'ok': False, 'error': 'Movimiento no encontrado'}), 404

        negocio_id = mov['negocio_id']
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            conn.close()
            return error

        bodega_origen = int(mov['bodega'])
        if bodega_origen == nueva_bodega_id:
            conn.close()
            return jsonify({'ok': False, 'error': 'El movimiento ya pertenece a esa bodega'}), 400

        nueva_cu = conn.execute("""
            SELECT id, codigo, nombre FROM centros_utilidad
            WHERE id = %s AND negocio_id = %s AND activo = TRUE
        """, (nueva_bodega_id, negocio_id)).fetchone()

        if not nueva_cu:
            conn.close()
            return jsonify({'ok': False, 'error': 'La bodega de destino no existe o está inactiva'}), 400

        origen_cu = conn.execute("""
            SELECT id, codigo, nombre FROM centros_utilidad
            WHERE id = %s AND negocio_id = %s
        """, (bodega_origen, negocio_id)).fetchone()
        nombre_origen = origen_cu['nombre'] if origen_cu else f"Sede #{bodega_origen}"
        nombre_destino = nueva_cu['nombre']

        doc_num = mov['documento_numero'] or mov['numero_documento']
        tipo_doc = mov['tipo_documento']

        productos_a_recostear = set()
        productos_a_recostear.add(mov['producto_id'])

        if reclasificar_todo_documento and doc_num and tipo_doc:
            movs_doc = conn.execute("""
                SELECT id, producto_id FROM movimientos_inventario
                WHERE negocio_id = %s AND tipo_documento = %s AND (documento_numero = %s OR numero_documento = %s)
            """, (negocio_id, tipo_doc, doc_num, doc_num)).fetchall()

            for md in movs_doc:
                productos_a_recostear.add(md['producto_id'])

            conn.execute("""
                UPDATE movimientos_inventario
                SET bodega = %s
                WHERE negocio_id = %s AND tipo_documento = %s AND (documento_numero = %s OR numero_documento = %s)
            """, (nueva_bodega_id, negocio_id, tipo_doc, doc_num, doc_num))

            conn.execute("""
                UPDATE movimientos_contables
                SET centro_utilidad_id = %s
                WHERE negocio_id = %s AND (numero_documento = %s OR numero_documento = %s OR numero_documento LIKE %s)
            """, (nueva_bodega_id, negocio_id, doc_num, f"{tipo_doc}-{doc_num}", f"%{doc_num}%"))
            total_movs_afectados = len(movs_doc)
        else:
            conn.execute("""
                UPDATE movimientos_inventario
                SET bodega = %s
                WHERE id = %s
            """, (nueva_bodega_id, movimiento_id))

            conn.execute("""
                UPDATE movimientos_contables
                SET centro_utilidad_id = %s
                WHERE movimiento_inventario_id = %s
            """, (nueva_bodega_id, movimiento_id))
            total_movs_afectados = 1

        conn.commit()

        # Recosteo atómico de ambas sedes para todos los productos afectados
        u_id = session.get('usuario_id')
        u_nom = session.get('usuario_nombre') or 'Admin'
        for p_id in productos_a_recostear:
            _recostear_producto(conn, negocio_id, p_id, bodega=bodega_origen,
                                origen='reclasificacion_bodega',
                                doc_tipo=tipo_doc, doc_num=doc_num,
                                usuario_id=u_id, usuario_nombre=u_nom)
            _recostear_producto(conn, negocio_id, p_id, bodega=nueva_bodega_id,
                                origen='reclasificacion_bodega',
                                doc_tipo=tipo_doc, doc_num=doc_num,
                                usuario_id=u_id, usuario_nombre=u_nom)

        # Persistir recosteo origen+destino: sin esto close() lo revierte
        conn.commit()
        conn.close()
        return jsonify({
            'ok': True,
            'mensaje': f'Se reclasificó a {nombre_destino} exitosamente ({total_movs_afectados} movimiento/s sincronizados con contabilidad y recosteo).',
            'bodega_origen': bodega_origen,
            'bodega_destino': nueva_bodega_id,
            'movimientos_afectados': total_movs_afectados
        })
    except Exception as e:
        try: conn.rollback()
        except: pass
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/inventario/producto/<int:producto_id>/conteo')
def api_inventario_producto_conteo(producto_id):
    """Consulta ultra rápida que solo cuenta registros en base de datos para verificación inmediata."""
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        negocio_id = _negocio_id_de_producto(conn, producto_id)
        if not negocio_id:
            conn.close()
            return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404

        bodega_kardex = request.args.get('bodega')
        if not bodega_kardex or str(bodega_kardex).lower() in ('consolidado', 'todas', 'all', 'none'):
            bodega_kardex = session.get('centro_utilidad_id') or 1

        try:
            bod_int = int(bodega_kardex)
        except Exception:
            bod_int = 1

        # 1. Total Global Empresa (todos los centros/bodegas sin filtro)
        row_global = conn.execute("""
            SELECT COUNT(*) AS total
            FROM movimientos_inventario
            WHERE negocio_id = %s AND producto_id = %s
        """, (negocio_id, producto_id)).fetchone()
        total_global = int(row_global['total'] or 0) if row_global else 0

        # 2. Total Centro Activo / Bodega
        row_centro = conn.execute("""
            SELECT COUNT(*) AS total
            FROM movimientos_inventario
            WHERE negocio_id = %s AND producto_id = %s AND (bodega = %s OR (bodega IS NULL AND %s = 1))
        """, (negocio_id, producto_id, bod_int, bod_int)).fetchone()
        total_centro = int(row_centro['total'] or 0) if row_centro else 0

        row_nom = conn.execute("SELECT nombre, codigo FROM centros_utilidad WHERE id = %s", (bod_int,)).fetchone()
        nombre_centro = row_nom['nombre'] if row_nom and row_nom['nombre'] else f"Sede #{bod_int}"

        conn.close()
        return jsonify({
            'ok': True,
            'producto_id': producto_id,
            'negocio_id': negocio_id,
            'total_global': total_global,
            'total_centro': total_centro,
            'total_bd': total_centro,
            'centro_id': bodega_kardex,
            'centro_nombre': nombre_centro,
            'es_consolidado': False
        })
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/inventario/producto/<int:producto_id>/kardex/pdf')
def api_inventario_kardex_pdf(producto_id):
    """Genera un PDF del Kardex del producto.
    Encabezado: nombre del negocio. Pie: TUC TUC (herramienta) + fecha/hora de
    impresion y usuario que genero el reporte.
    """
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    if FPDF is None:
        return jsonify({'ok': False, 'error': 'PDF no disponible (falta fpdf2)'}), 500
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        negocio_id = _negocio_id_de_producto(conn, producto_id)
        if not negocio_id:
            return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        contexto = _contexto_negocio(conn, negocio_id)
        nombre_negocio = (contexto.get('negocio_nombre') or 'Negocio') if contexto else 'Negocio'

        prod_row = conn.execute(
            "SELECT nombre FROM productos WHERE id = %s", (producto_id,)
        ).fetchone()
        nombre_producto = prod_row['nombre'] if prod_row else 'Producto'
        codigo_producto = ''

        bodega_kardex = request.args.get('bodega') or session.get('centro_utilidad_id') or 1
        es_consolidado_k = str(bodega_kardex).lower() in ('consolidado', 'todas', 'all')

        filtro_bodega_sql = ""
        params_kardex = [producto_id]
        if not es_consolidado_k:
            try:
                bod_int = int(bodega_kardex)
                filtro_bodega_sql = " AND (m.bodega = %s OR m.bodega IS NULL) "
                params_kardex.append(bod_int)
            except Exception:
                bod_int = 1

        rows = conn.execute(f"""
            SELECT m.id, m.tipo, m.motivo, m.cantidad, m.stock_anterior, m.stock_nuevo,
                   m.valor_unitario, m.costo_und, m.valor_total, m.notas, m.tipo_documento,
                   tdn.nombre AS tipo_documento_nombre,
                   m.documento_numero, m.documento_fecha,
                   COALESCE(t.nombre, m.proveedor_nombre) AS proveedor_nombre,
                   TO_CHAR(m.documento_fecha, 'DD/MM/YY') || ' ' || TO_CHAR(m.created_at, 'HH24:MI') AS fecha,
                   TO_CHAR(m.documento_fecha, 'YYYY-MM-DD') AS documento_fecha_iso,
                   p_padre.nombre AS producto_padre_nombre,
                   m.presentacion_id,
                   pres.nombre AS presentacion_nombre,
                   pres.equivalencia AS presentacion_equivalencia
            FROM movimientos_inventario m
            LEFT JOIN terceros t ON t.id = m.proveedor_id
            LEFT JOIN productos p_padre ON p_padre.id = m.producto_padre_id
            LEFT JOIN presentaciones pres ON pres.id = m.presentacion_id
            LEFT JOIN tipos_documento_negocio tdn ON tdn.id = m.tipo_documento_id AND tdn.negocio_id = m.negocio_id
            WHERE m.producto_id = %s {filtro_bodega_sql}
            ORDER BY COALESCE(m.documento_fecha, m.created_at::date) ASC, m.created_at ASC, m.id ASC
        """, tuple(params_kardex)).fetchall()

        movimientos_pdf = []
        saldo_acumulado_pdf = Decimal('0')
        for r in rows:
            m_dict = dict(r)
            cant = Decimal(str(m_dict.get('cantidad') or 0))
            if m_dict.get('tipo') == 'entrada':
                saldo_acumulado_pdf += cant
            elif m_dict.get('tipo') == 'salida':
                saldo_acumulado_pdf -= cant
            m_dict['saldo_calculado'] = float(saldo_acumulado_pdf)
            m_dict['stock_nuevo'] = float(saldo_acumulado_pdf)
            movimientos_pdf.append(m_dict)

        if not es_consolidado_k:
            try:
                bod_int = int(bodega_kardex)
            except Exception:
                bod_int = 1
            prod_info = conn.execute("""
                SELECT p.costo, COALESCE(s.stock, 0.0) AS stock,
                       COALESCE(s.valor_existencia, 0.0) AS valor_existencia
                FROM productos p
                LEFT JOIN saldos_inventario s ON s.producto_id = p.id AND s.bodega = %s
                WHERE p.id = %s
            """, (bod_int, producto_id)).fetchone()
        else:
            prod_info = conn.execute("""
                SELECT p.costo, COALESCE(SUM(s.stock), 0.0) AS stock,
                       COALESCE(SUM(s.valor_existencia), 0.0) AS valor_existencia
                FROM productos p
                LEFT JOIN saldos_inventario s ON s.producto_id = p.id
                WHERE p.id = %s
                GROUP BY p.id, p.costo
            """, (producto_id,)).fetchone()

        stock_actual = float(prod_info['stock']) if prod_info and prod_info['stock'] is not None else 0.0
        costo_actual = float(prod_info['costo']) if prod_info and prod_info['costo'] is not None else 0.0
        valor_existencia = float(prod_info['valor_existencia']) if prod_info else 0.0

        usuario = session.get('nombre') or session.get('usuario') or 'Usuario'
        usuario_id = session.get('usuario_id')
        if usuario_id:
            try:
                u_row = conn.execute("SELECT nombre FROM usuarios WHERE id = %s", (usuario_id,)).fetchone()
                if u_row and u_row['nombre']:
                    usuario = u_row['nombre']
            except Exception:
                pass

        sede_str = "Vista Consolidada (Todas las sedes)" if es_consolidado_k else None
        if not es_consolidado_k:
            try:
                bod_int = int(bodega_kardex)
                cu_row = conn.execute("SELECT nombre, codigo FROM centros_utilidad WHERE id = %s AND negocio_id = %s", (bod_int, negocio_id)).fetchone()
                if cu_row:
                    sede_str = f"{cu_row['nombre']} ({cu_row['codigo']})"
                else:
                    sede_str = f"Sede #{bod_int}"
            except Exception:
                sede_str = "Sede Principal"

        pdf = _pdf_kardex_producto(
            nombre_negocio, nombre_producto, codigo_producto,
            stock_actual, costo_actual, valor_existencia,
            [dict(r) for r in rows], usuario, sede_str=sede_str
        )
        resp = Response(bytes(pdf.output()), mimetype='application/pdf')
        resp.headers['Content-Disposition'] = f"inline; filename=kardex_{producto_id}.pdf"
        return resp
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# ── Debug: Analisis Kardex vs Contabilidad por factura ────────────────────────
@bp.route('/api/debug/analisis-factura/<int:negocio_id>/<numero_doc>')
def api_debug_analisis_factura(negocio_id, numero_doc):
    """Devuelve JSON con los registros de Kardex y Contabilidad para una factura."""
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401

    conn = get_db_connection()
    try:
        kardex = conn.execute("""
            SELECT m.producto_id, m.producto_padre_id, m.nombre_producto,
                   m.cantidad, m.costo_und,
                   COALESCE(m.valor_total, m.cantidad * m.costo_und, 0) AS total,
                   m.tipo, m.documento_numero
            FROM movimientos_inventario m
            WHERE m.negocio_id = %s
              AND m.documento_numero = %s
              AND m.tipo = 'salida'
            ORDER BY m.nombre_producto
        """, (negocio_id, numero_doc)).fetchall()

        contab_rows = conn.execute("""
            SELECT mc.id, mc.cuenta, c.codigo AS cuenta_codigo, c.nombre AS cuenta_nombre,
                   mc.concepto, mc.tipo, mc.monto,
                   mc.producto_id, mc.producto_padre_id, mc.numero_documento,
                   mc.tipo_documento_id, mc.fecha
            FROM movimientos_contables mc
            LEFT JOIN cuentas_puc c ON c.codigo = mc.cuenta
            WHERE mc.negocio_id = %s
              AND (mc.numero_documento = %s OR mc.numero_documento = %s OR mc.numero_documento = %s)
            ORDER BY mc.concepto
        """, (negocio_id, f'FACTURA_DE_VENTA-{numero_doc}', str(numero_doc), f'VENTA-{numero_doc}')).fetchall()

        contab = [c for c in contab_rows if str(c['cuenta_codigo']).startswith('14') and c['tipo'] == 'credito']

        grupos = conn.execute("""
            SELECT gi.id, gi.nombre, gi.cuenta_inve_id, gi.cuenta_cos_id, gi.cuenta_ingre_id,
                   c_inv.codigo AS cod_inve, c_cos.codigo AS cod_cos, c_ingre.codigo AS cod_ingre
            FROM grupos_inventario gi
            LEFT JOIN cuentas_puc c_inv ON c_inv.id = gi.cuenta_inve_id
            LEFT JOIN cuentas_puc c_cos ON c_cos.id = gi.cuenta_cos_id
            LEFT JOIN cuentas_puc c_ingre ON c_ingre.id = gi.cuenta_ingre_id
            WHERE gi.negocio_id = %s
        """, (negocio_id,)).fetchall()

        todos_contab = [{
                'id': c['id'],
                'cuenta': c['cuenta'],
                'cuenta_codigo': c['cuenta_codigo'],
                'cuenta_nombre': c['cuenta_nombre'],
                'concepto': c['concepto'],
                'tipo': c['tipo'],
                'monto': float(c['monto']),
                'producto_id': c['producto_id'],
                'producto_padre_id': c['producto_padre_id'],
                'numero_documento': c['numero_documento'],
                'tipo_documento_id': c['tipo_documento_id'],
                'fecha': str(c['fecha']) if c.get('fecha') else None,
            } for c in contab_rows]

        return jsonify({
            'ok': True,
            'factura': numero_doc,
            'kardex': [{
                'producto_id': k['producto_id'],
                'producto_padre_id': k['producto_padre_id'],
                'nombre': k['nombre_producto'],
                'cantidad': float(k['cantidad']),
                'costo_und': float(k['costo_und']),
                'total': float(k['total']),
            } for k in kardex],
            'contabilidad_todos': todos_contab,
            'contabilidad_14': [{
                'id': c['id'],
                'cuenta': c['cuenta'],
                'cuenta_codigo': c['cuenta_codigo'],
                'cuenta_nombre': c['cuenta_nombre'],
                'concepto': c['concepto'],
                'tipo': c['tipo'],
                'monto': float(c['monto']),
                'producto_id': c['producto_id'],
                'producto_padre_id': c['producto_padre_id'],
                'numero_documento': c['numero_documento'],
                'tipo_documento_id': c['tipo_documento_id'],
                'fecha': str(c['fecha']) if c.get('fecha') else None,
            } for c in contab],
            'resumen': {
                'kardex_registros': len(kardex),
                'contab_total': len(todos_contab),
                'contab_14': len(contab),
            },
            'grupos_inventario': [{
                'nombre': g['nombre'],
                'cuenta_inve': g['cod_inve'],
                'cuenta_cos': g['cod_cos'],
                'cuenta_ingre': g['cod_ingre'],
            } for g in grupos]
        })
    except Exception as e:
        import traceback
        return jsonify({'ok': False, 'error': str(e), 'trace': traceback.format_exc()}), 500
    finally:
        conn.close()


# ── Vincular producto_id / producto_padre_id en registros contables ───────────
@bp.route('/api/inventario/<int:negocio_id>/vincular-ids-contabilidad', methods=['GET', 'POST'])
def api_vincular_ids_contabilidad(negocio_id):
    """GET=preview de matches, POST=ejecuta UPDATEs.
    Cruza movimientos_contables (Baja Inv 14* credito, producto_id NULL)
    con movimientos_inventario (salida) por nombre del componente y numero_documento.
    Acepta: numero_doc (factura especifica), producto_padre_id + rango fechas, o solo rango.
    """
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401

    numero_doc = request.args.get('numero_doc', '').strip()
    prod_padre_id = request.args.get('producto_padre_id', type=int)
    fecha_desde = request.args.get('fecha_desde', '').strip()
    fecha_hasta = request.args.get('fecha_hasta', '').strip()
    es_ejecucion = request.method == 'POST'

    conn = get_db_connection()
    try:
        # 1. Construir WHERE para Baja Inv
        where_extra = ""
        params = [negocio_id]

        if numero_doc:
            where_extra += " AND (mc.numero_documento = %s OR mc.numero_documento = %s OR mc.numero_documento = %s)"
            params.extend([str(numero_doc), f'FACTURA_DE_VENTA-{numero_doc}', f'VENTA-{numero_doc}'])

        if fecha_desde:
            where_extra += " AND mc.fecha >= %s"
            params.append(fecha_desde)
        if fecha_hasta:
            where_extra += " AND mc.fecha <= %s"
            params.append(fecha_hasta)

        # Si hay producto_padre_id, buscar los documentos que tienen salidas de ese producto
        doc_filter = ""
        if prod_padre_id and not numero_doc:
            doc_rows = conn.execute("""
                SELECT DISTINCT documento_numero FROM movimientos_inventario
                WHERE negocio_id = %s AND producto_padre_id = %s AND tipo = 'salida'
            """, (negocio_id, prod_padre_id)).fetchall()
            doc_nums = list(set([d['documento_numero'] for d in doc_rows if d['documento_numero']]))
            if doc_nums:
                placeholders = ','.join(['%s'] * len(doc_nums))
                doc_filter = f" AND mc.numero_documento IN ({placeholders})"
                params.extend(doc_nums)
            else:
                doc_filter = " AND 1=0"

        contab_rows = conn.execute(f"""
            SELECT mc.id, mc.concepto, mc.monto, mc.numero_documento,
                   mc.cuenta, mc.tipo_documento
            FROM movimientos_contables mc
            WHERE mc.negocio_id = %s
              AND mc.cuenta LIKE '14%%'
              AND (mc.tipo = 'credito' OR mc.tipo IS NULL)
              AND UPPER(mc.concepto) NOT LIKE '%%COSTO%%'
              AND mc.producto_id IS NULL
              {where_extra}
              {doc_filter}
            ORDER BY mc.concepto, mc.monto
        """, params).fetchall()

        if not contab_rows:
            return jsonify({'ok': True, 'matches': [], 'resumen': {
                'total_contab': 0, 'vinculados': 0, 'sin_kardex': 0
            }})

        # 2. Obtener Kardex salidas - misma lógica de filtros
        k_params = [negocio_id]
        k_where = ""
        if numero_doc:
            k_where += " AND m.documento_numero = %s"
            k_params.append(str(numero_doc))
        if fecha_desde:
            k_where += " AND COALESCE(m.documento_fecha, m.created_at::date) >= %s"
            k_params.append(fecha_desde)
        if fecha_hasta:
            k_where += " AND COALESCE(m.documento_fecha, m.created_at::date) <= %s"
            k_params.append(fecha_hasta)
        if prod_padre_id:
            k_where += " AND (m.producto_padre_id = %s OR m.referencia_tipo = 'produccion')"
            k_params.append(prod_padre_id)

        kardex_rows = conn.execute(f"""
            SELECT m.producto_id, m.producto_padre_id, m.nombre_producto,
                   m.documento_numero,
                   m.cantidad, m.costo_und,
                   COALESCE(m.valor_total, m.cantidad * m.costo_und, 0) AS total
            FROM movimientos_inventario m
            WHERE m.negocio_id = %s
              AND m.tipo = 'salida'
              {k_where}
            ORDER BY m.nombre_producto, COALESCE(m.valor_total, m.cantidad * m.costo_und, 0)
        """, k_params).fetchall()

        def _clean_concepto_str(s):
            s = s or ''
            s = s.replace('Baja Inv:', '').replace('BAJA INV:', '').replace('Baja Inv', '').replace('BAJA INV', '')
            return s.strip().upper()

        # Si hay prod_padre_id + numero_doc, filtrar contab_rows a solo los componentes de ese producto
        if prod_padre_id and numero_doc:
            comp_names = set()
            for k in kardex_rows:
                if k['producto_padre_id'] == prod_padre_id or not k['producto_padre_id']:
                    comp_names.add(k['nombre_producto'].strip().upper())
            if comp_names:
                contab_rows = [c for c in contab_rows
                               if _clean_concepto_str(c['concepto']) in comp_names]

        # 3. Indexar Kardex por nombre + documento
        from collections import defaultdict
        kardex_por_nombre_doc = defaultdict(list)
        for k in kardex_rows:
            nombre_norm = k['nombre_producto'].strip().upper()
            doc = str(k['documento_numero']) if k['documento_numero'] else ''
            kardex_por_nombre_doc[(nombre_norm, doc)].append({
                'producto_id': k['producto_id'],
                'producto_padre_id': k['producto_padre_id'] or prod_padre_id,
                'nombre': k['nombre_producto'],
                'total': float(k['total']),
            })

        # 4. Emparejar: cada entrada Kardex busca su contab más cercana
        matches = []
        sin_kardex = 0

        # Indexar contab por (nombre, doc)
        contab_por_grupo = defaultdict(list)
        for c in contab_rows:
            nombre_comp = _clean_concepto_str(c['concepto'])
            doc = str(c['numero_documento']) if c['numero_documento'] else ''
            contab_por_grupo[(nombre_comp, doc)].append({
                'id': c['id'],
                'concepto': c['concepto'],
                'monto': float(c['monto']),
            })

        # Iterar Kardex, cada uno busca su pareja contab más cercana
        contab_used = set()
        for (nombre_comp, doc), kardex_list in kardex_por_nombre_doc.items():
            candidatos_contab = contab_por_grupo.get((nombre_comp, doc), [])
            for k in sorted(kardex_list, key=lambda x: x['total']):
                mejor = None
                mejor_dif = float('inf')
                for j, c in enumerate(candidatos_contab):
                    if (nombre_comp, doc, j) in contab_used:
                        continue
                    dif = abs(c['monto'] - k['total'])
                    if dif < mejor_dif:
                        mejor_dif = dif
                        mejor = j
                if mejor is not None:
                    contab_used.add((nombre_comp, doc, mejor))
                    c = candidatos_contab[mejor]
                    matches.append({
                        'contab_id': c['id'],
                        'componente': c['concepto'],
                        'contab_monto': c['monto'],
                        'kardex_producto_id': k['producto_id'],
                        'kardex_producto_padre_id': k['producto_padre_id'],
                        'kardex_nombre': k['nombre'],
                        'kardex_monto': k['total'],
                        'diferencia': c['monto'] - k['total'],
                    })
                else:
                    sin_kardex += 1
                    matches.append({
                        'contab_id': None,
                        'componente': f"Baja Inv: {k['nombre']}",
                        'contab_monto': None,
                        'kardex_producto_id': k['producto_id'],
                        'kardex_producto_padre_id': k['producto_padre_id'],
                        'kardex_nombre': k['nombre'],
                        'kardex_monto': k['total'],
                        'diferencia': None,
                    })

        # 5. Ejecutar si es POST
        vinculados = 0
        if es_ejecucion:
            # Si el frontend envía matches pre-calculados, usarlos directamente
            body_matches = (request.get_json(silent=True) or {}).get('matches')
            if body_matches is not None:
                for m in body_matches:
                    cid = m.get('contab_id')
                    kpid = m.get('kardex_producto_id')
                    kppid = m.get('kardex_producto_padre_id')
                    if cid is not None and kpid is not None:
                        conn.execute("""
                            UPDATE movimientos_contables
                            SET producto_id = %s, producto_padre_id = %s
                            WHERE id = %s AND negocio_id = %s
                        """, (kpid, kppid, cid, negocio_id))
                        vinculados += 1
            else:
                for m in matches:
                    if m['contab_id'] is not None and m['kardex_producto_id'] is not None:
                        conn.execute("""
                            UPDATE movimientos_contables
                            SET producto_id = %s, producto_padre_id = %s
                            WHERE id = %s AND negocio_id = %s
                        """, (m['kardex_producto_id'], m['kardex_producto_padre_id'],
                              m['contab_id'], negocio_id))
                        vinculados += 1
            conn.commit()

        return jsonify({
            'ok': True,
            'ejecutado': es_ejecucion,
            'matches': matches,
            'resumen': {
                'total_contab': len(contab_rows),
                'vinculados': vinculados if es_ejecucion else len([m for m in matches if m['kardex_producto_id']]),
                'sin_kardex': sin_kardex,
            }
        })
    except Exception as e:
        import traceback
        return jsonify({'ok': False, 'error': str(e), 'trace': traceback.format_exc()}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/desvincular-ids-contabilidad', methods=['POST'])
def api_desvincular_ids_contabilidad(negocio_id):
    """Desvincula: pone producto_id=NULL y producto_padre_id=NULL en movimientos_contables 14*
    para un documento + producto especifico.
    Body JSON: { numero_doc: str, producto_padre_id: int }
    """
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401

    data = request.get_json(silent=True) or {}
    numero_doc = data.get('numero_doc', '').strip()
    prod_padre_id = data.get('producto_padre_id')

    if not numero_doc and not prod_padre_id:
        return jsonify({'ok': False, 'error': 'numero_doc o producto_padre_id requerido'}), 400

    conn = get_db_connection()
    try:
        # Buscar todas las entradas 14* que tengan producto_padre_id para este documento
        where_extra = ""
        params = [negocio_id]
        if numero_doc:
            where_extra += " AND (mc.numero_documento = %s OR mc.numero_documento = %s OR mc.numero_documento = %s)"
            params.extend([str(numero_doc), f'FACTURA_DE_VENTA-{numero_doc}', f'VENTA-{numero_doc}'])
        if prod_padre_id:
            where_extra += " AND mc.producto_padre_id = %s"
            params.append(prod_padre_id)

        rows = conn.execute(f"""
            SELECT mc.id, mc.concepto, mc.monto, mc.producto_id, mc.producto_padre_id
            FROM movimientos_contables mc
            WHERE mc.negocio_id = %s
              AND mc.cuenta LIKE '14%%'
              AND mc.tipo = 'credito'
              AND UPPER(mc.concepto) LIKE 'BAJA INV:%%'
              AND mc.producto_id IS NOT NULL
              {where_extra}
        """, params).fetchall()

        if not rows:
            return jsonify({'ok': True, 'desvinculados': 0, 'mensaje': 'No hay registros vinculados para desvincular'})

        row_ids = [r['id'] for r in rows]
        placeholders = ','.join(['%s'] * len(row_ids))
        conn.execute(f"""
            UPDATE movimientos_contables
            SET producto_id = NULL, producto_padre_id = NULL
            WHERE id IN ({placeholders})
        """, row_ids)
        conn.commit()

        return jsonify({
            'ok': True,
            'desvinculados': len(rows),
            'detalles': [{'id': r['id'], 'concepto': r['concepto'], 'monto': float(r['monto'])} for r in rows]
        })
    except Exception as e:
        import traceback
        return jsonify({'ok': False, 'error': str(e), 'trace': traceback.format_exc()}), 500
    finally:
        conn.close()


# ── Reparador de Costos de Venta ─────────────────────────────────────────────
def _ventas_sin_descarga(conn, negocio_id, fecha_desde, fecha_hasta, prod_padre_id=None, numero_doc=''):
    """Ventas del rango sin salidas kardex (producto_padre_id;
    simples sin receta con salida directa NO se listan) — ej. bondiola 328/FV-440.

    Contrato: lista de dicts por documento {producto_id, producto_nombre,
    pedido_id, numero_documento, tipo_documento_id, cliente_tercero_id,
    fecha ISO, cantidad float, costo_pos_total float}. Excluidas de la
    reparación automática por copia (no hay kardex contra el cual copiar).
    """
    filt = ""
    params = [negocio_id, fecha_desde, fecha_hasta]
    if prod_padre_id:
        filt += " AND pi.producto_id = %s"
        params.append(prod_padre_id)
    if numero_doc:
        bare = numero_doc.split('-')[-1].strip() if '-' in numero_doc else numero_doc
        filt += (" AND (ped.numero_documento = %s OR ped.numero_documento = %s"
                 " OR SPLIT_PART(ped.numero_documento, '-', 2) = %s)")
        params.extend([numero_doc, bare, bare])
    params.extend([negocio_id, fecha_desde, fecha_hasta])
    rows = conn.execute(f"""
        SELECT
            pi.producto_id,
            p.nombre AS producto_nombre,
            ped.id AS pedido_id,
            ped.numero_documento,
            ped.tipo_documento_id,
            COALESCE(ped.cliente_id, ped.id_tercero) AS cliente_tercero_id,
            COALESCE(ped.fecha, ped.created_at::date) AS fecha,
            SUM(pi.cantidad) AS cantidad,
            SUM(pi.cantidad * COALESCE(pi.costo_unitario, 0)) AS costo_pos_total
        FROM pedido_items pi
        JOIN pedidos ped ON ped.id = pi.pedido_id
        JOIN productos p ON p.id = pi.producto_id
        WHERE ped.negocio_id = %s
          AND (ped.estado IS NULL OR ped.estado = '' OR ped.estado NOT IN ('anulado', 'premontado'))
          AND ped.numero_documento IS NOT NULL AND ped.numero_documento != ''
          AND COALESCE(ped.fecha, ped.created_at::date) >= %s::date
          AND COALESCE(ped.fecha, ped.created_at::date) <= %s::date
          {filt}
          AND NOT EXISTS (
            SELECT 1 FROM movimientos_inventario mi
            WHERE mi.negocio_id = %s AND mi.tipo = 'salida'
              AND (
                mi.producto_padre_id = pi.producto_id
                OR (
                  mi.producto_id = pi.producto_id
                  AND mi.producto_padre_id IS NULL
                  AND NOT EXISTS (
                    SELECT 1 FROM tarjeta_estandar t WHERE t.producto_id = pi.producto_id
                  )
                )
              )
              AND COALESCE(mi.documento_fecha, mi.created_at::date) >= %s::date
              AND COALESCE(mi.documento_fecha, mi.created_at::date) <= %s::date
          )
        GROUP BY pi.producto_id, p.nombre, ped.id, ped.numero_documento,
                 ped.tipo_documento_id, COALESCE(ped.cliente_id, ped.id_tercero),
                 COALESCE(ped.fecha, ped.created_at::date)
        ORDER BY p.nombre, COALESCE(ped.fecha, ped.created_at::date), ped.id
    """, tuple(params)).fetchall()
    out = []
    for r in rows:
        f = r['fecha']
        out.append({
            'producto_id': r['producto_id'],
            'producto_nombre': r['producto_nombre'],
            'pedido_id': r['pedido_id'],
            'numero_documento': r['numero_documento'],
            'tipo_documento_id': r['tipo_documento_id'],
            'cliente_tercero_id': r['cliente_tercero_id'],
            'fecha': (f.date().isoformat() if hasattr(f, 'date') else f.isoformat()) if hasattr(f, 'isoformat') else str(f or ''),
            'cantidad': float(r['cantidad'] or 0),
            'costo_pos_total': float(r['costo_pos_total'] or 0),
        })
        d = out[-1]
        d['propuesta'] = _propuesta_sin_descarga(conn, negocio_id, d['producto_id'], d['cantidad'], d['fecha'])
        d['estado'] = _estado_sin_descarga(conn, negocio_id, d['pedido_id'], d['producto_id'], d['numero_documento'])
    return out


def _costo_historico_full(conn, negocio_id, producto_id, fecha):
    """Ultimo costo_und kardex conocido a fecha <= `fecha` (YYYY-MM-DD) + evidencia.

    Prefiere entradas (costo vigente), fallback a cualquier movimiento.
    Retorna dict {costo_und|None, origen, movimiento_id, fecha, tipo, documento} .
    """
    row = conn.execute("""
        SELECT id, costo_und, tipo, documento_numero,
               COALESCE(documento_fecha, created_at::date) AS fecha
        FROM movimientos_inventario
        WHERE negocio_id = %s AND producto_id = %s
          AND COALESCE(documento_fecha, created_at::date) <= %s::date
          AND costo_und IS NOT NULL AND costo_und > 0
        ORDER BY CASE WHEN tipo = 'entrada' THEN 0 ELSE 1 END,
                 COALESCE(documento_fecha, created_at::date) DESC, id DESC
        LIMIT 1
    """, (negocio_id, producto_id, fecha)).fetchone()
    if not row:
        return {'costo_und': None, 'origen': None, 'movimiento_id': None,
                'fecha': None, 'tipo': None, 'documento': None}
    f = row['fecha']
    return {'costo_und': float(row['costo_und']), 'origen': 'kardex',
            'movimiento_id': row['id'],
            'fecha': f.isoformat() if hasattr(f, 'isoformat') else str(f or ''),
            'tipo': row['tipo'], 'documento': row['documento_numero']}


def _costo_historico(conn, negocio_id, producto_id, fecha):
    """Compat: (costo_float|None, 'kardex'|None). Ver _costo_historico_full."""
    full = _costo_historico_full(conn, negocio_id, producto_id, fecha)
    return full['costo_und'], full['origen']


def _estado_sin_descarga(conn, negocio_id, pedido_id, producto_id, numero_doc):
    """Estado actual en las 3 tablas para una venta sin descarga.

    Retorna {pedido_items, kardex_salidas, contables_61, contables_14} con
    montos float. Lo normal: solo pedido_items con el snapshot POS.
    """
    consecutive = numero_doc.split('-')[-1].strip() if '-' in numero_doc else numero_doc
    pi_rows = conn.execute("""
        SELECT id, cantidad, COALESCE(costo_unitario, 0) AS costo_unitario,
               cantidad * COALESCE(costo_unitario, 0) AS total
        FROM pedido_items WHERE pedido_id = %s AND producto_id = %s ORDER BY id
    """, (pedido_id, producto_id)).fetchall()
    kx_rows = conn.execute("""
        SELECT id, producto_id, nombre_producto, cantidad, costo_und,
               COALESCE(valor_total, cantidad * costo_und, 0) AS total
        FROM movimientos_inventario
        WHERE negocio_id = %s AND tipo = 'salida' AND producto_padre_id = %s
          AND (documento_numero = %s OR documento_numero = %s
               OR (referencia_id = %s AND referencia_tipo LIKE 'pedido%%'))
        ORDER BY id
    """, (negocio_id, producto_id, consecutive, numero_doc, pedido_id)).fetchall()
    c61_rows = conn.execute("""
        SELECT id, cuenta, concepto, monto FROM movimientos_contables
        WHERE negocio_id = %s AND LEFT(cuenta, 2) = '61'
          AND (numero_documento = %s OR numero_documento = %s)
          AND (producto_padre_id = %s OR producto_id = %s)
        ORDER BY id
    """, (negocio_id, consecutive, numero_doc, producto_id, producto_id)).fetchall()
    c14_rows = conn.execute("""
        SELECT id, cuenta, concepto, monto, producto_id FROM movimientos_contables
        WHERE negocio_id = %s AND LEFT(cuenta, 2) = '14' AND (tipo = 'credito' OR tipo IS NULL)
          AND (numero_documento = %s OR numero_documento = %s)
          AND (producto_padre_id = %s OR producto_id = %s)
        ORDER BY id
    """, (negocio_id, consecutive, numero_doc, producto_id, producto_id)).fetchall()
    return {
        'pedido_items': [{'id': r['id'], 'cantidad': float(r['cantidad'] or 0),
                          'costo_unitario': float(r['costo_unitario'] or 0),
                          'total': float(r['total'] or 0)} for r in pi_rows],
        'kardex_salidas': [{'id': r['id'], 'producto_id': r['producto_id'],
                            'nombre': r['nombre_producto'], 'cantidad': float(r['cantidad'] or 0),
                            'costo_und': float(r['costo_und'] or 0),
                            'total': float(r['total'] or 0)} for r in kx_rows],
        'contables_61': [{'id': r['id'], 'cuenta': r['cuenta'], 'concepto': r['concepto'],
                          'monto': float(r['monto'] or 0)} for r in c61_rows],
        'contables_14': [{'id': r['id'], 'cuenta': r['cuenta'], 'concepto': r['concepto'],
                          'monto': float(r['monto'] or 0), 'producto_id': r['producto_id']} for r in c14_rows],
    }


def _propuesta_sin_descarga(conn, negocio_id, producto_id, cantidad, fecha, overrides=None):
    """Reconstruccion de costo para una venta sin descarga.

    Con tarjeta actual: componentes x costo kardex <= fecha (cero editable
    si el insumo no existia). Sin tarjeta: costo propio historico. Sin
    nada: tipo 'sin_costo'. `overrides` {componente_id: costo_und digitado}.
    """
    overrides = overrides or {}
    tarjeta = conn.execute("""
        SELECT t.componente_id, t.cantidad, p.nombre
        FROM tarjeta_estandar t
        JOIN productos p ON p.id = t.componente_id
        WHERE t.producto_id = %s
    """, (producto_id,)).fetchall()
    componentes = []
    if tarjeta:
        for t in tarjeta:
            cid = t['componente_id']
            cant = float(t['cantidad'] or 0) * float(cantidad or 0)
            if cid in overrides:
                cu, origen, ev = float(overrides[cid]), 'digitado', None
            else:
                full = _costo_historico_full(conn, negocio_id, cid, fecha)
                if full['costo_und'] is None:
                    cu, origen, ev = 0.0, 'cero', None
                else:
                    cu, origen = full['costo_und'], 'kardex'
                    ev = {'movimiento_id': full['movimiento_id'], 'fecha': full['fecha'],
                          'tipo': full['tipo'], 'documento': full['documento'],
                          'costo_und': full['costo_und']}
            componentes.append({
                'componente_id': cid, 'nombre': t['nombre'], 'cantidad': round(cant, 4),
                'costo_und': round(cu, 4), 'costo_total': round(cant * cu, 2),
                'origen': origen, 'editable': origen != 'kardex', 'evidencia': ev,
            })
        tipo = 'tarjeta'
    else:
        full = _costo_historico_full(conn, negocio_id, producto_id, fecha)
        h = full['costo_und']
        if h is None and producto_id not in overrides:
            return {'tipo': 'sin_costo', 'componentes': [], 'total': 0.0, 'cantidad': float(cantidad or 0)}
        cu = float(overrides[producto_id]) if producto_id in overrides else h
        origen = 'digitado' if producto_id in overrides else 'kardex'
        ev = None if origen == 'digitado' else {'movimiento_id': full['movimiento_id'], 'fecha': full['fecha'],
                                                'tipo': full['tipo'], 'documento': full['documento'],
                                                'costo_und': full['costo_und']}
        cant = float(cantidad or 0)
        prod = conn.execute("SELECT nombre FROM productos WHERE id = %s", (producto_id,)).fetchone()
        componentes.append({
            'componente_id': producto_id, 'nombre': prod['nombre'] if prod else f'ID {producto_id}',
            'cantidad': round(cant, 4), 'costo_und': round(cu, 4),
            'costo_total': round(cant * cu, 2), 'origen': origen, 'editable': origen != 'kardex',
            'evidencia': ev,
        })
        tipo = 'kardex_propio'
    total = round(sum(c['costo_total'] for c in componentes), 2)
    return {'tipo': tipo, 'componentes': componentes, 'total': total, 'cantidad': float(cantidad or 0)}


def _ejecutar_reparacion_sin_descarga(conn, negocio_id, pedido_id, producto_id, overrides, usuario_id):
    """Reparacion completa de una venta sin descarga (sin commit).

    Genera salidas faltantes (tarjeta actual x costos historicos/digitados),
    bajas 14*, COGS 61* y correccion de pedido_items. Contabilidad balanceada
    por construccion (61* = Σ 14* = total reconstruido).
    """
    ped = conn.execute("""
        SELECT id, numero_documento, tipo_documento_id,
               COALESCE(fecha, created_at::date) AS fecha, centro_utilidad_id
        FROM pedidos WHERE id = %s AND negocio_id = %s
    """, (pedido_id, negocio_id)).fetchone()
    if not ped:
        return {'ok': False, 'error': 'Pedido no encontrado'}
    numero_doc = ped['numero_documento'] or str(pedido_id)
    consecutive = numero_doc.split('-')[-1].strip() if '-' in numero_doc else numero_doc
    fecha = ped['fecha'].isoformat() if hasattr(ped['fecha'], 'isoformat') else str(ped['fecha'])
    items = conn.execute("""
        SELECT COALESCE(SUM(cantidad), 0) AS cant
        FROM pedido_items WHERE pedido_id = %s AND producto_id = %s
    """, (pedido_id, producto_id)).fetchone()
    qty = float(items['cant'] or 0)
    if qty <= 0:
        return {'ok': False, 'error': 'El pedido no tiene ese producto'}
    prop = _propuesta_sin_descarga(conn, negocio_id, producto_id, qty, fecha, overrides=overrides)
    if prop['tipo'] == 'sin_costo':
        return {'ok': False, 'error': 'Sin tarjeta ni kardex: no hay costo reconstruible'}
    pendientes = [c['nombre'] for c in prop['componentes'] if c['origen'] == 'cero']
    if pendientes:
        return {'ok': False, 'error': 'Insumos en cero sin digitar: ' + ', '.join(pendientes)}
    total = prop['total']
    if total <= 0:
        return {'ok': False, 'error': 'Total reconstruido en cero: digite los costos faltantes'}
    ya = conn.execute("""
        SELECT id FROM movimientos_inventario
        WHERE negocio_id = %s AND tipo = 'salida' AND producto_padre_id = %s
          AND (documento_numero = %s OR documento_numero = %s
               OR (referencia_id = %s AND referencia_tipo LIKE 'pedido%%'))
        LIMIT 1
    """, (negocio_id, producto_id, consecutive, numero_doc, pedido_id)).fetchone()
    if ya:
        return {'ok': True, 'reparado': False, 'motivo': 'ya_existe',
                'detalle': 'El documento ya tiene salidas para este producto'}
    sib = conn.execute("""
        SELECT tipo_documento, documento_numero, tipo_documento_id, referencia_tipo, bodega
        FROM movimientos_inventario
        WHERE negocio_id = %s AND referencia_id = %s AND tipo = 'salida'
        LIMIT 1
    """, (negocio_id, pedido_id)).fetchone()
    bodega = (sib['bodega'] if sib and sib['bodega'] else None) or ped['centro_utilidad_id'] or 1
    try:
        bodega = int(bodega)
    except (ValueError, TypeError):
        bodega = 1
    tipo_doc_mov = sib['tipo_documento'] if sib else 'FACTURA_DE_VENTA'
    ref_tipo = sib['referencia_tipo'] if sib and sib['referencia_tipo'] else 'pedido_tienda'
    tipo_doc_id = (sib['tipo_documento_id'] if sib and sib['tipo_documento_id'] else None) or ped['tipo_documento_id']
    padre = conn.execute("SELECT nombre, categoria FROM productos WHERE id = %s", (producto_id,)).fetchone()
    padre_nombre = padre['nombre'] if padre else f'ID {producto_id}'
    warnings = []
    salidas_ids = []
    recosteos = []
    overrides_aplicados = []
    booked = {}
    for c in prop['componentes']:
        cid, cant_c, cu = c['componente_id'], c['cantidad'], c['costo_und']
        tot_c = round(cant_c * cu, 2)
        srow = conn.execute(
            "SELECT stock, costo_und, valor_existencia FROM saldos_inventario "
            "WHERE negocio_id = %s AND producto_id = %s AND bodega = %s",
            (negocio_id, cid, bodega)).fetchone()
        stock_ant = float(srow['stock']) if srow else 0.0
        costo_ant = float(srow['costo_und']) if srow else 0.0
        val_ant = float(srow['valor_existencia']) if srow else 0.0
        stock_nvo = stock_ant - cant_c
        if stock_ant < cant_c:
            warnings.append(f"{c['nombre']}: stock {stock_ant} < requerido {cant_c} (quedará {stock_nvo})")
        val_nvo = max(0.0, round(val_ant - tot_c, 2))
        costo_nvo = round(val_nvo / stock_nvo, 6) if stock_nvo > 0 else costo_ant
        mov = conn.execute("""
            INSERT INTO movimientos_inventario
                (negocio_id, producto_id, nombre_producto, tipo, motivo,
                 cantidad, stock_anterior, stock_nuevo, registrado_por, notas,
                 valor_unitario, valor_total, costo_und, referencia_id, referencia_tipo,
                 tipo_documento, documento_numero, numero_documento, documento_fecha,
                 producto_padre_id, tipo_documento_id, bodega)
            VALUES (%s,%s,%s,'salida','venta',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING id
        """, (negocio_id, cid, c['nombre'], cant_c, stock_ant, stock_nvo, usuario_id,
              f"Reparación sin-descarga doc {numero_doc}", cu, tot_c, cu,
              pedido_id, ref_tipo, tipo_doc_mov, consecutive, consecutive, fecha,
              producto_id, tipo_doc_id, bodega)).fetchone()
        salidas_ids.append(mov['id'])
        if srow:
            conn.execute("UPDATE saldos_inventario SET stock = %s, costo_und = %s, valor_existencia = %s, updated_at = NOW() WHERE negocio_id = %s AND producto_id = %s AND bodega = %s",
                         (stock_nvo, costo_nvo, val_nvo, negocio_id, cid, bodega))
        else:
            conn.execute("INSERT INTO saldos_inventario (negocio_id, producto_id, bodega, stock, costo_und, valor_existencia) VALUES (%s,%s,%s,%s,%s,%s)",
                         (negocio_id, cid, bodega, stock_nvo, costo_nvo, val_nvo))
        conn.execute("UPDATE productos SET costo = %s WHERE id = %s AND negocio_id = %s", (costo_nvo, cid, negocio_id))
        _sync_precio(conn, negocio_id, cid)
        # Recosteo por componente: se tocó el kardex con insertos históricos
        res_rec = _recostear_producto(conn, negocio_id, cid, bodega=bodega,
                                      origen='reparacion_sin_descarga',
                                      doc_tipo=tipo_doc_mov, doc_num=consecutive,
                                      usuario_id=usuario_id)
        recosteos.append({'producto_id': cid, 'nombre': c['nombre'],
                          'movimientos_procesados': res_rec.get('movimientos_procesados', 0),
                          'movimientos_ajustados': res_rec.get('movimientos_ajustados', 0),
                          'asientos_14_ajustados': res_rec.get('asientos_14_ajustados', 0),
                          'asientos_cp_ajustados': res_rec.get('asientos_cp_ajustados', 0),
                          'pedidos_ajustados': res_rec.get('pedidos_ajustados', 0),
                          'costo_final': res_rec.get('costo_final', 0)})
        rep = conn.execute("SELECT costo_und, valor_total FROM movimientos_inventario WHERE id = %s",
                           (salidas_ids[-1],)).fetchone()
        b_cu = float(rep['costo_und'] or 0)
        b_tot = float(rep['valor_total'] or 0)
        if cid in (overrides or {}) and c.get('origen') == 'digitado':
            # El replay valora salidas al promedio corrido: reimponer lo digitado
            t_tot = round(cant_c * float(overrides[cid]), 2)
            if abs(t_tot - b_tot) > 0.01:
                conn.execute("UPDATE movimientos_inventario SET costo_und = %s, valor_unitario = %s, valor_total = %s WHERE id = %s",
                             (float(overrides[cid]), float(overrides[cid]), t_tot, salidas_ids[-1]))
                s2 = conn.execute("SELECT stock, costo_und, valor_existencia FROM saldos_inventario WHERE negocio_id = %s AND producto_id = %s AND bodega = %s",
                                  (negocio_id, cid, bodega)).fetchone()
                if s2:
                    v2 = max(0.0, round(float(s2['valor_existencia'] or 0) + (t_tot - b_tot), 2))
                    st2 = float(s2['stock'] or 0)
                    c2 = round(v2 / st2, 6) if st2 > 0 else float(s2['costo_und'] or 0)
                    conn.execute("UPDATE saldos_inventario SET costo_und = %s, valor_existencia = %s, updated_at = NOW() WHERE negocio_id = %s AND producto_id = %s AND bodega = %s",
                                 (c2, v2, negocio_id, cid, bodega))
                    conn.execute("UPDATE productos SET costo = %s WHERE id = %s AND negocio_id = %s", (c2, cid, negocio_id))
                overrides_aplicados.append({'componente_id': cid, 'nombre': c['nombre'],
                                            'recosteado': b_tot, 'digitado': t_tot})
                b_cu, b_tot = float(overrides[cid]), t_tot
        booked[cid] = {'costo_und': b_cu, 'costo_total': b_tot}
    total_booked = round(sum(b['costo_total'] for b in booked.values()), 2)
    doc_ref = conn.execute("""
        SELECT comprobante_id, tipo_documento_id, tipo_documento, fecha
        FROM movimientos_contables
        WHERE negocio_id = %s AND (numero_documento = %s OR numero_documento = %s)
        ORDER BY id LIMIT 1
    """, (negocio_id, consecutive, numero_doc)).fetchone()
    comprobante_id = doc_ref['comprobante_id'] if doc_ref and doc_ref['comprobante_id'] else None
    if not comprobante_id:
        c_next = conn.execute("SELECT nextval('seq_comprobante_id')").fetchone()
        comprobante_id = c_next[0] if c_next else None
    tipo_doc_id_c = (doc_ref['tipo_documento_id'] if doc_ref and doc_ref['tipo_documento_id'] else None) or tipo_doc_id
    tipo_doc_nombre = (doc_ref['tipo_documento'] if doc_ref and doc_ref['tipo_documento'] else None) or tipo_doc_mov or 'FACTURA_DE_VENTA'
    fecha_ref = (doc_ref['fecha'] if doc_ref and doc_ref.get('fecha') else None) or fecha
    # F2c: tercero del documento para completar lineas huerfanas
    tercero_doc = _tercero_del_comprobante(conn, negocio_id, comprobante_id)
    cta14 = conn.execute("SELECT id FROM cuentas_puc WHERE codigo = '140505' LIMIT 1").fetchone()
    cta14_id = cta14['id'] if cta14 else None
    bajas_ids = []
    for c in prop['componentes']:
        tot_c = booked[c['componente_id']]['costo_total']
        ex = conn.execute("""
            SELECT id FROM movimientos_contables
            WHERE negocio_id = %s AND LEFT(cuenta, 2) = '14' AND (tipo = 'credito' OR tipo IS NULL)
              AND (numero_documento = %s OR numero_documento = %s) AND producto_id = %s
              AND (producto_padre_id = %s OR producto_padre_id IS NULL)
            ORDER BY id LIMIT 1
        """, (negocio_id, consecutive, numero_doc, c['componente_id'], producto_id)).fetchone()
        if ex:
            conn.execute("UPDATE movimientos_contables SET monto = %s, producto_padre_id = %s WHERE id = %s", (tot_c, producto_id, ex['id']))
            bajas_ids.append(ex['id'])
        else:
            ins = conn.execute("""
                INSERT INTO movimientos_contables (negocio_id, comprobante_id, cuenta, cuenta_id, tipo, monto,
                    concepto, producto_id, producto_padre_id, numero_documento, tipo_documento,
                    tipo_documento_id, fecha, created_at)
                VALUES (%s, %s, '140505', %s, 'credito', %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)
                RETURNING id
            """, (negocio_id, comprobante_id, cta14_id, tot_c, f"Baja Inv: {c['nombre']}",
                  c['componente_id'], producto_id, consecutive, tipo_doc_nombre, tipo_doc_id_c, fecha_ref)).fetchone()
            bajas_ids.append(ins['id'] if ins else None)
    cogs = conn.execute("""
        SELECT id FROM movimientos_contables
        WHERE negocio_id = %s AND LEFT(cuenta, 2) = '61'
          AND (numero_documento = %s OR numero_documento = %s)
          AND (producto_padre_id = %s OR producto_id = %s)
        ORDER BY id LIMIT 1
    """, (negocio_id, consecutive, numero_doc, producto_id, producto_id)).fetchone()
    cogs_id = None
    if cogs:
        conn.execute("UPDATE movimientos_contables SET monto = %s, producto_id = %s, producto_padre_id = %s WHERE id = %s",
                     (total_booked, producto_id, producto_id, cogs['id']))
        cogs_id = cogs['id']
    else:
        cod61 = None
        if padre and padre.get('categoria'):
            gi = conn.execute("SELECT c.codigo AS cod FROM grupos_inventario gi LEFT JOIN cuentas_puc c ON c.id = gi.cuenta_cos_id WHERE gi.negocio_id = %s AND gi.nombre = %s",
                              (negocio_id, padre['categoria'])).fetchone()
            cod61 = gi['cod'] if gi and gi['cod'] else None
        if not cod61:
            r61 = conn.execute("SELECT codigo FROM cuentas_puc WHERE (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) AND codigo LIKE '61%%' AND acepta_movimiento IS TRUE AND LENGTH(codigo) >= 6 ORDER BY codigo ASC LIMIT 1", (negocio_id,)).fetchone()
            cod61 = r61['codigo'] if r61 else '614005'
        id61 = conn.execute("SELECT id FROM cuentas_puc WHERE codigo = %s LIMIT 1", (cod61,)).fetchone()
        ins = conn.execute("""
            INSERT INTO movimientos_contables (negocio_id, comprobante_id, tipo_documento, tipo_documento_id,
                numero_documento, cuenta, cuenta_id, concepto, tipo, monto,
                producto_id, producto_padre_id, fecha, created_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'debito', %s, %s, %s, %s, CURRENT_TIMESTAMP)
            RETURNING id
        """, (negocio_id, comprobante_id, tipo_doc_nombre, tipo_doc_id_c, consecutive,
              cod61, id61['id'] if id61 else None, f"Costo Venta: {padre_nombre}",
              total_booked, producto_id, producto_id, fecha_ref)).fetchone()
        cogs_id = ins['id'] if ins else None
    cur_pi = conn.execute("UPDATE pedido_items SET costo_unitario = %s WHERE pedido_id = %s AND producto_id = %s",
                          (round(total_booked / qty, 2), pedido_id, producto_id))
    n_pi = cur_pi.rowcount if hasattr(cur_pi, 'rowcount') else 0
    credito_total = round(sum(b['costo_total'] for b in booked.values()), 2)
    _n_terc = _backfill_tercero_voucher(conn, negocio_id, comprobante_id, tercero_doc)
    if _n_terc:
        print(f"[reparo] tercero {tercero_doc} imputado a {_n_terc} lineas comp={comprobante_id} (sin_descarga)")
    return {'ok': True, 'reparado': True, 'total': total_booked,
            'propuesto': total, 'contabilizado': total_booked,
            'salidas_ids': salidas_ids, 'bajas_ids': bajas_ids, 'cogs_id': cogs_id,
            'pedido_items_n': n_pi, 'debito_total': total_booked, 'credito_total': credito_total,
            'balanceado': abs(total_booked - credito_total) < 0.01, 'warnings': warnings,
            'tipo_propuesta': prop['tipo'], 'recosteos': recosteos,
            'overrides_aplicados': overrides_aplicados}


@bp.route('/api/inventario/<int:negocio_id>/reparar-sin-descarga', methods=['POST'])
def api_reparar_sin_descarga(negocio_id):
    """Ejecuta reparacion completa de una venta sin descarga."""
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    try:
        pedido_id = int(data.get('pedido_id') or 0)
        producto_id = int(data.get('producto_id') or 0)
    except (ValueError, TypeError):
        return jsonify({'ok': False, 'error': 'pedido_id y producto_id requeridos'}), 400
    if not pedido_id or not producto_id:
        return jsonify({'ok': False, 'error': 'pedido_id y producto_id requeridos'}), 400
    overrides = {}
    for k, v in (data.get('overrides') or {}).items():
        try:
            cid = int(k)
            val = float(v)
            if cid > 0 and val >= 0:
                overrides[cid] = val
        except (ValueError, TypeError):
            continue
    conn = get_db_connection()
    try:
        contexto = _contexto_negocio(conn, negocio_id)
        if not contexto or not _puede_gestionar_negocio(contexto):
            return jsonify({'ok': False, 'error': 'No autorizado'}), 403
        res = _ejecutar_reparacion_sin_descarga(conn, negocio_id, pedido_id, producto_id, overrides, session.get('usuario_id'))
        if not res.get('ok'):
            conn.rollback()
            return jsonify(res), 400
        conn.commit()
        return jsonify(res)
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def _tiene_diferencia_venta(dif_pi, dif_cogs):
    """Un documento necesita reparo si pedido o contable difieren (> 0.01).

    Misma regla que el botón Reparar Doc (frontend): sin redondeo previo,
    para no esconder desfases de centavos.
    """
    try:
        dpi = abs(float(dif_pi or 0))
    except (ValueError, TypeError):
        dpi = 0.0
    try:
        dco = abs(float(dif_cogs or 0))
    except (ValueError, TypeError):
        dco = 0.0
    return dpi > 0.01 or dco > 0.01


@bp.route('/api/inventario/<int:negocio_id>/reparar-costos-venta', methods=['GET', 'POST'])
def api_reparar_costos_venta(negocio_id):
    """Preview (GET) o ejecucion (POST) de reparacion de costos de venta.
    Corrige pedido_items.costo_unitario y movimientos_contables asociados.
    Si no se pasa producto_padre_id, procesa TODOS los productos con salidas en el rango.
    Si se pasa numero_doc, filtra solo esa factura.
    """
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    prod_padre_id = _int_o_none(request.args.get('producto_padre_id'))
    numero_doc = request.args.get('numero_doc', '').strip()
    fecha_desde = request.args.get('fecha_desde', '').strip()
    fecha_hasta = request.args.get('fecha_hasta', '').strip()
    es_ejecucion = request.method == 'POST'
    if not fecha_desde or not fecha_hasta:
        return jsonify({'ok': False, 'error': 'Fechas requeridas'}), 400
    conn = get_db_connection()
    try:
        contexto = _contexto_negocio(conn, negocio_id)
        if not contexto or not _puede_gestionar_negocio(contexto):
            return jsonify({'ok': False, 'error': 'No autorizado'}), 403
        # 1. Obtener salidas — filtrar por producto padre si se indica, si no todos
        if prod_padre_id:
            padre = conn.execute(
                "SELECT id, nombre FROM productos WHERE id = %s AND negocio_id = %s",
                (prod_padre_id, negocio_id)
            ).fetchone()
            if not padre:
                return jsonify({'ok': False, 'error': 'Producto padre no encontrado'}), 404

        where_extra = ""
        params_where = [negocio_id]
        if prod_padre_id:
            where_extra += " AND m.producto_padre_id = %s"
            params_where.append(prod_padre_id)
        if numero_doc:
            where_extra += " AND m.documento_numero = %s"
            params_where.append(str(numero_doc))
        params_where.extend([fecha_desde, fecha_hasta])
        salidas = conn.execute(f"""
            SELECT
                m.id AS movimiento_id,
                m.documento_numero,
                m.tipo_documento,
                m.tipo_documento_id,
                COALESCE(m.documento_fecha, m.created_at::date) AS fecha,
                m.producto_padre_id,
                m.producto_id,
                m.nombre_producto,
                m.cantidad,
                m.costo_und,
                COALESCE(m.valor_total, m.cantidad * m.costo_und, 0) AS costo_total
            FROM movimientos_inventario m
            WHERE m.negocio_id = %s
              AND m.producto_padre_id IS NOT NULL
              AND m.tipo = 'salida'
              {where_extra}
              AND COALESCE(m.documento_fecha, m.created_at::date) >= %s
              AND COALESCE(m.documento_fecha, m.created_at::date) <= %s
            ORDER BY m.producto_padre_id, m.documento_numero, m.nombre_producto
        """, params_where).fetchall()
        sin_descarga = _ventas_sin_descarga(conn, negocio_id, fecha_desde, fecha_hasta,
                                            prod_padre_id=prod_padre_id, numero_doc=numero_doc)
        monto_sd = round(sum(s['costo_pos_total'] for s in sin_descarga), 2)
        if not salidas:
            return jsonify({'ok': True, 'productos': [], 'ventas_sin_descarga': sin_descarga, 'resumen': {
                'total_productos': 0, 'total_facturas': 0, 'con_diferencia': 0, 'monto_corregir': 0,
                'total_sin_descarga': len(sin_descarga), 'monto_sin_descarga': monto_sd,
            }})
        # Obtener nombres de productos padres
        padres_ids = list(set(s['producto_padre_id'] for s in salidas))
        placeholders = ','.join(['%s'] * len(padres_ids))
        padres_rows = conn.execute(f"""
            SELECT id, nombre FROM productos WHERE id IN ({placeholders}) AND negocio_id = %s
        """, padres_ids + [negocio_id]).fetchall()
        padres_map = {p['id']: p['nombre'] for p in padres_rows}
        # Mapear nombres y codigos de tipos de documento desde tipos_documento_negocio
        td_rows = conn.execute(
            "SELECT id, codigo, nombre FROM tipos_documento_negocio WHERE negocio_id = %s",
            (negocio_id,)
        ).fetchall()
        td_nombre_map = {}
        td_codigo_map = {}
        for td in td_rows:
            td_nombre_map[td['codigo'].upper()] = td['nombre']
            td_nombre_map[td['codigo'].lower()] = td['nombre']
            td_codigo_map[td['id']] = td['codigo']
        # 2. Agrupar por producto padre > factura
        por_producto = {}
        for s in salidas:
            ppid = s['producto_padre_id']
            doc = s['documento_numero']
            if ppid not in por_producto:
                por_producto[ppid] = {}
            if doc not in por_producto[ppid]:
                tipo_doc_codigo = s['tipo_documento'] or 'FACTURA_DE_VENTA'
                tipo_doc_nombre = td_nombre_map.get(tipo_doc_codigo, td_nombre_map.get(tipo_doc_codigo.upper(), tipo_doc_codigo.replace('_', ' ')))
                td_id = s['tipo_documento_id']
                td_code = td_codigo_map.get(td_id, tipo_doc_codigo) if td_id else tipo_doc_codigo
                por_producto[ppid][doc] = {
                    'documento_numero': doc,
                    'tipo_documento': tipo_doc_nombre,
                    'tipo_documento_codigo': td_code,
                    'fecha': s['fecha'].isoformat() if s['fecha'] else '',
                    'componentes': [],
                    'costo_real_kardex': 0,
                }
            ff = por_producto[ppid][doc]
            raw_costo = s['costo_total'] if s['costo_total'] is not None else (s['cantidad'] * (s['costo_und'] or 0))
            comp_costo_dec = Decimal(str(raw_costo)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            comp_costo_flt = float(comp_costo_dec)
            ff['componentes'].append({
                'id': s['movimiento_id'],
                'producto_id': s['producto_id'],
                'nombre': s['nombre_producto'],
                'cantidad': float(s['cantidad']),
                'costo_und': float(s['costo_und'] or 0),
                'costo_total': comp_costo_flt,
            })
            if '_costo_real_dec' not in ff:
                ff['_costo_real_dec'] = Decimal('0.00')
            ff['_costo_real_dec'] += comp_costo_dec
            ff['costo_real_kardex'] = float(ff['_costo_real_dec'])
        # 3. Para cada producto > factura: buscar costos actuales
        todos_resultados = []
        for ppid, docs in por_producto.items():
            nombre_padre = padres_map.get(ppid, f'ID {ppid}')
            padre_row = conn.execute("SELECT nombre FROM productos WHERE id = %s", (ppid,)).fetchone()
            padre_nombre = padre_row['nombre'] if padre_row else ''
            facturas_producto = []
            for doc_num, f in docs.items():
                consecutive = doc_num.split('-')[-1].strip() if '-' in doc_num else doc_num
                td_code = f.get('tipo_documento_codigo', 'FACTURA_DE_VENTA')
                num_completo = f"{td_code}-{consecutive}"
                
                # Detectar tipo de referencia o produccion
                ref_row = conn.execute("""
                    SELECT DISTINCT referencia_tipo, referencia_id
                    FROM movimientos_inventario
                    WHERE negocio_id = %s AND producto_padre_id = %s AND documento_numero = %s
                    LIMIT 1
                """, (negocio_id, ppid, doc_num)).fetchone()
                ref_type = ref_row['referencia_tipo'] if ref_row else None
                ref_id = ref_row['referencia_id'] if ref_row else None
                ref_id_int = _int_o_none(ref_id)

                es_produccion = (ref_type == 'produccion') or ('PRODUCC' in (td_code or '').upper()) or ('PRODUCC' in (f.get('tipo_documento') or '').upper())
                if not es_produccion:
                    chk_prod = conn.execute("""
                        SELECT 1 FROM movimientos_inventario
                        WHERE negocio_id = %s AND producto_id = %s AND tipo = 'entrada' AND referencia_tipo = 'produccion'
                          AND (documento_numero = %s OR documento_numero = %s)
                        LIMIT 1
                    """, (negocio_id, ppid, consecutive, doc_num)).fetchone()
                    if chk_prod:
                        es_produccion = True

                costo_real = f['costo_real_kardex']

                if es_produccion:
                    grupo_tipo = 'produccion'
                    grupo_label = 'Grupo 2 (Producción)'
                    # Cantidad elaborada en la entrada de producción
                    qty_row = conn.execute("""
                        SELECT SUM(cantidad) FROM movimientos_inventario
                        WHERE negocio_id = %s AND producto_id = %s AND tipo = 'entrada'
                          AND referencia_tipo = 'produccion' AND (documento_numero = %s OR referencia_id = %s OR documento_numero = %s)
                    """, (negocio_id, ppid, doc_num, ref_id, consecutive)).fetchone()
                    qty = float(qty_row[0]) if (qty_row and qty_row[0] is not None) else 0.0
                    
                    # Asiento contable principal: 14* Débito del producto elaborado
                    deb_row = conn.execute("""
                        SELECT SUM(monto) AS total_deb, ARRAY_AGG(id) AS ids
                        FROM movimientos_contables
                        WHERE negocio_id = %s
                          AND (numero_documento = %s OR numero_documento = %s)
                          AND (
                              tipo_documento ILIKE '%%PRODUC%%'
                              OR tipo_documento ILIKE '%%REPORTE%%'
                              OR tipo_documento ILIKE '%%ENSAMBLE%%'
                              OR REPLACE(UPPER(tipo_documento), '_', ' ') = REPLACE(UPPER(%s), '_', ' ')
                          )
                          AND LEFT(cuenta, 2) = '14'
                          AND tipo = 'debito'
                          AND (
                              producto_id = %s
                              OR producto_padre_id = %s
                              OR UPPER(concepto) = UPPER(%s)
                              OR UPPER(concepto) LIKE '%%' || UPPER(%s) || '%%'
                              OR (producto_id IS NULL AND producto_padre_id IS NULL)
                          )
                    """, (negocio_id, consecutive, doc_num, td_code, ppid, ppid, padre_nombre, padre_nombre)).fetchone()
                    contab_monto = float(deb_row['total_deb']) if (deb_row and deb_row['total_deb'] is not None) else 0.0
                    contab_ids = list(deb_row['ids']) if (deb_row and deb_row['ids']) else []
                    
                    costo_unitario_real = costo_real / qty if qty > 0 else 0.0
                    costo_unitario_contable = contab_monto / qty if qty > 0 else 0.0
                    dif = contab_monto - costo_real
                    
                    pi_id = None
                    costo_actual_pi = costo_unitario_contable
                    dif_pi = 0.0
                    dif_cogs = dif
                    cogs_monto = contab_monto
                    cogs_ids = contab_ids

                    # Contrapartidas de inventario (14xxx creditos de produccion)
                    contras_raw = conn.execute("""
                        SELECT id, monto, cuenta, concepto, producto_id, producto_padre_id
                        FROM movimientos_contables
                        WHERE negocio_id = %s
                          AND (numero_documento = %s OR numero_documento = %s)
                          AND (
                              tipo_documento ILIKE '%%PRODUC%%'
                              OR tipo_documento ILIKE '%%REPORTE%%'
                              OR tipo_documento ILIKE '%%ENSAMBLE%%'
                              OR REPLACE(UPPER(tipo_documento), '_', ' ') = REPLACE(UPPER(%s), '_', ' ')
                          )
                          AND LEFT(cuenta, 2) = '14'
                          AND tipo = 'credito'
                          AND UPPER(concepto) NOT LIKE '%%COSTO%%'
                          AND (producto_padre_id = %s OR producto_padre_id IS NULL)
                        ORDER BY id
                    """, (negocio_id, consecutive, doc_num, td_code, ppid)).fetchall()
                    # Líneas de producción individuales si aplica
                    prod_entries = conn.execute("""
                        SELECT id, cantidad, costo_und, COALESCE(valor_total, cantidad * costo_und, 0) AS total
                        FROM movimientos_inventario
                        WHERE negocio_id = %s AND producto_id = %s AND tipo = 'entrada'
                          AND referencia_tipo = 'produccion' AND (documento_numero = %s OR referencia_id = %s OR documento_numero = %s)
                        ORDER BY id
                    """, (negocio_id, ppid, doc_num, ref_id, consecutive)).fetchall()
                    lineas_detalle = [{'id': pe['id'], 'cantidad': float(pe['cantidad'] or 0)} for pe in prod_entries]
                else:
                    grupo_tipo = 'venta'
                    grupo_label = 'Grupo 3 (Venta)'
                    # Cantidad vendida en pedido_items
                    qty_row = conn.execute("""
                        SELECT SUM(pi.cantidad) AS cant_vendida,
                               SUM(pi.cantidad * COALESCE(pi.costo_unitario, 0)) AS costo_total_ped,
                               MAX(pi.id) AS max_pi_id
                        FROM pedido_items pi
                        JOIN pedidos p ON p.id = pi.pedido_id
                        WHERE p.negocio_id = %s AND pi.producto_id = %s
                          AND (
                              p.numero_documento = %s 
                              OR p.numero_documento = %s 
                              OR SPLIT_PART(p.numero_documento, '-', 2) = %s 
                              OR p.id = %s
                          )
                    """, (negocio_id, ppid, doc_num, consecutive, consecutive, ref_id_int)).fetchone()
                    qty = float(qty_row['cant_vendida']) if (qty_row and qty_row['cant_vendida'] is not None) else 0.0
                    costo_total_pi = float(qty_row['costo_total_ped']) if (qty_row and qty_row['costo_total_ped'] is not None) else 0.0
                    pi_id = qty_row['max_pi_id'] if (qty_row and qty_row['max_pi_id']) else None

                    # Obtener líneas individuales del pedido para mostrar desglose (ej: 1 + 24)
                    lineas_pi = conn.execute("""
                        SELECT pi.id, pi.cantidad, pi.precio_unitario, COALESCE(pi.costo_unitario, 0) AS costo_unitario
                        FROM pedido_items pi
                        JOIN pedidos p ON p.id = pi.pedido_id
                        WHERE p.negocio_id = %s AND pi.producto_id = %s
                          AND (
                              p.numero_documento = %s 
                              OR p.numero_documento = %s 
                              OR SPLIT_PART(p.numero_documento, '-', 2) = %s 
                              OR p.id = %s
                          )
                        ORDER BY pi.id
                    """, (negocio_id, ppid, doc_num, consecutive, consecutive, ref_id_int)).fetchall()

                    lineas_detalle = []
                    for li in lineas_pi:
                        lineas_detalle.append({
                            'id': li['id'],
                            'cantidad': float(li['cantidad'] or 0),
                            'precio_unitario': float(li['precio_unitario'] or 0),
                            'costo_unitario': float(li['costo_unitario'] or 0),
                        })
                    
                    # COGS (61*) — SUM
                    cogs_row = conn.execute("""
                        SELECT SUM(monto) AS total_cogs, ARRAY_AGG(id) AS ids
                        FROM movimientos_contables
                        WHERE negocio_id = %s
                          AND (
                              numero_documento = %s 
                              OR numero_documento = %s 
                              OR SPLIT_PART(numero_documento, '-', 2) = %s
                          )
                          AND (
                              REPLACE(UPPER(tipo_documento), '_', ' ') = REPLACE(UPPER(%s), '_', ' ')
                              OR tipo_documento ILIKE '%%VENTA%%'
                              OR tipo_documento ILIKE '%%FACTURA%%'
                          )
                          AND LEFT(cuenta, 2) = '61'
                          AND (
                              (producto_padre_id = %s OR producto_id = %s)
                              OR (
                                  (producto_padre_id IS NULL AND producto_id IS NULL)
                                  AND (
                                      UPPER(concepto) = 'COSTO VENTA: ' || UPPER(%s)
                                      OR UPPER(concepto) = 'COSTO DE VENTA: ' || UPPER(%s)
                                      OR UPPER(concepto) LIKE '%%' || UPPER(%s) || '%%'
                                  )
                              )
                          )
                    """, (negocio_id, doc_num, consecutive, consecutive, td_code, ppid, ppid, padre_nombre, padre_nombre, padre_nombre)).fetchone()
                    cogs_monto = float(cogs_row['total_cogs']) if (cogs_row and cogs_row['total_cogs'] is not None) else 0.0
                    cogs_ids = list(cogs_row['ids']) if (cogs_row and cogs_row['ids']) else []
                    
                    costo_unitario_real = costo_real / qty if qty > 0 else 0.0
                    costo_actual_pi = costo_total_pi / qty if qty > 0 else 0.0
                    dif_pi = costo_total_pi - costo_real
                    dif_cogs = cogs_monto - costo_real

                    # Contrapartidas de inventario (14xxx creditos de venta)
                    contras_raw = conn.execute("""
                        SELECT id, monto, cuenta, concepto, producto_id, producto_padre_id
                        FROM movimientos_contables
                        WHERE negocio_id = %s
                          AND (
                              numero_documento = %s 
                              OR numero_documento = %s 
                              OR SPLIT_PART(numero_documento, '-', 2) = %s
                          )
                          AND (
                              REPLACE(UPPER(tipo_documento), '_', ' ') = REPLACE(UPPER(%s), '_', ' ')
                              OR tipo_documento ILIKE '%%VENTA%%'
                              OR tipo_documento ILIKE '%%FACTURA%%'
                          )
                          AND LEFT(cuenta, 2) = '14'
                          AND (tipo = 'credito' OR tipo IS NULL)
                          AND UPPER(concepto) NOT LIKE '%%COSTO%%'
                          AND (producto_padre_id = %s OR producto_padre_id IS NULL)
                        ORDER BY id
                    """, (negocio_id, doc_num, consecutive, consecutive, td_code, ppid)).fetchall()
                # Emparejamiento inteligente 1 a 1 de insumos de Kardex con asientos 14*
                matched_cids = set()
                contras_list = []

                for comp in f['componentes']:
                    comp_pid = comp.get('producto_id')
                    comp_nombre = (comp.get('nombre') or '').strip().upper()
                    comp_total = float(comp.get('costo_total') or 0)

                    candidatos = []
                    for c in contras_raw:
                        if c['id'] in matched_cids:
                            continue
                        c_pid = c.get('producto_id')
                        c_ppid = c.get('producto_padre_id')
                        
                        # Si ya tiene producto_padre_id y no coincide con este plato, omitir
                        if c_ppid is not None and c_ppid != ppid:
                            continue

                        concepto_upper = (c['concepto'] or '').strip().upper()
                        monto_c = float(c['monto'] or 0)

                        if c_pid and c_pid == comp_pid:
                            candidatos.append((0, abs(monto_c - comp_total), c, 'producto_id'))
                        elif comp_nombre in concepto_upper or concepto_upper.replace('BAJA INV:', '').strip() in comp_nombre:
                            candidatos.append((1, abs(monto_c - comp_total), c, 'nombre'))

                    if candidatos:
                        candidatos.sort(key=lambda x: (x[0], x[1]))
                        best_c = candidatos[0][2]
                        best_match_tipo = candidatos[0][3]
                        matched_cids.add(best_c['id'])
                        contras_list.append({
                            'id': best_c['id'],
                            'concepto': (best_c['concepto'] or best_c['cuenta'] or '').strip(),
                            'cuenta': best_c['cuenta'],
                            'monto_actual': float(best_c['monto'] or 0),
                            'producto_id': best_c.get('producto_id'),
                            'producto_padre_id': best_c.get('producto_padre_id'),
                            'esta_vinculado': bool(best_c.get('producto_id')),
                            'comp_nombre': comp['nombre'],
                            'match_tipo': best_match_tipo,
                        })

                # Incluir asientos 14* de este documento que tengan producto_padre_id explícito y no hayan sido emparejados
                for c in contras_raw:
                    if c['id'] not in matched_cids and c.get('producto_padre_id') == ppid:
                        matched_cids.add(c['id'])
                        contras_list.append({
                            'id': c['id'],
                            'concepto': (c['concepto'] or c['cuenta'] or '').strip(),
                            'cuenta': c['cuenta'],
                            'monto_actual': float(c['monto'] or 0),
                            'producto_id': c.get('producto_id'),
                            'producto_padre_id': c.get('producto_padre_id'),
                            'esta_vinculado': bool(c.get('producto_id')),
                            'comp_nombre': c['concepto'],
                            'match_tipo': 'producto_padre_id',
                        })

                facturas_producto.append({
                    'documento_numero': doc_num,
                    'tipo_documento': f['tipo_documento'],
                    'tipo_documento_codigo': td_code,
                    'grupo_tipo': grupo_tipo,
                    'grupo_label': grupo_label,
                    'fecha': f['fecha'],
                    'componentes': f['componentes'],
                    'cantidad_base': qty,
                    'costo_real_kardex': costo_real,
                    'costo_unitario_real': round(costo_unitario_real, 2),
                    'pedido_item': {
                        'id': pi_id,
                        'costo_unitario_actual': round(costo_actual_pi, 2),
                        'diferencia': dif_pi,
                    },
                    'cogs_contable': {
                        'ids': cogs_ids,
                        'monto_actual': cogs_monto,
                        'diferencia': dif_cogs,
                    },
                    'contrapartidas': contras_list,
                    'tiene_diferencia': _tiene_diferencia_venta(dif_pi, dif_cogs),
                    'num_lineas': len(lineas_detalle),
                    'lineas_detalle': lineas_detalle,
                })
            con_dif = sum(1 for ff in facturas_producto if ff['tiene_diferencia'])
            total_contable = sum(ff['cogs_contable']['monto_actual'] for ff in facturas_producto if ff['cogs_contable']['ids'])
            total_kardex = sum(ff['costo_real_kardex'] for ff in facturas_producto)
            todos_resultados.append({
                'producto_padre_id': ppid,
                'producto_padre_nombre': nombre_padre,
                'facturas': facturas_producto,
                'con_diferencia': con_dif,
                'costo_total_contable': total_contable,
                'costo_total_kardex': total_kardex,
            })
        # 4. Si es ejecucion, aplicar cambios
        cambios_aplicados = 0
        if es_ejecucion:
            for prod_res in todos_resultados:
                for r in prod_res['facturas']:
                    if not r['tiene_diferencia']:
                        continue
                    cant = r.get('cantidad_base', 0)
                    consecutive_r = r['documento_numero'].split('-')[-1].strip() if '-' in r['documento_numero'] else r['documento_numero']
                    
                    if r.get('grupo_tipo') == 'produccion':
                        nuevo_costo_und = r['costo_real_kardex'] / cant if cant > 0 else 0
                        # Actualizar entrada en movimientos_inventario
                        conn.execute("""
                            UPDATE movimientos_inventario
                            SET costo_und = %s, valor_total = %s
                            WHERE negocio_id = %s AND producto_id = %s AND tipo = 'entrada' AND referencia_tipo = 'produccion'
                              AND (documento_numero = %s OR documento_numero = %s)
                        """, (nuevo_costo_und, r['costo_real_kardex'], negocio_id, prod_res['producto_padre_id'], r['documento_numero'], consecutive_r))
                        
                        # Actualizar asiento 14* debito
                        if r['cogs_contable']['ids'] and abs(r['cogs_contable']['diferencia']) > 0.01:
                            ids_14 = r['cogs_contable']['ids']
                            conn.execute(
                                "UPDATE movimientos_contables SET monto = %s WHERE id = %s",
                                (r['costo_real_kardex'], ids_14[0])
                            )
                            if len(ids_14) > 1:
                                ids_borrar = ids_14[1:]
                                placeholders = ','.join(['%s'] * len(ids_borrar))
                                conn.execute(f"DELETE FROM movimientos_contables WHERE id IN ({placeholders})", ids_borrar)
                            cambios_aplicados += 1
                    else:
                        if cant > 0 and abs(r['pedido_item']['diferencia']) > 0.01:
                            nuevo_costo_und = round(r['costo_real_kardex'] / cant, 2)
                            if r['pedido_item']['id']:
                                conn.execute("UPDATE pedido_items SET costo_unitario = %s WHERE id = %s", (nuevo_costo_und, r['pedido_item']['id']))
                            conn.execute("""
                                UPDATE pedido_items
                                SET costo_unitario = %s
                                WHERE id IN (
                                    SELECT pi.id
                                    FROM pedido_items pi
                                    JOIN pedidos p ON p.id = pi.pedido_id
                                    WHERE p.negocio_id = %s AND pi.producto_id = %s
                                      AND (
                                          p.numero_documento = %s 
                                          OR p.numero_documento = %s 
                                          OR SPLIT_PART(p.numero_documento, '-', 2) = %s 
                                          OR p.id::text = %s
                                      )
                                )
                            """, (nuevo_costo_und, negocio_id, prod_res['producto_padre_id'], r['documento_numero'], consecutive_r, consecutive_r, consecutive_r))
                            cambios_aplicados += 1
                        if r['cogs_contable']['ids'] and abs(r['cogs_contable']['diferencia']) > 0.01:
                            ids_61 = r['cogs_contable']['ids']
                            conn.execute(
                                "UPDATE movimientos_contables SET monto = %s WHERE id = %s",
                                (r['costo_real_kardex'], ids_61[0])
                            )
                            if len(ids_61) > 1:
                                ids_borrar = ids_61[1:]
                                placeholders = ','.join(['%s'] * len(ids_borrar))
                                conn.execute(f"DELETE FROM movimientos_contables WHERE id IN ({placeholders})", ids_borrar)
                            cambios_aplicados += 1
                        for c in r.get('contrapartidas', []):
                            for comp in r.get('componentes', []):
                                if (c.get('producto_id') and c.get('producto_id') == comp.get('producto_id')) or (c.get('comp_nombre') == comp.get('nombre')):
                                    if abs(c['monto_actual'] - comp['costo_total']) > 0.01:
                                        conn.execute(
                                            "UPDATE movimientos_contables SET monto = %s WHERE id = %s",
                                            (comp['costo_total'], c['id'])
                                        )
                                        cambios_aplicados += 1
                                    break
            conn.commit()
        # 5. Resumen
        total_facturas = sum(len(pr['facturas']) for pr in todos_resultados)
        con_diferencia = sum(pr['con_diferencia'] for pr in todos_resultados)
        monto_corregir = 0
        for pr in todos_resultados:
            for ff in pr['facturas']:
                if ff['tiene_diferencia']:
                    monto_corregir += abs(ff['pedido_item']['diferencia'])
        return jsonify({
            'ok': True,
            'ejecutado': es_ejecucion,
            'cambios_aplicados': cambios_aplicados,
            'resumen': {
                'total_productos': len(todos_resultados),
                'total_facturas': total_facturas,
                'con_diferencia': con_diferencia,
                'monto_corregir': round(monto_corregir, 2),
                'total_sin_descarga': len(sin_descarga), 'monto_sin_descarga': monto_sd,
            },
            'productos': todos_resultados,
            'ventas_sin_descarga': sin_descarga,
        })
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/reparar-costos-preview', methods=['GET'])
def api_reparar_costos_preview(negocio_id):
    """Preview de diferencias de costos. Detecta automaticamente:
    - Grupo 2 (produccion): tiene entradas kardex con referencia_tipo='produccion'
    - Grupo 3 (ventas): tiene salidas kardex normales
    Retorna asientos contables correctos segun el tipo.
    """
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401

    prod_padre_id = request.args.get('producto_padre_id', type=int)
    fecha_desde = request.args.get('fecha_desde', '').strip()
    fecha_hasta = request.args.get('fecha_hasta', '').strip()
    numero_doc = request.args.get('numero_doc', '').strip()

    if not fecha_desde or not fecha_hasta:
        return jsonify({'ok': False, 'error': 'Fechas requeridas'}), 400

    conn = get_db_connection()
    try:
        contexto = _contexto_negocio(conn, negocio_id)
        if not contexto or not _puede_gestionar_negocio(contexto):
            return jsonify({'ok': False, 'error': 'No autorizado'}), 403

        # 1. Obtener productos con movimientos en el rango
        where_extra = ""
        params = [negocio_id, fecha_desde, fecha_hasta]
        if prod_padre_id:
            where_extra = "AND m.producto_padre_id = %s"
            params.append(prod_padre_id)
        if numero_doc:
            where_extra += " AND m.documento_numero = %s"
            params.append(str(numero_doc))

        # Detectar tipo de producto: produccion o venta
        productos_tipo = conn.execute(f"""
            SELECT DISTINCT
                COALESCE(m.producto_padre_id, m.producto_id) AS prod_id,
                CASE
                    WHEN EXISTS (
                        SELECT 1 FROM movimientos_inventario mi2
                        WHERE mi2.negocio_id = m.negocio_id
                          AND mi2.producto_id = COALESCE(m.producto_padre_id, m.producto_id)
                          AND mi2.tipo = 'entrada'
                          AND mi2.referencia_tipo = 'produccion'
                    ) THEN 'produccion'
                    ELSE 'venta'
                END AS tipo_producto
            FROM movimientos_inventario m
            WHERE m.negocio_id = %s
              AND COALESCE(m.documento_fecha, m.created_at::date) >= %s
              AND COALESCE(m.documento_fecha, m.created_at::date) <= %s
              {where_extra}
        """, params).fetchall()

        tipo_map = {r['prod_id']: r['tipo_producto'] for r in productos_tipo}

        # 2. Para cada tipo, buscar los asientos correspondientes
        todos_resultados = []

        # Grupo 2: Productos de produccion
        prod_produccion = [pid for pid, t in tipo_map.items() if t == 'produccion']
        if prod_produccion:
            ph = ','.join(['%s'] * len(prod_produccion))
            docs_prod = conn.execute(f"""
                SELECT DISTINCT documento_numero
                FROM movimientos_inventario
                WHERE negocio_id = %s AND producto_id IN ({ph})
                  AND tipo = 'entrada' AND referencia_tipo = 'produccion'
                  AND COALESCE(documento_fecha, created_at::date) >= %s
                  AND COALESCE(documento_fecha, created_at::date) <= %s
            """, [negocio_id] + prod_produccion + [fecha_desde, fecha_hasta]).fetchall()

            for doc_row in docs_prod:
                doc_num = str(doc_row['documento_numero'])
                for ppid in prod_produccion:
                    # Buscar entrada kardex del producto terminado
                    kardex_prod = conn.execute("""
                        SELECT id, cantidad, costo_und,
                               COALESCE(valor_total, cantidad * costo_und, 0) AS total
                        FROM movimientos_inventario
                        WHERE negocio_id = %s AND producto_id = %s
                          AND tipo = 'entrada' AND referencia_tipo = 'produccion'
                          AND documento_numero = %s
                        LIMIT 1
                    """, (negocio_id, ppid, doc_num)).fetchone()

                    if not kardex_prod:
                        continue

                    # Buscar asiento 14xx debito (producto terminado) - buscar por cuenta, no por concepto
                    contab_debito = conn.execute("""
                        SELECT id, monto, concepto
                        FROM movimientos_contables
                        WHERE negocio_id = %s
                          AND cuenta LIKE '14%%' AND tipo = 'debito'
                          AND numero_documento = %s
                        ORDER BY id
                        LIMIT 1
                    """, (negocio_id, doc_num)).fetchone()

                    # Buscar asientos 14xx credito (materias primas de produccion)
                    # Excluir BAJA INV (es de ventas) y COSTO (es de costo de venta)
                    contab_creditos = conn.execute("""
                        SELECT id, monto, concepto, cuenta
                        FROM movimientos_contables
                        WHERE negocio_id = %s
                          AND cuenta LIKE '14%%' AND tipo = 'credito'
                          AND numero_documento = %s
                          AND UPPER(concepto) NOT LIKE '%%COSTO%%'
                          AND UPPER(concepto) NOT LIKE '%%BAJA%%'
                        ORDER BY id
                    """, (negocio_id, doc_num)).fetchall()

                    # Buscar salidas kardex de materias primas (las que alimentan la produccion)
                    # Las materias primas salen con referencia_tipo='produccion' y referencia_id apuntando a la produccion
                    ref_id = conn.execute("""
                        SELECT referencia_id FROM movimientos_inventario
                        WHERE negocio_id = %s AND producto_id = %s
                          AND tipo = 'entrada' AND referencia_tipo = 'produccion'
                          AND documento_numero = %s
                        LIMIT 1
                    """, (negocio_id, ppid, doc_num)).fetchone()

                    mp_kardex = []
                    if ref_id and ref_id['referencia_id']:
                        mp_kardex = conn.execute("""
                            SELECT producto_id, nombre_producto,
                                   COALESCE(valor_total, cantidad * costo_und, 0) AS total
                            FROM movimientos_inventario
                            WHERE negocio_id = %s
                              AND tipo = 'salida'
                              AND referencia_tipo = 'produccion'
                              AND referencia_id = %s
                            ORDER BY nombre_producto
                        """, (negocio_id, ref_id['referencia_id'])).fetchall()

                    # Indexar kardex MP por nombre
                    mp_por_nombre = {}
                    for mp in mp_kardex:
                        nombre = mp['nombre_producto'].strip().upper()
                        mp_por_nombre[nombre] = {
                            'producto_id': mp['producto_id'],
                            'nombre': mp['nombre_producto'],
                            'total': float(mp['total']),
                        }

                    # Emparejar creditos contables con kardex MP
                    contrapartidas = []
                    total_contab_debito = float(contab_debito['monto']) if contab_debito else 0
                    total_contab_creditos = 0
                    for c in contab_creditos:
                        nombre_c = (c['concepto'] or '').strip().upper()
                        match = mp_por_nombre.get(nombre_c)
                        if not match:
                            match = next((v for k, v in mp_por_nombre.items() if k in nombre_c or nombre_c in k), None)
                        contrapartidas.append({
                            'id': c['id'],
                            'concepto': c['concepto'],
                            'monto': float(c['monto']),
                            'kardex_nombre': match['nombre'] if match else None,
                            'kardex_total': match['total'] if match else None,
                            'match': match is not None,
                        })
                        total_contab_creditos += float(c['monto'])

                    kardex_total = float(kardex_prod['total'])
                    nombre_prod = conn.execute(
                        "SELECT nombre FROM productos WHERE id = %s AND negocio_id = %s",
                        (ppid, negocio_id)
                    ).fetchone()
                    nombre = nombre_prod['nombre'] if nombre_prod else f'ID {ppid}'

                    todos_resultados.append({
                        'producto_padre_id': ppid,
                        'producto_padre_nombre': nombre,
                        'tipo': 'produccion',
                        'documento_numero': doc_num,
                        'kardex_total': kardex_total,
                        'contab_total': total_contab_debito,
                        'diferencia': total_contab_debito - kardex_total,
                        'contrapartidas': contrapartidas,
                        'tiene_diferencia': abs(total_contab_debito - kardex_total) > 0.01,
                    })

        # Grupo 3: Productos de venta (logica existente simplificada)
        prod_venta = [pid for pid, t in tipo_map.items() if t == 'venta']
        if prod_venta:
            ph = ','.join(['%s'] * len(prod_venta))
            salidas = conn.execute(f"""
                SELECT
                    m.documento_numero,
                    m.producto_padre_id,
                    m.producto_id,
                    m.nombre_producto,
                    COALESCE(m.valor_total, m.cantidad * m.costo_und, 0) AS total
                FROM movimientos_inventario m
                WHERE m.negocio_id = %s
                  AND m.producto_padre_id IN ({ph})
                  AND m.tipo = 'salida'
                  AND COALESCE(m.documento_fecha, m.created_at::date) >= %s
                  AND COALESCE(m.documento_fecha, m.created_at::date) <= %s
                ORDER BY m.producto_padre_id, m.documento_numero
            """, [negocio_id] + prod_venta + [fecha_desde, fecha_hasta]).fetchall()

            # Agrupar por producto > documento
            por_producto = {}
            for s in salidas:
                ppid = s['producto_padre_id']
                doc = str(s['documento_numero'])
                if ppid not in por_producto:
                    por_producto[ppid] = {}
                if doc not in por_producto[ppid]:
                    por_producto[ppid][doc] = {'componentes': [], 'kardex_total': 0}
                por_producto[ppid][doc]['componentes'].append({
                    'nombre': s['nombre_producto'],
                    'total': float(s['total']),
                })
                por_producto[ppid][doc]['kardex_total'] += float(s['total'])

            # Buscar asientos 61* para cada producto/documento
            td_rows = conn.execute(
                "SELECT id, codigo FROM tipos_documento_negocio WHERE negocio_id = %s",
                (negocio_id,)
            ).fetchall()
            td_codigo_map = {td['id']: td['codigo'] for td in td_rows}

            for ppid, docs in por_producto.items():
                nombre_row = conn.execute(
                    "SELECT nombre FROM productos WHERE id = %s AND negocio_id = %s",
                    (ppid, negocio_id)
                ).fetchone()
                nombre = nombre_row['nombre'] if nombre_row else f'ID {ppid}'

                for doc_num, f in docs.items():
                    consecutive = doc_num.split('-')[-1].strip() if '-' in doc_num else doc_num

                    # Buscar tipo documento
                    td_id_row = conn.execute("""
                        SELECT tipo_documento_id FROM movimientos_contables
                        WHERE negocio_id = %s AND numero_documento = %s LIMIT 1
                    """, (negocio_id, consecutive)).fetchone()
                    td_id = td_id_row['tipo_documento_id'] if td_id_row else None
                    td_code = td_codigo_map.get(td_id, 'FACTURA_DE_VENTA') if td_id else 'FACTURA_DE_VENTA'

                    cogs_row = conn.execute("""
                        SELECT id, monto
                        FROM movimientos_contables
                        WHERE negocio_id = %s
                          AND (numero_documento = %s OR numero_documento = %s)
                          AND LEFT(cuenta, 2) = '61'
                          AND (
                              UPPER(concepto) = 'COSTO VENTA: ' || UPPER(%s)
                              OR UPPER(concepto) = 'COSTO DE VENTA: ' || UPPER(%s)
                              OR producto_id = %s
                          )
                        LIMIT 1
                    """, (negocio_id, consecutive, doc_num, nombre, nombre, ppid)).fetchone()

                    contab_total = float(cogs_row['monto']) if cogs_row and cogs_row['monto'] else 0

                    # Buscar contrapartidas 14xx (Baja Inv) y comparar con kardex
                    contras_raw = conn.execute("""
                        SELECT id, monto, cuenta, concepto, producto_id
                        FROM movimientos_contables
                        WHERE negocio_id = %s
                          AND (numero_documento = %s OR numero_documento = %s)
                          AND LEFT(cuenta, 2) = '14'
                          AND UPPER(concepto) NOT LIKE '%%COSTO%%'
                          AND UPPER(concepto) LIKE '%%BAJA%%'
                        ORDER BY id
                    """, (negocio_id, consecutive, doc_num)).fetchall()

                    # Agregar kardex por nombre (sumar si hay multiples entradas del mismo componente)
                    kardex_agregado = {}
                    for comp in f['componentes']:
                        nombre = comp['nombre'].strip().upper()
                        if nombre not in kardex_agregado:
                            kardex_agregado[nombre] = {'nombre': comp['nombre'], 'total': 0.0, 'count': 0}
                        kardex_agregado[nombre]['total'] += float(comp['total'])
                        kardex_agregado[nombre]['count'] += 1

                    # Agregar contable BAJA por nombre
                    contab_agregado = {}
                    for c in contras_raw:
                        concepto_upper = (c['concepto'] or '').strip().upper()
                        nombre_limpio = concepto_upper.replace('BAJA INV:', '').strip()
                        if nombre_limpio not in contab_agregado:
                            contab_agregado[nombre_limpio] = {'monto': 0.0, 'count': 0}
                        contab_agregado[nombre_limpio]['monto'] += float(c['monto'])
                        contab_agregado[nombre_limpio]['count'] += 1

                    # Construir contrapartidas: unirse por nombre
                    todos_nombres = sorted(set(list(kardex_agregado.keys()) + list(contab_agregado.keys())))
                    contrapartidas = []
                    for nombre in todos_nombres:
                        k = kardex_agregado.get(nombre)
                        c = contab_agregado.get(nombre)
                        monto_c = c['monto'] if c else 0
                        total_k = k['total'] if k else None
                        match = k is not None
                        contrapartidas.append({
                            'concepto': k['nombre'] if k else nombre,
                            'monto': monto_c,
                            'kardex_nombre': k['nombre'] if k else None,
                            'kardex_total': total_k,
                            'match': match,
                            'contab_count': c['count'] if c else 0,
                            'kardex_count': k['count'] if k else 0,
                        })

                    todos_resultados.append({
                        'producto_padre_id': ppid,
                        'producto_padre_nombre': nombre,
                        'tipo': 'venta',
                        'documento_numero': doc_num,
                        'kardex_total': f['kardex_total'],
                        'contab_total': contab_total,
                        'diferencia': contab_total - f['kardex_total'],
                        'contrapartidas': contrapartidas,
                        'tiene_diferencia': abs(contab_total - f['kardex_total']) > 0.01,
                    })

        # Ordenar por nombre
        todos_resultados.sort(key=lambda x: x['producto_padre_nombre'])

        con_diferencia = sum(1 for r in todos_resultados if r['tiene_diferencia'])
        return jsonify({
            'ok': True,
            'productos': todos_resultados,
            'resumen': {
                'total_documentos': len(todos_resultados),
                'con_diferencia': con_diferencia,
            }
        })

    except Exception as e:
        import traceback
        return jsonify({'ok': False, 'error': str(e), 'trace': traceback.format_exc()}), 500
    finally:
        conn.close()


def _reparar_pares(conn, negocio_id, pares, td_codigo_map):
    """Ciclo sobre el motor por documento con savepoint por par.

    pares: [(producto_padre_id, numero_doc)]. Un par venenoso no mata el lote:
    se revierte solo ese par y queda reportado con ok=False + error.
    """
    resultados = []
    for i, (ppid, doc_num) in enumerate(pares):
        conn.execute(f"SAVEPOINT rp_{i}")
        try:
            r = _reparar_un_documento(conn, negocio_id, ppid, doc_num, td_codigo_map)
            r['ok'] = True
            conn.execute(f"RELEASE SAVEPOINT rp_{i}")
        except Exception as e:
            conn.execute(f"ROLLBACK TO SAVEPOINT rp_{i}")
            r = {'producto_padre_id': ppid, 'numero_doc': doc_num, 'ok': False,
                 'error': str(e)[:300], 'cambios_contables': []}
        resultados.append(r)
    return resultados


@bp.route('/api/inventario/<int:negocio_id>/reparar-costos-documento', methods=['POST'])
def api_reparar_costos_documento(negocio_id):
    """Repara costos llamando al motor por documento. Dos cuerpos:
    - Documento: { numero_doc, producto_padre_id }
    - Lote: { pares: [{producto_padre_id, numero_doc}, ...] } (lo que muestra el informe)
    Ajusta movimientos_contables 14*, contrapartida 6xxx y pedido_items.costo_unitario.
    """
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401

    data = request.get_json(silent=True) or {}
    pares = []
    if isinstance(data.get('pares'), list) and data['pares']:
        for p in data['pares'][:2000]:
            try:
                ppid = int(p.get('producto_padre_id'))
                doc = str(p.get('numero_doc', '')).strip()
            except (ValueError, TypeError, AttributeError):
                continue
            if ppid > 0 and doc:
                pares.append((ppid, doc))
        if not pares:
            return jsonify({'ok': False, 'error': 'Pares vacíos o inválidos'}), 400
    else:
        numero_doc = str(data.get('numero_doc', '')).strip()
        try:
            ppid = int(data.get('producto_padre_id'))
        except (ValueError, TypeError):
            return jsonify({'ok': False, 'error': 'Envía numero_doc+producto_padre_id o pares:[...]'}), 400
        if not numero_doc or ppid <= 0:
            return jsonify({'ok': False, 'error': 'Envía numero_doc+producto_padre_id o pares:[...]'}), 400
        pares = [(ppid, numero_doc)]

    conn = get_db_connection()
    try:
        contexto = _contexto_negocio(conn, negocio_id)
        if not contexto or not _puede_gestionar_negocio(contexto):
            return jsonify({'ok': False, 'error': 'No autorizado'}), 403

        # Mapa de tipos de documento
        td_rows = conn.execute(
            "SELECT id, codigo FROM tipos_documento_negocio WHERE negocio_id = %s",
            (negocio_id,)
        ).fetchall()
        td_codigo_map = {td['id']: td['codigo'] for td in td_rows}

        resultados = _reparar_pares(conn, negocio_id, pares, td_codigo_map)
        conn.commit()

        total_cambios = sum(len(r.get('cambios_contables', [])) for r in resultados)
        total_docs_modificados = sum(1 for r in resultados if r.get('cambios_contables') or r.get('cogs_modificado') or r.get('pedido_item_modificado') or r.get('debito_modificado'))
        total_fallidos = sum(1 for r in resultados if r.get('ok') is False)

        return jsonify({
            'ok': True,
            'documentos_procesados': len(resultados),
            'documentos_modificados': total_docs_modificados,
            'documentos_fallidos': total_fallidos,
            'total_cambios_contables': total_cambios,
            'resultados': resultados,
        })

    except Exception as e:
        conn.rollback()
        import traceback
        return jsonify({'ok': False, 'error': str(e), 'trace': traceback.format_exc()}), 500
    finally:
        conn.close()


def _reparar_un_documento(conn, negocio_id, prod_padre_id, numero_doc, td_codigo_map):
    """Repara un par (producto_padre, documento) puntual.
    Detecta automaticamente si es grupo 2 (produccion) o grupo 3 (ventas).
    """
    consecutive = str(numero_doc).split('-')[-1].strip() if '-' in str(numero_doc) else str(numero_doc)
    # Detectar tipo: buscar si hay entradas de produccion para este producto/documento
    es_produccion = conn.execute("""
        SELECT 1 FROM movimientos_inventario
        WHERE negocio_id = %s AND producto_id = %s
          AND tipo = 'entrada' AND referencia_tipo = 'produccion'
          AND (documento_numero = %s OR documento_numero = %s OR numero_documento = %s)
        LIMIT 1
    """, (negocio_id, prod_padre_id, numero_doc, consecutive, consecutive)).fetchone()

    if es_produccion:
        return _reparar_produccion(conn, negocio_id, prod_padre_id, numero_doc)
    else:
        return _reparar_venta(conn, negocio_id, prod_padre_id, numero_doc, td_codigo_map)


def _reparar_produccion(conn, negocio_id, prod_padre_id, numero_doc):
    """Repara un documento de produccion (grupo 2).
    Ajusta los asientos 14xx (debito=producto terminado, creditos=materias primas).
    """
    consecutive = str(numero_doc).split('-')[-1].strip() if '-' in str(numero_doc) else str(numero_doc)

    # 1. Buscar entrada kardex del producto terminado
    kardex_prod = conn.execute("""
        SELECT id, cantidad, costo_und,
               COALESCE(valor_total, cantidad * costo_und, 0) AS total,
               referencia_id
        FROM movimientos_inventario
        WHERE negocio_id = %s AND producto_id = %s
          AND tipo = 'entrada' AND referencia_tipo = 'produccion'
          AND (documento_numero = %s OR documento_numero = %s OR numero_documento = %s)
        LIMIT 1
    """, (negocio_id, prod_padre_id, numero_doc, consecutive, consecutive)).fetchone()

    if not kardex_prod:
        return {'numero_doc': numero_doc, 'producto_padre_id': prod_padre_id,
                'cambios_contables': [], 'tipo': 'produccion', 'skip': True}

    ref_id = kardex_prod['referencia_id']

    # 2. Buscar asiento 14xx debito (producto terminado)
    padre_row = conn.execute(
        "SELECT nombre FROM productos WHERE id = %s AND negocio_id = %s",
        (prod_padre_id, negocio_id)
    ).fetchone()
    padre_nombre = padre_row['nombre'] if padre_row else ''

    contab_debitos = conn.execute("""
        SELECT id, monto, concepto, comprobante_id, tipo_documento_id, tipo_documento, fecha
        FROM movimientos_contables
        WHERE negocio_id = %s
          AND cuenta LIKE '14%%' AND tipo = 'debito'
          AND (numero_documento = %s OR numero_documento = %s)
          AND (
              (producto_id = %s OR producto_padre_id = %s)
              OR (
                  (producto_id IS NULL AND producto_padre_id IS NULL)
                  AND (
                      tipo_documento ILIKE '%%PRODUC%%'
                      OR tipo_documento ILIKE '%%REPORTE%%'
                      OR tipo_documento ILIKE '%%ENSAMBLE%%'
                      OR UPPER(concepto) LIKE '%%' || UPPER(%s) || '%%'
                  )
              )
          )
        ORDER BY id ASC
    """, (negocio_id, numero_doc, consecutive, prod_padre_id, prod_padre_id, padre_nombre)).fetchall()

    contab_debito = contab_debitos[0] if contab_debitos else None
    comp_id_deb = contab_debito['comprobante_id'] if contab_debito else None

    # 3. Buscar asientos 14xx credito (materias primas de produccion)
    # Excluir BAJA INV (es de ventas), COSTO (es de costo de venta) y AJUSTES (ajustes físicos)
    where_comp_cred = ""
    params_cred = [negocio_id, numero_doc, consecutive]
    if comp_id_deb:
        where_comp_cred = "AND comprobante_id = %s"
        params_cred.append(comp_id_deb)
    else:
        where_comp_cred = """AND (
            tipo_documento ILIKE '%%PRODUC%%'
            OR tipo_documento ILIKE '%%REPORTE%%'
            OR tipo_documento ILIKE '%%ENSAMBLE%%'
            OR (producto_padre_id = %s)
        ) AND UPPER(concepto) NOT LIKE '%%COSTO%%' AND UPPER(concepto) NOT LIKE '%%BAJA%%' AND UPPER(concepto) NOT LIKE '%%AJUSTE%%'"""
        params_cred.append(prod_padre_id)

    contab_creditos = conn.execute(f"""
        SELECT id, monto, concepto, cuenta, producto_id, producto_padre_id, comprobante_id, tipo_documento_id, tipo_documento, fecha
        FROM movimientos_contables
        WHERE negocio_id = %s
          AND cuenta LIKE '14%%' AND tipo = 'credito'
          AND (numero_documento = %s OR numero_documento = %s)
          {where_comp_cred}
        ORDER BY id
    """, params_cred).fetchall()

    # 4. Buscar salidas kardex de materias primas (aislado estrictamente a producción)
    if ref_id:
        mp_kardex = conn.execute("""
            SELECT producto_id, nombre_producto,
                   COALESCE(valor_total, cantidad * costo_und, 0) AS total
            FROM movimientos_inventario
            WHERE negocio_id = %s
              AND tipo = 'salida'
              AND (referencia_tipo = 'produccion' OR motivo = 'produccion' OR tipo_documento_id = 5 OR UPPER(COALESCE(tipo_documento, '')) LIKE '%%PRODUC%%')
              AND (
                  referencia_id = %s
                  OR (producto_padre_id = %s AND (documento_numero = %s OR documento_numero = %s))
              )
            ORDER BY nombre_producto
        """, (negocio_id, ref_id, prod_padre_id, numero_doc, consecutive)).fetchall()
    else:
        mp_kardex = conn.execute("""
            SELECT producto_id, nombre_producto,
                   COALESCE(valor_total, cantidad * costo_und, 0) AS total
            FROM movimientos_inventario
            WHERE negocio_id = %s
              AND tipo = 'salida'
              AND (referencia_tipo = 'produccion' OR motivo = 'produccion' OR tipo_documento_id = 5 OR UPPER(COALESCE(tipo_documento, '')) LIKE '%%PRODUC%%')
              AND (documento_numero = %s OR documento_numero = %s)
            ORDER BY nombre_producto
        """, (negocio_id, numero_doc, consecutive)).fetchall()

    # Indexar kardex MP por nombre y por producto_id
    mp_por_nombre = {}
    mp_por_pid = {}
    for mp in mp_kardex:
        nombre = mp['nombre_producto'].strip().upper()
        raw_t = mp['total'] if mp['total'] is not None else 0
        dec_t = Decimal(str(raw_t)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        mp_data = {
            'producto_id': mp['producto_id'],
            'nombre': mp['nombre_producto'],
            'total': float(dec_t),
            'total_dec': dec_t,
        }
        mp_por_nombre[nombre] = mp_data
        if mp['producto_id']:
            mp_por_pid[mp['producto_id']] = mp_data

    # 5. Emparejar y actualizar creditos (materias primas)
    cambios = []
    total_nuevo_creditos_dec = Decimal('0.00')
    matched_kardex_pids = set()

    # Resolver comprobante_id, tipo_documento_id y fecha_ref de forma robusta
    comp_ref = contab_creditos[0] if contab_creditos else contab_debito
    if not comp_ref:
        consecutive_p = str(numero_doc).split('-')[-1].strip() if '-' in str(numero_doc) else str(numero_doc)
        comp_ref = conn.execute("""
            SELECT comprobante_id, tipo_documento_id, tipo_documento, fecha
            FROM movimientos_contables
            WHERE negocio_id = %s
              AND (tipo_documento_id = 5 OR origen_tipo = 'produccion' OR UPPER(COALESCE(tipo_documento, '')) LIKE '%%PRODUC%%')
              AND (numero_documento = %s OR numero_documento = %s)
            LIMIT 1
        """, (negocio_id, numero_doc, consecutive_p)).fetchone()

    comprobante_id = None
    tipo_doc_id = None
    fecha_ref = None
    if comp_ref:
        comprobante_id = comp_ref['comprobante_id'] if 'comprobante_id' in comp_ref else comp_ref.get('comprobante_id')
        tipo_doc_id = comp_ref['tipo_documento_id'] if 'tipo_documento_id' in comp_ref else comp_ref.get('tipo_documento_id')
        fecha_ref = comp_ref['fecha'] if 'fecha' in comp_ref else comp_ref.get('fecha')

    if not comprobante_id:
        c_next = conn.execute("SELECT nextval('seq_comprobante_id')").fetchone()
        comprobante_id = c_next[0] if c_next else None

    if not tipo_doc_id:
        td_prod = conn.execute("""
            SELECT id FROM tipos_documento_negocio
            WHERE negocio_id = %s AND (codigo = 'PRODUCCION' OR UPPER(nombre) LIKE '%%PRODUCC%%')
            LIMIT 1
        """, (negocio_id,)).fetchone()
        tipo_doc_id = td_prod['id'] if td_prod else None

    if contab_creditos:
        for c in contab_creditos:
            c_pid = c['producto_id']
            match = None
            if c_pid and c_pid in mp_por_pid and mp_por_pid[c_pid]['producto_id'] not in matched_kardex_pids:
                match = mp_por_pid[c_pid]
            elif not match:
                nombre_c = (c['concepto'] or '').strip().upper()
                match = next((v for k, v in mp_por_nombre.items() if (k in nombre_c or nombre_c in k) and v['producto_id'] not in matched_kardex_pids), None)

            if match:
                matched_kardex_pids.add(match['producto_id'])
                nuevo_monto_dec = match['total_dec']
                nuevo_monto = match['total']
                monto_c_dec = Decimal(str(c['monto'] or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                if abs(monto_c_dec - nuevo_monto_dec) > Decimal('0.005') or c['producto_id'] != match['producto_id'] or c.get('producto_padre_id') != prod_padre_id or not c.get('comprobante_id'):
                    conn.execute("""
                        UPDATE movimientos_contables
                        SET monto = %s, producto_id = %s, producto_padre_id = %s, comprobante_id = COALESCE(comprobante_id, %s)
                        WHERE id = %s
                    """, (nuevo_monto, match['producto_id'], prod_padre_id, comprobante_id, c['id']))
                    cambios.append({
                        'id': c['id'],
                        'concepto': c['concepto'],
                        'monto_anterior': float(c['monto']),
                        'monto_nuevo': nuevo_monto,
                        'componente': match['nombre'],
                    })
                total_nuevo_creditos_dec += nuevo_monto_dec
            else:
                # Si es una fila duplicada o huérfana de este producto elaborado, eliminarla
                if c.get('producto_padre_id') == prod_padre_id or (c_pid and c_pid in mp_por_pid):
                    conn.execute("DELETE FROM movimientos_contables WHERE id = %s", (c['id'],))
                    cambios.append({
                        'id': c['id'],
                        'concepto': c['concepto'],
                        'monto_anterior': float(c['monto']),
                        'monto_nuevo': 0.0,
                        'componente': f"{c['concepto']} (Eliminado por duplicado)",
                    })
                else:
                    total_nuevo_creditos_dec += Decimal(str(c['monto'] or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)

        for mp in mp_kardex:
            mp_pid = mp['producto_id']
            if mp_pid not in matched_kardex_pids:
                monto_k_dec = Decimal(str(mp['total'] or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                monto_k = float(monto_k_dec)
                c_res = conn.execute("""
                    INSERT INTO movimientos_contables (
                        negocio_id, comprobante_id, tipo_documento, tipo_documento_id,
                        numero_documento, cuenta, concepto, tipo, monto,
                        producto_id, producto_padre_id, fecha, created_at
                    ) VALUES (
                        %s, %s, 'PRODUCCION', %s,
                        %s, '140505', %s, 'credito', %s,
                        %s, %s, %s, CURRENT_TIMESTAMP
                    ) RETURNING id
                """, (
                    negocio_id, comprobante_id, tipo_doc_id,
                    numero_doc, mp['nombre_producto'], monto_k,
                    mp_pid, prod_padre_id, fecha_ref
                )).fetchone()
                cambios.append({
                    'id': c_res['id'] if c_res else 0,
                    'concepto': mp['nombre_producto'],
                    'monto_anterior': 0.0,
                    'monto_nuevo': monto_k,
                    'componente': f"{mp['nombre_producto']} (Creado)",
                })
                total_nuevo_creditos_dec += monto_k_dec
                matched_kardex_pids.add(mp_pid)

    elif mp_kardex:
        # Si no habia creditos contables registrados, crearlos todos desde el Kardex
        for mp in mp_kardex:
            monto_k_dec = Decimal(str(mp['total'] or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            monto_k = float(monto_k_dec)
            c_res = conn.execute("""
                INSERT INTO movimientos_contables (
                    negocio_id, comprobante_id, tipo_documento, tipo_documento_id,
                    numero_documento, cuenta, concepto, tipo, monto,
                    producto_id, producto_padre_id, fecha, created_at
                )
                VALUES (%s, %s, 'PRODUCCION', %s, %s, '140505', %s, 'credito', %s, %s, %s, %s, CURRENT_TIMESTAMP)
                RETURNING id
            """, (
                negocio_id, comprobante_id, tipo_doc_id,
                numero_doc, mp['nombre_producto'], monto_k,
                mp['producto_id'], prod_padre_id, fecha_ref
            )).fetchone()
            cambios.append({
                'id': c_res['id'] if c_res else 0,
                'concepto': mp['nombre_producto'],
                'monto_anterior': 0.0,
                'monto_nuevo': monto_k,
                'componente': mp['nombre_producto'],
            })
            total_nuevo_creditos_dec += monto_k_dec

    # 6. Actualizar o crear debito (producto terminado) = suma de creditos
    debito_modificado = False
    total_nuevo_creditos = float(total_nuevo_creditos_dec)
    if contab_debito:
        monto_actual_dec = Decimal(str(contab_debito['monto'] or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        if abs(monto_actual_dec - total_nuevo_creditos_dec) > Decimal('0.005') or not contab_debito.get('comprobante_id'):
            conn.execute("""
                UPDATE movimientos_contables
                SET monto = %s, comprobante_id = COALESCE(comprobante_id, %s)
                WHERE id = %s
            """, (total_nuevo_creditos, comprobante_id, contab_debito['id']))
        if len(contab_debitos) > 1:
            ids_borrar_deb = [r['id'] for r in contab_debitos[1:]]
            placeholders = ','.join(['%s'] * len(ids_borrar_deb))
            conn.execute(f"DELETE FROM movimientos_contables WHERE id IN ({placeholders})", ids_borrar_deb)
            debito_modificado = True
    elif total_nuevo_creditos > 0:
        conn.execute("""
            INSERT INTO movimientos_contables (
                negocio_id, comprobante_id, tipo_documento, tipo_documento_id,
                numero_documento, cuenta, concepto, tipo, monto,
                producto_id, producto_padre_id, fecha, created_at
            )
            VALUES (%s, %s, 'PRODUCCION', %s, %s, '140505', %s, 'debito', %s, %s, %s, %s, CURRENT_TIMESTAMP)
        """, (
            negocio_id, comprobante_id, tipo_doc_id,
            numero_doc, padre_nombre or 'PRODUCTO ELABORADO', total_nuevo_creditos,
            prod_padre_id, prod_padre_id, fecha_ref
        ))
        debito_modificado = True

    return {
        'numero_doc': numero_doc,
        'producto_padre_id': prod_padre_id,
        'tipo': 'produccion',
        'cambios_contables': cambios,
        'debito_modificado': debito_modificado,
        'cogs_modificado': debito_modificado,
        'pedido_item_modificado': False,
        'debito_id': contab_debito['id'] if contab_debito else None,
    }


def _reparar_venta(conn, negocio_id, prod_padre_id, numero_doc, td_codigo_map):
    """Repara un documento de venta (grupo 3).
    Ajusta 14* credito (Baja Inv), crea insumos faltantes de Kardex,
    elimina asientos duplicados/sobrantes de 14*,
    ajusta 61* debito (Costo Venta) y pedido_items.costo_unitario.
    """
    consecutive = numero_doc.split('-')[-1].strip() if '-' in numero_doc else numero_doc

    # 1. Buscar salidas kardex (aislado estrictamente a ventas)
    kardex_rows = conn.execute("""
        SELECT producto_id, nombre_producto,
               cantidad, costo_und,
               COALESCE(valor_total, cantidad * costo_und, 0) AS total,
               documento_fecha, created_at
        FROM movimientos_inventario
        WHERE negocio_id = %s
          AND (producto_padre_id = %s OR (producto_id = %s AND producto_padre_id IS NULL))
          AND tipo = 'salida'
          AND (motivo = 'venta' OR referencia_tipo LIKE 'pedido%%' OR tipo_documento_id = 6 OR UPPER(COALESCE(tipo_documento, '')) LIKE '%%VENTA%%')
          AND (documento_numero = %s OR documento_numero = %s)
        ORDER BY nombre_producto
    """, (negocio_id, prod_padre_id, prod_padre_id, consecutive, numero_doc)).fetchall()

    if not kardex_rows:
        return {'numero_doc': numero_doc, 'producto_padre_id': prod_padre_id,
                'cambios_contables': [], 'tipo': 'venta', 'skip': True}

    # Consolidar total del plato con precisión Decimal
    total_kardex_padre_dec = Decimal('0.00')
    for k in kardex_rows:
        raw_t = k['total'] if k['total'] is not None else 0
        dec_t = Decimal(str(raw_t)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
        total_kardex_padre_dec += dec_t
    total_kardex_padre = float(total_kardex_padre_dec)

    # 2. Buscar entradas 14* vinculadas existentes (incluyendo producto_padre_id explícito)
    contab_rows = conn.execute("""
        SELECT id, monto, cuenta, concepto, producto_id, producto_padre_id, comprobante_id, tipo_documento_id, tipo_documento, fecha
        FROM movimientos_contables
        WHERE negocio_id = %s
          AND cuenta LIKE '14%%'
          AND tipo = 'credito'
          AND (numero_documento = %s OR numero_documento = %s)
          AND (
              producto_padre_id = %s
              OR (producto_padre_id IS NULL AND UPPER(concepto) LIKE 'BAJA INV:%%')
          )
          AND (tipo_documento IS NULL OR UPPER(REPLACE(tipo_documento, '_', ' ')) LIKE '%%VENTA%%' OR UPPER(REPLACE(tipo_documento, '_', ' ')) LIKE '%%FACTURA%%')
        ORDER BY producto_id, id
    """, (negocio_id, consecutive, numero_doc, prod_padre_id)).fetchall()

    # Si no hay 14* pero hay otros asientos de la factura (ej 61* o 41*), obtener comprobante_id de referencia
    doc_ref_row = None
    if contab_rows:
        doc_ref_row = contab_rows[0]
    else:
        doc_ref_row = conn.execute("""
            SELECT id, comprobante_id, tipo_documento_id, tipo_documento, fecha
            FROM movimientos_contables
            WHERE negocio_id = %s
              AND (numero_documento = %s OR numero_documento = %s)
              AND (tipo_documento IS NULL OR UPPER(REPLACE(tipo_documento, '_', ' ')) LIKE '%%VENTA%%' OR UPPER(REPLACE(tipo_documento, '_', ' ')) LIKE '%%FACTURA%%')
            ORDER BY id
            LIMIT 1
        """, (negocio_id, consecutive, numero_doc)).fetchone()

    comprobante_id = doc_ref_row['comprobante_id'] if doc_ref_row else None
    if not comprobante_id:
        c_next = conn.execute("SELECT nextval('seq_comprobante_id')").fetchone()
        comprobante_id = c_next[0] if c_next else None
    tipo_doc_id = doc_ref_row['tipo_documento_id'] if doc_ref_row else None
    tipo_doc_nombre = doc_ref_row['tipo_documento'] if doc_ref_row else 'FACTURA DE VENTA'
    if not tipo_doc_id:
        td_v = conn.execute("""
            SELECT id, codigo, nombre FROM tipos_documento_negocio
            WHERE negocio_id = %s AND (codigo = 'FACTURA_DE_VENTA' OR codigo = 'VENTA' OR UPPER(nombre) LIKE '%%VENTA%%')
            LIMIT 1
        """, (negocio_id,)).fetchone()
        if td_v:
            tipo_doc_id = td_v['id']
            tipo_doc_nombre = td_v['nombre']
    fecha_ref = doc_ref_row['fecha'] if doc_ref_row and doc_ref_row.get('fecha') else None
    if not fecha_ref and kardex_rows:
        fecha_ref = kardex_rows[0].get('documento_fecha') or (kardex_rows[0]['created_at'].date() if kardex_rows[0].get('created_at') else None)
    cta_140505_row = conn.execute("SELECT id FROM cuentas_puc WHERE codigo = '140505' LIMIT 1").fetchone()
    cta_140505_id = cta_140505_row['id'] if cta_140505_row else None
    # F2c: tercero del documento para completar lineas huerfanas
    tercero_doc = _tercero_del_comprobante(conn, negocio_id, comprobante_id)

    # 3. Agrupar salidas de Kardex por insumo (producto_id o nombre) para emparejamiento línea por línea
    from collections import defaultdict
    k_por_insumo = defaultdict(list)
    for k in kardex_rows:
        pid = k['producto_id']
        key = pid if pid else (k['nombre_producto'] or '').strip().upper()
        k_por_insumo[key].append(k)

    cambios = []
    asientos_usados = set()
    asientos_disponibles = list(contab_rows)

    # 4. Emparejar cada salida individual de Kardex con un asiento 14*
    for key, k_list in k_por_insumo.items():
        nombre_insumo = (k_list[0]['nombre_producto'] or '').strip()
        pid = k_list[0]['producto_id']

        # Buscar asientos contables disponibles que coincidan con este insumo
        c_candidatos = []
        for c in asientos_disponibles:
            if c['id'] in asientos_usados:
                continue
            c_pid = c.get('producto_id')
            c_conc = (c.get('concepto') or '').strip().upper()
            nombre_upper = nombre_insumo.upper()
            if pid and c_pid == pid:
                c_candidatos.append(c)
            elif (nombre_upper and nombre_upper in c_conc) or (c_conc and c_conc.replace('BAJA INV:', '').strip() in nombre_upper):
                c_candidatos.append(c)

        # Ordenar por monto para emparejar ordenadamente (la salida menor con el asiento menor, etc.)
        k_sorted = sorted(k_list, key=lambda x: float(x['total'] or 0))
        c_sorted = sorted(c_candidatos, key=lambda x: float(x['monto'] or 0))

        for idx, k in enumerate(k_sorted):
            raw_t = k['total'] if k['total'] is not None else 0
            k_monto_dec = Decimal(str(raw_t)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            k_monto = float(k_monto_dec)
            if idx < len(c_sorted):
                c = c_sorted[idx]
                asientos_usados.add(c['id'])
                if abs(float(c['monto']) - k_monto) > 0.01 or c.get('producto_id') != pid or c.get('producto_padre_id') != prod_padre_id:
                    conn.execute(
                        "UPDATE movimientos_contables SET monto = %s, producto_id = %s, producto_padre_id = %s WHERE id = %s",
                        (k_monto, pid, prod_padre_id, c['id'])
                    )
                    cambios.append({
                        'id': c['id'],
                        'concepto': c['concepto'],
                        'monto_anterior': float(c['monto']),
                        'monto_nuevo': k_monto,
                        'componente': nombre_insumo,
                    })
            else:
                # Falta asiento para esta salida individual -> INSERTARLO
                ins_res = conn.execute("""
                    INSERT INTO movimientos_contables (
                        negocio_id, comprobante_id, cuenta, cuenta_id, tipo, monto,
                        concepto, producto_id, producto_padre_id,
                        numero_documento, tipo_documento, tipo_documento_id,
                        fecha, created_at
                    ) VALUES (
                        %s, %s, '140505', %s, 'credito', %s,
                        %s, %s, %s,
                        %s, %s, %s,
                        %s, CURRENT_TIMESTAMP
                    ) RETURNING id
                """, (
                    negocio_id, comprobante_id, cta_140505_id, k_monto,
                    f"Baja Inv: {nombre_insumo}", pid, prod_padre_id,
                    consecutive, tipo_doc_nombre, tipo_doc_id,
                    fecha_ref
                )).fetchone()

                cambios.append({
                    'id': ins_res['id'] if ins_res else None,
                    'concepto': f"Baja Inv: {nombre_insumo}",
                    'monto_anterior': 0.0,
                    'monto_nuevo': k_monto,
                    'componente': f"{nombre_insumo} (Creado)",
                })

    # 5. Eliminar asientos sobrantes / duplicados de la 14* para este producto_padre en este documento
    for c in asientos_disponibles:
        if c['id'] not in asientos_usados:
            if c.get('producto_padre_id') != prod_padre_id:
                # F2: linea de otro plato/producto (ej. venta directa huerfana): no tocar
                continue
            conn.execute("DELETE FROM movimientos_contables WHERE id = %s", (c['id'],))
            cambios.append({
                'id': c['id'],
                'concepto': c['concepto'],
                'monto_anterior': float(c['monto']),
                'monto_nuevo': 0.0,
                'componente': f"{c['concepto']} (Eliminado por duplicado)",
            })

    # 5. Buscar y actualizar contrapartida 6xxx (Costo de Venta)
    td_code = td_codigo_map.get(tipo_doc_id, 'FACTURA_DE_VENTA') if (doc_ref_row and doc_ref_row['tipo_documento_id']) else 'FACTURA_DE_VENTA'

    padre_row = conn.execute(
        "SELECT nombre, categoria FROM productos WHERE id = %s AND negocio_id = %s",
        (prod_padre_id, negocio_id)
    ).fetchone()
    padre_nombre = padre_row['nombre'] if padre_row else ''

    cogs_rows = conn.execute("""
        SELECT id, monto
        FROM movimientos_contables
        WHERE negocio_id = %s
          AND (numero_documento = %s OR numero_documento = %s)
          AND (
              REPLACE(UPPER(tipo_documento), '_', ' ') = REPLACE(UPPER(%s), '_', ' ')
              OR UPPER(tipo_documento) LIKE '%%VENTA%%'
              OR UPPER(tipo_documento) LIKE '%%FACTURA%%'
          )
          AND LEFT(cuenta, 2) = '61'
          AND (
              (producto_padre_id = %s OR producto_id = %s)
              OR (
                  (producto_padre_id IS NULL AND producto_id IS NULL)
                  AND (
                      UPPER(concepto) = 'COSTO VENTA: ' || UPPER(%s)
                      OR UPPER(concepto) = 'COSTO DE VENTA: ' || UPPER(%s)
                      OR UPPER(concepto) LIKE '%%' || UPPER(%s) || '%%'
                  )
              )
          )
        ORDER BY id ASC
    """, (negocio_id, consecutive, numero_doc, td_code, prod_padre_id, prod_padre_id, padre_nombre, padre_nombre, padre_nombre)).fetchall()

    cogs_modificado = False
    cogs_row_id = None
    if cogs_rows:
        primer_cogs = cogs_rows[0]
        cogs_row_id = primer_cogs['id']
        conn.execute(
            "UPDATE movimientos_contables SET monto = %s, producto_id = %s, producto_padre_id = %s WHERE id = %s",
            (total_kardex_padre, prod_padre_id, prod_padre_id, primer_cogs['id'])
        )
        cogs_modificado = True

        # Eliminar asientos 61* duplicados para este mismo producto/documento
        if len(cogs_rows) > 1:
            ids_borrar = [r['id'] for r in cogs_rows[1:]]
            placeholders = ','.join(['%s'] * len(ids_borrar))
            conn.execute(f"DELETE FROM movimientos_contables WHERE id IN ({placeholders})", ids_borrar)
    elif total_kardex_padre > 0:
        # Resolver cuenta 61* de costo de venta (por categoría/grupo_inventario o por defecto 614005/6135)
        gi_sold = None
        padre_cat = padre_row['categoria'] if (padre_row and 'categoria' in padre_row) else None
        if padre_cat:
            gi_sold = conn.execute("""
                SELECT gi.cuenta_cos_id, c_cos.codigo AS cod_costo
                FROM grupos_inventario gi
                LEFT JOIN cuentas_puc c_cos ON c_cos.id = gi.cuenta_cos_id
                WHERE gi.negocio_id = %s AND gi.nombre = %s
            """, (negocio_id, padre_cat)).fetchone()

        cuenta_61_cod = (gi_sold['cod_costo'] if gi_sold and gi_sold['cod_costo'] else None)
        if not cuenta_61_cod:
            rp_61 = conn.execute("""
                SELECT codigo FROM cuentas_puc 
                WHERE (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) AND codigo LIKE '61%%' AND acepta_movimiento IS TRUE AND LENGTH(codigo) >= 6
                ORDER BY codigo ASC LIMIT 1
            """, (negocio_id,)).fetchone()
            cuenta_61_cod = rp_61['codigo'] if rp_61 else '614005'

        c_puc = conn.execute("SELECT id FROM cuentas_puc WHERE codigo = %s LIMIT 1", (cuenta_61_cod,)).fetchone()
        cuenta_61_id = c_puc['id'] if c_puc else None

        c_res = conn.execute("""
            INSERT INTO movimientos_contables (
                negocio_id, comprobante_id, tipo_documento, tipo_documento_id,
                numero_documento, cuenta, cuenta_id, concepto, tipo, monto,
                producto_id, producto_padre_id, fecha, created_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'debito', %s, %s, %s, %s, CURRENT_TIMESTAMP)
            RETURNING id
        """, (
            negocio_id, comprobante_id, tipo_doc_nombre or 'FACTURA DE VENTA', tipo_doc_id,
            consecutive, cuenta_61_cod, cuenta_61_id, f"Costo Venta: {padre_nombre}",
            total_kardex_padre, prod_padre_id, prod_padre_id, fecha_ref
        )).fetchone()
        cogs_row_id = c_res['id'] if c_res else None
        cogs_modificado = True

    # 6. Actualizar pedido_items.costo_unitario para todos los items de este producto en el pedido
    ref_row = conn.execute("""
        SELECT DISTINCT referencia_tipo, referencia_id
        FROM movimientos_inventario
        WHERE negocio_id = %s AND producto_padre_id = %s AND (documento_numero = %s OR documento_numero = %s)
        LIMIT 1
    """, (negocio_id, prod_padre_id, consecutive, numero_doc)).fetchone()

    ref_type = ref_row['referencia_tipo'] if ref_row else None
    ref_id = ref_row['referencia_id'] if ref_row else None
    ref_id_int = _int_o_none(ref_id)

    pi_modificado = False
    qty = 0.0
    if ref_type != 'produccion':
        qty_row = conn.execute("""
            SELECT SUM(pi.cantidad) AS cant_vendida, MAX(pi.id) AS max_pi_id
            FROM pedido_items pi
            JOIN pedidos p ON p.id = pi.pedido_id
            WHERE p.negocio_id = %s AND pi.producto_id = %s
              AND (p.numero_documento = %s OR p.numero_documento = %s OR p.id = %s)
        """, (negocio_id, prod_padre_id, consecutive, numero_doc, ref_id_int)).fetchone()
        qty = float(qty_row['cant_vendida']) if (qty_row and qty_row['cant_vendida'] is not None) else 0.0

        if qty > 0:
            nuevo_costo_und = total_kardex_padre / qty
            conn.execute("""
                UPDATE pedido_items
                SET costo_unitario = %s
                WHERE id IN (
                    SELECT pi.id
                    FROM pedido_items pi
                    JOIN pedidos p ON p.id = pi.pedido_id
                    WHERE p.negocio_id = %s AND pi.producto_id = %s
                      AND (p.numero_documento = %s OR p.numero_documento = %s OR p.id = %s)
                )
            """, (nuevo_costo_und, negocio_id, prod_padre_id, consecutive, numero_doc, ref_id_int))
            pi_modificado = True

    _n_terc = _backfill_tercero_voucher(conn, negocio_id, comprobante_id, tercero_doc)
    if _n_terc:
        print(f"[reparo] tercero {tercero_doc} imputado a {_n_terc} lineas comp={comprobante_id}")
    return {
        'numero_doc': numero_doc,
        'producto_padre_id': prod_padre_id,
        'tipo': 'venta',
        'cambios_contables': cambios,
        'cogs_modificado': cogs_modificado,
        'cogs_id': cogs_row_id,
        'pedido_item_modificado': pi_modificado,
    }


@bp.route('/api/tienda/<slug>/inventario/kardex')
def api_tienda_inventario_kardex(slug):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    producto_id = request.args.get('producto_id', type=int)
    if not producto_id:
        return jsonify({'ok': False, 'error': 'producto_id requerido'}), 400
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        negocio_id, error = _negocio_id_tienda(conn, slug)
        if error:
            return jsonify({'ok': False, 'error': error}), 404
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        rows = conn.execute("""
            SELECT m.id, m.tipo, m.motivo, m.cantidad, m.stock_anterior, m.stock_nuevo,
                   m.valor_unitario, m.costo_und, m.valor_total, m.notas, m.tipo_documento,
                   tdn.nombre AS tipo_documento_nombre,
                   m.documento_numero, m.documento_fecha, m.proveedor_id,
                   COALESCE(t.nombre, m.proveedor_nombre) AS proveedor_nombre, m.iva_total, m.documento_total,
                   COALESCE(TO_CHAR(m.documento_fecha, 'DD/MM/YY') || ' ' || TO_CHAR(m.created_at, 'HH24:MI'), TO_CHAR(m.created_at, 'DD/MM/YY HH24:MI')) AS fecha,
                   p_padre.nombre AS producto_padre_nombre
            FROM movimientos_inventario m
            LEFT JOIN terceros t ON t.id = m.proveedor_id
            LEFT JOIN productos p_padre ON p_padre.id = m.producto_padre_id
            WHERE m.producto_id = %s AND m.negocio_id = %s
            ORDER BY COALESCE(m.documento_fecha, m.created_at::date) DESC, m.created_at DESC, m.id DESC LIMIT 300
        """, (producto_id, negocio_id)).fetchall()
        prod_info = conn.execute("""
            SELECT p.costo, COALESCE(s.stock, 0.0) AS stock
            FROM productos p
            LEFT JOIN saldos_inventario s ON s.producto_id = p.id AND s.bodega = 1
            WHERE p.id = %s AND p.negocio_id = %s
        """, (producto_id, negocio_id)).fetchone()
        
        costo_actual = float(prod_info['costo']) if prod_info and prod_info['costo'] is not None else 0.0
        stock_actual = float(prod_info['stock']) if prod_info and prod_info['stock'] is not None else 0.0

        return jsonify({
            'ok': True, 
            'movimientos': [dict(r) for r in rows],
            'costo_actual': costo_actual,
            'stock_actual': stock_actual
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/producto/<int:producto_id>/disponible', methods=['POST'])
def api_inventario_producto_disponible(producto_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    if 'disponible' not in data:
        return jsonify({'ok': False, 'error': 'Falta disponible'}), 400
    conn = get_db_connection()
    try:
        negocio_id = _negocio_id_de_producto(conn, producto_id)
        if not negocio_id:
            return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        disp = bool(data.get('disponible'))
        conn.execute("UPDATE productos SET disponible = %s WHERE id = %s", (disp, producto_id))
        conn.commit()
        return jsonify({'ok': True, 'disponible': disp})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/producto/<int:producto_id>', methods=['POST', 'PUT'])
def api_inventario_producto_editar(producto_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        negocio_id = _negocio_id_de_producto(conn, producto_id)
        if not negocio_id:
            return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error

        nombre = (data.get('nombre') or '').strip()
        if not nombre:
            return jsonify({'ok': False, 'error': 'El nombre del producto es requerido'}), 400

        dup = conn.execute(
            "SELECT id FROM productos WHERE negocio_id = %s AND LOWER(TRIM(nombre)) = LOWER(TRIM(%s)) AND id != %s LIMIT 1",
            (negocio_id, nombre, producto_id)
        ).fetchone()
        if dup:
            return jsonify({'ok': False, 'error': f'Ya existe otro producto con el nombre "{nombre}" en este negocio. Los nombres de productos deben ser únicos.'}), 400

        dias_min = data.get('dias_min_stock')
        dias_min = int(dias_min) if (dias_min is not None and str(dias_min).strip() != '') else None
        dias_max = data.get('dias_max_stock')
        dias_max = int(dias_max) if (dias_max is not None and str(dias_max).strip() != '') else None
        peso_variable = bool(data.get('peso_variable', False))
        tol_peso = float(data.get('tolerancia_peso_pct') or 10.0)
        unidad_medida_id = _int_o_none(data.get('unidad_medida_id'))
        unidad_visual_id = _int_o_none(data.get('unidad_visual_id'))

        tol_costo = float(data.get('tolerancia_costo_pct') or 15.0)

        conn.execute("""
            UPDATE productos SET
                nombre=%s, categoria=%s, precio=%s, costo=%s,
                descripcion=%s, codigo_barra=%s, iva_pct=%s, disponible=%s,
                dias_min_stock=%s, dias_max_stock=%s,
                peso_variable=%s, tolerancia_peso_pct=%s,
                unidad_medida_id=%s, unidad_visual_id=%s,
                tolerancia_costo_pct=%s,
                tolerancia_vigente_desde = CASE WHEN COALESCE(tolerancia_costo_pct, 15.0) IS DISTINCT FROM %s THEN NOW() ELSE tolerancia_vigente_desde END
            WHERE id=%s
        """, (
            nombre,
            data.get('categoria') or None,
            float(data.get('precio') or 0),
            float(data.get('costo') or 0),
            data.get('descripcion') or None,
            data.get('codigo_barra') or None,
            float(data.get('iva_pct') or 0),
            bool(data.get('disponible', True)),
            dias_min,
            dias_max,
            peso_variable,
            tol_peso,
            unidad_medida_id,
            unidad_visual_id,
            tol_costo,
            tol_costo,
            producto_id,
        ))
        conn.commit()
        grupo_auto = None
        try:
            grupo_auto = _aplicar_politica_categoria(conn, int(negocio_id), data.get('categoria'))
            conn.commit()
        except Exception as _e:
            try: conn.rollback()
            except Exception: pass
            grupo_auto = {'ok': True, 'advertencias': [f"No se pudo autocrear el grupo: {_e}"]}
        return jsonify({'ok': True, 'grupo_auto': grupo_auto})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# ── Producción ────────────────────────────────────────────────────────────────

@bp.route('/api/inventario/<int:negocio_id>/produccion/preview')
def api_produccion_preview(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    producto_id = request.args.get('producto_id', type=int)
    cantidad    = request.args.get('cantidad', type=float, default=1)
    guia_id     = request.args.get('guia_id', type=int)
    cantidad_mp = request.args.get('cantidad_mp', type=float)
    bodega_param = request.args.get('bodega') or request.args.get('centro_utilidad_id') or session.get('centro_utilidad_id') or 1
    try:
        bodega_id = int(bodega_param)
    except (ValueError, TypeError):
        bodega_id = 1

    if not producto_id or cantidad <= 0:
        return jsonify({'ok': False, 'error': 'producto_id y cantidad requeridos'}), 400
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        producto = conn.execute(
            "SELECT nombre FROM productos WHERE id=%s AND negocio_id=%s",
            (producto_id, negocio_id)
        ).fetchone()
        if not producto:
            return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404
        componentes = conn.execute("""
            SELECT te.componente_id AS id, p.nombre,
                   te.cantidad AS cant_tarjeta,
                   COALESCE(s.stock, 0) AS stock_actual,
                   COALESCE(s.costo_und, p.costo, 0) AS costo_und
            FROM tarjeta_estandar te
            JOIN productos p ON p.id = te.componente_id
            LEFT JOIN saldos_inventario s
                   ON s.producto_id = te.componente_id
                  AND s.negocio_id  = %s AND s.bodega = %s
            WHERE te.producto_id = %s
        """, (negocio_id, bodega_id, producto_id)).fetchall()
        if not componentes:
            return jsonify({'ok': False, 'error': 'Este producto no tiene tarjeta estándar definida'}), 400
        qty = Decimal(str(cantidad))
        factor_escala = qty
        guia_cant_mp_dec = None
        if guia_id and cantidad_mp and cantidad_mp > 0:
            guia_comp = next((c for c in componentes if c['id'] == guia_id), None)
            if guia_comp and Decimal(str(guia_comp['cant_tarjeta'] or 0)) > 0:
                guia_cant_mp_dec = Decimal(str(cantidad_mp))
                factor_escala = guia_cant_mp_dec / Decimal(str(guia_comp['cant_tarjeta']))

        lineas = []
        puede_producir = True
        costo_total_produccion = Decimal('0')
        for c in componentes:
            if guia_cant_mp_dec is not None and c['id'] == guia_id:
                a_consumir = guia_cant_mp_dec
            else:
                a_consumir = Decimal(str(c['cant_tarjeta'])) * factor_escala
            stock_actual = Decimal(str(c['stock_actual']))
            costo_und    = Decimal(str(c['costo_und']))
            costo_total  = a_consumir * costo_und
            costo_total_produccion += costo_total
            
            suficiente  = stock_actual >= a_consumir
            if not suficiente:
                puede_producir = False
            lineas.append({
                'id':           c['id'],
                'nombre':       c['nombre'],
                'cant_tarjeta':  float(c['cant_tarjeta']),
                'a_consumir':   float(a_consumir),
                'stock_actual': float(stock_actual),
                'costo_und':    float(costo_und),
                'costo_total':  float(costo_total),
                'suficiente':   suficiente,
            })
            
        costo_unitario_produccion = costo_total_produccion / qty if qty > 0 else Decimal('0')

        cu_row = conn.execute("""
            SELECT id, codigo, nombre, tipo, color_badge
            FROM centros_utilidad
            WHERE id = %s AND negocio_id = %s
        """, (bodega_id, negocio_id)).fetchone()

        centro_nombre = cu_row['nombre'] if cu_row else f"Bodega #{bodega_id}"
        centro_codigo = cu_row['codigo'] if cu_row else f"LOC-{bodega_id}"
        centro_tipo = cu_row['tipo'] if cu_row else "local"
        centro_color = cu_row['color_badge'] if (cu_row and cu_row['color_badge']) else "#0284c7"

        return jsonify({
            'ok': True,
            'producto_id': producto_id,
            'producto': producto['nombre'],
            'cantidad': cantidad,
            'bodega': bodega_id,
            'centro_nombre': centro_nombre,
            'centro_codigo': centro_codigo,
            'centro_tipo': centro_tipo,
            'centro_color': centro_color,
            'puede_producir': puede_producir,
            'costo_total_produccion': float(costo_total_produccion),
            'costo_unitario_produccion': float(costo_unitario_produccion),
            'lineas': lineas,
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/produccion/sugerencia')
def api_produccion_sugerencia(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    producto_id = request.args.get('producto_id', type=int)
    bodega_param = request.args.get('bodega') or request.args.get('centro_utilidad_id') or session.get('centro_utilidad_id') or 1
    try:
        bodega_id = int(bodega_param)
    except (ValueError, TypeError):
        bodega_id = 1
    modo = (request.args.get('modo') or 'max').strip().lower()
    guia_id = request.args.get('guia_id', type=int)
    cantidad_mp = request.args.get('cantidad_mp', type=float)

    if not producto_id:
        return jsonify({'ok': False, 'error': 'producto_id requerido'}), 400
    if modo == 'desde_mp' and (not guia_id or not cantidad_mp or cantidad_mp <= 0):
        return jsonify({'ok': False, 'error': 'guia_id y cantidad_mp (> 0) requeridos en modo desde_mp'}), 400
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        producto = conn.execute(
            "SELECT nombre FROM productos WHERE id=%s AND negocio_id=%s",
            (producto_id, negocio_id)
        ).fetchone()
        if not producto:
            return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404
        componentes = conn.execute("""
            SELECT te.componente_id AS id, p.nombre,
                   te.cantidad AS cant_tarjeta,
                   COALESCE(s.stock, 0) AS stock_actual
            FROM tarjeta_estandar te
            JOIN productos p ON p.id = te.componente_id
            LEFT JOIN saldos_inventario s
                   ON s.producto_id = te.componente_id
                  AND s.negocio_id  = %s AND s.bodega = %s
            WHERE te.producto_id = %s
        """, (negocio_id, bodega_id, producto_id)).fetchall()
        if not componentes:
            return jsonify({'ok': False, 'error': 'Este producto no tiene tarjeta estándar definida'}), 400

        def _floor4(x):
            try:
                v = float(x)
            except (ValueError, TypeError):
                return 0.0
            if v < 0:
                return 0.0
            return int(v * 10000 + 1e-6) / 10000

        items = []
        for c in componentes:
            cant_t = float(c['cant_tarjeta'] or 0)
            stock = float(c['stock_actual'] or 0)
            max_q = _floor4(stock / cant_t) if cant_t > 0 else None
            items.append({
                'id': c['id'],
                'nombre': c['nombre'],
                'stock': stock,
                'cant_tarjeta': cant_t,
                'max_qty': max_q,
            })
        computables = [i for i in items if i['max_qty'] is not None]
        if not computables:
            return jsonify({'ok': False, 'error': 'La tarjeta no tiene consumos válidos'}), 400
        limitante = min(computables, key=lambda i: i['max_qty'])
        guia = next((i for i in computables if i['id'] == guia_id), None) or limitante
        if modo == 'desde_mp':
            derivada = _floor4(cantidad_mp / guia['cant_tarjeta'])
            sugerida = derivada
            excede = cantidad_mp > guia['stock']
        else:
            # La sugerencia base no debe exceder el cuello de botella real de bodega
            sugerida = limitante['max_qty']
            derivada = None
            excede = False
        return jsonify({
            'ok': True,
            'producto_id': producto_id,
            'producto': producto['nombre'],
            'bodega': bodega_id,
            'modo': modo,
            'componentes': items,
            'limitante_id': limitante['id'],
            'limitante_nombre': limitante['nombre'],
            'limitante_stock': limitante['stock'],
            'limitante_max_qty': limitante['max_qty'],
            'guia_id': guia['id'],
            'guia_nombre': guia['nombre'],
            'guia_stock': guia['stock'],
            'guia_max_qty': guia['max_qty'],
            'sugerida': sugerida,
            'derivada': derivada,
            'tope_maximo': limitante['max_qty'],
            'excede_stock_guia': excede,
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/produccion', methods=['POST'])
def api_produccion_registrar(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data        = request.get_json() or {}
    producto_id = int(data.get('producto_id') or 0)
    cantidad    = Decimal(str(data.get('cantidad') or 1))
    notas       = data.get('notas') or None
    tipo_documento = (data.get('tipo_documento') or '').strip().upper() or None
    documento_numero = (data.get('documento_numero') or '').strip().upper() or None
    tercero_id  = _int_o_none(data.get('tercero_id'))
    tercero_nombre = (data.get('tercero_nombre') or '').strip() or None
    # En la pestaña de producción la fecha está estrictamente bloqueada a la fecha actual
    hoy_colombia = _hoy_bogota()
    fecha_prod  = hoy_colombia
    centro_utilidad_id = _int_o_none(data.get('centro_utilidad_id') or data.get('bodega')) or session.get('centro_utilidad_id') or 1
    try:
        centro_utilidad_id = int(centro_utilidad_id)
    except (ValueError, TypeError):
        centro_utilidad_id = 1

    if not producto_id or cantidad <= 0:
        return jsonify({'ok': False, 'error': 'producto_id y cantidad requeridos'}), 400
    if fecha_prod > hoy_colombia:
        return jsonify({'ok': False, 'error': f'La fecha de producción ({fecha_prod}) no puede ser futura respecto a la fecha actual ({hoy_colombia})'}), 400

    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error

        # ── Resolución robusta de tercero_id / responsable ──
        if not tercero_id:
            if tercero_nombre:
                t_row = conn.execute(
                    "SELECT id, nombre FROM terceros WHERE UPPER(TRIM(nombre)) = %s LIMIT 1",
                    (tercero_nombre.upper(),)
                ).fetchone()
                if not t_row:
                    t_row = conn.execute(
                        "SELECT id, nombre FROM terceros WHERE nombre ILIKE %s LIMIT 1",
                        (f"%{tercero_nombre}%",)
                    ).fetchone()
                if t_row:
                    tercero_id = t_row['id']
                    tercero_nombre = t_row['nombre']
                else:
                    t_new = conn.execute(
                        "INSERT INTO terceros (nombre, tipo_tercero) VALUES (%s, 'empleado') RETURNING id, nombre",
                        (tercero_nombre,)
                    ).fetchone()
                    if t_new:
                        tercero_id = t_new['id']
                        tercero_nombre = t_new['nombre']
            if not tercero_id and session.get('chat_tercero_id'):
                t_row = conn.execute("SELECT id, nombre FROM terceros WHERE id = %s", (session['chat_tercero_id'],)).fetchone()
                if t_row:
                    tercero_id = t_row['id']
                    tercero_nombre = t_row['nombre']
            if not tercero_id and session.get('usuario_id'):
                # Buscar si el usuario_id coincide con un tercero
                t_direct = conn.execute("SELECT id, nombre FROM terceros WHERE id = %s", (session['usuario_id'],)).fetchone()
                if t_direct:
                    tercero_id = t_direct['id']
                    tercero_nombre = t_direct['nombre']
                else:
                    u_row = conn.execute("SELECT id, nombre FROM usuarios WHERE id = %s", (session['usuario_id'],)).fetchone()
                    if u_row:
                        t_row = conn.execute(
                            "SELECT id, nombre FROM terceros WHERE UPPER(TRIM(nombre)) = %s LIMIT 1",
                            (u_row['nombre'].strip().upper(),)
                        ).fetchone()
                        if t_row:
                            tercero_id = t_row['id']
                            tercero_nombre = t_row['nombre']
                        else:
                            t_new = conn.execute(
                                "INSERT INTO terceros (nombre, tipo_tercero) VALUES (%s, 'admin') RETURNING id, nombre",
                                (u_row['nombre'],)
                            ).fetchone()
                            if t_new:
                                tercero_id = t_new['id']
                                tercero_nombre = t_new['nombre']
        elif not tercero_nombre and tercero_id:
            t_row = conn.execute("SELECT nombre FROM terceros WHERE id = %s", (tercero_id,)).fetchone()
            if t_row:
                tercero_nombre = t_row['nombre']

        try:
            from .contabilidad import _verificar_periodo_cerrado
            _verificar_periodo_cerrado(conn, negocio_id, fecha_prod)
        except Exception as exc:
            return jsonify({'ok': False, 'error': str(exc)}), 400
        
        # Resolve document type ID
        tipo_doc_id = _int_o_none(data.get('tipo_documento_id') or data.get('tipo_documento'))
        if not tipo_doc_id:
            # Fallback to predeterminado document type of type 'produccion'
            default_doc = conn.execute(
                "SELECT id FROM tipos_documento_negocio WHERE negocio_id = %s AND activo = TRUE AND predeterminado = TRUE AND tipo_movimiento = 'produccion' LIMIT 1",
                (negocio_id,)
            ).fetchone()
            if default_doc:
                tipo_doc_id = default_doc['id']
        elif not tipo_doc_id and data.get('tipo_documento'):
            tipo_str = str(data['tipo_documento']).strip()
            td_row = conn.execute("""
                SELECT id FROM tipos_documento_negocio
                WHERE negocio_id = %s AND (UPPER(nombre) = %s OR UPPER(codigo) = %s)
                LIMIT 1
            """, (negocio_id, tipo_str.upper(), tipo_str.upper())).fetchone()
            if td_row:
                tipo_doc_id = td_row['id']

        td = None
        if tipo_doc_id:
            td = conn.execute("""
                SELECT id, nombre, es_interno, codigo 
                FROM tipos_documento_negocio
                WHERE negocio_id = %s AND id = %s
            """, (negocio_id, tipo_doc_id)).fetchone()

        es_interno = td['es_interno'] if (td and td['es_interno'] is not None) else True
        tipo_documento = td['nombre'] if td else 'PRODUCCION'

        # Consecutivo de producción si aplica
        if tipo_doc_id:
            from .contabilidad import obtener_siguiente_consecutivo
            res_num, es_interno_actual = obtener_siguiente_consecutivo(conn, negocio_id, tipo_doc_id)
            if es_interno:
                if res_num:
                    try:
                        documento_numero = str(int(res_num))
                    except (ValueError, TypeError):
                        documento_numero = str(res_num)
            else:
                if not documento_numero:
                    return jsonify({'ok': False, 'error': f'El número de documento es obligatorio para el tipo de documento externo {tipo_documento}.'}), 400

        producto = conn.execute(
            "SELECT nombre FROM productos WHERE id=%s AND negocio_id=%s",
            (producto_id, negocio_id)
        ).fetchone()
        if not producto:
            return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404
        # Cargar componentes
        componentes_override = data.get('componentes')
        if componentes_override:
            # Viene override de componentes en la petición
            componentes_datos = []
            for c in componentes_override:
                componentes_datos.append({
                    'componente_id': int(c['componente_id']),
                    'cantidad_total': Decimal(str(c['cantidad']))
                })
        else:
            # Por defecto, leer de la tarjeta estándar y multiplicar por la cantidad producida
            componentes_db = conn.execute(
                "SELECT componente_id, cantidad FROM tarjeta_estandar WHERE producto_id=%s",
                (producto_id,)
            ).fetchall()
            if not componentes_db:
                return jsonify({'ok': False, 'error': 'Sin tarjeta estándar'}), 400
            componentes_datos = []
            for c in componentes_db:
                componentes_datos.append({
                    'componente_id': c['componente_id'],
                    'cantidad_total': Decimal(str(c['cantidad'])) * cantidad
                })

        # Verificar stock suficiente y leer costos ANTES de aplicar salidas
        faltantes    = []
        costo_total  = Decimal('0')
        comps_cont   = []
        for c in componentes_datos:
            a_consumir = c['cantidad_total']
            saldo = conn.execute("""
                SELECT COALESCE(s.stock, 0) AS stock,
                       COALESCE(s.costo_und, p.costo, 0) AS costo_und
                FROM productos p
                LEFT JOIN saldos_inventario s
                       ON s.producto_id = p.id
                      AND s.negocio_id  = %s AND s.bodega = %s
                WHERE p.id = %s AND p.negocio_id = %s
            """, (negocio_id, centro_utilidad_id, c['componente_id'], negocio_id)).fetchone()
            stock_actual = Decimal(str(saldo['stock']))     if saldo else Decimal('0')
            costo_und    = Decimal(str(saldo['costo_und'])) if saldo else Decimal('0')
            if stock_actual < a_consumir:
                nombre = conn.execute("SELECT nombre FROM productos WHERE id=%s",
                                      (c['componente_id'],)).fetchone()
                faltantes.append(
                    f"{nombre['nombre'] if nombre else c['componente_id']}: "
                    f"necesita {float(a_consumir)}, tiene {float(stock_actual)}"
                )
            costo_comp_dec = (a_consumir * costo_und).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            costo_total += costo_comp_dec
            comps_cont.append({
                'producto_id': c['componente_id'],
                'cantidad':    float(a_consumir),
                'costo_und':   float(costo_und),
            })

        if faltantes:
            return jsonify({'ok': False, 'error': 'Stock insuficiente:\n' + '\n'.join(faltantes)}), 400

        # Costo unitario del terminado = total componentes / cantidad producida
        costo_unitario = costo_total / cantidad if cantidad > 0 else Decimal('0')

        import time
        prod_token = int(time.time())

        # Salida de cada componente
        for i, c in enumerate(componentes_datos):
            cant_comp = c['cantidad_total']
            comp_cost = comps_cont[i]['costo_und']
            _mov_directo(conn, negocio_id, c['componente_id'], cant_comp,
                         'salida', 'produccion', session['usuario_id'],
                         valor_unitario=comp_cost,
                         bodega=centro_utilidad_id,
                         notas=notas, referencia_tipo='produccion', referencia_id=prod_token,
                         producto_padre_id=producto_id,
                         tipo_documento=tipo_documento, documento_numero=documento_numero,
                         documento_fecha=fecha_prod,
                         tipo_documento_id=tipo_doc_id,
                         proveedor_id=tercero_id,
                         proveedor_nombre=tercero_nombre)

        # Entrada del terminado con costo calculado desde componentes
        _mov_directo(conn, negocio_id, producto_id, cantidad,
                     'entrada', 'produccion', session['usuario_id'],
                     valor_unitario=costo_unitario,
                     valor_total=float(costo_total),
                     bodega=centro_utilidad_id,
                     notas=notas, referencia_tipo='produccion', referencia_id=prod_token,
                     tipo_documento=tipo_documento, documento_numero=documento_numero,
                     documento_fecha=fecha_prod,
                     tipo_documento_id=tipo_doc_id,
                     proveedor_id=tercero_id,
                     proveedor_nombre=tercero_nombre)

        # Asiento contable de producción (best-effort, no bloquea)
        if _asiento_produccion:
            try:
                _asiento_produccion(
                    conn, negocio_id, producto_id, float(costo_total), comps_cont,
                    registrado_por=session['usuario_id'],
                    descripcion=f'Producción {producto["nombre"]} x{float(cantidad)}',
                    origen_tipo='produccion',
                    origen_id=prod_token,
                    tipo_documento=tipo_documento,
                    documento_numero=documento_numero,
                    tipo_documento_id=tipo_doc_id,
                    tercero_id=tercero_id,
                    fecha=fecha_prod,
                    centro_utilidad_id=centro_utilidad_id
                )
            except Exception as _e:
                print(f'[cont] produccion prod={producto_id}: {_e}')

        # Recostear componentes y producto terminado en la bodega con auditoría
        for c in componentes_datos:
            _recostear_producto(conn, negocio_id, c['componente_id'], bodega=centro_utilidad_id, origen='produccion', doc_tipo=tipo_documento, doc_num=documento_numero)
        _recostear_producto(conn, negocio_id, producto_id, bodega=centro_utilidad_id, origen='produccion', doc_tipo=tipo_documento, doc_num=documento_numero)

        conn.commit()
        return jsonify({
            'ok': True,
            'producido':          float(cantidad),
            'producto':           producto['nombre'],
            'costo_unitario':     float(costo_unitario),
            'costo_total':        float(costo_total),
            'centro_utilidad_id': centro_utilidad_id,
        })
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def _aplica_residual_61(monto_actual, dif):
    """F1: decide si el residual de cuadre 61/14 puede aplicarse.

    Devuelve (aplica, nuevo_monto). Nunca aplica si el resultado seria
    un debito negativo: el llamador omite el cuadre y deja aviso.
    """
    nuevo = round(float(monto_actual or 0) + float(dif or 0), 2)
    return (nuevo >= 0, nuevo)


def _recostear_producto(conn, negocio_id, producto_id, bodega=None, origen=None, doc_tipo=None, doc_num=None, usuario_id=None, usuario_nombre=None):
    """
    Recalcula cronológicamente los saldos de inventario y el costo promedio de un producto por bodega.
    Si bodega es None, recostea todas las bodegas que tengan movimientos o saldos del producto.
    """
    from decimal import Decimal

    # Identificar las bodegas a recostear
    if bodega is not None and str(bodega).strip().lower() not in ('consolidado', 'todas', 'all', 'none'):
        try:
            bodegas_a_procesar = [int(bodega)]
        except Exception:
            bodegas_a_procesar = [1]
    else:
        # Obtener todas las bodegas con movimientos o saldos para este producto
        b_movs = conn.execute("""
            SELECT DISTINCT COALESCE(bodega, 1) AS b
            FROM movimientos_inventario
            WHERE negocio_id = %s AND producto_id = %s
        """, (negocio_id, producto_id)).fetchall()
        
        b_saldos = conn.execute("""
            SELECT DISTINCT bodega AS b
            FROM saldos_inventario
            WHERE negocio_id = %s AND producto_id = %s
        """, (negocio_id, producto_id)).fetchall()
        
        b_set = {r['b'] for r in b_movs} | {r['b'] for r in b_saldos}
        if not b_set:
            b_set = {1}
        bodegas_a_procesar = sorted(b_set)

    prod_row_meta = conn.execute("SELECT id, nombre, costo FROM productos WHERE id = %s", (producto_id,)).fetchone()
    prod_nombre = prod_row_meta['nombre'] if prod_row_meta else f"ID {producto_id}"
    costo_anterior_meta = float(prod_row_meta['costo'] or 0.0) if prod_row_meta else 0.0

    costos_bodegas = {}
    stocks_bodegas = {}

    tot_movs_proc = 0
    tot_movs_ajust = 0
    tot_as14_ajust = 0
    tot_ascp_ajust = 0
    tot_ped_ajust = 0
    tot_res61_omit = 0
    alertas_61 = []
    cambios_detalle = []

    for b_id in bodegas_a_procesar:
        if b_id == 1:
            where_b = "AND (bodega = 1 OR bodega IS NULL)"
        else:
            where_b = f"AND bodega = {b_id}"

        movs = conn.execute(f"""
            SELECT id, producto_id, tipo, motivo, cantidad, valor_unitario, valor_total, costo_und,
                   asiento_inventario_id, asiento_contrapartida_id, documento_numero,
                   tipo_documento, tipo_documento_id, producto_padre_id,
                   referencia_tipo, referencia_id
            FROM movimientos_inventario
            WHERE negocio_id = %s AND producto_id = %s {where_b}
            ORDER BY COALESCE(documento_fecha, created_at::date) ASC, created_at ASC, id ASC
        """, (negocio_id, producto_id)).fetchall()

        stock = Decimal('0')
        val_existencia = Decimal('0')
        costo_und = Decimal('0')

        for m in movs:
            tot_movs_proc += 1
            cant_m = Decimal(str(m['cantidad']))
            signo = Decimal('1') if m['tipo'] == 'entrada' else Decimal('-1')
            stock_ant = stock
            stock_nuevo = stock_ant + cant_m * signo

            td_str = str(m.get('tipo_documento') or '').upper()
            mot_str = str(m.get('motivo') or '').lower()
            ref_tipo_str = str(m.get('referencia_tipo') or '').lower()
            td_id_m = m.get('tipo_documento_id')
            doc_num_mov = m.get('documento_numero')
            consecutive = str(doc_num_mov).split('-')[-1].strip() if (doc_num_mov and '-' in str(doc_num_mov)) else (str(doc_num_mov) if doc_num_mov else '')

            es_prod_mov = (
                mot_str == 'produccion'
                or ref_tipo_str == 'produccion'
                or 'PRODUC' in td_str
                or td_id_m == 5
            )
            es_venta_mov = (
                mot_str == 'venta'
                or ref_tipo_str.startswith('pedido')
                or 'VENTA' in td_str
                or td_id_m == 6
            )
            es_compra_mov = (
                m['tipo'] == 'entrada'
                and not es_prod_mov
                and (mot_str == 'compra' or 'PROVEEDOR' in td_str or 'COMPRA' in td_str or td_id_m in (1, 2))
            )
            es_ajuste_mov = (
                not es_prod_mov
                and not es_venta_mov
                and not es_compra_mov
                and ('AJUSTE' in mot_str.upper() or 'AJUSTE' in td_str or 'IFD' in td_str or 'DISTRIBUIDO' in td_str or td_id_m in (3, 13))
            )

            vu_raw = Decimal(str(m['valor_unitario'])) if m['valor_unitario'] is not None else None
            vu = abs(vu_raw) if vu_raw is not None else None

            val_tot_prod_in = None
            val_tot_compra = None

            if m['tipo'] == 'entrada' and es_prod_mov and cant_m > 0:
                ref_id_m = m.get('referencia_id')
                sum_sal_row = None
                if ref_id_m:
                    sum_sal_row = conn.execute("""
                        SELECT round(SUM(valor_total)::numeric, 2)
                        FROM movimientos_inventario
                        WHERE negocio_id = %s AND tipo = 'salida'
                          AND referencia_tipo = 'produccion' AND referencia_id = %s
                    """, (negocio_id, ref_id_m)).fetchone()
                if (not sum_sal_row or sum_sal_row[0] is None) and doc_num_mov:
                    sum_sal_row = conn.execute("""
                        SELECT round(SUM(valor_total)::numeric, 2)
                        FROM movimientos_inventario
                        WHERE negocio_id = %s AND tipo = 'salida'
                          AND (documento_numero = %s OR documento_numero = %s)
                          AND (motivo = 'produccion' OR referencia_tipo = 'produccion' OR UPPER(COALESCE(tipo_documento, '')) LIKE '%%PRODUC%%' OR tipo_documento_id = 5)
                          AND (producto_padre_id = %s OR producto_padre_id IS NULL)
                    """, (negocio_id, str(doc_num_mov), str(consecutive), producto_id)).fetchone()
                if sum_sal_row and sum_sal_row[0] is not None and Decimal(str(sum_sal_row[0])) > 0:
                    val_tot_prod_in = Decimal(str(sum_sal_row[0])).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                    vu = val_tot_prod_in / cant_m

            elif m['tipo'] == 'entrada' and es_compra_mov and cant_m > 0:
                vt_existing = Decimal(str(m['valor_total'] or 0))
                if vt_existing > 0:
                    val_tot_compra = abs(vt_existing).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                    vu = val_tot_compra / cant_m

            if m['tipo'] == 'entrada' and vu is not None:
                costo_in_total = val_tot_prod_in if val_tot_prod_in is not None else (val_tot_compra if val_tot_compra is not None else cant_m * vu)
                costo_und = (val_existencia + costo_in_total) / stock_nuevo if stock_nuevo > 0 else vu
                costo_und = abs(costo_und)
                val_existencia = stock_nuevo * costo_und if stock_nuevo > 0 else Decimal('0')
            else:
                val_existencia = stock_nuevo * costo_und if stock_nuevo > 0 else Decimal('0')

            # Para salidas, el valor total y valor unitario del movimiento se valoran al costo promedio del inventario
            costo_linea = vu if (m['tipo'] == 'entrada' and vu is not None) else costo_und
            if val_tot_prod_in is not None:
                valor_total_dec = val_tot_prod_in
            elif val_tot_compra is not None:
                valor_total_dec = val_tot_compra
            else:
                valor_total_dec = abs(cant_m * (costo_linea or Decimal('0'))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            valor_total = float(valor_total_dec)
            vu_guardar = float(vu) if (m['tipo'] == 'entrada' and vu is not None) else (float(costo_und) if costo_und is not None else None)

            val_tot_ant = Decimal(str(m['valor_total'] or 0)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            dif_total = valor_total_dec - val_tot_ant
            hubo_cambio_mov = abs(dif_total) > Decimal('0.005') or abs(Decimal(str(m['costo_und'] or 0)) - (costo_linea or Decimal('0'))) > Decimal('0.005')

            if hubo_cambio_mov:
                tot_movs_ajust += 1
                if len(cambios_detalle) < 10:
                    cambios_detalle.append({
                        'mov_id': m['id'],
                        'doc': f"{m['tipo_documento'] or 'Doc'} #{m['documento_numero'] or m['id']}",
                        'cant': float(cant_m),
                        'costo_ant': float(val_tot_ant),
                        'costo_nuevo': valor_total,
                        'dif': float(dif_total)
                    })

            conn.execute("""
                UPDATE movimientos_inventario
                SET stock_anterior = %s,
                    stock_nuevo = %s,
                    costo_und = %s,
                    valor_unitario = %s,
                    valor_total = %s,
                    bodega = %s
                WHERE id = %s
            """, (float(stock_ant), float(stock_nuevo), float(costo_und), vu_guardar, valor_total, b_id, m['id']))

            # --- SINCRONIZACIÓN CONTABLE ATÓMICA CON AISLAMIENTO POR TIPO DE DOCUMENTO ---
            as_inv_id = m.get('asiento_inventario_id')
            as_cp_id = m.get('asiento_contrapartida_id')

            if es_prod_mov:
                td_filter_sql = "(UPPER(COALESCE(tipo_documento, '')) LIKE '%%PRODUC%%' OR tipo_documento_id = 5)"
            elif es_venta_mov:
                td_filter_sql = "(UPPER(COALESCE(tipo_documento, '')) LIKE '%%VENTA%%' OR tipo_documento_id = 6)"
            elif es_compra_mov:
                td_filter_sql = "(UPPER(COALESCE(tipo_documento, '')) LIKE '%%PROVEEDOR%%' OR UPPER(COALESCE(tipo_documento, '')) LIKE '%%COMPRA%%' OR tipo_documento_id IN (1, 2))"
            elif es_ajuste_mov:
                td_filter_sql = "(UPPER(COALESCE(tipo_documento, '')) LIKE '%%AJUSTE%%' OR UPPER(COALESCE(tipo_documento, '')) LIKE '%%IFD%%' OR UPPER(COALESCE(tipo_documento, '')) LIKE '%%DISTRIBUIDO%%' OR tipo_documento_id IN (3, 13))"
            else:
                td_filter_sql = "TRUE"

            expected_mc_tipos = ('debito', 'D') if m['tipo'] == 'entrada' else ('credito', 'C')

            # Validar que as_inv_id existente pertenezca al mismo tipo de documento, plato padre y no esté duplicado en otro movimiento
            comp_id_inv = None
            m_padre_id = m.get('producto_padre_id')
            if as_inv_id:
                chk_inv = conn.execute(f"""
                    SELECT id, comprobante_id
                    FROM movimientos_contables
                    WHERE id = %s AND negocio_id = %s AND cuenta LIKE '14%%'
                      AND tipo IN (%s, %s)
                      AND (producto_id = %s OR producto_id IS NULL)
                      AND (%s IS NULL OR producto_padre_id IS NULL OR producto_padre_id = %s)
                      AND {td_filter_sql}
                      AND NOT EXISTS (
                          SELECT 1 FROM movimientos_inventario mi2
                          WHERE mi2.negocio_id = %s AND mi2.asiento_inventario_id = %s AND mi2.id < %s
                      )
                """, (as_inv_id, negocio_id, expected_mc_tipos[0], expected_mc_tipos[1], producto_id, m_padre_id, m_padre_id, negocio_id, as_inv_id, m['id'])).fetchone()
                if chk_inv:
                    comp_id_inv = chk_inv['comprobante_id']
                else:
                    as_inv_id = None
                    as_cp_id = None
                    conn.execute("UPDATE movimientos_inventario SET asiento_inventario_id = NULL, asiento_contrapartida_id = NULL WHERE id = %s", (m['id'],))

            # Autocuración 1 a 1 (Cuenta 14*) con aislamiento estricto por tipo de documento y producto_padre_id
            if not as_inv_id and doc_num_mov:
                mc_inv = conn.execute(f"""
                    SELECT id, comprobante_id FROM movimientos_contables
                    WHERE negocio_id = %s AND cuenta LIKE '14%%'
                      AND tipo IN (%s, %s)
                      AND {td_filter_sql}
                      AND (numero_documento = %s OR numero_documento = %s OR SPLIT_PART(numero_documento, '-', 2) = %s)
                      AND (producto_id = %s OR (producto_id IS NULL AND producto_padre_id = %s))
                      AND (%s IS NULL OR producto_padre_id IS NULL OR producto_padre_id = %s)
                      AND id NOT IN (
                          SELECT asiento_inventario_id FROM movimientos_inventario
                          WHERE negocio_id = %s AND asiento_inventario_id IS NOT NULL AND id != %s
                      )
                    ORDER BY CASE WHEN producto_id = %s AND producto_padre_id = %s THEN 0 WHEN producto_id = %s THEN 1 ELSE 2 END, id ASC
                    LIMIT 1
                """, (negocio_id, expected_mc_tipos[0], expected_mc_tipos[1], str(doc_num_mov), str(consecutive), str(consecutive), producto_id, m_padre_id, m_padre_id, m_padre_id, negocio_id, m['id'], producto_id, m_padre_id, producto_id)).fetchone()
                if mc_inv:
                    as_inv_id = mc_inv['id']
                    comp_id_inv = mc_inv['comprobante_id']
                    conn.execute("UPDATE movimientos_inventario SET asiento_inventario_id = %s WHERE id = %s", (as_inv_id, m['id']))
                    try:
                        conn.execute("UPDATE movimientos_contables SET movimiento_inventario_id = %s WHERE id = %s", (m['id'], as_inv_id))
                    except Exception:
                        pass

            # Actualizar línea 14* en contabilidad (excepto en facturas de compra a proveedor para no alterar valores facturados)
            if as_inv_id and not es_compra_mov:
                tot_as14_ajust += 1
                conn.execute("UPDATE movimientos_contables SET monto = %s WHERE id = %s", (valor_total, as_inv_id))
                if es_ajuste_mov and as_cp_id:
                    conn.execute("UPDATE movimientos_contables SET monto = %s WHERE id = %s", (valor_total, as_cp_id))

            # --- 1) PRODUCCIÓN: Sincronizar entrada de producto terminado y Débito 14* del comprobante ---
            if es_prod_mov:
                if m['tipo'] == 'salida' and doc_num_mov:
                    p_term_id = m.get('producto_padre_id')
                    ref_id_m = m.get('referencia_id')
                    if p_term_id:
                        if ref_id_m:
                            tot_prod_row = conn.execute("""
                                SELECT round(SUM(valor_total)::numeric, 2)
                                FROM movimientos_inventario
                                WHERE negocio_id = %s AND tipo = 'salida'
                                  AND referencia_tipo = 'produccion' AND referencia_id = %s
                            """, (negocio_id, ref_id_m)).fetchone()
                        else:
                            tot_prod_row = conn.execute("""
                                SELECT round(SUM(valor_total)::numeric, 2)
                                FROM movimientos_inventario
                                WHERE negocio_id = %s AND tipo = 'salida'
                                  AND (documento_numero = %s OR documento_numero = %s)
                                  AND (motivo = 'produccion' OR referencia_tipo = 'produccion' OR UPPER(COALESCE(tipo_documento, '')) LIKE '%%PRODUC%%' OR tipo_documento_id = 5)
                            """, (negocio_id, str(doc_num_mov), str(consecutive))).fetchone()
                        tot_prod_val = float(tot_prod_row[0]) if (tot_prod_row and tot_prod_row[0] is not None) else 0.0
                        if tot_prod_val > 0:
                            conn.execute("""
                                UPDATE movimientos_inventario
                                SET valor_total = %s,
                                    valor_unitario = CASE WHEN cantidad > 0 THEN %s / cantidad ELSE valor_unitario END
                                WHERE negocio_id = %s AND tipo = 'entrada' AND producto_id = %s
                                  AND (documento_numero = %s OR documento_numero = %s)
                                  AND (motivo = 'produccion' OR referencia_tipo = 'produccion' OR UPPER(COALESCE(tipo_documento, '')) LIKE '%%PRODUC%%' OR tipo_documento_id = 5)
                            """, (tot_prod_val, tot_prod_val, negocio_id, p_term_id, str(doc_num_mov), str(consecutive)))

                if comp_id_inv:
                    sum_cred_prod = conn.execute("""
                        SELECT round(SUM(monto)::numeric, 2)
                        FROM movimientos_contables
                        WHERE negocio_id = %s AND comprobante_id = %s
                          AND tipo IN ('credito', 'C') AND cuenta LIKE '14%%'
                    """, (negocio_id, comp_id_inv)).fetchone()
                    if sum_cred_prod and sum_cred_prod[0] is not None and float(sum_cred_prod[0]) > 0:
                        conn.execute("""
                            UPDATE movimientos_contables
                            SET monto = %s
                            WHERE negocio_id = %s AND comprobante_id = %s
                              AND tipo IN ('debito', 'D') AND cuenta LIKE '14%%'
                        """, (float(sum_cred_prod[0]), negocio_id, comp_id_inv))

            # --- 2) VENTAS: Sincronizar pedido_items.costo_unitario y Débito 61* del comprobante ---
            elif es_venta_mov and m['tipo'] == 'salida' and doc_num_mov:
                ref_id_int = _int_o_none(m.get('referencia_id'))
                padre_id = m.get('producto_padre_id')

                if padre_id:
                    tot_plato_row = conn.execute("""
                        SELECT round(SUM(valor_total)::numeric, 2)
                        FROM movimientos_inventario
                        WHERE negocio_id = %s AND producto_padre_id = %s AND tipo = 'salida'
                          AND (documento_numero = %s OR documento_numero = %s)
                          AND (motivo = 'venta' OR referencia_tipo LIKE 'pedido%%' OR UPPER(COALESCE(tipo_documento, '')) LIKE '%%VENTA%%' OR tipo_documento_id = 6)
                    """, (negocio_id, padre_id, str(doc_num_mov), str(consecutive))).fetchone()
                    tot_kardex_padre = float(tot_plato_row[0]) if (tot_plato_row and tot_plato_row[0] is not None) else 0.0

                    qty_row = conn.execute("""
                        SELECT SUM(pi.cantidad) AS cant_vendida
                        FROM pedido_items pi
                        JOIN pedidos p ON p.id = pi.pedido_id
                        WHERE p.negocio_id = %s AND pi.producto_id = %s
                          AND (p.numero_documento = %s OR p.numero_documento = %s OR p.id = %s)
                    """, (negocio_id, padre_id, str(consecutive), str(doc_num_mov), ref_id_int)).fetchone()
                    cant_v = float(qty_row['cant_vendida']) if (qty_row and qty_row['cant_vendida']) else 0.0

                    if cant_v > 0 and tot_kardex_padre > 0:
                        c_und_pi = tot_kardex_padre / cant_v
                        tot_ped_ajust += 1
                        conn.execute("""
                            UPDATE pedido_items
                            SET costo_unitario = %s
                            WHERE id IN (
                                SELECT pi.id
                                FROM pedido_items pi
                                JOIN pedidos p ON p.id = pi.pedido_id
                                WHERE p.negocio_id = %s AND pi.producto_id = %s
                                  AND (p.numero_documento = %s OR p.numero_documento = %s OR p.id = %s)
                            )
                        """, (c_und_pi, negocio_id, padre_id, str(consecutive), str(doc_num_mov), ref_id_int))
                else:
                    tot_ped_ajust += 1
                    conn.execute("""
                        UPDATE pedido_items
                        SET costo_unitario = %s
                        WHERE id IN (
                            SELECT pi.id
                            FROM pedido_items pi
                            JOIN pedidos p ON p.id = pi.pedido_id
                            WHERE p.negocio_id = %s AND pi.producto_id = %s
                              AND (p.numero_documento = %s OR p.numero_documento = %s OR p.id = %s)
                        )
                    """, (float(costo_und), negocio_id, producto_id, str(consecutive), str(doc_num_mov), ref_id_int))

                if comp_id_inv:
                    target_prod_v = padre_id if padre_id else producto_id
                    # Sincronizar cada línea 61* de costo de ventas de este comprobante con la suma exacta de sus propios créditos 14* por plato/producto
                    conn.execute("""
                        UPDATE movimientos_contables mc61
                        SET monto = sub.sum_14
                        FROM (
                            SELECT COALESCE(producto_padre_id, producto_id) AS ppid,
                                   round(SUM(monto)::numeric, 2) AS sum_14
                            FROM movimientos_contables
                            WHERE negocio_id = %s AND comprobante_id = %s
                              AND tipo IN ('credito', 'C') AND LEFT(cuenta, 2) = '14'
                              AND COALESCE(producto_padre_id, producto_id) IS NOT NULL
                            GROUP BY COALESCE(producto_padre_id, producto_id)
                        ) sub
                        WHERE mc61.negocio_id = %s AND mc61.comprobante_id = %s
                          AND mc61.tipo IN ('debito', 'D') AND LEFT(mc61.cuenta, 2) = '61'
                          AND mc61.cuenta NOT LIKE '6142%%' AND mc61.cuenta NOT LIKE '6143%%'
                          AND (mc61.tipo_documento ILIKE '%%VENTA%%' OR mc61.tipo_documento ILIKE '%%FACTURA%%')
                          AND COALESCE(mc61.producto_padre_id, mc61.producto_id) = sub.ppid
                    """, (negocio_id, comp_id_inv, negocio_id, comp_id_inv))

                    # Si aún quedara diferencia residual entre 61* (costo de venta) y 14*, cuadrar contra la línea 61* del plato
                    diff_61_14 = conn.execute("""
                        SELECT
                            COALESCE(SUM(CASE WHEN tipo IN ('credito', 'C') AND LEFT(cuenta, 2) = '14' THEN monto ELSE 0 END), 0) -
                            COALESCE(SUM(CASE WHEN tipo IN ('debito', 'D') AND LEFT(cuenta, 2) = '61' AND cuenta NOT LIKE '6142%%' AND cuenta NOT LIKE '6143%%' THEN monto ELSE 0 END), 0) AS dif
                        FROM movimientos_contables
                        WHERE negocio_id = %s AND comprobante_id = %s
                          AND (tipo_documento ILIKE '%%VENTA%%' OR tipo_documento ILIKE '%%FACTURA%%')
                    """, (negocio_id, comp_id_inv)).fetchone()
                    if diff_61_14 and abs(float(diff_61_14['dif'] or 0)) >= 0.01:
                        lin_61 = conn.execute("""
                            SELECT id, monto, concepto FROM movimientos_contables
                            WHERE negocio_id = %s AND comprobante_id = %s
                              AND tipo IN ('debito', 'D') AND LEFT(cuenta, 2) = '61'
                              AND cuenta NOT LIKE '6142%%' AND cuenta NOT LIKE '6143%%'
                              AND (tipo_documento ILIKE '%%VENTA%%' OR tipo_documento ILIKE '%%FACTURA%%')
                            ORDER BY CASE WHEN (producto_padre_id = %s OR producto_id = %s) THEN 0 ELSE 1 END, id DESC
                            LIMIT 1
                        """, (negocio_id, comp_id_inv, target_prod_v, target_prod_v)).fetchone()
                        if lin_61:
                            _aplica61, _nuevo61 = _aplica_residual_61(lin_61['monto'], diff_61_14['dif'])
                            if not _aplica61:
                                # F1: el cuadre dejaria un debito negativo (caso FV-650):
                                # no se escribe, se cuenta y se avisa para arreglo manual.
                                tot_res61_omit += 1
                                alertas_61.append({
                                    'comprobante_id': comp_id_inv,
                                    'linea_61_id': lin_61['id'],
                                    'concepto': lin_61['concepto'],
                                    'monto_actual': float(lin_61['monto'] or 0),
                                    'residual_omitido': float(diff_61_14['dif'] or 0),
                                })
                                print(f"[recosteo] residual 61 omitido (evita negativo): comp={comp_id_inv} linea={lin_61['id']} monto={lin_61['monto']} dif={diff_61_14['dif']}")
                            else:
                                tot_ascp_ajust += 1
                                conn.execute("""
                                    UPDATE movimientos_contables
                                    SET monto = round((monto + %s)::numeric, 2)
                                    WHERE id = %s
                                """, (float(diff_61_14['dif']), lin_61['id']))

            # --- 3) AJUSTES DE INVENTARIO (E IFD): Sincronizar contrapartida 53*/42*/41*/61* dentro del mismo comprobante ---
            elif es_ajuste_mov and comp_id_inv:
                if as_cp_id:
                    chk_cp = conn.execute("""
                        SELECT id FROM movimientos_contables
                        WHERE id = %s AND negocio_id = %s AND comprobante_id = %s
                          AND LEFT(cuenta, 2) IN ('53', '42', '61', '51', '52', '41')
                    """, (as_cp_id, negocio_id, comp_id_inv)).fetchone()
                    if not chk_cp:
                        as_cp_id = None
                        conn.execute("UPDATE movimientos_inventario SET asiento_contrapartida_id = NULL WHERE id = %s", (m['id'],))

                if not as_cp_id:
                    mc_cp = conn.execute("""
                        SELECT id FROM movimientos_contables
                        WHERE negocio_id = %s AND comprobante_id = %s
                          AND LEFT(cuenta, 2) IN ('53', '42', '61', '51', '52', '41')
                          AND id != %s
                        ORDER BY CASE WHEN producto_id = %s THEN 0 ELSE 1 END, id ASC
                        LIMIT 1
                    """, (negocio_id, comp_id_inv, as_inv_id, producto_id)).fetchone()
                    if mc_cp:
                        as_cp_id = mc_cp['id']
                        conn.execute("UPDATE movimientos_inventario SET asiento_contrapartida_id = %s WHERE id = %s", (as_cp_id, m['id']))

                # Sincronizar cada línea de contrapartida que tenga producto_id con su 14* del mismo producto en el comprobante
                conn.execute("""
                    UPDATE movimientos_contables mccp
                    SET monto = sub.sum_14
                    FROM (
                        SELECT producto_id, round(SUM(monto)::numeric, 2) AS sum_14
                        FROM movimientos_contables
                        WHERE negocio_id = %s AND comprobante_id = %s
                          AND LEFT(cuenta, 2) = '14' AND producto_id IS NOT NULL
                        GROUP BY producto_id
                        HAVING COUNT(*) = 1
                    ) sub
                    WHERE mccp.negocio_id = %s AND mccp.comprobante_id = %s
                      AND LEFT(mccp.cuenta, 2) IN ('53', '42', '61', '51', '52', '41')
                      AND mccp.producto_id = sub.producto_id
                      AND (
                          SELECT COUNT(*) FROM movimientos_contables mc2
                          WHERE mc2.negocio_id = %s AND mc2.comprobante_id = %s
                            AND LEFT(mc2.cuenta, 2) IN ('53', '42', '61', '51', '52', '41')
                            AND mc2.producto_id = sub.producto_id
                      ) = 1
                """, (negocio_id, comp_id_inv, negocio_id, comp_id_inv, negocio_id, comp_id_inv))

                # Cuadrar el comprobante de ajuste contra su contrapartida de gasto/ingreso (53*/42*/61*) si queda diferencia
                diff_aj = conn.execute("""
                    SELECT
                        COALESCE(SUM(CASE WHEN tipo IN ('debito', 'D') THEN monto ELSE 0 END), 0) -
                        COALESCE(SUM(CASE WHEN tipo IN ('credito', 'C') THEN monto ELSE 0 END), 0) AS dif
                    FROM movimientos_contables
                    WHERE negocio_id = %s AND comprobante_id = %s
                """, (negocio_id, comp_id_inv)).fetchone()
                if diff_aj and abs(float(diff_aj['dif'] or 0)) >= 0.01 and as_cp_id:
                    cp_row = conn.execute("SELECT id, tipo FROM movimientos_contables WHERE id = %s", (as_cp_id,)).fetchone()
                    if cp_row:
                        tot_ascp_ajust += 1
                        delta_cp = -float(diff_aj['dif']) if cp_row['tipo'] in ('debito', 'D') else float(diff_aj['dif'])
                        conn.execute("""
                            UPDATE movimientos_contables
                            SET monto = round((monto + %s)::numeric, 2)
                            WHERE id = %s
                        """, (delta_cp, as_cp_id))

            stock = stock_nuevo

        costos_bodegas[b_id] = costo_und
        stocks_bodegas[b_id] = stock

        saldo_row = conn.execute("""
            SELECT id FROM saldos_inventario
            WHERE negocio_id = %s AND producto_id = %s AND bodega = %s
        """, (negocio_id, producto_id, b_id)).fetchone()

        if saldo_row:
            conn.execute("""
                UPDATE saldos_inventario
                SET stock = %s, costo_und = %s, valor_existencia = %s, updated_at = NOW()
                WHERE id = %s
            """, (float(stock), float(costo_und), float(val_existencia), saldo_row['id']))
        elif float(stock) != 0 or float(val_existencia) != 0:
            conn.execute("""
                INSERT INTO saldos_inventario (negocio_id, producto_id, bodega, stock, costo_und, valor_existencia)
                VALUES (%s, %s, %s, %s, %s, %s)
            """, (negocio_id, producto_id, b_id, float(stock), float(costo_und), float(val_existencia)))

    # Actualizar catálogo general productos.costo con promedio ponderado de existencias o principal
    total_val = Decimal('0')
    total_stk = Decimal('0')
    for b_id, stk in stocks_bodegas.items():
        if stk > 0:
            total_stk += stk
            total_val += stk * costos_bodegas.get(b_id, Decimal('0'))

    if total_stk > 0:
        costo_catalogo = float(total_val / total_stk)
    elif 1 in costos_bodegas and costos_bodegas[1] > 0:
        costo_catalogo = float(costos_bodegas[1])
    elif costos_bodegas:
        costo_catalogo = float(max(costos_bodegas.values()))
    else:
        costo_catalogo = 0.0

    if costo_catalogo > 0:
        conn.execute("""
            UPDATE productos
            SET costo = %s
            WHERE id = %s AND negocio_id = %s
        """, (costo_catalogo, producto_id, negocio_id))

    # --- REGISTRO DE AUDITORÍA DE RECOSTEO ---
    u_id = usuario_id
    u_nom = usuario_nombre
    if not u_id:
        try:
            from flask import session as flask_session
            u_id = flask_session.get('usuario_id')
            u_nom = u_nom or flask_session.get('nombre') or flask_session.get('username')
        except Exception:
            pass

    orig = origen or 'sistema'
    try:
        import json
        conn.execute("""
            INSERT INTO auditoria_recosteos 
            (negocio_id, producto_id, producto_nombre, origen, documento_tipo, documento_numero,
             usuario_id, usuario_nombre, costo_anterior, costo_nuevo, stock_final,
             movimientos_afectados, detalles, fecha_hora)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, NOW())
        """, (
            negocio_id, producto_id, prod_nombre, orig, doc_tipo, str(doc_num) if doc_num is not None else None,
            u_id, u_nom, costo_anterior_meta, costo_catalogo, float(total_stk),
            tot_movs_ajust, json.dumps({
                'movimientos_procesados': tot_movs_proc,
                'asientos_14_ajustados': tot_as14_ajust,
                'asientos_cp_ajustados': tot_ascp_ajust,
                'residuales_61_omitidos': tot_res61_omit,
                'alertas_61': alertas_61[:10],
                'pedidos_ajustados': tot_ped_ajust,
                'cambios_detalle': cambios_detalle[:5]
            })
        ))
    except Exception as _e_aud:
        print(f"[auditoria_recosteo] error registrando: {_e_aud}")

    return {
        'producto_id': producto_id,
        'producto_nombre': prod_nombre,
        'movimientos_procesados': tot_movs_proc,
        'movimientos_ajustados': tot_movs_ajust,
        'asientos_14_ajustados': tot_as14_ajust,
        'asientos_cp_ajustados': tot_ascp_ajust,
        'residuales_61_omitidos': tot_res61_omit,
        'alertas_61': alertas_61,
        'pedidos_ajustados': tot_ped_ajust,
        'stock_final': float(total_stk),
        'costo_final': float(costo_catalogo),
        'costo_anterior': costo_anterior_meta,
        'valor_existencia': float(total_val),
        'cambios_detalle': cambios_detalle
    }


def _movimiento_en_vigencia_tolerancia(created_at, vigente_desde):
    """True si el movimiento debe validarse contra la tolerancia actual.

    Los movimientos grabados antes de tolerancia_vigente_desde quedan
    congelados (ya fueron reportados); solo alertan los posteriores.
    Fail-open: ante cualquier duda se valida como antes.
    """
    if vigente_desde is None or created_at is None:
        return True
    try:
        def _naive(v):
            if hasattr(v, 'tzinfo') and v.tzinfo is not None:
                return v.replace(tzinfo=None)
            return v
        return _naive(created_at) >= _naive(vigente_desde)
    except Exception:
        return True


def _auditar_producto_recosteo(conn, negocio_id, producto_id, bodega=None):
    """Reconstruye un producto sin modificarlo y devuelve sus inconsistencias por bodega."""
    producto = conn.execute(
        "SELECT id, nombre, costo, tolerancia_vigente_desde, COALESCE(tolerancia_costo_pct, 15.0) AS tolerancia_costo_pct FROM productos WHERE id = %s AND negocio_id = %s",
        (producto_id, negocio_id)
    ).fetchone()
    if not producto:
        return None

    b_id = int(bodega) if bodega is not None and str(bodega).isdigit() else None
    if b_id:
        where_b = f"AND (bodega = {b_id} OR (bodega IS NULL AND {b_id} = 1))"
    else:
        where_b = ""

    movimientos = conn.execute(f"""
        SELECT id, tipo, motivo, cantidad, valor_unitario, valor_total, stock_anterior,
               stock_nuevo, costo_und, documento_fecha, created_at, COALESCE(bodega, 1) AS bodega,
               tipo_documento, documento_numero, proveedor_id, proveedor_nombre
        FROM movimientos_inventario
        WHERE negocio_id = %s AND producto_id = %s {where_b}
        ORDER BY COALESCE(documento_fecha, created_at::date) ASC,
                 created_at ASC, id ASC
    """, (negocio_id, producto_id)).fetchall()

    stocks_bodega = {}
    valores_bodega = {}
    costos_bodega = {}
    costo_und = Decimal('0')
    valor_existencia = Decimal('0')
    stock = Decimal('0')
    negativos = []
    inconsistencias = []

    def diferente(a, b):
        return abs(Decimal(str(a or 0)) - Decimal(str(b or 0))) > Decimal('0.0001')

    for mov in movimientos:
        b_actual = mov['bodega']
        cantidad = Decimal(str(mov['cantidad'] or 0))
        signo = Decimal('1') if mov['tipo'] == 'entrada' else Decimal('-1')
        
        stock_anterior = stocks_bodega.get(b_actual, Decimal('0'))
        stock_nuevo = stock_anterior + cantidad * signo
        valor_existencia = valores_bodega.get(b_actual, Decimal('0'))
        costo_und = costos_bodega.get(b_actual, Decimal('0'))

        if mov['tipo'] == 'entrada' and mov['valor_unitario'] is not None:
            valor_unitario = Decimal(str(mov['valor_unitario']))
            costo_und = ((valor_existencia + cantidad * valor_unitario) / stock_nuevo
                         if stock_nuevo > 0 else valor_unitario)
            valor_existencia = (stock_nuevo * costo_und
                                if stock_nuevo > 0 else Decimal('0'))
        else:
            valor_existencia = (stock_nuevo * costo_und
                                if stock_nuevo > 0 else Decimal('0'))

        stocks_bodega[b_actual] = stock_nuevo
        valores_bodega[b_actual] = valor_existencia
        costos_bodega[b_actual] = costo_und

        fecha = mov['documento_fecha'] or mov['created_at']
        fecha_texto = fecha.isoformat() if hasattr(fecha, 'isoformat') else str(fecha or '')
        if stock_nuevo < 0:
            negativos.append({
                'movimiento_id': mov['id'],
                'fecha': fecha_texto,
                'tipo': mov['tipo'],
                'stock': float(stock_nuevo),
                'bodega': b_actual
            })

        if (diferente(mov['stock_anterior'], stock_anterior)
                or diferente(mov['stock_nuevo'], stock_nuevo)):
            inconsistencias.append({
                'movimiento_id': mov['id'],
                'fecha': fecha_texto,
                'guardado_anterior': float(mov['stock_anterior'] or 0),
                'calculado_anterior': float(stock_anterior),
                'guardado_nuevo': float(mov['stock_nuevo'] or 0),
                'calculado_nuevo': float(stock_nuevo),
                'bodega': b_actual
            })

    if b_id:
        stock = stocks_bodega.get(b_id, Decimal('0'))
        costo_und = costos_bodega.get(b_id, Decimal('0'))
        valor_existencia = valores_bodega.get(b_id, Decimal('0'))
    else:
        stock = sum(stocks_bodega.values()) if stocks_bodega else Decimal('0')
        valor_existencia = sum(valores_bodega.values()) if valores_bodega else Decimal('0')
        costo_und = (valor_existencia / stock) if stock > Decimal('0') else Decimal('0')

    if b_id:
        saldo = conn.execute("""
            SELECT stock, costo_und, valor_existencia
            FROM saldos_inventario
            WHERE negocio_id = %s AND producto_id = %s AND bodega = %s
        """, (negocio_id, producto_id, b_id)).fetchone()
    else:
        saldo = conn.execute("""
            SELECT SUM(COALESCE(stock, 0)) AS stock,
                   AVG(COALESCE(costo_und, 0)) AS costo_und,
                   SUM(COALESCE(valor_existencia, 0)) AS valor_existencia
            FROM saldos_inventario
            WHERE negocio_id = %s AND producto_id = %s
        """, (negocio_id, producto_id)).fetchone()

    # Detección de posibles compras duplicadas y saltos atípicos de costo
    alertas_compras = []
    tol_costo_prod = Decimal(str(producto['tolerancia_costo_pct'] if 'tolerancia_costo_pct' in producto else 15.0))
    tol_vigencia_aud = producto['tolerancia_vigente_desde'] if 'tolerancia_vigente_desde' in producto else None
    
    # 1. Saltos atípicos de costo frente al costo promedio ponderado vigente
    costo_prom_anterior = Decimal('0')
    val_ex_track = Decimal('0')
    stock_track = Decimal('0')
    for m_chk in movimientos:
        cant_c = Decimal(str(m_chk['cantidad'] or 0))
        signo_c = Decimal('1') if m_chk['tipo'] == 'entrada' else Decimal('-1')
        stock_ant_c = stock_track
        stock_nue_c = stock_ant_c + cant_c * signo_c
        vu_c = Decimal(str(m_chk['valor_unitario'])) if m_chk['valor_unitario'] is not None else None

        if m_chk['tipo'] == 'entrada' and vu_c is not None and vu_c > 0:
            if costo_prom_anterior > Decimal('0'):
                diff_pct = ((vu_c - costo_prom_anterior) / costo_prom_anterior) * Decimal('100')
                if abs(diff_pct) > tol_costo_prod and _movimiento_en_vigencia_tolerancia(m_chk.get('created_at'), tol_vigencia_aud):
                    ratio = vu_c / costo_prom_anterior
                    es_multiplo = any(abs(ratio - Decimal(str(f))) < Decimal('0.15') or abs(ratio - Decimal(str(1/f))) < Decimal('0.05') for f in (2, 3, 4, 6, 12, 24))
                    f_txt = str(m_chk['documento_fecha'] or m_chk['created_at'] or '')[:10]
                    doc_label = f"{m_chk['tipo_documento'] or 'Doc'} #{m_chk['documento_numero'] or m_chk['id']}"
                    alertas_compras.append({
                        'tipo': 'variacion_costo',
                        'movimiento_id': m_chk['id'],
                        'fecha': f_txt,
                        'documento': doc_label,
                        'costo_transaccion': float(vu_c),
                        'costo_promedio_anterior': float(costo_prom_anterior),
                        'variacion_pct': round(float(diff_pct), 1),
                        'tolerancia_pct': float(tol_costo_prod),
                        'es_multiplo_empaque': es_multiplo,
                        'mensaje': f"{doc_label} ({f_txt}): Costo compra a ${float(vu_c):,.2f} ({diff_pct:+0.1f}% vs promedio anterior ${float(costo_prom_anterior):,.2f}). Excede tolerancia de {float(tol_costo_prod)}%.{' Posible confusión de empaque/unidad.' if es_multiplo else ''}"
                    })
            # Actualizar costo promedio track
            costo_prom_anterior = ((val_ex_track + cant_c * vu_c) / stock_nue_c) if stock_nue_c > 0 else vu_c
            val_ex_track = stock_nue_c * costo_prom_anterior if stock_nue_c > 0 else Decimal('0')
        else:
            val_ex_track = stock_nue_c * costo_prom_anterior if stock_nue_c > 0 else Decimal('0')
        stock_track = stock_nue_c

    # 2. Detección inteligente de posibles facturas duplicadas usando timestamps físicos (created_at)
    compras_map = {}
    for m_d in movimientos:
        if m_d['tipo'] == 'entrada' and m_d.get('valor_total') and Decimal(str(m_d['valor_total'])) > Decimal('0'):
            vt_key = round(float(m_d['valor_total']))
            f_d = m_d['documento_fecha'] or m_d['created_at']
            compras_map.setdefault(vt_key, []).append({
                'id': m_d['id'],
                'doc': f"{m_d.get('tipo_documento') or 'Doc'} #{m_d.get('documento_numero') or m_d['id']}",
                'fecha': f_d,
                'created_at': m_d.get('created_at'),
                'cant': float(m_d.get('cantidad') or 0),
                'vu': float(m_d.get('valor_unitario') or 0),
                'prov': m_d.get('proveedor_nombre') or 'Proveedor'
            })
    
    for vt_val, list_c in compras_map.items():
        if len(list_c) >= 2:
            for idx_a in range(len(list_c)):
                for idx_b in range(idx_a + 1, len(list_c)):
                    item_a = list_c[idx_a]
                    item_b = list_c[idx_b]
                    ca = item_a.get('created_at')
                    cb = item_b.get('created_at')
                    fa = item_a['fecha']
                    fb = item_b['fecha']
                    if hasattr(fa, 'date'): fa = fa.date()
                    if hasattr(fb, 'date'): fb = fb.date()
                    
                    diff_created_sec = abs((ca - cb).total_seconds()) if (ca and cb and hasattr(ca - cb, 'total_seconds')) else None
                    diff_doc_days = abs((fa - fb).days) if (fa and fb) else 999
                    
                    es_duplicado = False
                    detalle_tiempo = ""
                    
                    # Creadas en el mismo turno o jornada de trabajo (<= 24 horas de diferencia en el servidor)
                    if diff_created_sec is not None and diff_created_sec <= 24 * 3600:
                        es_duplicado = True
                        mins = round(diff_created_sec / 60)
                        if mins < 60:
                            detalle_tiempo = f"digitadas con apenas {mins} min de diferencia (mismo turno)"
                        else:
                            hrs = round(mins / 60, 1)
                            detalle_tiempo = f"digitadas con {hrs} h de diferencia (mismo día de trabajo)"
                    elif diff_doc_days <= 1 and diff_created_sec is not None and diff_created_sec <= 48 * 3600:
                        es_duplicado = True
                        detalle_tiempo = f"misma fecha comercial ({fa}) y grabadas con poca diferencia de tiempo"
                    
                    if es_duplicado:
                        ca_fmt = ca.strftime('%d/%m/%Y %I:%M %p') if (ca and hasattr(ca, 'strftime')) else str(ca or '')[:16]
                        cb_fmt = cb.strftime('%d/%m/%Y %I:%M %p') if (cb and hasattr(cb, 'strftime')) else str(cb or '')[:16]
                        desfase_a = (ca.date() - fa).days if (ca and hasattr(ca, 'date') and fa) else 0
                        desfase_b = (cb.date() - fb).days if (cb and hasattr(cb, 'date') and fb) else 0
                        retro_txt = ""
                        if desfase_a >= 2 or desfase_b >= 2:
                            retro_txt = f" (ambas digitadas retroactivamente con fecha comercial {fa})"
                            
                        alertas_compras.append({
                            'tipo': 'posible_duplicado',
                            'fecha': str(fa),
                            'valor_total': vt_val,
                            'doc1': item_a['doc'],
                            'doc2': item_b['doc'],
                            'proveedor': item_a['prov'],
                            'created_at_1': ca_fmt,
                            'created_at_2': cb_fmt,
                            'mensaje': (
                                f"Posible compra duplicada por ${vt_val:,.0f} a {item_a['prov']}: "
                                f"{item_a['doc']} (grabada el {ca_fmt}) y {item_b['doc']} (grabada el {cb_fmt}) — "
                                f"{detalle_tiempo}{retro_txt}. Revise si una debe ser anulada antes de recostear."
                            )
                        })

    # 3. Detección de entradas retroactivas que realmente afectaron salidas intermedias
    inconsistencias_ids = set(inc['movimiento_id'] for inc in inconsistencias)
    
    # Mapeo del costo promedio histórico previo a cada entrada
    costo_prom_al_momento = {}
    st_track = Decimal('0')
    val_track = Decimal('0')
    cp_track = Decimal('0')
    for m in movimientos:
        c_m = Decimal(str(m['cantidad'] or 0))
        s_m = Decimal('1') if m['tipo'] == 'entrada' else Decimal('-1')
        st_nuevo = st_track + c_m * s_m
        if m['tipo'] == 'entrada':
            costo_prom_al_momento[m['id']] = cp_track
            vu_in = abs(Decimal(str(m['valor_unitario'] or 0))) if m.get('valor_unitario') is not None else cp_track
            if st_nuevo > Decimal('0'):
                val_track = val_track + (c_m * vu_in)
                cp_track = val_track / st_nuevo
            else:
                cp_track = vu_in
                val_track = Decimal('0')
        else:
            val_track = st_nuevo * cp_track if st_nuevo > Decimal('0') else Decimal('0')
        st_track = st_nuevo

    for m_chk in movimientos:
        if m_chk['tipo'] == 'entrada':
            doc_f = m_chk['documento_fecha']
            cr_at = m_chk['created_at']
            if doc_f and cr_at and hasattr(cr_at, 'date'):
                diff_retro = (cr_at.date() - doc_f).days
                if diff_retro >= 1:
                    # A. Buscar salidas intermedias entre la fecha contable y la fecha real de digitación
                    salidas_intermedias = [
                        m for m in movimientos
                        if m['tipo'] == 'salida'
                        and m.get('documento_fecha')
                        and doc_f <= m['documento_fecha'] <= cr_at.date()
                        and m.get('created_at') and m['created_at'] < cr_at
                    ]

                    # Si no hubo salidas intermedias en ese lapso, no hubo ventas afectadas
                    if not salidas_intermedias:
                        continue

                    # B. Verificar si ya fue subsanada/sincronizada mediante Recosteo:
                    tiene_inconsistencias = (m_chk['id'] in inconsistencias_ids) or any(s['id'] in inconsistencias_ids for s in salidas_intermedias)
                    if not tiene_inconsistencias:
                        # Si ya no tiene inconsistencias en el Kardex, el recosteo ya la sincronizó
                        continue

                    # C. Evaluar las dos condiciones de daño real:
                    # 1. Saldo insuficiente en salidas intermedias
                    hubo_saldo_negativo = any(
                        (s.get('stock_anterior') is not None and Decimal(str(s['stock_anterior'])) < Decimal(str(s['cantidad'] or 0)))
                        or (s.get('stock_nuevo') is not None and Decimal(str(s['stock_nuevo'])) < Decimal('0'))
                        for s in salidas_intermedias
                    )

                    # 2. Costo compra difiere del costo promedio ponderado que traía
                    vu_compra = abs(Decimal(str(m_chk.get('valor_unitario') or 0)))
                    cp_previo = costo_prom_al_momento.get(m_chk['id'], Decimal('0'))
                    cambio_costo = False
                    if cp_previo > Decimal('0') and vu_compra > Decimal('0'):
                        cambio_costo = abs(vu_compra - cp_previo) > Decimal('0.50')
                    elif vu_compra > Decimal('0') and cp_previo == Decimal('0'):
                        cambio_costo = True

                    # Si había saldo suficiente Y el costo no varió, no alertar
                    if not hubo_saldo_negativo and not cambio_costo:
                        continue

                    f_txt = str(doc_f)[:10]
                    cr_txt = cr_at.strftime('%d/%m/%Y %I:%M %p') if hasattr(cr_at, 'strftime') else str(cr_at)[:16]
                    doc_lbl = f"{m_chk['tipo_documento'] or 'Doc'} #{m_chk['documento_numero'] or m_chk['id']}"
                    ya_en_dup = any(doc_lbl in a.get('mensaje', '') for a in alertas_compras if a.get('tipo') == 'posible_duplicado')
                    
                    if not ya_en_dup:
                        detalles_razon = []
                        if hubo_saldo_negativo:
                            detalles_razon.append("ventas operaron con saldo insuficiente")
                        if cambio_costo:
                            detalles_razon.append(f"costo compra (${vu_compra:,.0f}) varió vs prom. previo (${cp_previo:,.0f})")
                        
                        razon_str = " y ".join(detalles_razon)
                        alertas_compras.append({
                            'tipo': 'registro_retroactivo',
                            'fecha': f_txt,
                            'movimiento_id': m_chk['id'],
                            'desfase_dias': diff_retro,
                            'documento': doc_lbl,
                            'created_at': cr_txt,
                            'mensaje': (
                                f"{doc_lbl}: Fecha del documento {f_txt}, digitada {diff_retro} días después ({cr_txt}). "
                                f"Afecta a {len(salidas_intermedias)} salida(s) intermedia(s) ({razon_str}). "
                                f"Requiere Recostear para sincronizar costos y saldos."
                            )
                        })

    dups = [a for a in alertas_compras if a['tipo'] == 'posible_duplicado']
    retros = [a for a in alertas_compras if a['tipo'] == 'registro_retroactivo']
    vars_c = [a for a in alertas_compras if a['tipo'] not in ('posible_duplicado', 'registro_retroactivo')]
    dups.reverse()
    retros.reverse()
    vars_c.reverse()
    alertas_compras = dups + retros + vars_c

    # Detección de productos padre según tarjeta_estandar (Efecto Cascada en Costo de Ventas)
    padres_rows = conn.execute("""
        SELECT te.producto_id, p.nombre AS producto_nombre, te.cantidad
        FROM tarjeta_estandar te
        JOIN productos p ON p.id = te.producto_id
        WHERE te.componente_id = %s AND p.negocio_id = %s
        ORDER BY p.nombre ASC
    """, (producto_id, negocio_id)).fetchall()

    cascada_ensambles = None
    if padres_rows:
        fechas_dups = [str(d.get('fecha'))[:10] for d in dups if d.get('fecha')]
        fechas_alertas = [str(a.get('fecha'))[:10] for a in alertas_compras if a.get('fecha')]
        if fechas_dups:
            f_desde = min(fechas_dups)
        elif fechas_alertas:
            f_desde = min(fechas_alertas)
        elif movimientos:
            f_desde = str(movimientos[0]['documento_fecha'] or movimientos[0]['created_at'])[:10]
        else:
            f_desde = date.today().isoformat()
        
        cascada_ensambles = {
            'es_insumo': True,
            'total_productos_padre': len(padres_rows),
            'productos_padre': [{'id': r['producto_id'], 'nombre': r['producto_nombre'], 'cantidad': float(r['cantidad'])} for r in padres_rows],
            'fecha_desde': str(f_desde)[:10],
            'fecha_hasta': date.today().isoformat()
        }

    stock_inconsistente = bool(saldo and diferente(saldo['stock'], stock))
    costo_inconsistente = bool(saldo and (stock > 0 or Decimal(str(saldo['stock'] or 0)) > 0) and diferente(saldo['costo_und'], costo_und))
    valor_inconsistente = bool(
        saldo and abs(Decimal(str(saldo['valor_existencia'] or 0)) - valor_existencia)
        >= Decimal('1')
    )

    return {
        'producto_id': producto_id,
        'producto_nombre': producto['nombre'],
        'bodega': b_id or 'consolidado',
        'movimientos': len(movimientos),
        'stock_final': float(stock),
        'costo_reconstruido': float(costo_und),
        'stock_almacenado': float(saldo['stock']) if saldo and saldo['stock'] is not None else None,
        'costo_almacenado': float(saldo['costo_und']) if saldo and saldo['costo_und'] is not None else None,
        'valor_almacenado': float(saldo['valor_existencia']) if saldo and saldo['valor_existencia'] is not None else None,
        'valor_reconstruido': float(valor_existencia),
        'diferencia_valor': float((saldo['valor_existencia'] - valor_existencia) if saldo and saldo['valor_existencia'] is not None else 0),
        'stock_inconsistente': stock_inconsistente,
        'costo_inconsistente': costo_inconsistente,
        'valor_inconsistente': valor_inconsistente,
        'saldo_inconsistente': stock_inconsistente or costo_inconsistente or valor_inconsistente,
        'negativo_final': stock < 0,
        'negativos_intermedios': negativos,
        'inconsistencias_movimientos': inconsistencias,
        'alertas_compras': alertas_compras,
        'cascada_ensambles': cascada_ensambles,
        'problemas': bool(stock < 0 or negativos or inconsistencias
                          or stock_inconsistente or costo_inconsistente
                          or valor_inconsistente)
    }


@bp.route('/api/inventario/<int:negocio_id>/recosteo/auditoria', methods=['GET'])
def api_auditoria_recosteo(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401

    conn = get_db_connection()
    try:
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        ids_raw = request.args.get('producto_ids', '').strip()
        bodega_id = request.args.get('bodega', type=int) or request.args.get('centro_utilidad_id', type=int)

        if ids_raw:
            producto_ids = sorted({int(x) for x in ids_raw.split(',') if x.strip()})
        else:
            rows = conn.execute("""
                SELECT DISTINCT id FROM (
                    SELECT producto_id as id FROM movimientos_inventario WHERE negocio_id = %s
                    UNION
                    SELECT producto_padre_id as id FROM movimientos_inventario WHERE negocio_id = %s AND producto_padre_id IS NOT NULL
                ) u
                WHERE id IS NOT NULL
                ORDER BY id
            """, (negocio_id, negocio_id)).fetchall()
            producto_ids = [r['id'] for r in rows]

        productos_auditados = []
        for producto_id in producto_ids:
            resultado = _auditar_producto_recosteo(conn, negocio_id, producto_id, bodega=bodega_id)
            if resultado:
                productos_auditados.append(resultado)

        return jsonify({
            'ok': True,
            'productos_revisados': len(productos_auditados),
            'productos': productos_auditados,
            'resumen': {
                'negativos_finales': sum(1 for p in productos_auditados if p['negativo_final']),
                'negativos_intermedios': sum(1 for p in productos_auditados if p['negativos_intermedios']),
                'cadenas_inconsistentes': sum(1 for p in productos_auditados if p['inconsistencias_movimientos']),
                'saldos_inconsistentes': sum(1 for p in productos_auditados if p['saldo_inconsistente']),
                'stocks_inconsistentes': sum(1 for p in productos_auditados if p['stock_inconsistente']),
                'costos_inconsistentes': sum(1 for p in productos_auditados if p['costo_inconsistente']),
                'valores_inconsistentes': sum(1 for p in productos_auditados if p['valor_inconsistente'])
            }
        })
    except ValueError:
        return jsonify({'ok': False, 'error': 'Lista de productos inválida'}), 400
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def _productos_padre(conn, negocio_id, producto_id):
    """Padres que usan producto_id como componente (costo posiblemente afectado)."""
    try:
        rows = conn.execute("""
            SELECT te.producto_id, p.nombre AS producto_nombre, te.cantidad
            FROM tarjeta_estandar te
            JOIN productos p ON p.id = te.producto_id
            WHERE te.componente_id = %s AND p.negocio_id = %s
            ORDER BY p.nombre ASC
        """, (producto_id, negocio_id)).fetchall()
    except Exception:
        return []
    return [{'id': r['producto_id'], 'nombre': r['producto_nombre'],
             'cantidad': float(r['cantidad'] or 0)} for r in rows]


@bp.route('/api/inventario/<int:negocio_id>/recosteo/ejecutar', methods=['POST'])
def api_ejecutar_recosteo(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401

    data = request.get_json() or {}
    conn = get_db_connection()
    try:
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        producto_ids = data.get('producto_ids')
        bodega_id = data.get('bodega') or data.get('centro_utilidad_id')
        print(f"[recosteo/ejecutar] inicio neg={negocio_id} prods={producto_ids} bod={bodega_id}", flush=True)

        if data.get('todos') or not producto_ids:
            rows = conn.execute("""
                SELECT DISTINCT id FROM (
                    SELECT producto_id as id FROM movimientos_inventario WHERE negocio_id = %s
                    UNION
                    SELECT producto_padre_id as id FROM movimientos_inventario WHERE negocio_id = %s AND producto_padre_id IS NOT NULL
                ) u
                WHERE id IS NOT NULL
                ORDER BY id
            """, (negocio_id, negocio_id)).fetchall()
            producto_ids = [r['id'] for r in rows]
        producto_ids = sorted({int(x) for x in producto_ids})

        detalles = []
        for producto_id in producto_ids:
            if not conn.execute(
                "SELECT 1 FROM productos WHERE id = %s AND negocio_id = %s",
                (producto_id, negocio_id)
            ).fetchone():
                return jsonify({'ok': False, 'error': f'Producto no pertenece al negocio: {producto_id}'}), 400
            res_p = _recostear_producto(conn, negocio_id, producto_id, bodega=bodega_id, origen='manual_kardex', doc_tipo='MANUAL_KARDEX', doc_num=f'Prod #{producto_id}')
            if res_p:
                res_p['afectados'] = _productos_padre(conn, negocio_id, producto_id)
                detalles.append(res_p)

        conn.commit()

        # --- FASE 2: Sincronizar Lotes de Producción (Entradas = SUM(Insumos Salidas)) ---
        placeholders_p = ','.join(['%s'] * len(producto_ids))
        producciones = conn.execute(f"""
            SELECT DISTINCT mi.id, mi.producto_id, mi.documento_numero, mi.cantidad, mi.referencia_id, mi.asiento_inventario_id
            FROM movimientos_inventario mi
            WHERE mi.negocio_id = %s AND mi.tipo = 'entrada' AND mi.referencia_tipo = 'produccion'
              AND (
                  mi.producto_id IN ({placeholders_p})
                  OR mi.referencia_id IN (
                      SELECT mi_sal.referencia_id FROM movimientos_inventario mi_sal
                      WHERE mi_sal.negocio_id = %s AND mi_sal.tipo = 'salida' AND mi_sal.referencia_tipo = 'produccion'
                        AND mi_sal.producto_id IN ({placeholders_p}) AND mi_sal.referencia_id IS NOT NULL
                  )
                  OR mi.documento_numero IN (
                      SELECT mi_sal2.documento_numero FROM movimientos_inventario mi_sal2
                      WHERE mi_sal2.negocio_id = %s AND mi_sal2.tipo = 'salida' AND mi_sal2.producto_id IN ({placeholders_p})
                        AND (mi_sal2.producto_padre_id = mi.producto_id OR mi_sal2.referencia_tipo = 'produccion')
                  )
              )
            ORDER BY mi.id ASC
        """, [negocio_id] + producto_ids + [negocio_id] + producto_ids + [negocio_id] + producto_ids).fetchall()

        prods_recostear_extra = set()
        for prod_ent in producciones:
            p_ent_id = prod_ent['id']
            pid = prod_ent['producto_id']
            doc_num = prod_ent['documento_numero']
            ref_id = prod_ent['referencia_id']
            cant_el = float(prod_ent['cantidad'] or 0)
            
            comps = conn.execute("""
                SELECT SUM(COALESCE(valor_total, cantidad * costo_und, 0)) as total_comps
                FROM movimientos_inventario
                WHERE negocio_id = %s AND tipo = 'salida'
                  AND (
                      (referencia_id IS NOT NULL AND referencia_id = %s)
                      OR (producto_padre_id = %s AND documento_numero = %s)
                  )
            """, (negocio_id, ref_id, pid, doc_num)).fetchone()
            
            tot_c = float(comps['total_comps'] or 0) if comps else 0.0
            if cant_el > 0 and tot_c > 0:
                c_und = tot_c / cant_el
                conn.execute("""
                    UPDATE movimientos_inventario
                    SET costo_und = %s, valor_total = %s, valor_unitario = %s
                    WHERE id = %s
                """, (c_und, tot_c, c_und, p_ent_id))
                
                as_inv_id = prod_ent['asiento_inventario_id']
                if as_inv_id:
                    conn.execute("UPDATE movimientos_contables SET monto = %s WHERE id = %s", (tot_c, as_inv_id))
                else:
                    consec = normalizar_numero(doc_num)
                    conn.execute("""
                        UPDATE movimientos_contables
                        SET monto = %s
                        WHERE negocio_id = %s AND (numero_documento = %s OR numero_documento = %s)
                          AND LEFT(cuenta, 2) = '14' AND tipo = 'debito'
                          AND (tipo_documento ILIKE '%%PROD%%' OR tipo_documento ILIKE '%%ENSAMBLE%%' OR tipo_documento ILIKE '%%REPORTE%%')
                          AND (producto_id = %s OR producto_padre_id = %s)
                    """, (tot_c, negocio_id, str(doc_num), consec, pid, pid))
                prods_recostear_extra.add(pid)

        conn.commit()

        # Re-recostear recetas que hayan cambiado
        for extra_pid in prods_recostear_extra:
            _recostear_producto(conn, negocio_id, extra_pid, bodega=bodega_id, origen='propagacion_produccion', doc_tipo='PRODUCCION_LOTE', doc_num=f'Prod #{extra_pid}')
        conn.commit()

        # --- FASE 3: Sincronizar Ventas de Ensamble con Contabilidad (61*) y Pedidos POS ---
        # Identificar las ventas y platos afectados por los productos recosteados
        ventas_afectadas = conn.execute(f"""
            SELECT DISTINCT mi.producto_padre_id, mi.documento_numero
            FROM movimientos_inventario mi
            WHERE mi.negocio_id = %s AND mi.tipo = 'salida' AND mi.producto_padre_id IS NOT NULL
              AND (mi.producto_id IN ({placeholders_p}) OR mi.producto_padre_id IN ({placeholders_p}))
        """, [negocio_id] + producto_ids + producto_ids).fetchall()

        ventas_sincronizadas = 0
        pedidos_sincronizados = 0
        for v in ventas_afectadas:
            padre_id = v['producto_padre_id']
            doc_num = str(v['documento_numero'])
            consec = normalizar_numero(doc_num)

            # Sumar TODOS los insumos de este plato en este documento (no solo los recosteados)
            tot_row = conn.execute("""
                SELECT SUM(COALESCE(mi.valor_total, mi.cantidad * mi.costo_und, 0)) as total_kardex_plato
                FROM movimientos_inventario mi
                WHERE mi.negocio_id = %s AND mi.tipo = 'salida'
                  AND mi.producto_padre_id = %s
                  AND (mi.documento_numero = %s OR mi.documento_numero = %s)
            """, (negocio_id, padre_id, doc_num, consec)).fetchone()

            total_k = round(float(tot_row['total_kardex_plato'] or 0.0), 2) if tot_row else 0.0
            if total_k <= 0:
                continue

            # Actualizar cuenta 61* (COGS de alimentos/ventas) con el costo real del plato completo
            conn.execute("""
                UPDATE movimientos_contables
                SET monto = %s
                WHERE id IN (
                    SELECT id FROM movimientos_contables
                    WHERE negocio_id = %s
                      AND (numero_documento = %s OR numero_documento = %s OR numero_documento = SPLIT_PART(%s, '-', 2))
                      AND LEFT(cuenta, 2) = '61'
                      AND cuenta NOT LIKE '6142%%' AND cuenta NOT LIKE '6143%%'
                      AND (tipo_documento ILIKE '%%VENTA%%' OR tipo_documento ILIKE '%%FACTURA%%')
                      AND tipo IN ('debito', 'D')
                      AND (producto_padre_id = %s OR producto_id = %s)
                    ORDER BY id ASC
                    LIMIT 1
                )
            """, (total_k, negocio_id, doc_num, consec, doc_num, padre_id, padre_id))
            ventas_sincronizadas += 1

            # Actualizar pedido_items con el costo unitario del plato completo
            qty_row = conn.execute("""
                SELECT SUM(pi.cantidad) AS cant_vendida
                FROM pedido_items pi
                JOIN pedidos p ON p.id = pi.pedido_id
                WHERE p.negocio_id = %s AND pi.producto_id = %s
                  AND (p.numero_documento = %s OR p.numero_documento = %s OR p.numero_documento = SPLIT_PART(%s, '-', 2) OR p.id::text = %s)
            """, (negocio_id, padre_id, doc_num, consec, doc_num, consec)).fetchone()
            
            cant_v = float(qty_row['cant_vendida']) if (qty_row and qty_row['cant_vendida']) else 0.0
            if cant_v > 0 and total_k > 0:
                c_und_pi = round(total_k / cant_v, 2)
                conn.execute("""
                    UPDATE pedido_items
                    SET costo_unitario = %s
                    WHERE id IN (
                        SELECT pi.id
                        FROM pedido_items pi
                        JOIN pedidos p ON p.id = pi.pedido_id
                        WHERE p.negocio_id = %s AND pi.producto_id = %s
                          AND (p.numero_documento = %s OR p.numero_documento = %s OR p.numero_documento = SPLIT_PART(%s, '-', 2) OR p.id::text = %s)
                    )
                """, (c_und_pi, negocio_id, padre_id, doc_num, consec, doc_num, consec))
                pedidos_sincronizados += 1

        # GARANTÍA TOTAL DE PARTIDA DOBLE EN VENTAS:
        # Asegurar que en cada comprobante de venta afectado, cada línea 61* coincida exactamente con la suma de créditos 14* de sus ingredientes
        conn.execute("""
            UPDATE movimientos_contables mc61
            SET monto = sub.sum_14
            FROM (
                SELECT comprobante_id,
                       COALESCE(producto_padre_id, producto_id) AS ppid,
                       ROUND(SUM(monto)::numeric, 2) AS sum_14
                FROM movimientos_contables
                WHERE negocio_id = %s
                  AND tipo IN ('credito', 'C') AND LEFT(cuenta, 2) = '14'
                  AND COALESCE(producto_padre_id, producto_id) IS NOT NULL
                  AND (tipo_documento ILIKE '%%VENTA%%' OR tipo_documento ILIKE '%%FACTURA%%')
                GROUP BY comprobante_id, COALESCE(producto_padre_id, producto_id)
            ) sub
            WHERE mc61.negocio_id = %s
              AND mc61.comprobante_id = sub.comprobante_id
              AND mc61.tipo IN ('debito', 'D') AND LEFT(mc61.cuenta, 2) = '61'
              AND mc61.cuenta NOT LIKE '6142%%' AND mc61.cuenta NOT LIKE '6143%%'
              AND (mc61.tipo_documento ILIKE '%%VENTA%%' OR mc61.tipo_documento ILIKE '%%FACTURA%%')
              AND COALESCE(mc61.producto_padre_id, mc61.producto_id) = sub.ppid
              AND mc61.monto != sub.sum_14
        """, (negocio_id, negocio_id))

        conn.commit()

        # Consolidar métricas para el modal de la UI
        total_movs_proc = sum(d.get('movimientos_procesados', 0) for d in detalles)
        total_movs_ajust = sum(d.get('movimientos_ajustados', 0) for d in detalles)
        total_as14 = sum(d.get('asientos_14_ajustados', 0) for d in detalles)
        total_ascp = sum(d.get('asientos_cp_ajustados', 0) for d in detalles) + ventas_sincronizadas
        total_ped = sum(d.get('pedidos_ajustados', 0) for d in detalles) + pedidos_sincronizados
        total_res61 = sum(d.get('residuales_61_omitidos', 0) for d in detalles)
        alertas_res61 = [a for d in detalles for a in d.get('alertas_61', [])][:20]
        prods_con_cambios = sum(1 for d in detalles if d.get('movimientos_ajustados', 0) > 0 or d.get('asientos_14_ajustados', 0) > 0 or d.get('pedidos_ajustados', 0) > 0 or d.get('residuales_61_omitidos', 0) > 0)

        return jsonify({
            'ok': True,
            'productos_recosteados': len(producto_ids),
            'resumen': {
                'total_productos': len(producto_ids),
                'productos_con_cambios': prods_con_cambios,
                'total_movimientos_procesados': total_movs_proc,
                'total_movimientos_ajustados': total_movs_ajust,
                'total_asientos_inv_ajustados': total_as14,
                'total_asientos_cp_ajustados': total_ascp,
                'total_residuales_61_omitidos': total_res61,
                'alertas_61': alertas_res61,
                'total_pedidos_ajustados': total_ped,
            },
            'productos_detalle': detalles,
            'auditoria': 'Recosteo y sincronización integral completados exitosamente.'
        })
    except (TypeError, ValueError):
        conn.rollback()
        return jsonify({'ok': False, 'error': 'Lista de productos inválida'}), 400
    except Exception as e:
        import traceback as _tb_huella
        print(f"[recosteo/ejecutar] ERROR:\n{_tb_huella.format_exc()}", flush=True)
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/recosteo/historial', methods=['GET'])
def api_historial_recosteo(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        _crear_tablas(conn)
        limite = min(100, max(10, int(request.args.get('limite', 50))))
        producto_id = request.args.get('producto_id', type=int)

        params = [negocio_id]
        where_p = ""
        if producto_id:
            where_p = "AND ar.producto_id = %s"
            params.append(producto_id)

        params.append(limite)
        rows = conn.execute(f"""
            SELECT ar.id, ar.producto_id, ar.producto_nombre, ar.origen,
                   ar.documento_tipo, ar.documento_numero, ar.usuario_nombre,
                   ar.costo_anterior, ar.costo_nuevo, ar.stock_final,
                   ar.movimientos_afectados, ar.detalles,
                   TO_CHAR(ar.fecha_hora AT TIME ZONE 'America/Bogota', 'YYYY-MM-DD HH24:MI:SS') AS fecha_hora
            FROM auditoria_recosteos ar
            WHERE ar.negocio_id = %s {where_p}
            ORDER BY ar.id DESC
            LIMIT %s
        """, params).fetchall()

        return jsonify({
            'ok': True,
            'historial': [dict(r) for r in rows]
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/documento/verificar-cambio-fecha', methods=['POST'])
def api_verificar_cambio_fecha_documento(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401

    data = request.get_json() or {}
    tipo_documento_id = _int_o_none(data.get('tipo_documento_id'))
    tipo_documento = (_txt(data.get('tipo_documento')) or '').strip()
    documento_numero = (_txt(data.get('documento_numero')) or '').strip()
    nueva_fecha_raw = (_txt(data.get('nueva_fecha')) or '').strip()
    nueva_hora = (_txt(data.get('nueva_hora')) or '').strip() or None

    if (not tipo_documento_id and not tipo_documento) or not documento_numero:
        return jsonify({'ok': False, 'error': 'Tipo de documento y número son requeridos'}), 400

    conn = get_db_connection()
    try:
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error

        if not tipo_documento_id and tipo_documento:
            tipo_row = conn.execute("""
                SELECT id, codigo, nombre FROM tipos_documento_negocio
                WHERE negocio_id = %s AND (LOWER(codigo) = LOWER(%s) OR LOWER(nombre) = LOWER(%s))
                LIMIT 1
            """, (negocio_id, tipo_documento, tipo_documento)).fetchone()
            if tipo_row:
                tipo_documento_id = tipo_row['id']
                tipo_documento = tipo_row['codigo'] or tipo_row['nombre']
        elif tipo_documento_id:
            tipo_row = conn.execute("SELECT codigo, nombre FROM tipos_documento_negocio WHERE id = %s", (tipo_documento_id,)).fetchone()
            if tipo_row:
                tipo_documento = tipo_row['codigo'] or tipo_row['nombre']

        rows = conn.execute("""
            SELECT m.id, m.producto_id, p.nombre AS producto_nombre, m.tipo, m.cantidad, 
                   m.valor_unitario, m.costo_und, m.documento_fecha, m.created_at,
                   COALESCE(t.nombre, m.proveedor_nombre) AS proveedor_nombre,
                   m.tipo_documento, m.documento_numero, m.tipo_documento_id
            FROM movimientos_inventario m
            JOIN productos p ON p.id = m.producto_id
            LEFT JOIN terceros t ON t.id = m.proveedor_id
            WHERE m.negocio_id = %s 
              AND (m.tipo_documento_id = %s OR LOWER(COALESCE(m.tipo_documento, '')) = LOWER(%s) OR (m.tipo_documento_id IS NULL AND %s IS NULL))
              AND m.documento_numero = %s
            ORDER BY m.id ASC
        """, (negocio_id, tipo_documento_id, tipo_documento or '', tipo_documento, documento_numero)).fetchall()

        if not rows:
            rows = conn.execute("""
                SELECT m.id, m.producto_id, p.nombre AS producto_nombre, m.tipo, m.cantidad, 
                       m.valor_unitario, m.costo_und, m.documento_fecha, m.created_at,
                       COALESCE(t.nombre, m.proveedor_nombre) AS proveedor_nombre,
                       m.tipo_documento, m.documento_numero, m.tipo_documento_id
                FROM movimientos_inventario m
                JOIN productos p ON p.id = m.producto_id
                LEFT JOIN terceros t ON t.id = m.proveedor_id
                WHERE m.negocio_id = %s AND m.documento_numero = %s
                ORDER BY m.id ASC
            """, (negocio_id, documento_numero)).fetchall()

        if not rows:
            return jsonify({'ok': False, 'error': f'No se encontraron movimientos para el documento {documento_numero}'}), 404

        tipo_documento_id = tipo_documento_id or rows[0]['tipo_documento_id']
        tipo_documento = tipo_documento or rows[0]['tipo_documento']

        fecha_original = min((r['documento_fecha'] or r['created_at'].date()) for r in rows)
        hora_original = rows[0]['created_at'].strftime('%H:%M') if rows[0]['created_at'] else '00:00'
        created_at_original = rows[0]['created_at']

        target_fecha = nueva_fecha_raw[:10] if nueva_fecha_raw else fecha_original.isoformat()
        target_hora = nueva_hora if nueva_hora else hora_original

        from datetime import datetime, time
        try:
            d_obj = date.fromisoformat(target_fecha)
            h_obj = time.fromisoformat(target_hora if len(target_hora) == 5 else target_hora[:5])
            target_dt = datetime.combine(d_obj, h_obj)
        except Exception:
            target_dt = created_at_original

        min_dt = min(target_dt, created_at_original) if (target_dt and created_at_original) else (target_dt or created_at_original)

        items = []
        total_movimientos_posteriores = 0

        for r in rows:
            p_id = r['producto_id']
            posteriores = conn.execute("""
                SELECT COUNT(*) AS total
                FROM movimientos_inventario
                WHERE negocio_id = %s AND producto_id = %s AND created_at >= %s AND id != %s
            """, (negocio_id, p_id, min_dt, r['id'])).fetchone()['total']

            total_movimientos_posteriores += posteriores

            items.append({
                'movimiento_id': r['id'],
                'producto_id': p_id,
                'producto_nombre': r['producto_nombre'],
                'tipo': r['tipo'],
                'cantidad': float(r['cantidad'] or 0),
                'valor_unitario': float(r['valor_unitario'] or 0),
                'costo_und': float(r['costo_und'] or 0),
                'movimientos_posteriores': posteriores
            })

        return jsonify({
            'ok': True,
            'documento': {
                'tipo_documento': tipo_documento or rows[0]['tipo_documento'],
                'tipo_documento_id': tipo_documento_id,
                'documento_numero': documento_numero,
                'fecha_actual': fecha_original.isoformat(),
                'hora_actual': hora_original,
                'nueva_fecha': target_fecha,
                'nueva_hora': target_hora[:5],
                'proveedor_nombre': rows[0]['proveedor_nombre']
            },
            'items': items,
            'total_items': len(items),
            'total_movimientos_posteriores': total_movimientos_posteriores
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def _veredicto_cambio_fecha(conn, negocio_id, fecha_anterior, nueva_fecha):
    """Guards uniformes de fecha (protocolo): no futura + periodo cerrado origen/destino."""
    hoy = _hoy_bogota()
    if nueva_fecha > hoy:
        raise ValueError(f'La fecha no puede ser futura respecto a hoy ({hoy})')
    if fecha_anterior:
        _verificar_periodo_cerrado(conn, negocio_id, fecha_anterior)
    _verificar_periodo_cerrado(conn, negocio_id, nueva_fecha)


def _mover_fecha_documento(conn, negocio_id, tipo_documento_id, tipo_documento, documento_numero,
                            nueva_fecha, nueva_hora=None, rows_mi=(), variantes_mc=()):
    """Motor unico de fecha por documento (protocolo recosteo).
    Mismo veredicto desde cualquier evento: guards + MI (por IDs) + saldos + MC.
    rows_mi: movimientos inventario resueltos por la ruta. variantes_mc: numeros extra (mantenimiento).
    Retorna {'producto_ids', 'movimientos_actualizados', 'fecha_hora'}. Lanza ValueError."""
    from datetime import datetime, time
    rows_mi = list(rows_mi or [])
    anterior = None
    if rows_mi:
        anterior = date.fromisoformat(min(str(r['documento_fecha'] or r['created_at'])[:10] for r in rows_mi))
    else:
        _r = conn.execute("""
            SELECT MIN(fecha) AS f FROM movimientos_contables
            WHERE negocio_id = %s AND (LOWER(documento_numero) = LOWER(%s)
                OR LOWER(COALESCE(numero_documento, '')) = LOWER(%s))
        """, (negocio_id, documento_numero, documento_numero)).fetchone()
        if _r and _r.get('f'):
            anterior = date.fromisoformat(str(_r['f'])[:10])
    _veredicto_cambio_fecha(conn, negocio_id, anterior, nueva_fecha)
    _th = (nueva_hora or '').strip()
    if not _th and rows_mi and rows_mi[0].get('created_at'):
        _th = str(rows_mi[0]['created_at'])[11:16]
    _th = _th if len(_th) == 5 else (_th[:5] if _th else '00:00')
    try:
        fecha_hora = datetime.combine(nueva_fecha, time.fromisoformat(_th))
    except ValueError:
        fecha_hora = datetime.combine(nueva_fecha, time(0, 0))
    mov_ids = [r['id'] for r in rows_mi]
    if mov_ids:
        ph = ','.join(['%s'] * len(mov_ids))
        conn.execute(
            f"UPDATE movimientos_inventario SET documento_fecha = %s, created_at = %s WHERE id IN ({ph})",
            (nueva_fecha, fecha_hora, *mov_ids))
    conn.execute("""
        UPDATE saldo_por_documentos
        SET fecha_hora = %s, created_at = %s
        WHERE negocio_id = %s
          AND (tipo_documento_id = %s OR LOWER(COALESCE(tipo_documento, '')) = LOWER(%s)
               OR (tipo_documento_id IS NULL AND %s IS NULL))
          AND numero_documento = %s
    """, (fecha_hora, fecha_hora, negocio_id, tipo_documento_id, tipo_documento or '', tipo_documento, documento_numero))
    _mc_or = ''
    _mc_p = []
    if variantes_mc:
        _mc_or = " OR LOWER(documento_numero) IN %s OR LOWER(COALESCE(numero_documento, '')) IN %s"
        _mc_p = [tuple(variantes_mc), tuple(variantes_mc)]
    conn.execute(f"""
        UPDATE movimientos_contables
        SET fecha = %s, created_at = %s
        WHERE negocio_id = %s
          AND ((numero_documento = %s AND (tipo_documento_id = %s
                OR LOWER(COALESCE(tipo_documento, '')) = LOWER(%s)
                OR (tipo_documento_id IS NULL AND %s IS NULL))){_mc_or})
    """, (nueva_fecha, fecha_hora, negocio_id, documento_numero,
          tipo_documento_id, tipo_documento or '', tipo_documento, *_mc_p))
    return {'producto_ids': sorted({r['producto_id'] for r in rows_mi}),
            'movimientos_actualizados': len(rows_mi), 'fecha_hora': fecha_hora}


def _recostear_productos_detalle(conn, negocio_id, producto_ids):
    """Recostea c/u con motor unico + afectados (protocolo). Retorna detalle[]."""
    det = []
    for _pid in sorted(set(producto_ids or [])):
        _res = _recostear_producto(conn, negocio_id, _pid)
        _d = dict(_res) if _res else {'producto_id': _pid}
        _d.setdefault('producto_id', _pid)
        _d['afectados'] = _productos_padre(conn, negocio_id, _pid)
        det.append(_d)
    return det


@bp.route('/api/inventario/<int:negocio_id>/documento/cambiar-fecha', methods=['POST'])
def api_cambiar_fecha_documento_inventario(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401

    data = request.get_json() or {}
    tipo_documento_id = _int_o_none(data.get('tipo_documento_id'))
    tipo_documento = (_txt(data.get('tipo_documento')) or '').strip()
    documento_numero = (_txt(data.get('documento_numero')) or '').strip()
    nueva_fecha_raw = (_txt(data.get('nueva_fecha')) or '').strip()
    nueva_hora = (_txt(data.get('nueva_hora')) or '').strip() or None
    if (not tipo_documento_id and not tipo_documento) or not documento_numero or not nueva_fecha_raw:
        return jsonify({'ok': False, 'error': 'Tipo de documento, número y nueva fecha son requeridos'}), 400

    try:
        from datetime import datetime, time
        nueva_fecha = date.fromisoformat(nueva_fecha_raw[:10])
        hora = time.fromisoformat(nueva_hora if len(nueva_hora or '') == 5 else (nueva_hora[:5] if nueva_hora else '00:00')) if nueva_hora else None
    except ValueError:
        return jsonify({'ok': False, 'error': 'Fecha u hora inválida'}), 400

    if nueva_fecha > _hoy_bogota():
        return jsonify({'ok': False, 'error': f'La fecha del documento ({nueva_fecha}) no puede ser futura respecto a hoy ({_hoy_bogota()})'}), 400

    conn = get_db_connection()
    try:
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        if not tipo_documento_id and tipo_documento:
            tipo_row = conn.execute("""
                SELECT id, codigo, nombre FROM tipos_documento_negocio
                WHERE negocio_id = %s AND (LOWER(codigo) = LOWER(%s) OR LOWER(nombre) = LOWER(%s))
                LIMIT 1
            """, (negocio_id, tipo_documento, tipo_documento)).fetchone()
            if tipo_row:
                tipo_documento_id = tipo_row['id']
                tipo_documento = tipo_row['codigo'] or tipo_row['nombre']
        elif tipo_documento_id:
            tipo_row = conn.execute("SELECT codigo, nombre FROM tipos_documento_negocio WHERE id = %s", (tipo_documento_id,)).fetchone()
            if tipo_row:
                tipo_documento = tipo_row['codigo'] or tipo_row['nombre']

        rows = conn.execute("""
            SELECT id, producto_id, documento_fecha, created_at, tipo_documento_id, tipo_documento
            FROM movimientos_inventario
            WHERE negocio_id = %s 
              AND (tipo_documento_id = %s OR LOWER(COALESCE(tipo_documento, '')) = LOWER(%s) OR (tipo_documento_id IS NULL AND %s IS NULL)) 
              AND documento_numero = %s
        """, (negocio_id, tipo_documento_id, tipo_documento or '', tipo_documento, documento_numero)).fetchall()

        if not rows:
            rows = conn.execute("""
                SELECT id, producto_id, documento_fecha, created_at, tipo_documento_id, tipo_documento
                FROM movimientos_inventario
                WHERE negocio_id = %s AND documento_numero = %s
            """, (negocio_id, documento_numero)).fetchall()

        if not rows:
            return jsonify({'ok': False, 'error': f'No se encontraron movimientos para el documento {documento_numero}'}), 404

        tipo_documento_id = tipo_documento_id or rows[0]['tipo_documento_id']
        tipo_documento = tipo_documento or rows[0]['tipo_documento']

        try:
            _mv = _mover_fecha_documento(conn, negocio_id, tipo_documento_id, tipo_documento, documento_numero,
                                         nueva_fecha, nueva_hora, rows_mi=rows)
        except ValueError as exc:
            return jsonify({'ok': False, 'error': str(exc)}), 400
        hora_uso = _mv['fecha_hora'].time()
        fecha_hora = _mv['fecha_hora']

        # MI+saldos+MC los mueve el motor (mismo veredicto)





        producto_ids = sorted({r['producto_id'] for r in rows})
        detalle_cf = _recostear_productos_detalle(conn, negocio_id, producto_ids)

        conn.commit()
        return jsonify({
            'ok': True,
            'productos_recosteados': len(producto_ids),
            'productos_detalle': detalle_cf,
            'movimientos_actualizados': len(rows),
            'fecha': nueva_fecha.isoformat(),
            'hora': hora_uso.strftime('%H:%M')
        })
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/documento/previsualizar')
def api_documento_previsualizar(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    
    movimiento_id = request.args.get('movimiento_id', type=int)
    if not movimiento_id:
        return jsonify({'ok': False, 'error': 'movimiento_id requerido'}), 400

    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error

        mov = conn.execute("""
            SELECT m.id, m.producto_id, m.nombre_producto, m.tipo, m.cantidad, 
                   m.tipo_documento, m.documento_numero, m.referencia_id, m.referencia_tipo,
                   m.created_at, m.documento_total
            FROM movimientos_inventario m
            WHERE m.id = %s AND m.negocio_id = %s
        """, (movimiento_id, negocio_id)).fetchone()

        if not mov:
            return jsonify({'ok': False, 'error': 'Movimiento no encontrado'}), 404

        mov_dict = dict(mov)
        otros_items = []
        origen_id = None
        origen_tipo = None

        if mov['referencia_tipo'] == 'produccion' and mov['referencia_id']:
            origen_tipo = 'produccion'
            origen_id = mov['referencia_id']
            rows = conn.execute("""
                SELECT id, producto_id, nombre_producto, tipo, cantidad
                FROM movimientos_inventario
                WHERE negocio_id = %s AND referencia_tipo = 'produccion' AND referencia_id = %s AND id != %s
            """, (negocio_id, mov['referencia_id'], movimiento_id)).fetchall()
            otros_items = [dict(r) for r in rows]

        elif mov['tipo_documento'] and mov['documento_numero']:
            origen_tipo = 'inventario_entrada'
            origen_id = f"{mov['tipo_documento']}:{mov['documento_numero']}"
            rows = conn.execute("""
                SELECT id, producto_id, nombre_producto, tipo, cantidad
                FROM movimientos_inventario
                WHERE negocio_id = %s AND tipo_documento = %s AND documento_numero = %s AND id != %s
            """, (negocio_id, mov['tipo_documento'], mov['documento_numero'], movimiento_id)).fetchall()
            otros_items = [dict(r) for r in rows]

        comprobante = None
        if origen_id and origen_tipo:
            comp_row = conn.execute("""
                SELECT comprobante_id AS id, 
                       CASE WHEN tipo_documento IS NOT NULL AND tipo_documento <> '' AND POSITION('-' IN numero_documento) = 0 THEN tipo_documento || '-' || numero_documento ELSE numero_documento END AS numero_comprobante,
                       tipo_documento AS tipo, 
                       SUM(CASE WHEN tipo = 'debito' THEN monto ELSE 0 END) AS total_debitos, 
                       MAX(descripcion_general) AS descripcion, 
                       fecha
                FROM movimientos_contables
                WHERE negocio_id = %s AND origen_tipo = %s AND origen_id = %s
                GROUP BY comprobante_id, numero_documento, tipo_documento, fecha
                LIMIT 1
            """, (negocio_id, origen_tipo, origen_id)).fetchone()
            if comp_row:
                comprobante = dict(comp_row)
                comprobante['total_debitos'] = float(comprobante['total_debitos'])

        if not comprobante and mov['tipo_documento'] and mov['documento_numero']:
            comp_row = conn.execute("""
                SELECT comprobante_id AS id, 
                       CASE WHEN tipo_documento IS NOT NULL AND tipo_documento <> '' AND POSITION('-' IN numero_documento) = 0 THEN tipo_documento || '-' || numero_documento ELSE numero_documento END AS numero_comprobante,
                       tipo_documento AS tipo, 
                       SUM(CASE WHEN tipo = 'debito' THEN monto ELSE 0 END) AS total_debitos, 
                       MAX(descripcion_general) AS descripcion, 
                       fecha
                FROM movimientos_contables
                WHERE negocio_id = %s AND tipo_documento = 'COMPRA' AND fecha = %s::date
                GROUP BY comprobante_id, numero_documento, tipo_documento, fecha
                HAVING ABS(SUM(CASE WHEN tipo = 'debito' THEN monto ELSE 0 END) - %s) < 0.05
                LIMIT 1
            """, (negocio_id, mov['created_at'].date(), float(mov['documento_total'] or 0))).fetchone()
            if comp_row:
                comprobante = dict(comp_row)
                comprobante['total_debitos'] = float(comprobante['total_debitos'])

        return jsonify({
            'ok': True,
            'item_seleccionado': mov_dict,
            'otros_items': otros_items,
            'comprobante': comprobante
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/documento/anular', methods=['POST'])
def api_documento_anular(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    
    data = request.get_json() or {}
    movimiento_id = data.get('movimiento_id')
    anular_todo = bool(data.get('anular_todo', False))

    if not movimiento_id:
        return jsonify({'ok': False, 'error': 'movimiento_id requerido'}), 400

    conn = get_db_connection()
    try:
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error

        mov = conn.execute("""
            SELECT id, producto_id, tipo, cantidad, tipo_documento, documento_numero,
                   referencia_id, referencia_tipo, documento_total, created_at
            FROM movimientos_inventario
            WHERE id = %s AND negocio_id = %s
        """, (movimiento_id, negocio_id)).fetchone()

        if not mov:
            return jsonify({'ok': False, 'error': 'Movimiento no encontrado'}), 404

        movimientos_a_borrar = []
        productos_a_recostear = set()
        comprobantes_a_borrar = []

        if anular_todo:
            origen_id = None
            origen_tipo = None

            if mov['referencia_tipo'] == 'produccion' and mov['referencia_id']:
                origen_tipo = 'produccion'
                origen_id = mov['referencia_id']
                rows = conn.execute("""
                    SELECT id, producto_id FROM movimientos_inventario
                    WHERE negocio_id = %s AND referencia_tipo = 'produccion' AND referencia_id = %s
                """, (negocio_id, mov['referencia_id'])).fetchall()
                for r in rows:
                    movimientos_a_borrar.append(r['id'])
                    productos_a_recostear.add(r['producto_id'])

            elif mov['tipo_documento'] and mov['documento_numero']:
                origen_tipo = 'inventario_entrada'
                origen_id = f"{mov['tipo_documento']}:{mov['documento_numero']}"
                rows = conn.execute("""
                    SELECT id, producto_id FROM movimientos_inventario
                    WHERE negocio_id = %s AND tipo_documento = %s AND documento_numero = %s
                """, (negocio_id, mov['tipo_documento'], mov['documento_numero'])).fetchall()
                for r in rows:
                    movimientos_a_borrar.append(r['id'])
                    productos_a_recostear.add(r['producto_id'])

            else:
                movimientos_a_borrar.append(mov['id'])
                productos_a_recostear.add(mov['producto_id'])

            if origen_id and origen_tipo:
                comp_row = conn.execute("""
                    SELECT DISTINCT comprobante_id AS id FROM movimientos_contables
                    WHERE negocio_id = %s AND origen_tipo = %s AND origen_id = %s
                """, (negocio_id, origen_tipo, origen_id)).fetchone()
                if comp_row:
                    comprobantes_a_borrar.append(comp_row['id'])

            if not comprobantes_a_borrar and mov['tipo_documento'] and mov['documento_numero']:
                comp_row = conn.execute("""
                    SELECT comprobante_id AS id
                    FROM movimientos_contables
                    WHERE negocio_id = %s AND tipo_documento = 'COMPRA' AND fecha = %s::date
                    GROUP BY comprobante_id
                    HAVING ABS(SUM(CASE WHEN tipo = 'debito' THEN monto ELSE 0 END) - %s) < 0.05
                """, (negocio_id, mov['created_at'].date(), float(mov['documento_total'] or 0))).fetchone()
                if comp_row:
                    comprobantes_a_borrar.append(comp_row['id'])

        else:
            movimientos_a_borrar.append(mov['id'])
            productos_a_recostear.add(mov['producto_id'])

        for comp_id in comprobantes_a_borrar:
            conn.execute("DELETE FROM movimientos_contables WHERE comprobante_id = %s", (comp_id,))

        for mov_id in movimientos_a_borrar:
            conn.execute("DELETE FROM movimientos_inventario WHERE id = %s", (mov_id,))

        productos_recosteados = []
        for prod_id in productos_a_recostear:
            _recostear_producto(conn, negocio_id, prod_id)
            p_info = conn.execute("SELECT nombre FROM productos WHERE id=%s", (prod_id,)).fetchone()
            productos_recosteados.append(p_info['nombre'] if p_info else f"Prod #{prod_id}")

        conn.commit()

        return jsonify({
            'ok': True,
            'movimientos_borrados': len(movimientos_a_borrar),
            'comprobantes_borrados': len(comprobantes_a_borrar),
            'productos_recosteados': productos_recosteados
        })
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/proveedores/buscar')
def api_buscar_proveedores():
    q = request.args.get('q', '').strip()
    if len(q) < 2:
        return jsonify([])
    conn = get_db_connection()
    try:
        rows = conn.execute("""
            SELECT id, nombre, telefono 
            FROM terceros 
            WHERE (tipo_tercero IS NULL OR tipo_tercero IN ('persona', 'proveedor', 'negocio'))
              AND nombre ILIKE %s 
            ORDER BY nombre 
            LIMIT 50
        """, (f'%{q}%',)).fetchall()
        return jsonify([{'id': r['id'], 'nombre': r['nombre'], 'telefono': r['telefono']} for r in rows])
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/productos/buscar')
def api_buscar_productos_inventario(negocio_id):
    q = request.args.get('q', '').strip()
    if len(q) < 2:
        return jsonify({'ok': True, 'productos': []})
    conn = get_db_connection()
    try:
        rows = conn.execute("""
            SELECT id, nombre, COALESCE(costo, 0) AS costo, COALESCE(precio, 0) AS precio
            FROM productos
            WHERE negocio_id = %s AND disponible = TRUE AND nombre ILIKE %s
            ORDER BY nombre
            LIMIT 50
        """, (negocio_id, f'%{q}%')).fetchall()
        return jsonify({'ok': True, 'productos': [dict(r) for r in rows]})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/terceros/buscar')
def api_buscar_terceros():
    q = request.args.get('q', '').strip()
    conn = get_db_connection()
    try:
        if q and q.isdigit():
            hit = conn.execute(
                "SELECT id, nombre, telefono, direccion FROM terceros WHERE id = %s",
                (int(q),)).fetchall()
            if hit:
                return jsonify([{'id': r['id'], 'nombre': r['nombre'], 'telefono': r['telefono'], 'direccion': r['direccion']} for r in hit])
        if q:
            rows = conn.execute("""
                SELECT id, nombre, telefono, direccion 
                FROM terceros 
                WHERE nombre ILIKE %s OR COALESCE(telefono, '') ILIKE %s
                ORDER BY nombre 
                LIMIT 50
            """, (f'%{q}%', f'%{q}%')).fetchall()
        else:
            rows = conn.execute("""
                SELECT id, nombre, telefono, direccion 
                FROM terceros 
                ORDER BY nombre 
                LIMIT 50
            """).fetchall()
        return jsonify([{'id': r['id'], 'nombre': r['nombre'], 'telefono': r['telefono'], 'direccion': r['direccion']} for r in rows])
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/proveedores/crear', methods=['POST'])
def api_crear_proveedor():
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    nombre = _txt(data.get('nombre'))
    telefono = _txt(data.get('telefono'))
    direccion = _txt(data.get('direccion'))
    if not nombre:
        return jsonify({'ok': False, 'error': 'Nombre de proveedor requerido'}), 400
    conn = get_db_connection()
    try:
        # Check if already exists
        row = conn.execute("SELECT id, nombre FROM terceros WHERE LOWER(nombre) = LOWER(%s) LIMIT 1", (nombre,)).fetchone()
        if row:
            return jsonify({'ok': True, 'id': row['id'], 'nombre': row['nombre'], 'mensaje': 'Ya existía'})
        # Insert new
        row_ins = conn.execute("""
            INSERT INTO terceros (nombre, telefono, direccion, tipo_tercero) 
            VALUES (%s, %s, %s, 'proveedor') 
            RETURNING id
        """, (nombre, telefono, direccion)).fetchone()
        conn.commit()
        return jsonify({'ok': True, 'id': row_ins['id'], 'nombre': nombre, 'mensaje': 'Creado con éxito'})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def _min_grabado_iso(a, b):
    """MIN entre dos grabados (datetime o ISO str): el primero en registrarse."""
    def _iso(v):
        if v is None:
            return None
        return v.isoformat() if hasattr(v, 'isoformat') else str(v)
    ia, ib = _iso(a), _iso(b)
    if ia and ib:
        return ia if ia <= ib else ib
    return ia or ib


def _clave_tipo_doc(td_id, td_str, types_id_by_code, types_id_by_name):
    """Llave de fusion por tipo: prefiere el id; si solo hay texto lo resuelve
    al id vigente por codigo/nombre; si no resuelve, el texto en minusculas."""
    if td_id:
        return td_id
    s = (td_str or '').strip().lower()
    if not s:
        return ''
    return types_id_by_code.get(s) or types_id_by_name.get(s) or s


def _tercero_del_comprobante(conn, negocio_id, comprobante_id):
    """Tercero dominante del comprobante (para completar lineas huerfanas)."""
    if not comprobante_id:
        return None
    r = conn.execute("""
        SELECT tercero_id FROM movimientos_contables
        WHERE negocio_id = %s AND comprobante_id = %s AND tercero_id IS NOT NULL
        GROUP BY tercero_id ORDER BY COUNT(*) DESC LIMIT 1
    """, (negocio_id, comprobante_id)).fetchone()
    return r['tercero_id'] if r else None


def _backfill_tercero_voucher(conn, negocio_id, comprobante_id, tercero_id):
    """F2c: las lineas del comprobante sin tercero heredan el del documento."""
    if not comprobante_id or not tercero_id:
        return 0
    cur = conn.execute("""
        UPDATE movimientos_contables SET tercero_id = %s
        WHERE negocio_id = %s AND comprobante_id = %s AND tercero_id IS NULL
    """, (tercero_id, negocio_id, comprobante_id))
    return cur.rowcount if hasattr(cur, 'rowcount') else 0


def _audit_montos_dc(doc):
    """Replica Python de montosDC: par explicito va crudo salvo saldos; espejo solo en totales sueltos."""
    def _f(v):
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None
    d = _f(doc.get('total_debitos'))
    c = _f(doc.get('total_creditos'))
    # Valor facial: ventas al precio (el costo vive en el detalle); resto a su total
    if d is None and c is None:
        t_ped = _f(doc.get('total_pedidos') or None)
        if t_ped is not None:
            d, c = t_ped, t_ped
        else:
            t_inv = _f(doc.get('total_inventario') or doc.get('total_contable'))
            if t_inv is not None:
                d, c = t_inv, t_inv
            else:
                x = _f(doc.get('monto_total') or doc.get('total'))
                if x is not None:
                    d, c = x, x
    if (d is None or c is None) or doc.get('origen') == 'saldos':
        if not d and c:
            d = c
        elif not c and d:
            c = d
    return (d or 0, c or 0)


def _audit_saldo(doc):
    """Replica Python del saldo mostrado: diferencia D-C (sin cartera)."""
    d, c = _audit_montos_dc(doc)
    return d - c


@bp.route('/api/inventario/<int:negocio_id>/mantenimiento/documentos-tercero/<int:tercero_id>', methods=['GET'])
def api_mantenimiento_documentos_tercero(negocio_id, tercero_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        # Mapeo de tipos de documentos del negocio
        types_rows = conn.execute("SELECT id, nombre, codigo FROM tipos_documento_negocio WHERE negocio_id = %s", (negocio_id,)).fetchall()
        types_map = {r['id']: r['nombre'] for r in types_rows}
        types_code = {r['id']: r['codigo'] for r in types_rows}
        types_by_code = {str(r['codigo']).lower(): r['nombre'] for r in types_rows if r['codigo']}
        types_by_name = {str(r['nombre']).lower(): r['nombre'] for r in types_rows if r['nombre']}

        types_id_by_code = {str(r['codigo']).lower(): r['id'] for r in types_rows if r['codigo']}
        types_id_by_name = {str(r['nombre']).lower(): r['id'] for r in types_rows if r['nombre']}
        # Query unique documents in movimientos_inventario (purchases/entries)
        rows_inv = conn.execute("""
            SELECT mi.tipo_documento_id, mi.tipo_documento, mi.documento_numero, mi.documento_fecha, SUM(mi.valor_total) AS total,
                   MIN(sd.saldo) AS saldo_pendiente, MIN(mi.created_at) AS grabado_en
            FROM movimientos_inventario mi
            LEFT JOIN saldo_por_documentos sd ON sd.negocio_id = mi.negocio_id 
                                            AND sd.tercero_id = mi.proveedor_id
                                            AND sd.tipo_documento = mi.tipo_documento
                                            AND sd.numero_documento = mi.documento_numero
            WHERE mi.negocio_id = %s AND mi.proveedor_id = %s
            GROUP BY mi.tipo_documento_id, mi.tipo_documento, mi.documento_numero, mi.documento_fecha
            ORDER BY mi.documento_fecha DESC, mi.documento_numero DESC
        """, (negocio_id, tercero_id)).fetchall()
        
        consolidated = {}
        for r in rows_inv:
            td_id = r['tipo_documento_id']
            td_name = _nombre_tipo_doc(td_id, r['tipo_documento'], types_map, types_by_code, types_by_name)
            doc_num = r['documento_numero']
            pure_num = _num_documento_limpio(doc_num, td_id, types_code)
            td_key = _clave_tipo_doc(td_id, r['tipo_documento'], types_id_by_code, types_id_by_name)
            key = (td_key, pure_num)
            consolidated[key] = {
                'tipo_documento_id': td_id,
                'tipo_documento': td_name,
                'documento_numero': pure_num,
                'documento_numero_completo': doc_num,
                'fecha': r['documento_fecha'].isoformat() if r['documento_fecha'] else None,
                'origen': 'inventario',
                'total': float(r['total'] or 0),
                'saldo_pendiente': float(r['saldo_pendiente']) if r['saldo_pendiente'] is not None else None,
                'grabado_en': r['grabado_en'].isoformat() if r['grabado_en'] else None
            }
            
        # Query documents in pedidos (sales/orders) — solo ventas facturadas (con tipo de documento)
        rows_ped = conn.execute("""
            SELECT id, tipo_documento_id, numero_documento, fecha, created_at, total, estado
            FROM pedidos
            WHERE (cliente_id = %s OR id_tercero = %s)
              AND tipo_documento_id IS NOT NULL
            ORDER BY COALESCE(fecha, created_at) DESC, id DESC
        """, (tercero_id, tercero_id)).fetchall()
        
        for r in rows_ped:
            doc_num = r['numero_documento'] or str(r['id'])
            f_val = r['fecha'] or r['created_at']
            td_id = r['tipo_documento_id']
            td_name = types_map.get(td_id) if td_id else 'pedido_venta'
            pure_num = _num_documento_limpio(doc_num, td_id, types_code)
            td_key = _clave_tipo_doc(td_id, td_name, types_id_by_code, types_id_by_name)
            key = (td_key, pure_num)
            
            if key in consolidated:
                consolidated[key]['origen'] = 'ambos'
                consolidated[key]['total'] = float(r['total'] or 0)
                consolidated[key]['estado'] = r['estado']
                consolidated[key]['grabado_en'] = _min_grabado_iso(consolidated[key].get('grabado_en'), r['created_at'])
                if doc_num and len(doc_num) > len(consolidated[key].get('documento_numero_completo') or ''):
                    consolidated[key]['documento_numero_completo'] = doc_num
            else:
                consolidated[key] = {
                    'tipo_documento_id': td_id,
                    'tipo_documento': td_name,
                    'documento_numero': pure_num,
                    'documento_numero_completo': doc_num,
                    'fecha': f_val.date().isoformat() if f_val else None,
                    'origen': 'ventas',
                    'total': float(r['total'] or 0),
                    'estado': r['estado'],
                    'grabado_en': _min_grabado_iso(None, r['created_at'])
                }
            
        # Saldos por documento (cartera/tesoreria contable): cubre terceros cuya
        # actividad vive en saldos y no en movimientos ni pedidos facturados
        rows_sal = conn.execute("""
            SELECT s.tipo_documento, s.numero_documento,
                   TO_CHAR(COALESCE(s.fecha_hora, s.created_at), 'YYYY-MM-DD') AS fecha,
                   s.monto_original, s.saldo, c.codigo AS cuenta_codigo, s.created_at AS grabado_en
            FROM saldo_por_documentos s
            LEFT JOIN cuentas_puc c ON c.id = s.cuenta_id
            WHERE s.negocio_id = %s AND s.tercero_id = %s
            ORDER BY s.id DESC
        """, (negocio_id, tercero_id)).fetchall()
        for r in rows_sal:
            doc_num = r['numero_documento'] or ''
            td_name = _nombre_tipo_doc(None, r['tipo_documento'], types_map, types_by_code, types_by_name)
            pure_num = _num_documento_limpio(doc_num, None, types_code)
            key = (_clave_tipo_doc(None, r['tipo_documento'], types_id_by_code, types_id_by_name), pure_num)
            if key in consolidated:
                continue
            _cod = (r['cuenta_codigo'] or '')
            _td = (r['tipo_documento'] or '').lower()
            _es_cred = _cod.startswith(('22', '23')) or 'pago' in _td or 'egreso' in _td or ('cuenta' in _td and 'pagar' in _td)
            _tot_sal = float(r['monto_original'] or 0)
            consolidated[key] = {
                'tipo_documento_id': None,
                'tipo_documento': td_name,
                'documento_numero': pure_num,
                'documento_numero_completo': doc_num,
                'fecha': r['fecha'],
                'origen': 'saldos',
                'total': _tot_sal,
                'total_debitos': float(0 if _es_cred else _tot_sal),
                'total_creditos': float(_tot_sal if _es_cred else 0),
                'saldo_pendiente': float(r['saldo']) if r['saldo'] is not None else None,
                'grabado_en': _min_grabado_iso(None, r['grabado_en'])
            }

        # Documentos contables (movimientos_contables): cubre terceros cuya
        # actividad vive en comprobantes (CxP/CxC, desembolsos) sin rastro
        # en inventario, pedidos ni saldos por documento
        rows_cta = conn.execute("""
            SELECT mc.tipo_documento, mc.numero_documento,
                   TO_CHAR(MAX(mc.fecha), 'YYYY-MM-DD') AS fecha,
                   SUM(CASE WHEN mc.tipo IN ('debito', 'D') THEN mc.monto ELSE 0 END) AS total_debitos,
                   SUM(CASE WHEN mc.tipo IN ('credito', 'C') THEN mc.monto ELSE 0 END) AS total_creditos,
                   MIN(mc.created_at) AS grabado_en,
                   MIN(sd.saldo) AS saldo_pendiente
            FROM movimientos_contables mc
            LEFT JOIN saldo_por_documentos sd ON sd.negocio_id = mc.negocio_id
                                            AND sd.tercero_id = mc.tercero_id
                                            AND sd.tipo_documento = mc.tipo_documento
                                            AND sd.numero_documento = mc.numero_documento
            WHERE mc.negocio_id = %s AND mc.tercero_id = %s
              AND mc.tipo_documento IS NOT NULL AND TRIM(mc.tipo_documento) <> ''
            GROUP BY mc.tipo_documento, mc.numero_documento
            ORDER BY MAX(mc.fecha) DESC NULLS LAST, mc.numero_documento DESC
        """, (negocio_id, tercero_id)).fetchall()
        for r in rows_cta:
            doc_num = r['numero_documento'] or ''
            td_name = _nombre_tipo_doc(None, r['tipo_documento'], types_map, types_by_code, types_by_name)
            pure_num = _num_documento_limpio(doc_num, None, types_code)
            key = (_clave_tipo_doc(None, r['tipo_documento'], types_id_by_code, types_id_by_name), pure_num)
            if key in consolidated:
                # Paso1: fusionar totales contables en la fila unica (no gemelas)
                consolidated[key]['total_debitos'] = float(r['total_debitos'] or 0)
                consolidated[key]['total_creditos'] = float(r['total_creditos'] or 0)
                continue
            consolidated[key] = {
                'tipo_documento_id': None,
                'tipo_documento': td_name,
                'documento_numero': pure_num,
                'documento_numero_completo': doc_num,
                'fecha': r['fecha'],
                'origen': 'contable',
                'total': float(r['total_debitos'] or 0),
                'total_debitos': float(r['total_debitos'] or 0),
                'total_creditos': float(r['total_creditos'] or 0),
                'saldo_pendiente': float(r['saldo_pendiente']) if r['saldo_pendiente'] is not None else None,
                'grabado_en': r['grabado_en'].isoformat() if r['grabado_en'] else None
            }
        # Detalle/nota del usuario: tesoreria la guarda entre parentesis al final
        # del concepto (gas-nota). Se prefiere el concepto con parentesis.
        import re  # ligado local: esta funcion reimporta re mas abajo
        try:
            rows_not = conn.execute("""
                SELECT tipo_documento, numero_documento,
                       MAX(CASE WHEN concepto LIKE '%%(%%)%%' THEN concepto END) AS concepto_nota
                FROM movimientos_contables
                WHERE negocio_id = %s AND tercero_id = %s
                  AND tipo_documento IS NOT NULL AND TRIM(tipo_documento) <> ''
                GROUP BY tipo_documento, numero_documento
            """, (negocio_id, tercero_id)).fetchall()
        except Exception:
            rows_not = []
        nota_map = {}
        for rn in rows_not:
            cn = rn['concepto_nota'] or ''
            m = re.search(r'\(([^)]+)\)\s*$', cn)
            if not m or not m.group(1).strip():
                continue
            tdn = _nombre_tipo_doc(None, rn['tipo_documento'], types_map, types_by_code, types_by_name)
            pn = _num_documento_limpio(rn['numero_documento'] or '', None, types_code)
            nota_map[(str(tdn or '').lower(), pn)] = m.group(1).strip()
        for _k, _d in consolidated.items():
            if _k in nota_map:
                _d['detalle'] = nota_map[_k]
        # Sort combined documents naturally by date and numeric consecutive descending
        import re
        documentos = list(consolidated.values())
        def _sort_doc_tercero_key(d):
            f = d.get('fecha') or ''
            num_str = str(d.get('documento_numero') or '')
            match = re.search(r'\d+', num_str)
            num_int = int(match.group()) if match else 0
            return (f, num_int)
        documentos.sort(key=_sort_doc_tercero_key, reverse=True)
        
        return jsonify({
            'ok': True,
            'documentos': documentos
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def _num_documento_limpio(num_str, tipo_doc_id, types_code):
    """Devuelve el número de documento sin el prefijo del código del tipo y sin ceros a la izquierda si es numérico."""
    if not num_str:
        return num_str
    s = str(num_str).strip()
    cod = types_code.get(tipo_doc_id)
    if cod and s.upper().startswith(str(cod).upper() + '-'):
        s = s[len(str(cod)) + 1:].strip()
    if '-' in s:
        parts = s.split('-')
        suffix = parts[-1].strip()
        if suffix.isdigit():
            return str(int(suffix))
    elif s.isdigit():
        return str(int(s))
    return s


def _nombre_tipo_doc(td_id, td_str, types_map, types_by_code, types_by_name, por_defecto='otro'):
    """Nombre puro del tipo de documento: el vigente en tipos_documento_negocio.

    Si el usuario renombra el tipo, ese es el que sale. El codigo interno (slug)
    solo sirve para localizar, nunca para mostrar.
    """
    if td_id and td_id in types_map:
        return types_map[td_id]
    s = (td_str or '').strip()
    if not s:
        return por_defecto
    hit = types_by_code.get(s.lower())
    if hit:
        return hit
    hit = types_by_name.get(s.lower())
    if hit:
        return hit
    return s


@bp.route('/api/inventario/<int:negocio_id>/mantenimiento/documentos-recientes', methods=['GET'])
def api_mantenimiento_documentos_recientes(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    
    page = _int_o_none(request.args.get('page')) or 1
    limit = _int_o_none(request.args.get('limit')) or 50
    q = request.args.get('q', '').strip()
    tipo = request.args.get('tipo', '').strip()
    desde = request.args.get('desde', '').strip()
    hasta = request.args.get('hasta', '').strip()
    orden = request.args.get('orden', '').strip().lower()
    sentido = request.args.get('dir', '').strip().lower()
    _ORDENES_AUD = ('fecha', 'grabado', 'documento', 'tercero', 'debito', 'credito', 'saldo')
    if orden not in _ORDENES_AUD:
        orden = 'fecha'
    if sentido not in ('asc', 'desc'):
        sentido = 'desc'
    
    conn = get_db_connection()
    try:
        # Obtener mapeo de tipos de documentos del negocio
        types_rows = conn.execute("SELECT id, nombre, codigo FROM tipos_documento_negocio WHERE negocio_id = %s", (negocio_id,)).fetchall()
        types_map = {r['id']: r['nombre'] for r in types_rows}
        types_code = {r['id']: r['codigo'] for r in types_rows}
        types_by_code = {str(r['codigo']).lower(): r['nombre'] for r in types_rows if r['codigo']}
        types_by_name = {str(r['nombre']).lower(): r['nombre'] for r in types_rows if r['nombre']}

        # 1. Fetch recent inventory documents
        sql_inv = """
            SELECT mi.tipo_documento_id, mi.tipo_documento, mi.documento_numero, mi.documento_fecha, SUM(mi.valor_total) AS total_inventario, MIN(mi.created_at) AS grabado_en,
                   mi.proveedor_id, COALESCE(t.nombre, mi.proveedor_nombre) AS proveedor_nombre
            FROM movimientos_inventario mi
            LEFT JOIN terceros t ON t.id = mi.proveedor_id
            WHERE mi.negocio_id = %s AND mi.tipo_documento IS NOT NULL AND mi.tipo_documento <> '' 
              AND mi.documento_numero IS NOT NULL AND mi.documento_numero <> ''
        """
        params_inv = [negocio_id]
        
        if q:
            sql_inv += " AND (mi.documento_numero ILIKE %s OR mi.proveedor_nombre ILIKE %s OR t.nombre ILIKE %s)"
            params_inv.extend([f'%{q}%', f'%{q}%', f'%{q}%'])
        
        if tipo and tipo != 'todos':
            if tipo != 'pedido_venta':
                try:
                    tipo_id = int(tipo)
                    sql_inv += " AND mi.tipo_documento_id = %s"
                    params_inv.append(tipo_id)
                except ValueError:
                    sql_inv += " AND LOWER(mi.tipo_documento) = LOWER(%s)"
                    params_inv.append(tipo)
            else:
                # Si filtran por 'pedido_venta', no hay registros en movimientos_inventario con ese tipo directo
                sql_inv += " AND 1=0"
                
        if desde:
            sql_inv += " AND mi.documento_fecha >= %s"
            params_inv.append(desde)
        if hasta:
            sql_inv += " AND mi.documento_fecha <= %s"
            params_inv.append(hasta)
            
        sql_inv += """
            GROUP BY mi.tipo_documento_id, mi.tipo_documento, mi.documento_numero, mi.documento_fecha, mi.proveedor_id, COALESCE(t.nombre, mi.proveedor_nombre)
            ORDER BY mi.documento_fecha DESC, mi.documento_numero DESC
            LIMIT 1000
        """
        
        rows_inv = conn.execute(sql_inv, tuple(params_inv)).fetchall()
        
        consolidated = {}
        
        for r in rows_inv:
            td_id = r['tipo_documento_id']
            doc_num = r['documento_numero']
            
            pure_num = _num_documento_limpio(doc_num, td_id, types_code)
            
            td_name = _nombre_tipo_doc(td_id, r['tipo_documento'], types_map, types_by_code, types_by_name)
                
            p_id = r['proveedor_id']
            td_key = td_id if td_id else td_name.lower()
            key = (td_key, pure_num, p_id)
            
            consolidated[key] = {
                'tipo_documento_id': td_id,
                'tipo_documento': td_name,
                'documento_numero': _num_documento_limpio(doc_num, td_id, types_code),
                'documento_numero_completo': doc_num,
                'fecha': r['documento_fecha'].isoformat() if r['documento_fecha'] else None,
                'origen': 'inventario',
                'total_inventario': float(r['total_inventario'] or 0),
                'total_contable': None,
                'total_pedidos': None,
                'grabado_en': r['grabado_en'].isoformat() if r['grabado_en'] else None,
                'tercero_nombre': r['proveedor_nombre'] or '—',
                'tercero_id': p_id
            }
            
        # 2. Fetch recent orders (sales) — solo pedidos convertidos en venta facturada (con tipo de documento)
        sql_ped = """
            SELECT p.id, p.tipo_documento_id, p.numero_documento, p.fecha, p.created_at, p.total, p.cliente_id, p.id_tercero, p.nombre_cliente, p.estado
            FROM pedidos p
            WHERE p.negocio_id = %s AND p.tipo_documento_id IS NOT NULL
        """
        params_ped = [negocio_id]
        
        if q:
            sql_ped += " AND (p.numero_documento ILIKE %s OR p.nombre_cliente ILIKE %s)"
            params_ped.extend([f'%{q}%', f'%{q}%'])
            
        if tipo and tipo != 'todos':
            if tipo == 'pedido_venta':
                sql_ped += " AND p.tipo_documento_id IN (SELECT id FROM tipos_documento_negocio WHERE negocio_id = %s AND tipo_movimiento = 'venta')"
                params_ped.append(negocio_id)
            else:
                try:
                    tipo_id = int(tipo)
                    sql_ped += " AND p.tipo_documento_id = %s"
                    params_ped.append(tipo_id)
                except ValueError:
                    sql_ped += " AND p.tipo_documento_id IN (SELECT id FROM tipos_documento_negocio WHERE negocio_id = %s AND LOWER(nombre) = LOWER(%s))"
                    params_ped.extend([negocio_id, tipo])
                    
        if desde:
            sql_ped += " AND COALESCE(p.fecha, p.created_at::date) >= %s"
            params_ped.append(desde)
        if hasta:
            sql_ped += " AND COALESCE(p.fecha, p.created_at::date) <= %s"
            params_ped.append(hasta)
            
        sql_ped += """
            ORDER BY COALESCE(p.fecha, p.created_at) DESC, p.id DESC
            LIMIT 1000
        """
        
        rows_ped = conn.execute(sql_ped, tuple(params_ped)).fetchall()
        
        for r in rows_ped:
            # Resolve customer name
            c_name = r['nombre_cliente']
            c_id = r['cliente_id'] or r['id_tercero']
            if c_id:
                t_row = conn.execute("SELECT nombre FROM terceros WHERE id = %s", (c_id,)).fetchone()
                if t_row:
                    c_name = t_row['nombre']
                    
            doc_num = r['numero_documento'] or str(r['id'])
            
            td_id = r['tipo_documento_id']
            pure_num = _num_documento_limpio(doc_num, td_id, types_code)
            
            td_name = 'pedido_venta'
            if td_id and td_id in types_map:
                td_name = types_map[td_id]
                
            td_key = td_id if td_id else td_name.lower()
            f_val = r['fecha'] or r['created_at']
            date_str = f_val.strftime('%Y-%m-%d') if f_val else None
            
            # Buscar en consolidated por (td_key, pure_num, c_id) o por (td_key, pure_num, _)
            exact_key = (td_key, pure_num, c_id)
            found_key = None
            if exact_key in consolidated:
                found_key = exact_key
            else:
                for k in list(consolidated.keys()):
                    if k[0] == td_key and k[1] == pure_num:
                        if k[2] is None or c_id is None or k[2] == c_id:
                            found_key = k
                            break
            
            # Consolidación: si ya existe el documento por inventario, unificar
            if found_key:
                consolidated[found_key]['origen'] = 'ambos'
                if not consolidated[found_key]['tercero_id'] and c_id:
                    consolidated[found_key]['tercero_id'] = c_id
                    consolidated[found_key]['tercero_nombre'] = c_name or 'Cliente general'
                if r['total'] and float(r['total']) > (consolidated[found_key]['total_pedidos'] or 0):
                    consolidated[found_key]['total_pedidos'] = float(r['total'])
                consolidated[found_key]['grabado_en'] = _min_grabado_iso(consolidated[found_key].get('grabado_en'), r['created_at'])
                if doc_num and len(doc_num) > len(consolidated[found_key].get('documento_numero_completo') or ''):
                    consolidated[found_key]['documento_numero_completo'] = doc_num
            else:
                consolidated[exact_key] = {
                    'tipo_documento_id': td_id,
                    'tipo_documento': td_name,
                    'documento_numero': _num_documento_limpio(doc_num, td_id, types_code),
                    'documento_numero_completo': doc_num,
                    'fecha': date_str,
                    'origen': 'ventas',
                    'total_inventario': None,
                    'total_contable': None,
                    'total_pedidos': float(r['total'] or 0),
                    'tercero_nombre': c_name or 'Cliente general',
                    'tercero_id': c_id,
                    'estado': r['estado'],
                    'grabado_en': _min_grabado_iso(None, r['created_at'])
                }
            
        # 3. Fetch accounting totals for the source documents.
        sql_cont = """
            SELECT mc.tipo_documento_id, mc.numero_documento AS documento_numero,
                   SUM(CASE WHEN mc.tipo IN ('debito', 'D', 'deb') THEN mc.monto ELSE 0 END) AS total_contable,
                   SUM(CASE WHEN mc.tipo IN ('debito', 'D', 'deb') THEN mc.monto ELSE 0 END) AS total_debitos,
                   SUM(CASE WHEN mc.tipo IN ('credito', 'C') THEN mc.monto ELSE 0 END) AS total_creditos,
                   MIN(mc.created_at) AS grabado_en,
                   mc.tercero_id AS proveedor_id,
                   MIN(mc.fecha) AS documento_fecha
            FROM movimientos_contables mc
            WHERE mc.negocio_id = %s
        """
        params_cont = [negocio_id]
        
        if q:
            sql_cont += """ AND (
                mc.numero_documento ILIKE %s 
                OR mc.tipo_documento ILIKE %s 
                OR mc.concepto ILIKE %s 
                OR mc.tercero_id IN (SELECT id FROM terceros WHERE nombre ILIKE %s)
            )"""
            params_cont.extend([f'%{q}%', f'%{q}%', f'%{q}%', f'%{q}%'])
            
        if tipo and tipo != 'todos':
            if tipo == 'pedido_venta':
                sql_cont += " AND LOWER(mc.tipo_documento) IN ('factura', 'factura_de_venta', 'venta')"
            else:
                try:
                    tipo_id = int(tipo)
                    sql_cont += " AND (mc.tipo_documento_id = %s OR mc.tipo_documento IN (SELECT codigo FROM tipos_documento_negocio WHERE id = %s))"
                    params_cont.extend([tipo_id, tipo_id])
                except ValueError:
                    sql_cont += " AND (LOWER(mc.tipo_documento) = LOWER(%s) OR mc.tipo_documento_id IN (SELECT id FROM tipos_documento_negocio WHERE negocio_id = %s AND LOWER(codigo) = LOWER(%s)))"
                    params_cont.extend([tipo, negocio_id, tipo])
                    
        if desde:
            sql_cont += " AND mc.fecha >= %s"
            params_cont.append(desde)
        if hasta:
            sql_cont += " AND mc.fecha <= %s"
            params_cont.append(hasta)
            
        sql_cont += """
            GROUP BY mc.tipo_documento_id, mc.numero_documento, mc.tercero_id
            ORDER BY MIN(mc.fecha) DESC, mc.numero_documento DESC
            LIMIT 1000
        """
        
        rows_cont = conn.execute(sql_cont, tuple(params_cont)).fetchall()
        
        for r in rows_cont:
            td_id = r['tipo_documento_id']
            
            doc_num = r['documento_numero']
            pure_num = _num_documento_limpio(doc_num, td_id, types_code)
            
            td_name = types_map.get(td_id) if td_id else 'comprobante'
            td_key = td_id if td_id else 'comprobante'
            
            p_id = r['proveedor_id']
            p_name = '—'
            if p_id:
                t_row = conn.execute("SELECT nombre FROM terceros WHERE id = %s", (p_id,)).fetchone()
                if t_row:
                    p_name = t_row['nombre']
            
            date_str = r['documento_fecha'].isoformat() if r['documento_fecha'] else None
            
            exact_key = (td_key, pure_num, p_id)
            found_key = None
            if exact_key in consolidated:
                found_key = exact_key
            else:
                for k in list(consolidated.keys()):
                    if k[0] == td_key and k[1] == pure_num:
                        if k[2] is None or p_id is None or k[2] == p_id:
                            found_key = k
                            break
            
            # Consolidate
            if found_key:
                if consolidated[found_key]['origen'] in ('inventario', 'ventas'):
                    consolidated[found_key]['origen'] = 'ambos'
                if not consolidated[found_key]['tercero_id'] and p_id:
                    consolidated[found_key]['tercero_id'] = p_id
                    consolidated[found_key]['tercero_nombre'] = p_name or 'Cliente/Proveedor general'
                # Paso1: acumular (un doc puede venir en varios grupos por tercero)
                consolidated[found_key]['total_contable'] = float(consolidated[found_key].get('total_contable') or 0) + float(r['total_contable'] or 0)
                consolidated[found_key]['total_debitos'] = float(consolidated[found_key].get('total_debitos') or 0) + float(r['total_debitos'] or 0)
                consolidated[found_key]['total_creditos'] = float(consolidated[found_key].get('total_creditos') or 0) + float(r['total_creditos'] or 0)
                consolidated[found_key]['grabado_en'] = _min_grabado_iso(consolidated[found_key].get('grabado_en'), r['grabado_en'])
            else:
                consolidated[exact_key] = {
                    'tipo_documento_id': td_id,
                    'tipo_documento': td_name,
                    'documento_numero': _num_documento_limpio(doc_num, td_id, types_code),
                    'documento_numero_completo': doc_num,
                    'fecha': date_str,
                    'origen': 'contabilidad',
                    'total_inventario': None,
                    'total_contable': float(r['total_contable'] or 0),
                    'total_debitos': float(r['total_debitos'] or 0),
                    'total_creditos': float(r['total_creditos'] or 0),
                    'total_pedidos': None,
                    'grabado_en': r['grabado_en'].isoformat() if r['grabado_en'] else None,
                    'tercero_nombre': p_name or '—',
                    'tercero_id': p_id
                }
            
        # Convertir diccionario consolidado a lista y ordenar por la columna pedida
        documentos = list(consolidated.values())
        def _num_int_doc(d):
            mm = re.search(r'\d+', str(d.get('documento_numero') or ''))
            return int(mm.group()) if mm else 0
        def _sort_doc_key(d):
            if orden == 'grabado':
                return (d.get('grabado_en') or '',)
            if orden == 'documento':
                return ((d.get('tipo_documento') or ''), _num_int_doc(d), d.get('fecha') or '')
            if orden == 'tercero':
                return ((d.get('tercero_nombre') or '').lower(), d.get('fecha') or '')
            if orden in ('debito', 'credito'):
                _dd, _cc = _audit_montos_dc(d)
                return ((_cc if orden == 'credito' else _dd), d.get('fecha') or '')
            if orden == 'saldo':
                return (_audit_saldo(d), d.get('fecha') or '')
            return (d.get('fecha') or '', _num_int_doc(d))
        documentos.sort(key=_sort_doc_key, reverse=(sentido == 'desc'))
        
        # Calcular paginación
        total_registros = len(documentos)
        total_paginas = (total_registros + limit - 1) // limit if total_registros > 0 else 1
        
        start_idx = (page - 1) * limit
        end_idx = start_idx + limit
        paginados = documentos[start_idx:end_idx]
        
        return jsonify({
            'ok': True,
            'documentos': paginados,
            'pagina_actual': page,
            'total_paginas': total_paginas,
            'total_registros': total_registros
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/mantenimiento/negativos', methods=['GET'])
def api_mantenimiento_negativos(negocio_id):
    """Rastreo solo-lectura de montos negativos (nacio del -3110.97 de FV-650).

    Lista movimientos contables (monto<0) e inventario (valor/costo<0) del
    negocio. No escribe nada: GET puro con LIMIT.
    """
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    limite = min(500, max(10, _int_o_none(request.args.get('limite')) or 200))
    conn = get_db_connection()
    try:
        rows_mc = conn.execute("""
            SELECT mc.id, mc.comprobante_id, mc.cuenta, mc.concepto, mc.tipo, mc.monto,
                   mc.tipo_documento, mc.numero_documento, mc.producto_id,
                   TO_CHAR(mc.fecha, 'YYYY-MM-DD') AS fecha,
                   TO_CHAR(mc.created_at, 'YYYY-MM-DD HH24:MI:SS') AS creado_en
            FROM movimientos_contables mc
            WHERE mc.negocio_id = %s AND mc.monto < 0
            ORDER BY mc.id DESC
            LIMIT %s
        """, (negocio_id, limite)).fetchall()
        rows_mi = conn.execute("""
            SELECT m.id, m.producto_id, m.nombre_producto, m.cantidad,
                   m.costo_und, m.valor_total, m.motivo,
                   m.tipo_documento, m.documento_numero,
                   TO_CHAR(m.documento_fecha, 'YYYY-MM-DD') AS fecha,
                   TO_CHAR(m.created_at, 'YYYY-MM-DD HH24:MI:SS') AS creado_en
            FROM movimientos_inventario m
            WHERE m.negocio_id = %s AND (m.valor_total < 0 OR m.costo_und < 0 OR m.cantidad < 0)
            ORDER BY m.id DESC
            LIMIT %s
        """, (negocio_id, limite)).fetchall()
        est_mc = conn.execute("""
            SELECT COUNT(*) AS n, MIN(mc.monto) AS min_monto
            FROM movimientos_contables mc WHERE mc.negocio_id = %s
        """, (negocio_id,)).fetchone()
        est_mi = conn.execute("""
            SELECT COUNT(*) AS n, MIN(m.valor_total) AS min_valor,
                   MIN(m.costo_und) AS min_costo, MIN(m.cantidad) AS min_cant
            FROM movimientos_inventario m WHERE m.negocio_id = %s
        """, (negocio_id,)).fetchone()
        mc_neg = []
        for r in rows_mc:
            mc_neg.append({
                'id': r['id'], 'comprobante_id': r['comprobante_id'], 'cuenta': r['cuenta'],
                'concepto': r['concepto'], 'tipo': r['tipo'], 'monto': float(r['monto'] or 0),
                'tipo_documento': r['tipo_documento'], 'numero_documento': r['numero_documento'],
                'producto_id': r['producto_id'], 'fecha': r['fecha'], 'creado_en': r['creado_en'],
            })
        mi_neg = []
        for r in rows_mi:
            mi_neg.append({
                'id': r['id'], 'producto_id': r['producto_id'],
                'nombre_producto': r['nombre_producto'], 'cantidad': float(r['cantidad'] or 0),
                'costo_und': float(r['costo_und']) if r['costo_und'] is not None else None,
                'valor_total': float(r['valor_total']) if r['valor_total'] is not None else None,
                'motivo': r['motivo'], 'tipo_documento': r['tipo_documento'],
                'documento_numero': r['documento_numero'], 'fecha': r['fecha'],
                'creado_en': r['creado_en'],
            })
        return jsonify({
            'ok': True,
            'negocio_id': negocio_id,
            'mc_negativos': mc_neg,
            'mi_negativos': mi_neg,
            'totales': {'mc': len(mc_neg), 'mi': len(mi_neg), 'limite': limite},
            'estadisticas': {
                'mc_total': est_mc['n'], 'mc_min': float(est_mc['min_monto'] or 0),
                'mi_total': est_mi['n'], 'mi_min_valor': float(est_mi['min_valor'] or 0),
                'mi_min_costo': float(est_mi['min_costo'] or 0),
                'mi_min_cant': float(est_mi['min_cant'] or 0),
            },
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/mantenimiento/tipos-documentos', methods=['GET'])
def api_mantenimiento_tipos_documentos(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        rows = conn.execute("""
            SELECT id, nombre, codigo, tipo_movimiento
            FROM tipos_documento_negocio
            WHERE negocio_id = %s AND activo = TRUE
            ORDER BY nombre
        """, (negocio_id,)).fetchall()
        
        tipos = [{
            'id': r['id'],
            'nombre': r['nombre'],
            'codigo': r['codigo'],
            'tipo_movimiento': r['tipo_movimiento']
        } for r in rows]
        
        return jsonify({'ok': True, 'tipos': tipos})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def normalizar_numero(num_str):
    if not num_str:
        return ""
    num_str = str(num_str).strip().upper()
    if '-' in num_str:
        parts = num_str.split('-')
        suffix = parts[-1].strip()
        if suffix:
            num_str = suffix
    import re
    # Limpiar espacios intermedios que a veces se cuelan en documentos (ej: '12  450' -> '12450')
    num_clean = re.sub(r'\s+', '', num_str)
    if num_clean.isdigit():
        return str(int(num_clean))
    if num_str.isdigit():
        return str(int(num_str))
    return num_str

def resolver_variantes_numero(num_str):
    if not num_str:
        return []
    variantes = [num_str]
    # Normalizar quitando espacios alrededor del string
    num_str_clean = num_str.strip()
    if num_str_clean not in variantes:
        variantes.append(num_str_clean)
        
    # Si es puramente numérico, agregar variantes con ceros a la izquierda
    if num_str_clean.isdigit():
        val_num = int(num_str_clean)
        for length in [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]:
            v_padded = f"{val_num:0{length}d}"
            if v_padded not in variantes:
                variantes.append(v_padded)
                
    if '-' in num_str:
        parts = num_str.split('-')
        prefix = '-'.join(parts[:-1]).strip()
        suffix = parts[-1].strip()
        
        # Agregar el sufijo limpio por sí solo (ej: '956' de 'FACTURA PROVEEDOR-956')
        if suffix and suffix not in variantes:
            variantes.append(suffix)
            
        # También el sufijo anterior (antepenúltima parte si aplica, ej: 'PRODUCCION-4' de 'REPORTE-PRODUCCION-4')
        if len(parts) >= 3:
            v_mid = f"{parts[-2].strip()}-{parts[-1].strip()}"
            if v_mid not in variantes:
                variantes.append(v_mid)
                
        try:
            val_num = int(suffix)
            v_unpadded = f"{prefix}-{val_num}"
            if v_unpadded not in variantes:
                variantes.append(v_unpadded)
            # Agregar también el consecutivo numérico puro como string
            v_num_str = str(val_num)
            if v_num_str not in variantes:
                variantes.append(v_num_str)
                
            # Agregar variantes con ceros a la izquierda para el sufijo y el prefijo-sufijo
            for length in [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]:
                v_padded_suffix = f"{val_num:0{length}d}"
                v_padded = f"{prefix}-{v_padded_suffix}"
                if v_padded not in variantes:
                    variantes.append(v_padded)
                if v_padded_suffix not in variantes:
                    variantes.append(v_padded_suffix)
        except ValueError:
            pass
            
    # Variantes en minúsculas y mayúsculas
    all_variants = []
    for v in variantes:
        v_upper = v.upper()
        v_lower = v.lower()
        if v_upper not in all_variants:
            all_variants.append(v_upper)
        if v_lower not in all_variants:
            all_variants.append(v_lower)
            
    return all_variants


@bp.route('/api/inventario/<int:negocio_id>/mantenimiento/auditar-documento', methods=['GET'])
def api_auditar_documento(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    
    tipo_doc = request.args.get('tipo_documento', '').strip()
    num_doc = request.args.get('documento_numero', '').strip()
    proveedor_id = request.args.get('proveedor_id', '').strip()
    
    if not num_doc:
        return jsonify({'ok': False, 'error': 'documento_numero requerido'}), 400
    
    conn = get_db_connection()
    try:
        # Si no se pasó tipo_doc, intentar deducirlo de movimientos_inventario o pedidos
        num_variants_init = resolver_variantes_numero(num_doc)
        if not tipo_doc:
            row_guess = conn.execute("""
                SELECT tipo_documento_id, tipo_documento, proveedor_id
                FROM movimientos_inventario
                WHERE negocio_id = %s AND (documento_numero IN %s OR numero_documento IN %s)
                ORDER BY id DESC LIMIT 1
            """, (negocio_id, tuple(num_variants_init), tuple(num_variants_init))).fetchone()
            if row_guess:
                if row_guess['tipo_documento_id']:
                    tipo_doc = str(row_guess['tipo_documento_id'])
                elif row_guess['tipo_documento']:
                    tipo_doc = str(row_guess['tipo_documento'])
                if not proveedor_id and row_guess['proveedor_id']:
                    proveedor_id = str(row_guess['proveedor_id'])
            else:
                row_p_guess = conn.execute("""
                    SELECT tipo_documento_id, numero_documento
                    FROM pedidos
                    WHERE negocio_id = %s AND numero_documento IN %s
                    ORDER BY id DESC LIMIT 1
                """, (negocio_id, tuple(num_variants_init))).fetchone()
                if row_p_guess and row_p_guess['tipo_documento_id']:
                    tipo_doc = str(row_p_guess['tipo_documento_id'])

        # Resolver tipo_documento_id
        tipo_documento_id = None
        tipo_doc_codigo = None
        tipo_doc_nombre = None
        current_consecutivo = None
        es_interno = False
        tipo_movimiento = None
        try:
            tipo_documento_id = int(tipo_doc)
            td_row = conn.execute("SELECT id, codigo, nombre, consecutivo, es_interno, tipo_movimiento FROM tipos_documento_negocio WHERE id = %s", (tipo_documento_id,)).fetchone()
            if td_row:
                tipo_doc_codigo = td_row['codigo']
                tipo_doc_nombre = td_row['nombre']
                current_consecutivo = td_row['consecutivo']
                es_interno = bool(td_row['es_interno'])
                tipo_movimiento = td_row['tipo_movimiento']
        except ValueError:
            row_td = conn.execute("""
                SELECT id, codigo, nombre, consecutivo, es_interno, tipo_movimiento FROM tipos_documento_negocio 
                WHERE negocio_id = %s AND (LOWER(codigo) = LOWER(%s) OR LOWER(nombre) = LOWER(%s))
            """, (negocio_id, tipo_doc, tipo_doc)).fetchone()
            
            # Fallback for placeholder sales types (like 'pedido_venta', 'ventas', 'pedido')
            if not row_td and tipo_doc.lower() in ('pedido_venta', 'ventas', 'pedido'):
                row_td = conn.execute("""
                    SELECT id, codigo, nombre, consecutivo, es_interno, tipo_movimiento FROM tipos_documento_negocio 
                    WHERE negocio_id = %s AND tipo_movimiento = 'venta' AND activo = TRUE
                    ORDER BY predeterminado DESC, id LIMIT 1
                """, (negocio_id,)).fetchone()
                
            if row_td:
                tipo_documento_id = row_td['id']
                tipo_doc_codigo = row_td['codigo']
                tipo_doc_nombre = row_td['nombre']
                current_consecutivo = row_td['consecutivo']
                es_interno = bool(row_td['es_interno'])
                tipo_movimiento = row_td['tipo_movimiento']

        # Look up the order in `pedidos` if it exists
        pedido_row = None
        num_variants = resolver_variantes_numero(num_doc)
        
        # Extraer consecutivos puros y generar variantes con prefijo para enlace retrocompatible
        if '-' in num_doc:
            parts = num_doc.split('-')
            if len(parts) >= 2:
                variant_1 = f"{parts[-2].strip()}-{parts[-1].strip()}"
                variant_2 = parts[-1].strip()
                if variant_1 not in num_variants:
                    num_variants.append(variant_1)
                if variant_2 not in num_variants:
                    num_variants.append(variant_2)
                    
        if tipo_documento_id:
            td_row = conn.execute("SELECT nombre, codigo FROM tipos_documento_negocio WHERE id = %s", (tipo_documento_id,)).fetchone()
            if td_row:
                v_long = f"{td_row['nombre']}-{num_doc}"
                if v_long not in num_variants:
                    num_variants.append(v_long)
                v_long_code = f"{td_row['codigo']}-{num_doc}"
                if v_long_code not in num_variants:
                    num_variants.append(v_long_code)

        # El numero puro tambien localiza filas guardadas con prefijo CODIGO-/NOMBRE-
        # (las pantallas ya consultan con el consecutivo limpio).
        if tipo_doc_codigo:
            for _v in list(num_variants):
                for _cand in (f"{tipo_doc_codigo}-{_v}", f"{tipo_doc_codigo.upper()}-{_v}", f"{tipo_doc_codigo.lower()}-{_v}"):
                    if _cand not in num_variants:
                        num_variants.append(_cand)
        if tipo_doc_nombre:
            for _v in list(num_variants):
                for _cand in (f"{tipo_doc_nombre}-{_v}", f"{tipo_doc_nombre.upper()}-{_v}", f"{tipo_doc_nombre.lower()}-{_v}"):
                    if _cand not in num_variants:
                        num_variants.append(_cand)
        
        tipos_cod = {tipo_documento_id: tipo_doc_codigo} if (tipo_documento_id and tipo_doc_codigo) else {}
        num_doc_puro = _num_documento_limpio(num_doc, tipo_documento_id, tipos_cod)
        
        # Build list of possible string representations of the invoice/consecutive
        doc_codes = list(num_variants)
        if tipo_doc_codigo:
            for v in num_variants:
                doc_codes.append(f"{tipo_doc_codigo}-{v}")
                doc_codes.append(f"{tipo_doc_codigo.upper()}-{v}")
                doc_codes.append(f"{tipo_doc_codigo.lower()}-{v}")
        if tipo_doc_nombre:
            for v in num_variants:
                doc_codes.append(f"{tipo_doc_nombre}-{v}")
                doc_codes.append(f"{tipo_doc_nombre.upper()}-{v}")
                doc_codes.append(f"{tipo_doc_nombre.lower()}-{v}")
        doc_codes = list(set([d.lower() for d in doc_codes]))

        pedido_row = conn.execute("""
            SELECT * FROM pedidos
            WHERE negocio_id = %s 
              AND (
                LOWER(numero_documento) IN %s
                OR (numero_documento IS NOT NULL AND LOWER(numero_documento) IN %s)
              )
            LIMIT 1
        """, (negocio_id, tuple(doc_codes), tuple(doc_codes))).fetchone()


        if pedido_row and not tipo_documento_id:
            tipo_documento_id = pedido_row['tipo_documento_id']

        prov_id_param = _int_o_none(request.args.get('proveedor_id'))

        # 1. Query movimientos_inventario
        if tipo_documento_id:
            sql_inv = """
                SELECT m.id, m.producto_id, m.nombre_producto, m.tipo, m.motivo, m.cantidad, 
                       m.valor_unitario, m.valor_total, m.iva_pct, m.created_at, m.documento_fecha,
                       m.proveedor_id, COALESCE(t.nombre, m.proveedor_nombre) AS proveedor_nombre, m.producto_padre_id,
                       p_padre.nombre AS producto_padre_nombre, m.costo_und
                FROM movimientos_inventario m
                LEFT JOIN productos p_padre ON p_padre.id = m.producto_padre_id
                LEFT JOIN terceros t ON t.id = m.proveedor_id
                WHERE m.negocio_id = %s AND m.tipo_documento_id = %s AND m.documento_numero IN %s
            """
            params_inv = [negocio_id, tipo_documento_id, tuple(num_variants)]
            if prov_id_param:
                sql_inv += " AND m.proveedor_id = %s"
                params_inv.append(prov_id_param)
        else:
            # Fallback legacy
            if pedido_row:
                sql_inv = """
                    SELECT m.id, m.producto_id, m.nombre_producto, m.tipo, m.motivo, m.cantidad, 
                           m.valor_unitario, m.valor_total, m.iva_pct, m.created_at, m.documento_fecha,
                           m.proveedor_id, COALESCE(t.nombre, m.proveedor_nombre) AS proveedor_nombre, m.producto_padre_id,
                           p_padre.nombre AS producto_padre_nombre, m.costo_und
                    FROM movimientos_inventario m
                    LEFT JOIN productos p_padre ON p_padre.id = m.producto_padre_id
                    LEFT JOIN terceros t ON t.id = m.proveedor_id
                    WHERE m.negocio_id = %s AND (
                        (m.referencia_tipo IN ('pedido', 'pedido_tienda', 'pedido_restaurante') AND m.referencia_id = %s)
                        OR (LOWER(m.tipo_documento) = LOWER(%s) AND LOWER(m.documento_numero) IN %s)
                    )
                """
                params_inv = [negocio_id, pedido_row['id'], tipo_doc, tuple(v.lower() for v in num_variants)]
                if prov_id_param:
                    sql_inv += " AND m.proveedor_id = %s"
                    params_inv.append(prov_id_param)
            else:
                sql_inv = """
                    SELECT m.id, m.producto_id, m.nombre_producto, m.tipo, m.motivo, m.cantidad, 
                           m.valor_unitario, m.valor_total, m.iva_pct, m.created_at, m.documento_fecha,
                           m.proveedor_id, COALESCE(t.nombre, m.proveedor_nombre) AS proveedor_nombre, m.producto_padre_id,
                           p_padre.nombre AS producto_padre_nombre, m.costo_und
                    FROM movimientos_inventario m
                    LEFT JOIN productos p_padre ON p_padre.id = m.producto_padre_id
                    LEFT JOIN terceros t ON t.id = m.proveedor_id
                    WHERE m.negocio_id = %s AND LOWER(m.tipo_documento) = LOWER(%s) AND LOWER(m.documento_numero) IN %s
                """
                params_inv = [negocio_id, tipo_doc, tuple(v.lower() for v in num_variants)]
                if prov_id_param:
                    sql_inv += " AND m.proveedor_id = %s"
                    params_inv.append(prov_id_param)
        
        rows_inv = conn.execute(sql_inv, tuple(params_inv)).fetchall()
        if not rows_inv and tipo_documento_id:
            # Fallback legacy if no rows found with tipo_documento_id
            sql_inv_fallback = """
                SELECT m.id, m.producto_id, m.nombre_producto, m.tipo, m.motivo, m.cantidad, 
                       m.valor_unitario, m.valor_total, m.iva_pct, m.created_at, m.documento_fecha,
                       m.proveedor_id, COALESCE(t.nombre, m.proveedor_nombre) AS proveedor_nombre, m.producto_padre_id,
                       p_padre.nombre AS producto_padre_nombre, m.costo_und
                FROM movimientos_inventario m
                LEFT JOIN productos p_padre ON p_padre.id = m.producto_padre_id
                LEFT JOIN terceros t ON t.id = m.proveedor_id
                WHERE m.negocio_id = %s AND LOWER(m.tipo_documento) = LOWER(%s) AND LOWER(m.documento_numero) IN %s
            """
            params_fb = [negocio_id, tipo_doc, tuple(v.lower() for v in num_variants)]
            if prov_id_param:
                sql_inv_fallback += " AND m.proveedor_id = %s"
                params_fb.append(prov_id_param)
            rows_inv = conn.execute(sql_inv_fallback, tuple(params_fb)).fetchall()
            
        distinct_provs = {}
        for r in rows_inv:
            pid = r['proveedor_id']
            if pid:
                if pid not in distinct_provs:
                    distinct_provs[pid] = {
                        'id': pid,
                        'nombre': r['proveedor_nombre'] or 'Sin nombre',
                        'total': 0.0,
                        'fecha': r['documento_fecha'].isoformat() if r['documento_fecha'] else (r['created_at'].strftime('%Y-%m-%d') if r['created_at'] else None)
                    }
                val = float(r['valor_total'] if r['valor_total'] is not None else (float(r['cantidad'] or 0) * float(r['costo_und'] or 0)))
                distinct_provs[pid]['total'] += val
        
        multiples_proveedores = (len(distinct_provs) > 1 and not prov_id_param)
        lista_proveedores = list(distinct_provs.values())

        items_inventario = [
            {
                'id': r['id'],
                'producto_id': r['producto_id'],
                'nombre_producto': r['nombre_producto'],
                'tipo': r['tipo'],
                'motivo': r['motivo'],
                'cantidad': float(r['cantidad']),
                'valor_unitario': float(r['valor_unitario'] if r['valor_unitario'] is not None else float(r['costo_und'] or 0)),
                'valor_total': float(r['valor_total'] if r['valor_total'] is not None else (float(r['cantidad'] or 0) * float(r['costo_und'] or 0))),
                'iva_pct': float(r['iva_pct'] or 0),
                'created_at': r['created_at'].isoformat() if r['created_at'] else None,
                'documento_fecha': r['documento_fecha'].isoformat() if r['documento_fecha'] else None,
                'proveedor_id': r['proveedor_id'],
                'proveedor_nombre': r['proveedor_nombre'],
                'producto_padre_id': r['producto_padre_id'],
                'producto_padre_nombre': r['producto_padre_nombre']
            } for r in rows_inv
        ]
        
        # 2. Query movimientos_contables to find the grouped voucher
        tipo_variants = [tipo_doc.lower(), tipo_doc.lower().replace(' ', '_'), tipo_doc.lower().replace('_', ' ')]
        if tipo_doc_codigo:
            tipo_variants.append(tipo_doc_codigo.lower())
            tipo_variants.append(tipo_doc_codigo.lower().replace(' ', '_'))
            tipo_variants.append(tipo_doc_codigo.lower().replace('_', ' '))
        if tipo_doc_nombre:
            tipo_variants.append(tipo_doc_nombre.lower())
            tipo_variants.append(tipo_doc_nombre.lower().replace(' ', '_'))
            tipo_variants.append(tipo_doc_nombre.lower().replace('_', ' '))
            
        tipo_variants = list(set(tipo_variants))
        pedido_id_str = str(pedido_row['id']) if pedido_row else None
        
        comp_sql = """
            SELECT comprobante_id AS id, 
                   CASE WHEN tipo_documento IS NOT NULL AND tipo_documento <> '' AND POSITION('-' IN numero_documento) = 0 THEN tipo_documento || '-' || numero_documento ELSE numero_documento END AS numero_comprobante,
                   tipo_documento AS tipo, 
                   fecha, 
                   MAX(descripcion_general) AS descripcion, 
                   SUM(CASE WHEN tipo IN ('debito', 'D') THEN monto ELSE 0 END) AS total_debitos, 
                   SUM(CASE WHEN tipo IN ('credito', 'C') THEN monto ELSE 0 END) AS total_creditos,
                   '' AS notas
            FROM movimientos_contables
            WHERE negocio_id = %s 
              AND (
                tipo_documento_id = %s 
                OR LOWER(tipo_documento) IN %s
              )
              AND (
                numero_documento IN %s 
                OR numero_documento = %s
                OR (origen_tipo = 'pedido' AND origen_id = %s)
              )
        """
        comp_params = [negocio_id, tipo_documento_id, tuple(tipo_variants), tuple(num_variants), num_doc, pedido_id_str]
        if prov_id_param:
            comp_sql += " AND (tercero_id = %s OR tercero_id IS NULL)"
            comp_params.append(prov_id_param)
        comp_sql += " GROUP BY comprobante_id, numero_documento, tipo_documento, fecha ORDER BY MAX(CASE WHEN tercero_id IS NOT NULL THEN 1 ELSE 0 END) DESC LIMIT 1"
        comp_row = conn.execute(comp_sql, tuple(comp_params)).fetchone()
            
        comprobante = None
        if comp_row:
            entries = conn.execute("""
                SELECT mc.id, mc.cuenta_id, mc.cuenta, mc.concepto, mc.tipo, mc.monto
                FROM movimientos_contables mc
                WHERE mc.negocio_id = %s AND mc.comprobante_id = %s
                ORDER BY mc.tipo DESC, mc.id
            """, (negocio_id, comp_row['id'])).fetchall()
            
            comprobante = {
                'id': comp_row['id'],
                'numero_comprobante': _num_documento_limpio(comp_row['numero_comprobante'], tipo_documento_id, tipos_cod),
                'tipo': comp_row['tipo'],
                'fecha': comp_row['fecha'].isoformat() if comp_row['fecha'] else None,
                'descripcion': comp_row['descripcion'],
                'total_debitos': float(comp_row['total_debitos'] or 0),
                'total_creditos': float(comp_row['total_creditos'] or 0),
                'notas': comp_row['notas'],
                'documento_fisico': num_doc_puro
            }
            
            # If we don't have detailed entries but we have the comprobante list, render seats
            comprobante['asientos'] = [
                {
                    'id': e['id'],
                    'cuenta_id': e['cuenta_id'],
                    'cuenta': e['cuenta'],
                    'concepto': e['concepto'],
                    'tipo': 'D' if str(e['tipo']).strip().lower() in ('debito', 'd') else 'C',
                    'monto': float(e['monto'] or 0)
                } for e in entries
            ]
        
        # 3. Query sales (pedidos & pedido_items)
        pedido = None
        if pedido_row:
            p_items = conn.execute("""
                SELECT pi.id, pi.producto_id, pi.nombre_producto, pi.cantidad, pi.precio_unitario
                FROM pedido_items pi
                WHERE pi.pedido_id = %s
            """, (pedido_row['id'],)).fetchall()
            
            cliente_nombre = None
            c_tercero_id = pedido_row['cliente_id'] or pedido_row['id_tercero']
            if c_tercero_id:
                cli_row = conn.execute("SELECT nombre FROM terceros WHERE id = %s", (c_tercero_id,)).fetchone()
                if cli_row:
                    cliente_nombre = cli_row['nombre']
            else:
                cliente_nombre = pedido_row['nombre_cliente']
                
            pedido = {
                'id': pedido_row['id'],
                'fecha': pedido_row['fecha'].isoformat() if pedido_row['fecha'] else (pedido_row['created_at'].isoformat() if pedido_row['created_at'] else None),
                'total': float(pedido_row['total'] or 0),
                'metodo_pago': pedido_row['metodo_pago'],
                'estado': pedido_row['estado'] or 'registrado',
                'notas': pedido_row['notas'],
                'cliente_nombre': cliente_nombre or 'Cliente en local',
                'tercero_id': c_tercero_id,
                'items': [
                    {
                        'id': pi['id'],
                        'producto_id': pi['producto_id'],
                        'nombre_producto': pi['nombre_producto'],
                        'cantidad': float(pi['cantidad']),
                        'precio_unitario': float(pi['precio_unitario'] or 0),
                        'subtotal': float(pi['cantidad'] or 0) * float(pi['precio_unitario'] or 0)
                    } for pi in p_items
                ]
            }

        
        # 4. Query pending balance in saldo_por_documentos
        t_id = proveedor_id or (pedido['tercero_id'] if pedido else None) or (items_inventario[0]['proveedor_id'] if items_inventario else None)
        saldo_row = None
        if t_id:
            saldo_row = conn.execute("""
                SELECT saldo, monto_original FROM saldo_por_documentos
                WHERE negocio_id = %s AND tercero_id = %s AND (
                    tipo_documento = %s 
                    OR (tipo_documento_id IS NOT NULL AND tipo_documento_id = %s)
                ) AND numero_documento = %s
            """, (negocio_id, t_id, tipo_doc, pedido_row['tipo_documento_id'] if pedido_row else None, num_doc)).fetchone()
        else:
            saldo_row = conn.execute("""
                SELECT saldo, monto_original FROM saldo_por_documentos
                WHERE negocio_id = %s AND tipo_documento = %s AND numero_documento = %s
            """, (negocio_id, tipo_doc, num_doc)).fetchone()
            
        saldo_pendiente = float(saldo_row['saldo']) if (saldo_row and saldo_row['saldo'] is not None) else None
        monto_original = float(saldo_row['monto_original']) if (saldo_row and saldo_row['monto_original'] is not None) else None
        
        # Determine if it is the latest consecutive document of this type
        es_ultimo_consecutivo = False
        if current_consecutivo is not None:
            def extraer_consecutivo_num(n_str):
                if not n_str:
                    return None
                n_str = str(n_str).strip()
                if '-' in n_str:
                    n_str = n_str.split('-')[-1].strip()
                try:
                    return int(n_str)
                except ValueError:
                    return None
            doc_num_int = extraer_consecutivo_num(num_doc)
            if doc_num_int is not None and current_consecutivo == doc_num_int:
                es_ultimo_consecutivo = True
                
        return jsonify({
            'ok': True,
            'existe': bool(items_inventario or comprobante or pedido),
            'inventario': items_inventario,
            'contabilidad': comprobante,
            'ventas': pedido,
            'saldo_pendiente': saldo_pendiente,
            'monto_original': monto_original,
            'es_ultimo_consecutivo': es_ultimo_consecutivo,
            'es_interno': es_interno,
            'tipo_movimiento': tipo_movimiento,
            'tipo_documento_id': tipo_documento_id,
            'tipo_documento': tipo_doc_nombre or tipo_doc,
            'documento_numero_puro': num_doc_puro,
            'multiples_proveedores': multiples_proveedores,
            'lista_proveedores': lista_proveedores
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def _registrar_acta_anulacion(conn, negocio_id, producto_id, producto_nombre,
                              stock_antes, stock_despues, costo_despues,
                              tipo_doc, num_doc, usuario_id, usuario_nombre, notas):
    """Acta inmutable de anulacion (auditoria): puro registro, sin kardex.

    stock_sistema = antes, cantidad_contada = despues, diferencia = despues-antes.
    """
    if not usuario_nombre and usuario_id:
        u = conn.execute("SELECT nombre FROM usuarios WHERE id = %s", (usuario_id,)).fetchone()
        if u:
            usuario_nombre = u["nombre"]
    antes = float(stock_antes or 0)
    despues = float(stock_despues or 0)
    costo = float(costo_despues or 0)
    dif = despues - antes
    conn.execute("""
        INSERT INTO inventario_fisico_actas
            (negocio_id, centro_utilidad_id, producto_id, producto_nombre,
             usuario_id, usuario_nombre, modulo_origen, metodologia,
             tipo_documento, documento_numero, cantidad_contada, stock_sistema,
             diferencia, costo_unitario, valor_diferencia, notas, fecha_hora)
        VALUES (%s, NULL, %s, %s, %s, %s, 'auditoria', 'anulacion',
                %s, %s, %s, %s, %s, %s, %s, %s, NOW())
    """, (negocio_id, producto_id, producto_nombre,
          usuario_id, usuario_nombre or "Operario",
          tipo_doc, num_doc, despues, antes,
          dif, costo, round(abs(dif) * costo, 2), notas or ""))

@bp.route('/api/inventario/<int:negocio_id>/mantenimiento/anular-documento', methods=['POST'])
def api_anular_documento(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    
    data = request.get_json() or {}
    tipo_doc = _txt(data.get('tipo_documento'))
    num_doc = _txt(data.get('documento_numero'))
    proveedor_id = data.get('proveedor_id')
    
    if not tipo_doc or not num_doc:
        return jsonify({'ok': False, 'error': 'tipo_documento y documento_numero son requeridos'}), 400
    
    conn = get_db_connection()
    try:
        deleted_inventario = 0
        deleted_contables = 0
        deleted_comprobantes = 0
        pedido_anulado = False
        
        # Resolve document number variants
        num_variants = resolver_variantes_numero(num_doc)
        
        # Resolve type code
        row_td = conn.execute("""
            SELECT id, codigo, nombre, consecutivo, es_interno FROM tipos_documento_negocio 
            WHERE negocio_id = %s AND (LOWER(codigo) = LOWER(%s) OR LOWER(nombre) = LOWER(%s))
        """, (negocio_id, tipo_doc, tipo_doc)).fetchone()
        
        if not row_td and tipo_doc.lower() in ('pedido_venta', 'ventas', 'pedido'):
            row_td = conn.execute("""
                SELECT id, codigo, nombre, consecutivo, es_interno FROM tipos_documento_negocio 
                WHERE negocio_id = %s AND tipo_movimiento = 'venta' AND activo = TRUE
                ORDER BY predeterminado DESC, id LIMIT 1
            """, (negocio_id,)).fetchone()
            
        tipo_code = row_td['codigo'] if row_td else None
        
        # Build list of possible string representations of the invoice/consecutive
        doc_codes = list(num_variants)
        if tipo_code:
            for v in num_variants:
                doc_codes.append(f"{tipo_code}-{v}")
                doc_codes.append(f"{tipo_code.upper()}-{v}")
                doc_codes.append(f"{tipo_code.lower()}-{v}")
        doc_codes = list(set([d.lower() for d in doc_codes]))

        # Look up the order in `pedidos` if it exists
        pedido_row = conn.execute("""
            SELECT * FROM pedidos
            WHERE negocio_id = %s 
              AND (
                LOWER(numero_documento) IN %s
                OR (numero_documento IS NOT NULL AND LOWER(numero_documento) IN %s)
              )
            LIMIT 1
        """, (negocio_id, tuple(doc_codes), tuple(doc_codes))).fetchone()

        if not pedido_row:
            try:
                pedido_id_val = int(num_doc)
                pedido_row = conn.execute("SELECT * FROM pedidos WHERE id = %s AND negocio_id = %s LIMIT 1", (pedido_id_val, negocio_id)).fetchone()
            except ValueError:
                pass
        
        prov_id_val = _int_o_none(proveedor_id)
        
        # Get inventory movement IDs to be deleted, and their product IDs (for recosteo!)
        if pedido_row:
            sql_inv = """
                SELECT id, producto_id, proveedor_id
                FROM movimientos_inventario
                WHERE negocio_id = %s AND (
                    (referencia_tipo IN ('pedido', 'pedido_tienda', 'pedido_restaurante') AND referencia_id = %s)
                    OR (LOWER(tipo_documento) = LOWER(%s) AND LOWER(documento_numero) IN %s)
                    OR (LOWER(documento_numero) IN %s)
                )
            """
            params_inv = [negocio_id, pedido_row['id'], tipo_doc, tuple(doc_codes), tuple(doc_codes)]
            if prov_id_val:
                sql_inv += " AND proveedor_id = %s"
                params_inv.append(prov_id_val)
        else:
            sql_inv = """
                SELECT id, producto_id, proveedor_id
                FROM movimientos_inventario
                WHERE negocio_id = %s AND (
                    (LOWER(tipo_documento) = LOWER(%s) AND LOWER(documento_numero) IN %s)
                    OR (LOWER(documento_numero) IN %s)
                )
            """
            params_inv = [negocio_id, tipo_doc, tuple(doc_codes), tuple(doc_codes)]
            if prov_id_val:
                sql_inv += " AND proveedor_id = %s"
                params_inv.append(prov_id_val)
        
        movs = conn.execute(sql_inv, tuple(params_inv)).fetchall()
        mov_ids = [m['id'] for m in movs]
        prod_ids = list({m['producto_id'] for m in movs})
        # Snapshot pre-anulacion por producto (acta de auditoria)
        snap_antes = {}
        for _pid in prod_ids:
            _s = conn.execute("SELECT COALESCE(SUM(stock),0) AS s FROM saldos_inventario WHERE negocio_id=%s AND producto_id=%s", (negocio_id, _pid)).fetchone()
            _p = conn.execute("SELECT nombre FROM productos WHERE id=%s", (_pid,)).fetchone()
            snap_antes[_pid] = (float(_s["s"] or 0), (_p["nombre"] if _p else f"Producto #{_pid}"))
        p_id = prov_id_val or (pedido_row['cliente_id'] or pedido_row['id_tercero'] if pedido_row else None) or (movs[0]['proveedor_id'] if movs else None)
        
        # Delete inventory movements
        if mov_ids:
            placeholders = ','.join(['%s'] * len(mov_ids))
            conn.execute(f"DELETE FROM movimientos_inventario WHERE id IN ({placeholders})", tuple(mov_ids))
            deleted_inventario = len(mov_ids)
            
        # Delete pending balance record
        if p_id:
            conn.execute("""
                DELETE FROM saldo_por_documentos
                WHERE negocio_id = %s AND tercero_id = %s AND (
                    tipo_documento = %s
                    OR (tipo_documento_id IS NOT NULL AND tipo_documento_id = %s)
                    OR LOWER(numero_documento) IN %s
                ) AND LOWER(numero_documento) IN %s
            """, (negocio_id, p_id, tipo_doc, pedido_row['tipo_documento_id'] if pedido_row else None, tuple(doc_codes), tuple(doc_codes)))
        else:
            conn.execute("""
                DELETE FROM saldo_por_documentos
                WHERE negocio_id = %s AND (tipo_documento = %s OR LOWER(tipo_documento) = LOWER(%s)) AND LOWER(numero_documento) IN %s
            """, (negocio_id, tipo_doc, tipo_doc, tuple(doc_codes)))

        # Delete purchase cotizaciones generated by this entry
        if p_id:
            conn.execute("""
                DELETE FROM cotizaciones_compras
                WHERE negocio_id = %s AND tercero_id = %s AND LOWER(numero_cotizacion) IN %s AND origen = 'compra'
            """, (negocio_id, p_id, tuple(doc_codes)))
        
        # Delete accounting vouchers & entries
        origen_id_str = f"{tipo_doc}:{num_doc}"
        pedido_id_str = str(pedido_row['id']) if pedido_row else None
        
        # Delete directly from movimientos_contables using flat metadata
        sql_del_mc = """
            DELETE FROM movimientos_contables
            WHERE negocio_id = %s AND (
                (origen_tipo = 'pedido' AND origen_id = %s)
                OR (origen_tipo IS NOT NULL AND LOWER(origen_id) = LOWER(%s))
                OR (LOWER(numero_documento) IN %s)
            )
        """
        params_del_mc = [negocio_id, pedido_id_str, origen_id_str, tuple(doc_codes)]
        if prov_id_val:
            sql_del_mc += " AND (tercero_id = %s OR tercero_id IS NULL)"
            params_del_mc.append(prov_id_val)
        cur_mc = conn.execute(sql_del_mc, tuple(params_del_mc))
        deleted_contables = cur_mc.rowcount
        deleted_comprobantes = 0
            
        # Action handler: 'anular' (default) vs 'eliminar'
        accion = _txt(data.get('accion') or 'anular').lower()
        pedido_eliminado = False
        pedido_anulado = False
        consecutivo_liberado = False
        
        # Unified consecutive release logic (runs for both orders and flat documents)
        if row_td and accion == 'eliminar':
            # Extract pure numeric consecutive from the document string
            def extraer_consecutivo_num(n_str):
                if not n_str:
                    return None
                n_str = str(n_str).strip()
                if '-' in n_str:
                    n_str = n_str.split('-')[-1].strip()
                try:
                    return int(n_str)
                except ValueError:
                    return None
            
            doc_num_int = extraer_consecutivo_num(num_doc)
            if doc_num_int is not None:
                # Retrieve current sequence value for this document type
                td_curr = conn.execute("SELECT id, consecutivo FROM tipos_documento_negocio WHERE id = %s", (row_td['id'],)).fetchone()
                # Rollback sequence ONLY if it is exactly the one being deleted (no newer documents exist)
                if td_curr and td_curr['consecutivo'] == doc_num_int:
                    new_con = max(0, td_curr['consecutivo'] - 1)
                    conn.execute("UPDATE tipos_documento_negocio SET consecutivo = %s WHERE id = %s", (new_con, td_curr['id']))
                    consecutivo_liberado = True
                    
        if pedido_row:
            if accion == 'eliminar':
                # Delete completely from orders tables
                conn.execute("DELETE FROM pedido_items WHERE pedido_id = %s", (pedido_row['id'],))
                conn.execute("DELETE FROM pedido_pagos WHERE pedido_id = %s", (pedido_row['id'],))
                conn.execute("DELETE FROM pedidos WHERE id = %s", (pedido_row['id'],))
                pedido_eliminado = True
            else:
                # Void sales order
                conn.execute("UPDATE pedidos SET estado = 'anulado' WHERE id = %s", (pedido_row['id'],))
                pedido_anulado = True
                
        # Recosteo: Recalculate stock and average cost for all affected products
        for prod_id in prod_ids:
            _recostear_producto(conn, negocio_id, prod_id)

        # Acta inmutable de la anulacion (puro registro, sin kardex)
        _uid = session.get('usuario_id')
        _unom = session.get('nombre') or session.get('nombre_usuario')
        _nota = f"Anulacion {tipo_doc} {num_doc}: {deleted_inventario} movs MI + {deleted_contables} MC eliminados"
        if pedido_anulado:
            _nota += " (pedido anulado)"
        if pedido_eliminado:
            _nota += " (pedido eliminado)"
        for _pid in prod_ids:
            _d = conn.execute("SELECT COALESCE(SUM(stock),0) AS s, COALESCE(SUM(valor_existencia),0) AS v FROM saldos_inventario WHERE negocio_id=%s AND producto_id=%s", (negocio_id, _pid)).fetchone()
            _st_d = float(_d['s'] or 0)
            _costo_d = float(_d['v'] or 0) / _st_d if _st_d > 0 else 0.0
            _st_a, _pnom = snap_antes.get(_pid, (0.0, f"Producto #{_pid}"))
            _registrar_acta_anulacion(conn, negocio_id, _pid, _pnom, _st_a, _st_d, _costo_d, tipo_doc, num_doc, _uid, _unom, _nota)
        conn.commit()
        return jsonify({
            'ok': True,
            'deleted_inventario': deleted_inventario,
            'deleted_contables': deleted_contables,
            'deleted_comprobantes': deleted_comprobantes,
            'pedido_anulado': pedido_anulado,
            'pedido_eliminado': pedido_eliminado,
            'consecutivo_liberado': consecutivo_liberado
        })
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/mantenimiento/modificar-documento', methods=['POST'])
def api_modificar_documento_mantenimiento(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    
    data = request.get_json() or {}
    tipo_doc = _txt(data.get('tipo_documento'))
    num_doc = _txt(data.get('documento_numero'))
    nueva_fecha_raw = _txt(data.get('nueva_fecha'))
    nuevo_tercero_id = _int_o_none(data.get('nuevo_tercero_id'))
    
    if not num_doc:
        return jsonify({'ok': False, 'error': 'documento_numero requerido'}), 400
    if not nueva_fecha_raw and not nuevo_tercero_id:
        return jsonify({'ok': False, 'error': 'Debe especificar nueva_fecha o nuevo_tercero_id'}), 400
    
    nueva_fecha = None
    if nueva_fecha_raw:
        try:
            nueva_fecha = date.fromisoformat(nueva_fecha_raw[:10])
        except ValueError:
            return jsonify({'ok': False, 'error': 'Fecha invalida'}), 400
        if nueva_fecha > _hoy_bogota():
            return jsonify({'ok': False, 'error': f'La fecha no puede ser futura respecto a hoy ({_hoy_bogota()})'}), 400

    conn = get_db_connection()
    try:
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
            
        doc_codes = resolver_variantes_numero(num_doc)
        if tipo_doc:
            doc_codes.extend([f"{tipo_doc}-{num_doc}", f"{tipo_doc}{num_doc}"])
        doc_codes = list(set([d.lower() for d in doc_codes]))

        detalle_mant = []

        if nuevo_tercero_id:
            tercero_row = conn.execute("SELECT id, nombre FROM terceros WHERE id = %s", (nuevo_tercero_id,)).fetchone()
            if not tercero_row:
                return jsonify({'ok': False, 'error': 'El tercero especificado no existe'}), 404
            
            conn.execute("""
                UPDATE movimientos_inventario
                SET proveedor_id = %s
                WHERE negocio_id = %s AND (
                    LOWER(documento_numero) IN %s
                    OR (numero_documento IS NOT NULL AND LOWER(numero_documento) IN %s)
                )
            """, (nuevo_tercero_id, negocio_id, tuple(doc_codes), tuple(doc_codes)))

            conn.execute("""
                UPDATE movimientos_contables
                SET tercero_id = %s
                WHERE negocio_id = %s AND (
                    LOWER(documento_numero) IN %s
                    OR (numero_documento IS NOT NULL AND LOWER(numero_documento) IN %s)
                )
            """, (nuevo_tercero_id, negocio_id, tuple(doc_codes), tuple(doc_codes)))

            conn.execute("""
                UPDATE pedidos
                SET cliente_id = %s, id_tercero = %s
                WHERE negocio_id = %s AND (
                    LOWER(numero_documento) IN %s
                )
            """, (nuevo_tercero_id, nuevo_tercero_id, negocio_id, tuple(doc_codes)))

        if nueva_fecha:
            movs = conn.execute("""
                SELECT id, producto_id, documento_fecha, created_at
                FROM movimientos_inventario
                WHERE negocio_id = %s AND (
                    LOWER(documento_numero) IN %s
                    OR (numero_documento IS NOT NULL AND LOWER(numero_documento) IN %s)
                )
            """, (negocio_id, tuple(doc_codes), tuple(doc_codes))).fetchall()
            tiene_inventario = len(movs) > 0

            try:
                _mv = _mover_fecha_documento(conn, negocio_id, None, tipo_doc, num_doc,
                                             nueva_fecha, None, rows_mi=movs, variantes_mc=tuple(doc_codes))
            except ValueError as exc:
                return jsonify({'ok': False, 'error': str(exc)}), 400

            conn.execute("""
                UPDATE comprobantes_diario
                SET fecha = %s
                WHERE negocio_id = %s AND (
                    LOWER(numero) IN %s
                    OR (documento_fisico IS NOT NULL AND LOWER(documento_fisico) IN %s)
                )
            """, (nueva_fecha, negocio_id, tuple(doc_codes), tuple(doc_codes)))

            # MC lo mueve el motor (con created_at + veredicto)

            conn.execute("""
                UPDATE pedidos
                SET fecha = %s
                WHERE negocio_id = %s AND (
                    LOWER(numero_documento) IN %s
                )
            """, (nueva_fecha, negocio_id, tuple(doc_codes)))

            if tiene_inventario:
                detalle_mant = _recostear_productos_detalle(conn, negocio_id, sorted({m['producto_id'] for m in movs}))

        conn.commit()
        return jsonify({'ok': True, 'mensaje': 'Documento modificado y propagado con exito',
                            'productos_recosteados': len(detalle_mant), 'productos_detalle': detalle_mant})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/admin/inventario/<int:negocio_id>')
@bp.route('/admin/inventario/<int:negocio_id>/<tab_name>')
@bp.route('/inventario/<int:negocio_id>')
@bp.route('/inventario/<int:negocio_id>/<tab_name>')
def admin_inventario(negocio_id, tab_name=None):
    conn = get_db_connection()
    try:
        _rslug = conn.execute(
            "SELECT slug FROM restaurantes WHERE tercero_id = %s LIMIT 1",
            (negocio_id,)).fetchone()
        _slug = _rslug['slug'] if _rslug else None
        if not _slug:
            _tslug = conn.execute(
                "SELECT slug FROM tiendas WHERE tercero_id = %s LIMIT 1",
                (negocio_id,)).fetchone()
            _slug = _tslug['slug'] if _tslug else None
        if (tab_name or '').lower() == 'kardex':
            if not _slug:
                return "Negocio no encontrado", 404
            _qs = ('?' + request.query_string.decode('utf-8')) if request.query_string else ''
            return redirect(f'https://{_slug}.tuc-tuc.co/kardex{_qs}')
        tab_pedido = (tab_name or request.args.get('tab', '')).lower()
        if tab_pedido in ('ventas_costos', 'ventas-costos'):
            return redirect(f'/ventas-costos/{negocio_id}')
        if tab_pedido in ('ventas_clientes', 'ventas-clientes'):
            return redirect(f'/ventas-clientes/{negocio_id}')
        if tab_pedido in ('entradas', 'entrada'):
            return redirect(f'/entradas/{negocio_id}')
        if tab_pedido in ('produccion', 'producción'):
            return redirect(f'/produccion/{negocio_id}')
        if tab_pedido in ('desembolsos', 'gastos', 'tesoreria', 'tesorería'):
            return redirect(f'/tesoreria/{negocio_id}')
        if tab_pedido in ('productos', 'catalogo', 'catalogo-productos', 'catalogo_productos', 'catalogo-de-productos'):
            return redirect(f'/catalogo-productos/{negocio_id}')
        if 'usuario_id' not in session:
            return redirect(url_for('auth.admin_login'))
        _crear_tablas(conn)
        contexto = _contexto_negocio(conn, negocio_id)
        if not contexto:
            return "Negocio no encontrado", 404
        try:
            from .core import _sesion_tiene_pantalla as _grant_pant
            _ok_grant = _grant_pant(conn, negocio_id, 'inventarios.admin_inventario')
        except Exception:
            _ok_grant = False
        if not _puede_gestionar_negocio(contexto) and not _ok_grant:
            return "No autorizado para este negocio", 403

        # Si tab_name es 'gastos', mapear a 'desembolsos'
        if tab_name == 'gastos':
            tab_name = 'desembolsos'
        elif not tab_name:
            tab_name = request.args.get('tab', '')
            if tab_name == 'gastos':
                tab_name = 'desembolsos'

        # Consultar centros de utilidad configurados
        centros_rows = conn.execute("""
            SELECT id, codigo, nombre, tipo, color_badge, imagen_url, telefono, direccion
            FROM centros_utilidad
            WHERE negocio_id = %s AND activo = TRUE
            ORDER BY id ASC
        """, (negocio_id,)).fetchall()
        
        centros = [dict(c) for c in centros_rows]
        centro_activo_id = session.get('centro_utilidad_id')
        centro_activo = None
        if centro_activo_id:
            for c in centros:
                if str(c['id']) == str(centro_activo_id):
                    centro_activo = c
                    break
        if not centro_activo and centros:
            centro_activo = centros[0]
            session['centro_utilidad_id'] = centro_activo['id']
            session['centro_utilidad_nombre'] = centro_activo['nombre']
            session['centro_utilidad_codigo'] = centro_activo['codigo']
            session['centro_utilidad_color'] = centro_activo.get('color_badge', '#10b981')

        u_id = session.get('usuario_id')
        es_desarrollo = False
        if u_id:
            u_row = conn.execute("SELECT id, rol FROM usuarios WHERE id = %s", (u_id,)).fetchone()
            if u_row:
                es_desarrollo = True

        max_centros_utilidad = _get_max_centros_negocio(conn, negocio_id)
        return render_template('inventario_admin.html',
                               negocio_id=negocio_id,
                               negocio_nombre=contexto['negocio_nombre'],
                               volver_url=contexto['volver_url'],
                               volver_label=contexto['volver_label'],
                               centros_utilidad=centros,
                               centro_activo=centro_activo,
                               max_centros_utilidad=max_centros_utilidad,
                               tab_inicial=tab_name,
                               negocio_slug=_slug,
                               es_desarrollo=es_desarrollo)
    except Exception as e:
        return f"Error: {e}", 500
    finally:
        conn.close()


@bp.route('/ventas-costos')
@bp.route('/ventas-costos/<int:negocio_id>')
def ventas_costos_standalone(negocio_id=None):
    """Vista corporativa independiente de Ventas, Costos y Margen de Contribucion."""
    if 'usuario_id' not in session and 'rol' not in session:
        return redirect(url_for('auth.admin_login'))
    
    conn = get_db_connection()
    try:
        if not negocio_id:
            negocio_activo = session.get('negocio_activo')
            if negocio_activo and isinstance(negocio_activo, dict) and negocio_activo.get('id'):
                negocio_id = negocio_activo['id']
            elif session.get('negocio_id'):
                negocio_id = session.get('negocio_id')
            else:
                n_row = conn.execute("SELECT id FROM negocios WHERE activo = TRUE ORDER BY id ASC LIMIT 1").fetchone()
                if not n_row:
                    n_row = conn.execute("SELECT id FROM terceros WHERE es_empresa = TRUE OR es_proveedor = TRUE ORDER BY id ASC LIMIT 1").fetchone()
                if n_row:
                    negocio_id = n_row['id']
                else:
                    return "No hay negocios registrados", 404

        contexto = _contexto_negocio(conn, negocio_id)
        if not contexto:
            return "Negocio no encontrado", 404
        if not _puede_gestionar_negocio(contexto):
            return "No autorizado para este negocio", 403

        centros_rows = conn.execute("""
            SELECT id, codigo, nombre, tipo, color_badge
            FROM centros_utilidad
            WHERE negocio_id = %s AND activo = TRUE
            ORDER BY id ASC
        """, (negocio_id,)).fetchall()
        centros = [dict(c) for c in centros_rows]
        
        centro_activo_id = session.get('centro_utilidad_id')
        centro_activo = None
        if centro_activo_id:
            for c in centros:
                if str(c['id']) == str(centro_activo_id):
                    centro_activo = c
                    break
        if not centro_activo and centros:
            centro_activo = centros[0]

        return render_template('ventas_costos.html',
                               negocio_id=negocio_id,
                               negocio_nombre=contexto['negocio_nombre'],
                               centros_utilidad=centros,
                               centro_activo=centro_activo,
                               volver_url='/inicio')
    except Exception as e:
        return f"Error: {e}", 500
    finally:
        conn.close()


@bp.route('/ventas-clientes')
@bp.route('/ventas-clientes/<int:negocio_id>')
def ventas_clientes_standalone(negocio_id=None):
    """Vista corporativa independiente de Ventas por Cliente y Margen."""
    if 'usuario_id' not in session and 'rol' not in session:
        return redirect(url_for('auth.admin_login'))
    
    conn = get_db_connection()
    try:
        if not negocio_id:
            negocio_activo = session.get('negocio_activo')
            if negocio_activo and isinstance(negocio_activo, dict) and negocio_activo.get('id'):
                negocio_id = negocio_activo['id']
            elif session.get('negocio_id'):
                negocio_id = session.get('negocio_id')
            else:
                n_row = conn.execute("SELECT id FROM negocios WHERE activo = TRUE ORDER BY id ASC LIMIT 1").fetchone()
                if not n_row:
                    n_row = conn.execute("SELECT id FROM terceros WHERE es_empresa = TRUE OR es_proveedor = TRUE ORDER BY id ASC LIMIT 1").fetchone()
                if n_row:
                    negocio_id = n_row['id']
                else:
                    return "No hay negocios registrados", 404

        contexto = _contexto_negocio(conn, negocio_id)
        if not contexto:
            return "Negocio no encontrado", 404
        if not _puede_gestionar_negocio(contexto):
            return "No autorizado para este negocio", 403

        centros_rows = conn.execute("""
            SELECT id, codigo, nombre, tipo, color_badge
            FROM centros_utilidad
            WHERE negocio_id = %s AND activo = TRUE
            ORDER BY id ASC
        """, (negocio_id,)).fetchall()
        centros = [dict(c) for c in centros_rows]
        
        centro_activo_id = session.get('centro_utilidad_id')
        centro_activo = None
        if centro_activo_id:
            for c in centros:
                if str(c['id']) == str(centro_activo_id):
                    centro_activo = c
                    break
        if not centro_activo and centros:
            centro_activo = centros[0]

        return render_template('ventas_clientes.html',
                               negocio_id=negocio_id,
                               negocio_nombre=contexto['negocio_nombre'],
                               centros_utilidad=centros,
                               centro_activo=centro_activo,
                               volver_url='/inicio')
    except Exception as e:
        return f"Error: {e}", 500
    finally:
        conn.close()


@bp.route('/tarjeta')
@bp.route('/tarjeta/<int:producto_id>')
@bp.route('/tarjeta/<int:negocio_id>/<int:producto_id>')
def tarjeta_standalone(producto_id=None, negocio_id=None):
    """Ficha unica de Tarjeta Estandar (receta) por producto."""
    if 'usuario_id' not in session and 'rol' not in session:
        return redirect(url_for('auth.admin_login'))

    conn = get_db_connection()
    try:
        prod_row = None
        if producto_id:
            prod_row = conn.execute(
                "SELECT id, nombre, negocio_id FROM productos WHERE id = %s", (producto_id,)
            ).fetchone()
            if not prod_row:
                return "Producto no encontrado", 404
        if not negocio_id:
            negocio_id = (request.args.get('negocio_id', type=int)
                          or (prod_row['negocio_id'] if prod_row else None)
                          or session.get('negocio_id'))
            if not negocio_id:
                negocio_activo = session.get('negocio_activo')
                if negocio_activo and isinstance(negocio_activo, dict) and negocio_activo.get('id'):
                    negocio_id = negocio_activo['id']
        if not negocio_id:
            return "Negocio no encontrado", 404
        contexto = _contexto_negocio(conn, negocio_id)
        if not contexto:
            return "Negocio no encontrado", 404
        if not _puede_gestionar_negocio(contexto):
            return "No autorizado para este negocio", 403
        return render_template('tarjeta.html',
                               negocio_id=negocio_id,
                               negocio_nombre=contexto['negocio_nombre'],
                               producto_id=prod_row['id'] if prod_row else None,
                               producto_nombre=prod_row['nombre'] if prod_row else '',
                               volver_url='/inicio')
    except Exception as e:
        return f"Error: {e}", 500
    finally:
        conn.close()


@bp.route('/entradas')
@bp.route('/entradas/<int:negocio_id>')
def entradas_standalone(negocio_id=None):
    """Vista corporativa independiente de Entradas de Inventario y Compras."""
    if 'usuario_id' not in session and 'rol' not in session:
        return redirect(url_for('auth.admin_login'))
    
    conn = get_db_connection()
    try:
        if not negocio_id:
            negocio_activo = session.get('negocio_activo')
            if negocio_activo and isinstance(negocio_activo, dict) and negocio_activo.get('id'):
                negocio_id = negocio_activo['id']
            elif session.get('negocio_id'):
                negocio_id = session.get('negocio_id')
            else:
                n_row = conn.execute("SELECT id FROM negocios WHERE activo = TRUE ORDER BY id ASC LIMIT 1").fetchone()
                if not n_row:
                    n_row = conn.execute("SELECT id FROM terceros WHERE es_empresa = TRUE OR es_proveedor = TRUE ORDER BY id ASC LIMIT 1").fetchone()
                if n_row:
                    negocio_id = n_row['id']
                else:
                    return "No hay negocios registrados", 404

        contexto = _contexto_negocio(conn, negocio_id)
        if not contexto:
            return "Negocio no encontrado", 404
        if not _puede_gestionar_negocio(contexto):
            return "No autorizado para este negocio", 403

        centros_rows = conn.execute("""
            SELECT id, codigo, nombre, tipo, color_badge, imagen_url, telefono, direccion
            FROM centros_utilidad
            WHERE negocio_id = %s AND activo = TRUE
            ORDER BY id ASC
        """, (negocio_id,)).fetchall()
        centros = [dict(c) for c in centros_rows]
        
        centro_activo_id = session.get('centro_utilidad_id')
        centro_activo = None
        if centro_activo_id:
            for c in centros:
                if str(c['id']) == str(centro_activo_id):
                    centro_activo = c
                    break
        if not centro_activo and centros:
            centro_activo = centros[0]

        _slug = contexto.get('slug') or session.get('negocio_slug') or ''

        # Consultar tipos de documentos de entrada activos para renderizado inmediato
        tipos_doc_rows = conn.execute("""
            SELECT id, codigo, nombre, activo, consecutivo, numero_inicio, predeterminado, mueve_inventario, tipo_movimiento, es_interno
            FROM tipos_documento_negocio
            WHERE negocio_id = %s AND activo = TRUE AND mueve_inventario = TRUE AND tipo_movimiento = 'entrada'
            ORDER BY predeterminado DESC, nombre ASC
        """, (negocio_id,)).fetchall()
        tipos_doc = [dict(t) for t in tipos_doc_rows]

        return render_template('entradas.html',
                               negocio_id=negocio_id,
                               negocio_nombre=contexto['negocio_nombre'],
                               centros_utilidad=centros,
                               centro_activo=centro_activo,
                               tipos_documento=tipos_doc,
                               negocio_slug=_slug,
                               volver_url='/inicio')
    except Exception as e:
        return f"Error: {e}", 500
    finally:
        conn.close()


@bp.route('/produccion')
@bp.route('/produccion/<int:negocio_id>')
def produccion_standalone(negocio_id=None):
    """Vista corporativa independiente de Órdenes y Registro de Producción."""
    if 'usuario_id' not in session and 'rol' not in session:
        return redirect(url_for('auth.admin_login'))
    
    conn = get_db_connection()
    try:
        if not negocio_id:
            negocio_activo = session.get('negocio_activo')
            if negocio_activo and isinstance(negocio_activo, dict) and negocio_activo.get('id'):
                negocio_id = negocio_activo['id']
            elif session.get('negocio_id'):
                negocio_id = session.get('negocio_id')
            else:
                n_row = conn.execute("SELECT id FROM negocios WHERE activo = TRUE ORDER BY id ASC LIMIT 1").fetchone()
                if not n_row:
                    n_row = conn.execute("SELECT id FROM terceros WHERE es_empresa = TRUE OR es_proveedor = TRUE ORDER BY id ASC LIMIT 1").fetchone()
                if n_row:
                    negocio_id = n_row['id']
                else:
                    return "No hay negocios registrados", 404

        contexto = _contexto_negocio(conn, negocio_id)
        if not contexto:
            return "Negocio no encontrado", 404
        if not _puede_gestionar_negocio(contexto):
            return "No autorizado para este negocio", 403

        centros_rows = conn.execute("""
            SELECT id, codigo, nombre, tipo, color_badge, imagen_url, telefono, direccion
            FROM centros_utilidad
            WHERE negocio_id = %s AND activo = TRUE
            ORDER BY id ASC
        """, (negocio_id,)).fetchall()
        centros = [dict(c) for c in centros_rows]
        
        centro_activo_id = session.get('centro_utilidad_id')
        centro_activo = None
        if centro_activo_id:
            for c in centros:
                if str(c['id']) == str(centro_activo_id):
                    centro_activo = c
                    break
        if not centro_activo and centros:
            centro_activo = centros[0]

        _slug = contexto.get('slug') or session.get('negocio_slug') or ''

        return render_template('produccion.html',
                               negocio_id=negocio_id,
                               negocio_nombre=contexto['negocio_nombre'],
                               centros_utilidad=centros,
                               centro_activo=centro_activo,
                               negocio_slug=_slug,
                               volver_url='/inicio')
    except Exception as e:
        return f"Error: {e}", 500
    finally:
        conn.close()



@bp.route('/catalogo-productos')
@bp.route('/catalogo-productos/<int:negocio_id>')
@bp.route('/productos')
@bp.route('/productos/<int:negocio_id>')
def catalogo_productos_standalone(negocio_id=None):
    """Vista corporativa independiente de Catálogo de Productos e Insumos."""
    if 'usuario_id' not in session and 'rol' not in session:
        return redirect(url_for('auth.admin_login'))
    
    conn = get_db_connection()
    try:
        if not negocio_id:
            negocio_activo = session.get('negocio_activo')
            if negocio_activo and isinstance(negocio_activo, dict) and negocio_activo.get('id'):
                negocio_id = negocio_activo['id']
            elif session.get('negocio_id'):
                negocio_id = session.get('negocio_id')
            else:
                n_row = conn.execute("SELECT id FROM negocios WHERE activo = TRUE ORDER BY id ASC LIMIT 1").fetchone()
                if not n_row:
                    n_row = conn.execute("SELECT id FROM terceros WHERE es_empresa = TRUE OR es_proveedor = TRUE ORDER BY id ASC LIMIT 1").fetchone()
                if n_row:
                    negocio_id = n_row['id']
                else:
                    return "No hay negocios registrados", 404

        contexto = _contexto_negocio(conn, negocio_id)
        if not contexto:
            return "Negocio no encontrado", 404
        if not _puede_gestionar_negocio(contexto):
            return "No autorizado para este negocio", 403

        centros_rows = conn.execute("""
            SELECT id, codigo, nombre, tipo, color_badge
            FROM centros_utilidad
            WHERE negocio_id = %s AND activo = TRUE
            ORDER BY id ASC
        """, (negocio_id,)).fetchall()
        centros = [dict(c) for c in centros_rows]
        
        centro_activo_id = session.get('centro_utilidad_id')
        centro_activo = None
        if centro_activo_id:
            for c in centros:
                if str(c['id']) == str(centro_activo_id):
                    centro_activo = c
                    break
        if not centro_activo and centros:
            centro_activo = centros[0]

        _slug = contexto.get('slug') or session.get('negocio_slug') or ''

        return render_template('catalogo_productos.html',
                               negocio_id=negocio_id,
                               negocio_nombre=contexto['negocio_nombre'],
                               centros_utilidad=centros,
                               centro_activo=centro_activo,
                               negocio_slug=_slug,
                               volver_url='/inicio')
    except Exception as e:
        return f"Error: {e}", 500
    finally:
        conn.close()

@bp.route('/kardex')
def kardex_standalone():
    if 'usuario_id' not in session:
        return redirect('/entrar')
    from ..dominios_negocio import resolver_negocio_por_host
    neg = resolver_negocio_por_host(request.host)
    if not neg or not neg.get('slug'):
        return "Abre el Kardex desde el subdominio del negocio", 404
    slug = neg['slug']
    conn = get_db_connection()
    try:
        row = conn.execute(
            "SELECT tercero_id FROM tiendas WHERE slug = %s AND activo = TRUE LIMIT 1",
            (slug,)).fetchone()
        if not row:
            row = conn.execute(
                "SELECT tercero_id FROM restaurantes WHERE slug = %s AND activo = TRUE LIMIT 1",
                (slug,)).fetchone()
        if not row:
            return "Negocio no encontrado", 404
        negocio_id = row['tercero_id']
        _crear_tablas(conn)
        contexto = _contexto_negocio(conn, negocio_id)
        if not contexto:
            return "Negocio no encontrado", 404
        if not _puede_gestionar_negocio(contexto):
            return "No autorizado para este negocio", 403
        centros_rows = conn.execute("""
            SELECT id, codigo, nombre, tipo, color_badge, imagen_url, telefono, direccion
            FROM centros_utilidad
            WHERE negocio_id = %s AND activo = TRUE
            ORDER BY id ASC
        """, (negocio_id,)).fetchall()
        centros = [dict(c) for c in centros_rows]
        centro_activo_id = session.get('centro_utilidad_id')
        centro_activo = None
        if centro_activo_id:
            for c in centros:
                if str(c['id']) == str(centro_activo_id):
                    centro_activo = c
                    break
        if not centro_activo and centros:
            centro_activo = centros[0]
            session['centro_utilidad_id'] = centro_activo['id']
            session['centro_utilidad_nombre'] = centro_activo['nombre']
            session['centro_utilidad_codigo'] = centro_activo['codigo']
            session['centro_utilidad_color'] = centro_activo.get('color_badge', '#10b981')
        return render_template('kardex.html',
                               negocio_id=negocio_id,
                               negocio_nombre=contexto['negocio_nombre'],
                               nombre=session.get('nombre', ''),
                               centros_utilidad=centros,
                               centro_activo=centro_activo)
    finally:
        conn.close()


@bp.route('/admin/mantenimiento/<int:negocio_id>')
def admin_negocio_mantenimiento(negocio_id):
    if 'usuario_id' not in session:
        return redirect(url_for('auth.admin_login'))
    conn = get_db_connection()
    try:
        contexto = _contexto_negocio(conn, negocio_id)
        if not contexto:
            return "Negocio no encontrado", 404
        if not _puede_gestionar_negocio(contexto):
            return "No autorizado para este negocio", 403
        return render_template('mantenimiento_admin.html',
                               negocio_id=negocio_id,
                               negocio_nombre=contexto['negocio_nombre'],
                               volver_url=contexto['volver_url'],
                               volver_label=contexto['volver_label'])
    except Exception as e:
        return f"Error: {e}", 500
    finally:
        conn.close()


@bp.route('/auditor-documentos')
@bp.route('/auditor-documentos/<int:negocio_id>')
def auditor_documentos_standalone(negocio_id=None):
    """Vista corporativa independiente de Auditoria de Documentos."""
    if 'usuario_id' not in session and 'rol' not in session:
        return redirect(url_for('auth.admin_login'))
    
    conn = get_db_connection()
    try:
        if not negocio_id:
            negocio_activo = session.get('negocio_activo')
            if negocio_activo and isinstance(negocio_activo, dict) and negocio_activo.get('id'):
                negocio_id = negocio_activo['id']
            elif session.get('negocio_id'):
                negocio_id = session.get('negocio_id')
            else:
                n_row = conn.execute("SELECT id FROM negocios WHERE activo = TRUE ORDER BY id ASC LIMIT 1").fetchone()
                if not n_row:
                    n_row = conn.execute("SELECT id FROM terceros WHERE es_empresa = TRUE OR es_proveedor = TRUE ORDER BY id ASC LIMIT 1").fetchone()
                if n_row:
                    negocio_id = n_row['id']
                else:
                    return "No hay negocios registrados", 404

        contexto = _contexto_negocio(conn, negocio_id)
        if not contexto:
            return "Negocio no encontrado", 404
        if not _puede_gestionar_negocio(contexto):
            return "No autorizado para este negocio", 403

        centros_rows = conn.execute("""
            SELECT id, codigo, nombre, tipo, color_badge, imagen_url, telefono, direccion
            FROM centros_utilidad
            WHERE negocio_id = %s AND activo = TRUE
            ORDER BY id ASC
        """, (negocio_id,)).fetchall()
        centros = [dict(c) for c in centros_rows]
        
        centro_activo_id = session.get('centro_utilidad_id')
        centro_activo = None
        if centro_activo_id:
            for c in centros:
                if str(c['id']) == str(centro_activo_id):
                    centro_activo = c
                    break
        if not centro_activo and centros:
            centro_activo = centros[0]

        return render_template('auditor_documentos.html',
                               negocio_id=negocio_id,
                               negocio_nombre=contexto['negocio_nombre'],
                               volver_url=contexto['volver_url'],
                               volver_label=contexto['volver_label'],
                               centros_utilidad=centros,
                               centro_activo=centro_activo)
    except Exception as e:
        return f"Error: {e}", 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/mantenimiento/unificar-terceros', methods=['POST'])
def api_unificar_terceros(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    
    conn = get_db_connection()
    try:
        contexto = _contexto_negocio(conn, negocio_id)
        if not contexto or not _puede_gestionar_negocio(contexto):
            return jsonify({'ok': False, 'error': 'No autorizado'}), 403
            
        data = request.get_json() or {}
        principal_id = _int_o_none(data.get('principal_id'))
        sobrantes_ids = data.get('sobrantes_ids', [])
        
        # Clean and validate IDs
        sobrantes_ids = [int(x) for x in sobrantes_ids if _int_o_none(x) is not None]
        
        if not principal_id:
            return jsonify({'ok': False, 'error': 'Debe seleccionar el tercero principal'}), 400
        if not sobrantes_ids:
            return jsonify({'ok': False, 'error': 'Debe seleccionar al menos un tercero sobrante'}), 400
        if principal_id in sobrantes_ids:
            return jsonify({'ok': False, 'error': 'El tercero principal no puede estar en la lista de sobrantes'}), 400
            
        # Verify principal exists
        p_row = conn.execute("SELECT id, nombre, telefono FROM terceros WHERE id = %s", (principal_id,)).fetchone()
        if not p_row:
            conn.close()
            return jsonify({'ok': False, 'error': 'El tercero principal no existe'}), 400
            
        # Verify sobrantes exist
        placeholders = ', '.join(['%s'] * len(sobrantes_ids))
        s_rows = conn.execute(f"SELECT id, nombre, telefono, tipo_tercero FROM terceros WHERE id IN ({placeholders})", tuple(sobrantes_ids)).fetchall()
        if len(s_rows) != len(sobrantes_ids):
            conn.close()
            return jsonify({'ok': False, 'error': 'Uno o más terceros sobrantes no existen'}), 400
            
        # Validaciones de seguridad para no eliminar terceros administradores/plenipotenciarios
        for s in s_rows:
            if s['tipo_tercero'] == 'admin':
                conn.close()
                return jsonify({
                    'ok': False, 
                    'error': f"Seguridad: No se permite eliminar al tercero '{s['nombre']}' porque es de tipo 'admin' (usuario plenipotenciario/activo del sistema). Establézcalo como el Tercero Principal si desea unificar sus duplicados."
                }), 400
            
        # Start transaction to merge
        principal_nombre = p_row['nombre']
        
        # Obtener el teléfono definido por el usuario o conservar el del principal
        telefono_definido = data.get('telefono_definido')
        if telefono_definido:
            conn.execute("UPDATE terceros SET telefono = %s WHERE id = %s", (telefono_definido, principal_id))
            principal_telefono = telefono_definido
        else:
            principal_telefono = p_row['telefono']
            # Fallback automático si no se definió y el principal no lo tiene
            if not principal_telefono:
                phone_row = conn.execute(f"SELECT telefono FROM terceros WHERE id IN ({placeholders}) AND telefono IS NOT NULL AND telefono != '' LIMIT 1", tuple(sobrantes_ids)).fetchone()
                if phone_row:
                    conn.execute("UPDATE terceros SET telefono = %s WHERE id = %s", (phone_row['telefono'], principal_id))
                    principal_telefono = phone_row['telefono']
        
        # 1. Update movimientos_inventario (both ID and name)
        conn.execute(f"""
            UPDATE movimientos_inventario 
            SET proveedor_id = %s, proveedor_nombre = %s
            WHERE proveedor_id IN ({placeholders})
        """, (principal_id, principal_nombre) + tuple(sobrantes_ids))
        
        # 2. Update cotizaciones
        conn.execute(f"""
            UPDATE cotizaciones_compras 
            SET tercero_id = %s 
            WHERE tercero_id IN ({placeholders})
        """, (principal_id,) + tuple(sobrantes_ids))
        
        # 3. Update movimientos_contables
        conn.execute(f"""
            UPDATE movimientos_contables 
            SET tercero_id = %s 
            WHERE tercero_id IN ({placeholders})
        """, (principal_id,) + tuple(sobrantes_ids))
        
        # 4. Update pedidos (clients, cajeros, names)
        conn.execute(f"""
            UPDATE pedidos 
            SET cliente_id = CASE WHEN cliente_id IN ({placeholders}) THEN %s ELSE cliente_id END,
                id_tercero = CASE WHEN id_tercero IN ({placeholders}) THEN %s ELSE id_tercero END,
                id_tercero_cajero = CASE WHEN id_tercero_cajero IN ({placeholders}) THEN %s ELSE id_tercero_cajero END,
                nombre_cliente = CASE WHEN (cliente_id IN ({placeholders}) OR id_tercero IN ({placeholders})) THEN %s ELSE nombre_cliente END
        """, tuple(sobrantes_ids) + (principal_id,) + 
             tuple(sobrantes_ids) + (principal_id,) + 
             tuple(sobrantes_ids) + (principal_id,) + 
             tuple(sobrantes_ids) + tuple(sobrantes_ids) + (principal_nombre,))
        
        # 5. Update saldo_por_documentos
        conn.execute(f"""
            UPDATE saldo_por_documentos 
            SET tercero_id = %s 
            WHERE tercero_id IN ({placeholders})
        """, (principal_id,) + tuple(sobrantes_ids))
        
        # 6. Update contactos
        conn.execute(f"""
            UPDATE contactos 
            SET tercero_id = %s 
            WHERE tercero_id IN ({placeholders})
        """, (principal_id,) + tuple(sobrantes_ids))
        
        # 7. Update terceros_direcciones
        conn.execute(f"""
            UPDATE terceros_direcciones 
            SET tercero_id = %s 
            WHERE tercero_id IN ({placeholders})
        """, (principal_id,) + tuple(sobrantes_ids))

        # 8. Update other tables that might refer to third parties
        for tbl in ['colaboradores_entrega', 'config_negocio', 'restaurantes', 'tiendas', 'tienda_cajeros', 'rockola_biblioteca', 'rockola_cola', 'solicitudes_transporte']:
            conn.execute(f"""
                UPDATE {tbl} 
                SET tercero_id = %s 
                WHERE tercero_id IN ({placeholders})
            """, (principal_id,) + tuple(sobrantes_ids))
            
        # 8b. Unificar y registrar todos los teléfonos únicos en terceros_telefonos
        # Mapear los registros de terceros_telefonos de los sobrantes hacia el principal
        conn.execute(f"""
            UPDATE terceros_telefonos 
            SET tercero_id = %s 
            WHERE tercero_id IN ({placeholders})
        """, (principal_id,) + tuple(sobrantes_ids))
        
        # Registrar números alternativos únicos detectados
        todos_los_telefonos = set()
        if principal_telefono:
            todos_los_telefonos.add(principal_telefono.strip())
        if p_row.get('telefono'):
            todos_los_telefonos.add(p_row['telefono'].strip())
        for s in s_rows:
            if s.get('telefono'):
                todos_los_telefonos.add(s['telefono'].strip())
                
        for tel in todos_los_telefonos:
            if tel:
                existe = conn.execute("SELECT 1 FROM terceros_telefonos WHERE tercero_id = %s AND telefono = %s", (principal_id, tel)).fetchone()
                if not existe:
                    conn.execute("INSERT INTO terceros_telefonos (tercero_id, telefono) VALUES (%s, %s)", (principal_id, tel))
            
        # 9. Delete duplicates from terceros
        conn.execute(f"""
            DELETE FROM terceros 
            WHERE id IN ({placeholders})
        """, tuple(sobrantes_ids))
        
        conn.commit()
        return jsonify({'ok': True, 'mensaje': f'Se han unificado {len(sobrantes_ids)} terceros en "{p_row["nombre"]}"'})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/documento/consultar')
def api_consultar_documento_existente(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
        
    tipo_doc = request.args.get('tipo_documento', '').strip()
    num_doc = request.args.get('documento_numero', '').strip()
    proveedor_id = _int_o_none(request.args.get('proveedor_id'))
    proveedor_nombre = request.args.get('proveedor_nombre', '').strip()
    
    if not tipo_doc or not num_doc:
        return jsonify({'ok': False, 'error': 'Tipo y número de documento requeridos'}), 400
        
    conn = get_db_connection()
    try:
        tipo_doc_id = _int_o_none(tipo_doc)
        if not tipo_doc_id and tipo_doc:
            td_row = conn.execute("""
                SELECT id FROM tipos_documento_negocio
                WHERE negocio_id = %s AND (UPPER(nombre) = %s OR UPPER(codigo) = %s)
                LIMIT 1
            """, (negocio_id, tipo_doc.upper(), tipo_doc.upper())).fetchone()
            if td_row:
                tipo_doc_id = td_row['id']

        # Alternativas de tipos de documentos heredados (legacy)
        tipo_names = [tipo_doc.lower()]
        if tipo_doc_id == 1:
            tipo_names.extend(['factura de proveedor', 'factura proveedor', 'factura'])
        elif tipo_doc_id == 3:
            tipo_names.extend(['ajuste de inventario', 'ajuste entrada', 'ajuste'])

        # Resolver todas las variantes posibles del número de documento
        num_variants = resolver_variantes_numero(num_doc)

        # Check if there is any movement with this key
        query_base = """
SELECT m.id, m.producto_id, m.nombre_producto, m.cantidad, m.valor_unitario, m.valor_total, m.iva_pct, m.notas,
       m.presentacion_id, p_pres.nombre AS presentacion_nombre, p_pres.equivalencia AS presentacion_equivalencia,
       m.bodega, m.metodo_pago, m.proveedor_id, COALESCE(t.nombre, m.proveedor_nombre) AS proveedor_nombre,
       m.tipo_documento_id, m.tipo_documento, m.documento_fecha, m.created_at
FROM movimientos_inventario m
LEFT JOIN presentaciones p_pres ON p_pres.id = m.presentacion_id
LEFT JOIN terceros t ON t.id = m.proveedor_id
WHERE m.negocio_id = %s AND m.tipo = 'entrada'
AND (
    (m.tipo_documento_id IS NOT NULL AND m.tipo_documento_id = %s)
    OR (LOWER(COALESCE(m.tipo_documento, '')) IN %s)
    OR %s IS NULL
)
AND (LOWER(m.documento_numero) IN %s OR LOWER(COALESCE(m.numero_documento, '')) IN %s)
"""
        params = [negocio_id, tipo_doc_id, tuple(tipo_names), tipo_doc_id, tuple(v.lower() for v in num_variants), tuple(v.lower() for v in num_variants)]

        if proveedor_id:
            query_base += " AND m.proveedor_id = %s"
            params.append(proveedor_id)
        elif proveedor_nombre:
            query_base += " AND LOWER(COALESCE(t.nombre, m.proveedor_nombre)) = LOWER(%s)"
            params.append(proveedor_nombre)

        query = query_base + " ORDER BY m.id"
        rows = conn.execute(query, tuple(params)).fetchall()
        if not rows:
            return jsonify({'ok': True, 'existe': False})
            
        first_row = rows[0]
        notes = first_row['notas'] or ''
        
        doc_date = None
        if first_row['documento_fecha']:
            doc_date = first_row['documento_fecha'].isoformat()
        elif first_row['created_at']:
            doc_date = first_row['created_at'].strftime('%Y-%m-%d')
            
        return jsonify({
            'ok': True,
            'existe': True,
            'notas': notes,
            'fecha': doc_date,
            'bodega': first_row['bodega'],
            'metodo_pago': first_row['metodo_pago'],
            'proveedor_id': first_row['proveedor_id'],
            'proveedor_nombre': first_row['proveedor_nombre'],
            'tipo_documento_id': first_row['tipo_documento_id'],
            'tipo_documento': first_row['tipo_documento'],
            'items': [{
                'producto_id': r['producto_id'],
                'nombre_producto': r['nombre_producto'],
                'cantidad': float(r['cantidad']),
                'valor_unitario': float(r['valor_unitario'] or 0),
                'valor_total': float(r['valor_total'] or 0),
                'iva_pct': float(r['iva_pct'] or 0),
                'notas': r['notas'],
                'presentacion_id': r['presentacion_id'],
                'presentacion_nombre': r['presentacion_nombre'] or '',
                'presentacion_equivalencia': float(r['presentacion_equivalencia'] or 1.0)
            } for r in rows]
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/tarjetas-resumen')
def api_inventario_tarjetas_resumen(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
            
        # 1. Fetch all products
        productos = conn.execute("""
            SELECT id, nombre, categoria, precio, costo AS costo_base 
            FROM productos 
            WHERE negocio_id = %s
            ORDER BY nombre
        """, (negocio_id,)).fetchall()
        
        # 2. Fetch all recipe lines for this business
        recipe_lines = conn.execute("""
            SELECT te.producto_id, te.componente_id, te.cantidad,
                   p.nombre AS componente_nombre,
                   COALESCE(s.costo_und, p.costo, 0) AS costo_und,
                   p.unidad_medida_id, p.unidad_visual_id,
                   um_base.codigo AS unidad_base_codigo,
                   um_vis.codigo AS unidad_visual_codigo,
                   COALESCE(eq.factor, 1.0) AS factor_visual
            FROM tarjeta_estandar te
            JOIN productos prod ON prod.id = te.producto_id
            JOIN productos p ON p.id = te.componente_id
            LEFT JOIN unidades_medida um_base ON um_base.id = p.unidad_medida_id
            LEFT JOIN unidades_medida um_vis ON um_vis.id = p.unidad_visual_id
            LEFT JOIN equivalencias_unidades eq ON eq.unidad_origen_id = p.unidad_medida_id AND eq.unidad_destino_id = p.unidad_visual_id
            LEFT JOIN (
                SELECT DISTINCT ON (producto_id, negocio_id) producto_id, negocio_id, costo_und
                FROM saldos_inventario
                WHERE bodega = 1
                ORDER BY producto_id, negocio_id, id DESC
            ) s ON s.producto_id = te.componente_id AND s.negocio_id = prod.negocio_id
            WHERE prod.negocio_id = %s
            ORDER BY te.id ASC
        """, (negocio_id,)).fetchall()
        
        # Group recipe lines by product_id
        recipes_by_prod = {}
        for r in recipe_lines:
            pid = r['producto_id']
            if pid not in recipes_by_prod:
                recipes_by_prod[pid] = []
            recipes_by_prod[pid].append(r)
            
        # 3. Assemble response list
        resumen = []
        for p in productos:
            pid = p['id']
            lines = recipes_by_prod.get(pid, [])
            tiene_tarjeta = len(lines) > 0
            
            costo_total = Decimal('0')
            componentes_list = []
            
            if tiene_tarjeta:
                for line in lines:
                    cant = Decimal(str(line['cantidad']))
                    costo_u = Decimal(str(line['costo_und']))
                    line_cost = cant * costo_u
                    costo_total += line_cost
                    componentes_list.append({
                        'componente_id': line['componente_id'],
                        'nombre': line['componente_nombre'],
                        'cantidad': float(cant),
                        'costo_und': float(costo_u),
                        'costo_total': float(line_cost),
                        'unidad_base': line['unidad_base_codigo'],
                        'unidad_visual': line['unidad_visual_codigo'],
                        'factor_visual': float(line['factor_visual'] or 1.0)
                    })
            else:
                costo_total = Decimal(str(p['costo_base'] or 0))
                
            precio = Decimal(str(p['precio'] or 0))
            margen_usd = precio - costo_total
            margen_pct = (margen_usd / precio * 100) if precio > 0 else Decimal('0')
            
            resumen.append({
                'id': pid,
                'nombre': p['nombre'],
                'categoria': p['categoria'],
                'precio': float(precio),
                'tiene_tarjeta': tiene_tarjeta,
                'costo_total': float(costo_total),
                'margen_usd': float(margen_usd),
                'margen_pct': float(margen_pct),
                'componentes': componentes_list
            })
            
        return jsonify({'ok': True, 'productos': resumen})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/presentaciones/buscar')
def api_presentaciones_buscar():
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    q = request.args.get('q', '').strip()
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        query_sql = """
            SELECT id, nombre, equivalencia 
            FROM presentaciones
        """
        params = []
        if q:
            try:
                val = float(q)
                query_sql += " WHERE nombre ILIKE %s OR equivalencia = %s"
                params = [f"%{q}%", val]
            except ValueError:
                query_sql += " WHERE nombre ILIKE %s"
                params = [f"%{q}%"]
        
        query_sql += " ORDER BY nombre ASC LIMIT 50"
        rows = conn.execute(query_sql, tuple(params)).fetchall()
        
        return jsonify({
            'ok': True,
            'presentaciones': [{
                'id': r['id'],
                'nombre': r['nombre'],
                'equivalencia': float(r['equivalencia'])
            } for r in rows]
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/presentaciones/crear', methods=['POST'])
def api_presentaciones_crear():
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    nombre = (data.get('nombre') or '').strip()
    try:
        equivalencia = Decimal(str(data.get('equivalencia') or 1.0))
    except Exception:
        equivalencia = Decimal('1.0')
        
    if not nombre or equivalencia <= 0:
        return jsonify({'ok': False, 'error': 'Nombre y equivalencia válidos requeridos'}), 400
        
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        existente = conn.execute("""
            SELECT id, nombre, equivalencia FROM presentaciones
            WHERE LOWER(nombre) = LOWER(%s) AND equivalencia = %s
            LIMIT 1
        """, (nombre, float(equivalencia))).fetchone()
        
        if existente:
            return jsonify({
                'ok': True,
                'presentacion': {
                    'id': existente['id'],
                    'nombre': existente['nombre'],
                    'equivalencia': float(existente['equivalencia'])
                }
            })
            
        row = conn.execute("""
            INSERT INTO presentaciones (nombre, equivalencia)
            VALUES (%s, %s)
            RETURNING id, nombre, equivalencia
        """, (nombre, float(equivalencia))).fetchone()
        conn.commit()
        
        return jsonify({
            'ok': True,
            'presentacion': {
                'id': row['id'],
                'nombre': row['nombre'],
                'equivalencia': float(row['equivalencia'])
            }
        })
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/presentaciones/todas')
def api_presentaciones_todas():
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        rows = conn.execute("""
            SELECT p.id, p.nombre, p.equivalencia, p.created_at,
                   COALESCE((SELECT COUNT(*) FROM movimientos_inventario m WHERE m.presentacion_id = p.id), 0) as uso_movimientos,
                   COALESCE((SELECT COUNT(*) FROM cotizaciones_compras c WHERE c.presentacion_id = p.id), 0) as uso_cotizaciones
            FROM presentaciones p
            ORDER BY p.nombre ASC
        """).fetchall()

        return jsonify({
            'ok': True,
            'presentaciones': [{
                'id': r['id'],
                'nombre': r['nombre'],
                'equivalencia': float(r['equivalencia']),
                'uso_movimientos': int(r['uso_movimientos']),
                'uso_cotizaciones': int(r['uso_cotizaciones']),
                'total_usos': int(r['uso_movimientos']) + int(r['uso_cotizaciones'])
            } for r in rows]
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/presentaciones/<int:pres_id>/editar', methods=['POST', 'PUT'])
def api_presentaciones_editar(pres_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    nombre = (data.get('nombre') or '').strip()
    try:
        equivalencia = Decimal(str(data.get('equivalencia') or 1.0))
    except Exception:
        equivalencia = Decimal('1.0')
    recalcular = bool(data.get('recalcular_movimientos', False))

    if not nombre or equivalencia <= 0:
        return jsonify({'ok': False, 'error': 'Nombre y equivalencia válidos requeridos'}), 400

    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        old_pres = conn.execute("SELECT id, nombre, equivalencia FROM presentaciones WHERE id = %s", (pres_id,)).fetchone()
        if not old_pres:
            return jsonify({'ok': False, 'error': 'Presentación no encontrada'}), 404

        old_equiv = Decimal(str(old_pres['equivalencia']))

        conn.execute("""
            UPDATE presentaciones
            SET nombre = %s, equivalencia = %s
            WHERE id = %s
        """, (nombre, float(equivalencia), pres_id))

        prods_recalculados = []
        if recalcular and old_equiv != equivalencia and old_equiv > 0:
            movs = conn.execute("""
                SELECT id, producto_id, cantidad, valor_total, valor_unitario
                FROM movimientos_inventario
                WHERE presentacion_id = %s AND LOWER(tipo) = 'entrada'
            """, (pres_id,)).fetchall()

            ratio = equivalencia / old_equiv
            affected_prods = set()
            for m in movs:
                affected_prods.add(m['producto_id'])
                new_cant = Decimal(str(m['cantidad'])) * ratio
                v_tot = Decimal(str(m['valor_total'] or 0))
                new_vu = (v_tot / new_cant) if new_cant > 0 else Decimal('0')
                conn.execute("""
                    UPDATE movimientos_inventario
                    SET cantidad = %s, valor_unitario = %s
                    WHERE id = %s
                """, (float(new_cant), float(new_vu), m['id']))

            for pid in affected_prods:
                p_movs = conn.execute("""
                    SELECT id, tipo, motivo, cantidad, valor_unitario, valor_total
                    FROM movimientos_inventario
                    WHERE producto_id = %s
                    ORDER BY id ASC
                """, (pid,)).fetchall()

                c_stock = Decimal('0')
                c_cost = Decimal('0')
                for pm in p_movs:
                    pm_tipo = (pm['tipo'] or '').lower()
                    pm_motivo = (pm['motivo'] or '').lower()
                    pm_cant = Decimal(str(pm['cantidad'] or 0))
                    s_ant = c_stock
                    if pm_tipo == 'entrada' or (pm_tipo == 'ajuste' and pm_motivo != 'ajuste_negativo'):
                        pm_tot = Decimal(str(pm['valor_total'] or (pm_cant * Decimal(str(pm['valor_unitario'] or 0)))))
                        pm_vu = pm_tot / pm_cant if pm_cant > 0 else Decimal('0')
                        tot_before = c_stock * c_cost
                        new_s = c_stock + pm_cant
                        c_cost = ((tot_before + pm_tot) / new_s) if new_s > 0 else pm_vu
                        c_stock = new_s
                        conn.execute("""
                            UPDATE movimientos_inventario
                            SET stock_anterior = %s, stock_nuevo = %s, costo_und = %s, valor_unitario = %s, valor_total = %s
                            WHERE id = %s
                        """, (float(s_ant), float(c_stock), float(c_cost), float(pm_vu), float(pm_tot), pm['id']))
                    else:
                        c_stock = c_stock - pm_cant
                        s_vu = c_cost
                        s_tot = pm_cant * s_vu
                        conn.execute("""
                            UPDATE movimientos_inventario
                            SET stock_anterior = %s, stock_nuevo = %s, costo_und = %s, valor_unitario = %s, valor_total = %s
                            WHERE id = %s
                        """, (float(s_ant), float(c_stock), float(c_cost), float(s_vu), float(s_tot), pm['id']))

                val_exist = c_stock * c_cost
                conn.execute("""
                    UPDATE saldos_inventario
                    SET stock = %s, costo_und = %s, valor_existencia = %s, updated_at = NOW()
                    WHERE producto_id = %s
                """, (float(c_stock), float(c_cost), float(val_exist), pid))
                conn.execute("""
                    UPDATE productos
                    SET costo = %s
                    WHERE id = %s
                """, (float(c_cost), pid))
                prods_recalculados.append(pid)

        conn.commit()
        return jsonify({
            'ok': True,
            'presentacion': {'id': pres_id, 'nombre': nombre, 'equivalencia': float(equivalencia)},
            'recalculados': len(prods_recalculados)
        })
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/presentaciones/<int:pres_id>/eliminar', methods=['POST', 'DELETE'])
def api_presentaciones_eliminar(pres_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    reemplazar_por_id = _int_o_none(data.get('reemplazar_por_id'))

    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        p = conn.execute("SELECT id, nombre FROM presentaciones WHERE id = %s", (pres_id,)).fetchone()
        if not p:
            return jsonify({'ok': False, 'error': 'Presentación no encontrada'}), 404

        if p['nombre'].lower() == 'unidad':
            return jsonify({'ok': False, 'error': 'La presentación "Unidad" base del sistema no puede eliminarse'}), 400

        uso_m = conn.execute("SELECT COUNT(*) as c FROM movimientos_inventario WHERE presentacion_id = %s", (pres_id,)).fetchone()['c']
        uso_c = conn.execute("SELECT COUNT(*) as c FROM cotizaciones_compras WHERE presentacion_id = %s", (pres_id,)).fetchone()['c']

        if (uso_m > 0 or uso_c > 0) and not reemplazar_por_id:
            return jsonify({
                'ok': False,
                'en_uso': True,
                'uso_movimientos': uso_m,
                'uso_cotizaciones': uso_c,
                'error': f'Esta presentación está en uso en {uso_m} movimientos y {uso_c} cotizaciones. Debes seleccionar otra presentación para reemplazarla o reasignarla.'
            }), 400

        if reemplazar_por_id:
            conn.execute("UPDATE movimientos_inventario SET presentacion_id = %s WHERE presentacion_id = %s", (reemplazar_por_id, pres_id))
            conn.execute("UPDATE cotizaciones_compras SET presentacion_id = %s WHERE presentacion_id = %s", (reemplazar_por_id, pres_id))

        conn.execute("DELETE FROM presentaciones WHERE id = %s", (pres_id,))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/producto/<int:producto_id>/proveedor/<int:proveedor_id>/ultima-presentacion')
def api_ultima_presentacion(negocio_id, producto_id, proveedor_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        row = conn.execute("""
            SELECT c.presentacion_id, p.nombre AS presentacion_nombre, p.equivalencia
            FROM cotizaciones_compras c
            JOIN presentaciones p ON p.id = c.presentacion_id
            WHERE c.negocio_id = %s AND c.tercero_id = %s AND c.item_id = %s
            ORDER BY c.fecha_cotizacion DESC, c.id DESC
            LIMIT 1
        """, (negocio_id, proveedor_id, producto_id)).fetchone()
        
        if row:
            return jsonify({
                'ok': True,
                'encontrada': True,
                'presentacion_id': row['presentacion_id'],
                'presentacion_nombre': row['presentacion_nombre'],
                'equivalencia': float(row['equivalencia'])
            })
            
        u_row = conn.execute("""
            SELECT id, nombre, equivalencia FROM presentaciones
            WHERE LOWER(nombre) = 'unidad' AND equivalencia = 1.0
            LIMIT 1
        """).fetchone()
        
        if u_row:
            return jsonify({
                'ok': True,
                'encontrada': False,
                'presentacion_id': u_row['id'],
                'presentacion_nombre': u_row['nombre'],
                'equivalencia': float(u_row['equivalencia'])
            })
            
        return jsonify({'ok': True, 'encontrada': False, 'presentacion_id': None, 'presentacion_nombre': 'Unidad', 'equivalencia': 1.0})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/producto/<int:producto_id>/historial-presentaciones')
@bp.route('/api/inventario/<int:negocio_id>/producto/<int:producto_id>/proveedor/<int:proveedor_id>/historial-presentaciones')
def api_historial_presentaciones(negocio_id, producto_id, proveedor_id=None):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        if not proveedor_id:
            proveedor_id = None

        # 1. Cotizaciones del proveedor para este producto (si hay proveedor)
        rows = []
        if proveedor_id:
            rows = conn.execute("""
                SELECT c.presentacion_id, p.nombre AS presentacion_nombre, p.equivalencia,
                       c.precio, c.fecha_cotizacion, c.numero_cotizacion,
                       CASE WHEN c.fecha_vencimiento >= CURRENT_DATE THEN TRUE ELSE FALSE END AS vigente
                FROM cotizaciones_compras c
                JOIN presentaciones p ON p.id = c.presentacion_id
                WHERE c.negocio_id = %s AND c.tercero_id = %s AND c.item_id = %s
                ORDER BY c.fecha_cotizacion DESC, c.id DESC
                LIMIT 8
            """, (negocio_id, proveedor_id, producto_id)).fetchall()

        # Si no hay con este proveedor, buscar cotizaciones de cualquier proveedor
        if not rows:
            rows = conn.execute("""
                SELECT c.presentacion_id, p.nombre AS presentacion_nombre, p.equivalencia,
                       c.precio, c.fecha_cotizacion, c.numero_cotizacion,
                       CASE WHEN c.fecha_vencimiento >= CURRENT_DATE THEN TRUE ELSE FALSE END AS vigente
                FROM cotizaciones_compras c
                JOIN presentaciones p ON p.id = c.presentacion_id
                WHERE c.negocio_id = %s AND c.item_id = %s
                ORDER BY c.fecha_cotizacion DESC, c.id DESC
                LIMIT 8
            """, (negocio_id, producto_id)).fetchall()

        # Si aún no hay cotizaciones, buscar presentaciones activas del producto
        if not rows:
            rows = conn.execute("""
                SELECT p.id AS presentacion_id, p.nombre AS presentacion_nombre, p.equivalencia,
                       NULL AS precio, NULL AS fecha_cotizacion, NULL AS numero_cotizacion,
                       FALSE AS vigente
                FROM presentaciones p
                WHERE p.negocio_id = %s AND p.producto_id = %s AND p.activo = TRUE
                ORDER BY p.id ASC
            """, (negocio_id, producto_id)).fetchall()

        # Si aún no hay presentaciones, usar la unidad base
        if not rows:
            rows = [{
                'presentacion_id': None,
                'presentacion_nombre': 'Unidad',
                'equivalencia': 1.0,
                'precio': None,
                'fecha_cotizacion': None,
                'numero_cotizacion': None,
                'vigente': False
            }]

        # 2. Movimientos de entrada GLOBALES del producto para determinar volumen habitual y crecimiento
        # Indiferente del proveedor (el negocio puede estar comprando el ítem en mayores cantidades a otros proveedores)
        mov_rows_global = conn.execute("""
            SELECT m.cantidad, m.valor_unitario, m.valor_total, m.presentacion_id, m.created_at, m.proveedor_id
            FROM movimientos_inventario m
            WHERE m.negocio_id = %s AND m.producto_id = %s AND m.tipo = 'entrada'
            ORDER BY m.id DESC
            LIMIT 25
        """, (negocio_id, producto_id)).fetchall()

        # Costo de catálogo por defecto
        prod_row = conn.execute("""
            SELECT costo FROM productos WHERE id = %s AND negocio_id = %s
        """, (producto_id, negocio_id)).fetchone()
        costo_catalogo = float(prod_row['costo']) if (prod_row and prod_row['costo']) else 0.0

        historial_resultado = []
        for r in rows:
            pres_id = r['presentacion_id']
            equiv = float(r['equivalencia']) if (r['equivalencia'] and float(r['equivalencia']) > 0) else 1.0

            # Filtrar movimientos de esta presentación (o todos si no coincide la presentación)
            movs_pres = [m for m in mov_rows_global if m['presentacion_id'] == pres_id]
            if not movs_pres and mov_rows_global:
                movs_pres = mov_rows_global

            # Cantidades habituales globales del ítem (indiferente del proveedor)
            cants_emp = [round(float(m['cantidad']) / equiv, 2) for m in movs_pres if m['cantidad']]
            
            # Para precios, si hay proveedor específico, preferir compras a ese proveedor
            movs_pres_prov = [m for m in movs_pres if proveedor_id and m['proveedor_id'] == proveedor_id]
            precios_emp = [round(float(m['valor_unitario']) * equiv, 2) for m in (movs_pres_prov or movs_pres) if m['valor_unitario']]

            ultima_cant = cants_emp[0] if cants_emp else None
            # Promedio reciente de las últimas 5 compras
            cants_recientes = cants_emp[:5] if cants_emp else []
            prom_cant = round(sum(cants_recientes) / len(cants_recientes), 2) if cants_recientes else None
            max_cant = max(cants_recientes) if cants_recientes else None

            precio_ref = float(r['precio']) if r['precio'] is not None else (precios_emp[0] if precios_emp else (costo_catalogo * equiv if costo_catalogo > 0 else None))

            historial_resultado.append({
                'presentacion_id': pres_id,
                'presentacion_nombre': r['presentacion_nombre'],
                'equivalencia': equiv,
                'precio': precio_ref,
                'fecha_cotizacion': r['fecha_cotizacion'].isoformat() if r['fecha_cotizacion'] else None,
                'numero_cotizacion': r['numero_cotizacion'],
                'vigente': bool(r['vigente']),
                'ultima_cantidad': ultima_cant,
                'promedio_cantidad': prom_cant,
                'max_cantidad': max_cant
            })

        general_cants = [float(m['cantidad']) for m in mov_rows_global if m['cantidad']]
        general_costos = [float(m['valor_unitario']) for m in mov_rows_global if m['valor_unitario']]
        referencia_general = {
            'costo_base': general_costos[0] if general_costos else costo_catalogo,
            'ultima_cantidad_base': general_cants[0] if general_cants else None,
            'promedio_cantidad_base': round(sum(general_cants[:5]) / len(general_cants[:5]), 2) if general_cants else None,
            'max_cantidad_base': max(general_cants[:5]) if general_cants else None
        }

        return jsonify({
            'ok': True,
            'historial': historial_resultado,
            'referencia_general': referencia_general
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# ── COTIZACIONES DE COMPRA POR PRESENTACIÓN ───────────────────────────────────

@bp.route('/api/inventario/<int:negocio_id>/cotizaciones')
def api_cotizaciones_listar(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    conn = get_db_connection()
    try:
        buscar = (request.args.get('q') or '').strip()
        query = """
            SELECT c.id, c.numero_cotizacion, c.tercero_id, t.nombre AS proveedor_nombre,
                   t.telefono AS proveedor_telefono, c.item_id, p.nombre AS producto_nombre,
                   c.presentacion_id, pr.nombre AS presentacion_nombre, pr.equivalencia,
                   c.unidades_item, c.precio, c.descripcion_presentacion,
                   c.fecha_cotizacion, c.fecha_vencimiento, c.origen,
                   c.validada_proveedor, c.observaciones, c.created_at, c.negocio_id,
                   c.promo_dia_semana, c.promo_dias_anticipacion, c.promo_avisos_por_dia,
                   CASE WHEN c.fecha_vencimiento >= CURRENT_DATE THEN TRUE ELSE FALSE END AS vigente
            FROM cotizaciones_compras c
            JOIN terceros t ON t.id = c.tercero_id
            JOIN productos p ON p.id = c.item_id
            LEFT JOIN presentaciones pr ON pr.id = c.presentacion_id
            WHERE p.id IN (SELECT id FROM productos WHERE negocio_id = %s AND disponible = TRUE)
        """
        params = [negocio_id]
        if buscar:
            query += " AND (p.nombre ILIKE %s OR t.nombre ILIKE %s OR pr.nombre ILIKE %s)"
            like = f"%{buscar}%"
            params.extend([like, like, like])
        query += " ORDER BY p.nombre, t.nombre, c.precio ASC"
        rows = conn.execute(query, params).fetchall()
        return jsonify({'ok': True, 'cotizaciones': [dict(r) for r in rows]})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/cotizaciones', methods=['POST'])
def api_cotizaciones_crear(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    tercero_id = _int_o_none(data.get('tercero_id'))
    item_id = _int_o_none(data.get('item_id'))
    presentacion_id = _int_o_none(data.get('presentacion_id'))
    precio = data.get('precio')
    unidades_item = data.get('unidades_item', 1)
    descripcion = (data.get('descripcion_presentacion') or '').strip()
    observaciones = (data.get('observaciones') or '').strip()
    fecha_vencimiento = data.get('fecha_vencimiento')
    promo_dia_semana = (data.get('promo_dia_semana') or '').strip().lower() or None
    promo_dias_anticipacion = _int_o_none(data.get('promo_dias_anticipacion')) or 1
    promo_avisos_por_dia = _int_o_none(data.get('promo_avisos_por_dia')) or 1
    
    if not tercero_id or not item_id or precio is None:
        return jsonify({'ok': False, 'error': 'Proveedor, producto y precio son requeridos'}), 400
    
    conn = get_db_connection()
    try:
        # Resolver presentación
        if not presentacion_id and descripcion:
            pres = conn.execute("SELECT id FROM presentaciones WHERE LOWER(nombre) = LOWER(%s) LIMIT 1", (descripcion,)).fetchone()
            if pres:
                presentacion_id = pres['id']
        
        # Calcular unidades_item desde presentación
        if presentacion_id and (not unidades_item or float(unidades_item) <= 1):
            pr = conn.execute("SELECT equivalencia FROM presentaciones WHERE id = %s", (presentacion_id,)).fetchone()
            if pr:
                unidades_item = float(pr['equivalencia'])
                if not descripcion:
                    pr_name = conn.execute("SELECT nombre FROM presentaciones WHERE id = %s", (presentacion_id,)).fetchone()
                    descripcion = pr_name['nombre'] if pr_name else ''
        
        # Verificar duplicado
        existing = conn.execute("""
            SELECT id FROM cotizaciones_compras
            WHERE (negocio_id = %s OR negocio_id IS NULL) AND tercero_id = %s AND item_id = %s 
              AND (presentacion_id = %s OR (presentacion_id IS NULL AND %s IS NULL))
        """, (negocio_id, tercero_id, item_id, presentacion_id, presentacion_id)).fetchone()
        
        f_vence = fecha_vencimiento
        if not f_vence or not str(f_vence).strip() or str(f_vence).strip().lower() in ('null', 'none'):
            f_vence = date.today() + timedelta(days=180)
        
        if existing:
            conn.execute("""
                UPDATE cotizaciones_compras
                SET precio = %s, unidades_item = %s, descripcion_presentacion = %s,
                    observaciones = %s, fecha_vencimiento = %s,
                    promo_dia_semana = %s, promo_dias_anticipacion = %s, promo_avisos_por_dia = %s,
                    negocio_id = %s, updated_at = NOW()
                WHERE id = %s
            """, (float(precio), float(unidades_item), descripcion, observaciones, f_vence,
                  promo_dia_semana, promo_dias_anticipacion, promo_avisos_por_dia, negocio_id, existing['id']))
            cot_id = existing['id']
        else:
            row = conn.execute("""
                INSERT INTO cotizaciones_compras
                    (negocio_id, tercero_id, item_id, presentacion_id, precio,
                     unidades_item, descripcion_presentacion, observaciones,
                     promo_dia_semana, promo_dias_anticipacion, promo_avisos_por_dia,
                     fecha_cotizacion, fecha_vencimiento, origen, validada_proveedor, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_DATE, %s, 'manual', TRUE, NOW())
                RETURNING id
            """, (negocio_id, tercero_id, item_id, presentacion_id, float(precio),
                  float(unidades_item), descripcion, observaciones,
                  promo_dia_semana, promo_dias_anticipacion, promo_avisos_por_dia, f_vence)).fetchone()
            cot_id = row['id']
        
        conn.commit()

        # Evaluación inmediata de alertas promocionales para insumos agotados
        alerta_info = {'enviados': 0}
        try:
            if promo_dia_semana:
                conn.execute("""
                    UPDATE inventario_alertas_agotados
                    SET avisos_promo_hoy = 0, fecha_ultimo_aviso_promo = NULL
                    WHERE negocio_id = %s AND producto_id = %s
                """, (negocio_id, item_id))
                conn.commit()

            alerta_res = _evaluar_y_despachar_alertas_promociones(conn, negocio_id, forzar=True)
            if alerta_res and isinstance(alerta_res, dict):
                alerta_info = alerta_res
        except Exception as _e_promo:
            print(f"[api_cotizaciones_crear] Error evaluando alertas promo: {_e_promo}")

        msg = 'Cotización guardada'
        if alerta_info.get('enviados', 0) > 0:
            msg += f" (Se envió alerta a Telegram: {alerta_info.get('enviados')} mensaje(s))"

        return jsonify({'ok': True, 'id': cot_id, 'mensaje': msg, 'alertas_enviadas': alerta_info.get('enviados', 0)})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/cotizaciones/<int:cot_id>', methods=['PUT'])
def api_cotizaciones_actualizar(negocio_id, cot_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    conn = get_db_connection()
    try:
        existing = conn.execute("SELECT id, item_id, negocio_id FROM cotizaciones_compras WHERE id = %s AND (negocio_id = %s OR negocio_id IS NULL)", (cot_id, negocio_id)).fetchone()
        if not existing:
            return jsonify({'ok': False, 'error': 'Cotización no encontrada'}), 404
        
        updates = []
        params = []
        if 'precio' in data and data['precio'] is not None and str(data['precio']).strip() != '':
            try:
                updates.append("precio = %s")
                params.append(float(data['precio']))
            except (ValueError, TypeError):
                pass
        if 'unidades_item' in data and data['unidades_item'] is not None and str(data['unidades_item']).strip() != '':
            try:
                val_u = float(data['unidades_item'])
                if val_u <= 0: val_u = 1.0
                updates.append("unidades_item = %s")
                params.append(val_u)
            except (ValueError, TypeError):
                pass
        if 'descripcion_presentacion' in data:
            updates.append("descripcion_presentacion = %s")
            params.append(data['descripcion_presentacion'])
        if 'observaciones' in data:
            updates.append("observaciones = %s")
            params.append(data['observaciones'])
        if 'fecha_vencimiento' in data:
            f_venc = data.get('fecha_vencimiento')
            if not f_venc or not str(f_venc).strip() or str(f_venc).strip().lower() in ('null', 'none'):
                f_venc = date.today() + timedelta(days=180)
            updates.append("fecha_vencimiento = %s")
            params.append(f_venc)
        if 'presentacion_id' in data:
            updates.append("presentacion_id = %s")
            params.append(_int_o_none(data['presentacion_id']))
        if 'validada_proveedor' in data:
            updates.append("validada_proveedor = %s")
            params.append(bool(data['validada_proveedor']))
        if 'promo_dia_semana' in data:
            val = (data['promo_dia_semana'] or '').strip().lower() or None
            updates.append("promo_dia_semana = %s")
            params.append(val)
        if 'promo_dias_anticipacion' in data:
            val = _int_o_none(data['promo_dias_anticipacion'])
            if val is None or val < 0: val = 1
            updates.append("promo_dias_anticipacion = %s")
            params.append(val)
        if 'promo_avisos_por_dia' in data:
            val = _int_o_none(data['promo_avisos_por_dia'])
            if val is None or val < 1: val = 1
            updates.append("promo_avisos_por_dia = %s")
            params.append(val)
        
        updates.append("negocio_id = %s")
        params.append(negocio_id)

        if not updates:
            return jsonify({'ok': False, 'error': 'Nada que actualizar'}), 400
        
        updates.append("updated_at = NOW()")
        params.append(cot_id)
        conn.execute(f"UPDATE cotizaciones_compras SET {', '.join(updates)} WHERE id = %s", params)
        conn.commit()

        # Evaluación inmediata de alertas promocionales para insumos agotados
        alerta_info = {'enviados': 0}
        try:
            item_afectado = existing['item_id']
            if data.get('promo_dia_semana'):
                conn.execute("""
                    UPDATE inventario_alertas_agotados
                    SET avisos_promo_hoy = 0, fecha_ultimo_aviso_promo = NULL
                    WHERE negocio_id = %s AND producto_id = %s
                """, (negocio_id, item_afectado))
                conn.commit()

            alerta_res = _evaluar_y_despachar_alertas_promociones(conn, negocio_id, forzar=True)
            if alerta_res and isinstance(alerta_res, dict):
                alerta_info = alerta_res
        except Exception as _e_promo:
            print(f"[api_cotizaciones_actualizar] Error evaluando alertas promo: {_e_promo}")

        msg = 'Cotización actualizada'
        if alerta_info.get('enviados', 0) > 0:
            msg += f" (Se envió alerta a Telegram: {alerta_info.get('enviados')} mensaje(s))"

        return jsonify({'ok': True, 'mensaje': msg, 'alertas_enviadas': alerta_info.get('enviados', 0)})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/cotizaciones/<int:cot_id>', methods=['DELETE'])
def api_cotizaciones_eliminar(negocio_id, cot_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    conn = get_db_connection()
    try:
        conn.execute("DELETE FROM cotizaciones_compras WHERE id = %s AND negocio_id = %s", (cot_id, negocio_id))
        conn.commit()
        return jsonify({'ok': True, 'mensaje': 'Cotización eliminada'})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/cotizaciones/resumen')
def api_cotizaciones_resumen(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    conn = get_db_connection()
    try:
        total = conn.execute("SELECT COUNT(*) AS n FROM cotizaciones_compras WHERE item_id IN (SELECT id FROM productos WHERE negocio_id = %s AND disponible = TRUE)", (negocio_id,)).fetchone()['n']
        vigentes = conn.execute("SELECT COUNT(*) AS n FROM cotizaciones_compras WHERE item_id IN (SELECT id FROM productos WHERE negocio_id = %s AND disponible = TRUE) AND fecha_vencimiento >= CURRENT_DATE", (negocio_id,)).fetchone()['n']
        vencidas = total - vigentes
        productos = conn.execute("SELECT COUNT(DISTINCT item_id) AS n FROM cotizaciones_compras WHERE item_id IN (SELECT id FROM productos WHERE negocio_id = %s AND disponible = TRUE)", (negocio_id,)).fetchone()['n']
        proveedores = conn.execute("SELECT COUNT(DISTINCT tercero_id) AS n FROM cotizaciones_compras WHERE item_id IN (SELECT id FROM productos WHERE negocio_id = %s AND disponible = TRUE)", (negocio_id,)).fetchone()['n']
        return jsonify({'ok': True, 'total': total, 'vigentes': vigentes, 'vencidas': vencidas, 'productos': productos, 'proveedores': proveedores})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/productos/<int:producto_id>/evaluar-sobre-stock')
def api_evaluar_sobre_stock(negocio_id, producto_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    unidades = request.args.get('unidades', type=float)
    if not unidades or unidades <= 0:
        return jsonify({'ok': True, 'sobre_stock': False})
    
    conn = get_db_connection()
    try:
        p = conn.execute("""
            SELECT id, nombre, dias_max_stock
            FROM productos
            WHERE id = %s AND negocio_id = %s
        """, (producto_id, negocio_id)).fetchone()
        if not p:
            return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404
        
        # Obtener dias_max_stock global si el producto no tiene uno específico
        dias_max_global = 15
        row_param = conn.execute("""
            SELECT valor_texto FROM parametros_sistema 
            WHERE nombre = 'inventario_stock_max_dias' AND negocio_id = %s
        """, (negocio_id,)).fetchone()
        if row_param and row_param[0]:
            try: dias_max_global = int(row_param[0])
            except: pass
        
        dias_max_aplicado = p['dias_max_stock'] if p['dias_max_stock'] is not None else dias_max_global
        
        # Calcular demanda promedio diaria (DDP)
        ddp, frecuencia, growth_rate = _calcular_demanda_y_ciclo(
            conn, negocio_id, producto_id, 0, *_motor_params_demanda(conn, negocio_id))
        demanda_proyectada = ddp * (1.0 + growth_rate)
        
        if demanda_proyectada <= 0.0001:
            return jsonify({
                'ok': True,
                'sobre_stock': False,
                'demanda_diaria': 0,
                'mensaje': 'Sin historial de consumo suficiente para proyectar sobre-stock'
            })
        
        max_comprar_permitido = demanda_proyectada * dias_max_aplicado
        if unidades > max_comprar_permitido:
            import math
            dias_cubiertos = round(unidades / demanda_proyectada, 1)
            dias_sugeridos = max(int(math.ceil(dias_cubiertos)), dias_max_aplicado + 1)
            return jsonify({
                'ok': True,
                'sobre_stock': True,
                'producto_id': producto_id,
                'producto_nombre': p['nombre'],
                'unidades_presentacion': unidades,
                'demanda_diaria': round(demanda_proyectada, 2),
                'dias_max_actual': dias_max_aplicado,
                'max_unidades_permitidas': round(max_comprar_permitido, 1),
                'dias_cubiertos': dias_cubiertos,
                'dias_sugeridos': dias_sugeridos
            })
        else:
            return jsonify({
                'ok': True,
                'sobre_stock': False,
                'demanda_diaria': round(demanda_proyectada, 2),
                'dias_max_actual': dias_max_aplicado,
                'max_unidades_permitidas': round(max_comprar_permitido, 1)
            })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/parametros-compras')
def api_parametros_compras(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    conn = get_db_connection()
    try:
        params = {'dias_stock_max_global': 15, 'dias_stock_min_global': 8, 'dias_entrega_global': 2,
                  'dias_historial': 30, 'growth_window': 7, 'max_growth': 100.0, 'min_growth': -50.0}
        row = conn.execute("SELECT valor_texto FROM parametros_sistema WHERE nombre = 'inventario_stock_max_dias' AND negocio_id = %s", (negocio_id,)).fetchone()
        if row and row[0]: params['dias_stock_max_global'] = int(row[0])
        row = conn.execute("SELECT valor_texto FROM parametros_sistema WHERE nombre = 'inventario_stock_min_dias' AND negocio_id = %s", (negocio_id,)).fetchone()
        if row and row[0]: params['dias_stock_min_global'] = int(row[0])
        row = conn.execute("SELECT valor_texto FROM parametros_sistema WHERE nombre = 'inventario_dias_entrega' AND negocio_id = %s", (negocio_id,)).fetchone()
        if row and row[0]: params['dias_entrega_global'] = int(row[0])
        dh, gw, maxg, ming = _motor_params_demanda(conn, negocio_id)
        params['dias_historial'] = dh
        params['growth_window'] = gw
        params['max_growth'] = round(maxg * 100, 2)
        params['min_growth'] = round(ming * 100, 2)
        return jsonify({'ok': True, 'parametros': params})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/produccion/historial')
def api_produccion_historial(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    try:
        pagina = max(1, int(request.args.get('pagina', 1)))
    except (TypeError, ValueError):
        pagina = 1
    por_pagina = 50
    offset = (pagina - 1) * por_pagina
    conn = get_db_connection()
    try:
        total_row = conn.execute("""
            SELECT COUNT(*) AS total FROM movimientos_inventario
            WHERE negocio_id = %s AND tipo = 'entrada' AND referencia_tipo = 'produccion'
        """, (negocio_id,)).fetchone()
        total = total_row['total'] if total_row else 0
        rows = conn.execute("""
            SELECT m.id, m.producto_id, m.nombre_producto, m.cantidad, m.valor_unitario, m.valor_total,
                   m.documento_numero, m.tipo_documento_id, tdn.nombre AS tipo_documento_nombre, 
                   m.documento_fecha, m.created_at, m.referencia_id AS prod_token, m.notas,
                   COALESCE(t.nombre, m.proveedor_nombre, t_reg.nombre, u.nombre, '') AS responsable
            FROM movimientos_inventario m
            LEFT JOIN tipos_documento_negocio tdn ON tdn.id = m.tipo_documento_id
            LEFT JOIN terceros t ON t.id = m.proveedor_id
            LEFT JOIN terceros t_reg ON t_reg.id = m.registrado_por
            LEFT JOIN usuarios u ON u.id = m.registrado_por
            WHERE m.negocio_id = %s AND m.tipo = 'entrada' AND m.referencia_tipo = 'produccion'
            ORDER BY m.id DESC
            LIMIT %s OFFSET %s
        """, (negocio_id, por_pagina, offset)).fetchall()

        historial = []
        for r in rows:
            if r['documento_fecha']:
                fecha_str = r['documento_fecha'].strftime('%Y-%m-%d')
            elif r['created_at']:
                fecha_str = r['created_at'].strftime('%Y-%m-%d %H:%M')
            else:
                fecha_str = ''
            historial.append({
                'id': r['id'],
                'producto_id': r['producto_id'],
                'producto_nombre': r['nombre_producto'],
                'cantidad': float(r['cantidad']),
                'valor_unitario': float(r['valor_unitario'] or 0),
                'valor_total': float(r['valor_total'] or 0),
                'documento_numero': r['documento_numero'],
                'tipo_documento_id': r['tipo_documento_id'],
                'tipo_documento_nombre': r['tipo_documento_nombre'] or 'PRODUCCIÓN',
                'fecha': fecha_str,
                'prod_token': r['prod_token'],
                'responsable': r['responsable'] or '',
                'notas': r['notes'] if 'notes' in r else r['notas']
            })
        total_paginas = (total + por_pagina - 1) // por_pagina if total else 1
        return jsonify({
            'ok': True,
            'historial': historial,
            'pagina': pagina,
            'por_pagina': por_pagina,
            'total': total,
            'total_paginas': max(1, total_paginas)
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/produccion/<int:prod_token>/imprimir')
def api_produccion_imprimir(negocio_id, prod_token):
    if 'usuario_id' not in session:
        return redirect(url_for('auth.login'))
        
    conn = get_db_connection()
    try:
        # 1. Buscar negocio
        negocio = conn.execute("SELECT nombre FROM terceros WHERE id = %s", (negocio_id,)).fetchone()
        negocio_nombre = negocio['nombre'] if negocio else 'Mi Negocio'
        
        # 2. Buscar terminado
        terminado = conn.execute("""
            SELECT m.*, tdn.nombre AS tipo_documento_nombre,
                   t.nombre AS responsable_nombre,
                   t_reg.nombre AS reg_tercero_nombre,
                   u.nombre AS usuario_nombre,
                   cu.codigo AS centro_codigo, cu.nombre AS centro_nombre
            FROM movimientos_inventario m
            LEFT JOIN tipos_documento_negocio tdn ON tdn.id = m.tipo_documento_id
            LEFT JOIN terceros t ON t.id = m.proveedor_id
            LEFT JOIN terceros t_reg ON t_reg.id = m.registrado_por
            LEFT JOIN usuarios u ON u.id = m.registrado_por
            LEFT JOIN centros_utilidad cu ON cu.id = m.bodega
            WHERE m.negocio_id = %s AND m.tipo = 'entrada' AND m.referencia_tipo = 'produccion' AND (m.referencia_id = %s OR m.referencia_id = %s)
            LIMIT 1
        """, (negocio_id, str(prod_token), f"{prod_token}")).fetchone()
        
        if not terminado:
            return "No se encontró el registro de producción especificado.", 404
            
        # 3. Buscar componentes
        componentes = conn.execute("""
            SELECT m.*
            FROM movimientos_inventario m
            WHERE m.negocio_id = %s AND m.tipo = 'salida' AND m.referencia_tipo = 'produccion' AND (m.referencia_id = %s OR m.referencia_id = %s)
            ORDER BY m.id ASC
        """, (negocio_id, str(prod_token), f"{prod_token}")).fetchall()
        
        if terminado['documento_fecha']:
            fecha_doc = terminado['documento_fecha'].strftime('%Y-%m-%d')
        elif terminado['created_at']:
            fecha_doc = terminado['created_at'].strftime('%Y-%m-%d %H:%M')
        else:
            fecha_doc = ''
        total_insumos = sum(float(c['valor_total'] or 0) for c in componentes)
        
        responsable_nombre = (
            terminado['responsable_nombre'] or 
            terminado['proveedor_nombre'] or 
            terminado['usuario_nombre'] or 
            'Operario de Producción'
        )
        usuario_registro = (
            terminado['usuario_nombre'] or 
            terminado['reg_tercero_nombre'] or 
            session.get('nombre', 'Administrador')
        )
        centro_nombre = f"{terminado['centro_codigo']} — {terminado['centro_nombre']}" if terminado.get('centro_codigo') else None

        return render_template(
            'produccion_print.html',
            negocio_nombre=negocio_nombre,
            terminado=terminado,
            componentes=componentes,
            fecha_doc=fecha_doc,
            total_insumos=total_insumos,
            consecutivo=terminado['documento_numero'] or f"PROD-{prod_token}",
            tipo_documento_nombre=terminado['tipo_documento_nombre'] or 'PRODUCCIÓN',
            responsable_nombre=responsable_nombre,
            usuario_registro=usuario_registro,
            centro_nombre=centro_nombre
        )
    except Exception as e:
        import traceback
        traceback.print_exc()
        return f"Error al generar la impresión: {e}", 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/produccion/<int:prod_token>/anular', methods=['POST'])
def api_anular_produccion(negocio_id, prod_token):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    
    data = request.get_json() or {}
    forzar = bool(data.get('forzar', False))

    conn = get_db_connection()
    try:
        # Get all movements for this production to identify products
        movs = conn.execute("""
            SELECT id, producto_id, tipo, cantidad, documento_fecha, bodega
            FROM movimientos_inventario
            WHERE negocio_id = %s AND referencia_tipo = 'produccion' AND (referencia_id = %s OR referencia_id = %s)
        """, (negocio_id, str(prod_token), f"{prod_token}")).fetchall()
        
        if not movs:
            return jsonify({'ok': False, 'error': 'No se encontraron movimientos para esta producción'}), 404

        # Identificar el movimiento de entrada del producto terminado
        mov_entrada = next((m for m in movs if m['tipo'] == 'entrada'), None)
        
        # Validación de seguridad: verificar consumo posterior o fecha histórica si no viene forzado
        if mov_entrada and not forzar:
            p_id = mov_entrada['producto_id']
            cant_prod = Decimal(str(mov_entrada['cantidad']))
            fecha_prod = mov_entrada['documento_fecha']
            bodega_prod = mov_entrada['bodega'] or 1
            
            p_row = conn.execute("SELECT nombre FROM productos WHERE id = %s", (p_id,)).fetchone()
            p_nombre = p_row['nombre'] if p_row else f"Producto #{p_id}"
            
            # Stock actual en bodega
            saldo_row = conn.execute("""
                SELECT stock FROM saldos_inventario
                WHERE negocio_id = %s AND producto_id = %s AND bodega = %s
            """, (negocio_id, p_id, bodega_prod)).fetchone()
            stock_actual = Decimal(str(saldo_row['stock'])) if saldo_row else Decimal('0')
            
            # Ventas / salidas posteriores a esta entrada
            ventas_post = conn.execute("""
                SELECT COUNT(*) as cant, COALESCE(SUM(cantidad), 0) as total_consumido
                FROM movimientos_inventario
                WHERE negocio_id = %s AND producto_id = %s AND (bodega = %s OR bodega IS NULL)
                  AND tipo = 'salida'
                  AND (documento_fecha > %s OR (documento_fecha = %s AND id > %s))
            """, (negocio_id, p_id, bodega_prod, fecha_prod, fecha_prod, mov_entrada['id'])).fetchone()
            
            cant_salidas = int(ventas_post['cant'] or 0)
            total_consumido = Decimal(str(ventas_post['total_consumido'] or 0))
            
            hoy = _hoy_bogota()
            es_antigua = (fecha_prod < hoy) if fecha_prod else False
            stock_insuficiente = (stock_actual < cant_prod)
            
            if cant_salidas > 0 or stock_insuficiente or es_antigua:
                dias_atras = (hoy - fecha_prod).days if (fecha_prod and fecha_prod <= hoy) else 0
                motivos = []
                if es_antigua:
                    motivos.append(f"La producción se registró hace {dias_atras} días ({fecha_prod.strftime('%d/%m/%Y')}).")
                if cant_salidas > 0:
                    motivos.append(f"Ya se han registrado {cant_salidas} ventas o salidas posteriores que consumieron {float(total_consumido):,.2f} unidades de este producto.")
                if stock_insuficiente:
                    deficit = cant_prod - stock_actual
                    motivos.append(f"El stock actual ({float(stock_actual):,.2f}) es menor a la cantidad producida ({float(cant_prod):,.2f}). Anularla dejará el stock en déficit temporal (-{float(deficit):,.2f}).")
                
                return jsonify({
                    'ok': False,
                    'requiere_confirmacion': True,
                    'alerta': {
                        'producto_id': p_id,
                        'producto_nombre': p_nombre,
                        'cantidad_producida': float(cant_prod),
                        'stock_actual': float(stock_actual),
                        'total_consumido': float(total_consumido),
                        'cant_salidas': cant_salidas,
                        'fecha_produccion': str(fecha_prod),
                        'fecha_produccion_fmt': fecha_prod.strftime('%d/%m/%Y') if fecha_prod else '',
                        'dias_atras': dias_atras,
                        'motivos': motivos
                    }
                }), 200

        prod_ids = list({m['producto_id'] for m in movs})
        mov_ids = [m['id'] for m in movs]
        
        # 1. Delete inventory movements
        placeholders = ','.join(['%s'] * len(mov_ids))
        conn.execute(f"DELETE FROM movimientos_inventario WHERE id IN ({placeholders})", tuple(mov_ids))
        
        # 2. Delete accounting entry (vouchers)
        conn.execute("""
            DELETE FROM movimientos_contables
            WHERE negocio_id = %s AND origen_tipo = 'produccion' AND (origen_id = %s OR origen_id = %s)
        """, (negocio_id, str(prod_token), f"{prod_token}"))
            
        # 3. Recosteo: Recalculate stock and average cost for all affected products
        for prod_id in prod_ids:
            _recostear_producto(conn, negocio_id, prod_id)
            
        conn.commit()

        fecha_orig = str(mov_entrada['documento_fecha']) if (mov_entrada and mov_entrada['documento_fecha']) else None
        p_id_ret = mov_entrada['producto_id'] if mov_entrada else None

        return jsonify({
            'ok': True,
            'mensaje': 'Producción anulada y costos recalculados correctamente.',
            'fecha_original': fecha_orig,
            'producto_id': p_id_ret
        })
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()



def _contabilizar_ajuste_item(conn, negocio_id, producto_id, diff, costo_unitario, comp_id,
                              doc_num, tipo_documento_id, tipo_doc_code, desc_asiento=None,
                              usuario_id=None, tercero_id=None, fecha_doc=None, origen_tipo='ajuste_inventario',
                              centro_utilidad_id=None):
    """
    Motor centralizado y unificado para la contabilización de ajustes de inventario.
    Genera partida doble estricta en movimientos_contables:
      - Sobrante (diff > 0): Débito a Inventario (140505), Crédito a Ajuste a Favor (414101).
      - Faltante (diff < 0): Débito a Ajuste en Contra (614101), Crédito a Inventario (140505).
    Resuelve cuentas según grupos_inventario con fallback automático a subcuentas estándar (140505/414101/614101).
    """
    es_cero = abs(float(diff or 0)) < 0.000001

    prod = conn.execute(
        "SELECT id, nombre, categoria FROM productos WHERE id=%s AND negocio_id=%s",
        (producto_id, negocio_id)
    ).fetchone()
    if not prod:
        return False, f"Producto ID {producto_id} no encontrado"

    if es_cero:
        monto_ajuste = 0.0
    else:
        costo_u = abs(float(costo_unitario or 0))
        monto_ajuste = round(abs(float(diff)) * costo_u, 2)

    cuenta_inve_id = None
    cuenta_favor_id = None
    cuenta_contra_id = None

    if prod['categoria']:
        gi = conn.execute("""
            SELECT cuenta_inve_id, cuenta_ajuste_favor_id, cuenta_ajuste_contra_id
            FROM grupos_inventario
            WHERE negocio_id = %s AND LOWER(nombre) = LOWER(%s)
        """, (negocio_id, prod['categoria'])).fetchone()
        if gi:
            cuenta_inve_id = gi['cuenta_inve_id']
            cuenta_favor_id = gi['cuenta_ajuste_favor_id']
            cuenta_contra_id = gi['cuenta_ajuste_contra_id']

    # Fallback seguro a subcuentas estándar de la empresa si faltan en grupos_inventario
    if not cuenta_inve_id:
        c_inve = conn.execute("SELECT id FROM cuentas_puc WHERE codigo IN ('140505', '143505') AND acepta_movimiento=TRUE ORDER BY codigo LIMIT 1").fetchone()
        cuenta_inve_id = c_inve['id'] if c_inve else None

    if not cuenta_favor_id:
        c_fav = conn.execute("SELECT id FROM cuentas_puc WHERE codigo = '414101' AND acepta_movimiento=TRUE LIMIT 1").fetchone()
        cuenta_favor_id = c_fav['id'] if c_fav else None

    if not cuenta_contra_id:
        c_contra = conn.execute("SELECT id FROM cuentas_puc WHERE codigo = '614101' AND acepta_movimiento=TRUE LIMIT 1").fetchone()
        cuenta_contra_id = c_contra['id'] if c_contra else None

    if es_cero:
        db_id = cuenta_inve_id
        cr_id = cuenta_favor_id or cuenta_contra_id
        concepto = f"Conteo físico verificado (0 dif): {prod['nombre']}"
    elif diff > 0:
        db_id = cuenta_inve_id
        cr_id = cuenta_favor_id
        concepto = f"Ajuste entrada (+): {prod['nombre']}"
    else:
        db_id = cuenta_contra_id
        cr_id = cuenta_inve_id
        concepto = f"Ajuste salida (-): {prod['nombre']}"

    if not db_id or not cr_id:
        return False, f"No se pudieron resolver las cuentas PUC para el producto {prod['nombre']}"

    db_cod = conn.execute("SELECT codigo FROM cuentas_puc WHERE id=%s", (db_id,)).fetchone()['codigo']
    cr_cod = conn.execute("SELECT codigo FROM cuentas_puc WHERE id=%s", (cr_id,)).fetchone()['codigo']

    fecha_asiento = fecha_doc or "CURRENT_DATE"
    f_val = fecha_doc if fecha_doc else None

    if f_val:
        conn.execute("""
            INSERT INTO movimientos_contables (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, producto_id,
                                               tipo_documento_id, numero_documento, fecha, tipo_documento, origen_tipo, origen_id, descripcion_general, tercero_id, centro_utilidad_id)
            VALUES (%s, %s, %s, %s, %s, 'debito', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (negocio_id, comp_id, db_id, db_cod, concepto, monto_ajuste, usuario_id, producto_id,
              tipo_documento_id, str(doc_num), f_val, tipo_doc_code, origen_tipo, str(doc_num), desc_asiento, tercero_id, centro_utilidad_id))

        conn.execute("""
            INSERT INTO movimientos_contables (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, producto_id,
                                               tipo_documento_id, numero_documento, fecha, tipo_documento, origen_tipo, origen_id, descripcion_general, tercero_id, centro_utilidad_id)
            VALUES (%s, %s, %s, %s, %s, 'credito', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """, (negocio_id, comp_id, cr_id, cr_cod, concepto, monto_ajuste, usuario_id, producto_id,
              tipo_documento_id, str(doc_num), f_val, tipo_doc_code, origen_tipo, str(doc_num), desc_asiento, tercero_id, centro_utilidad_id))
    else:
        conn.execute("""
            INSERT INTO movimientos_contables (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, producto_id,
                                               tipo_documento_id, numero_documento, fecha, tipo_documento, origen_tipo, origen_id, descripcion_general, tercero_id, centro_utilidad_id)
            VALUES (%s, %s, %s, %s, %s, 'debito', %s, %s, %s, %s, %s, CURRENT_DATE, %s, %s, %s, %s, %s, %s)
        """, (negocio_id, comp_id, db_id, db_cod, concepto, monto_ajuste, usuario_id, producto_id,
              tipo_documento_id, str(doc_num), tipo_doc_code, origen_tipo, str(doc_num), desc_asiento, tercero_id, centro_utilidad_id))

        conn.execute("""
            INSERT INTO movimientos_contables (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, producto_id,
                                               tipo_documento_id, numero_documento, fecha, tipo_documento, origen_tipo, origen_id, descripcion_general, tercero_id, centro_utilidad_id)
            VALUES (%s, %s, %s, %s, %s, 'credito', %s, %s, %s, %s, %s, CURRENT_DATE, %s, %s, %s, %s, %s, %s)
        """, (negocio_id, comp_id, cr_id, cr_cod, concepto, monto_ajuste, usuario_id, producto_id,
              tipo_documento_id, str(doc_num), tipo_doc_code, origen_tipo, str(doc_num), desc_asiento, tercero_id, centro_utilidad_id))

    return True, None


def registrar_conteo_fisico_unificado(
    conn,
    negocio_id: int,
    producto_id: int,
    cantidad_contada: float,
    centro_utilidad_id: int = 1,
    usuario_id: int = None,
    usuario_nombre: str = None,
    modulo_origen: str = "inventario_fisico",
    metodologia: str = "completo",
    notas: str = "",
    costo_unitario: float = None,
    documento_numero: str = None,
    tipo_documento_id: int = None,
    tipo_doc_codigo: str = None,
    tercero_id: int = None,
    tercero_nombre: str = None,
    comp_id: int = None,
    contabilizar: bool = True,
    fecha_doc = None
):
    """
    Motor centralizado e inmutable de ajustes por inventarios físicos.
    Registra el acta inmutable de conteo físico en `inventario_fisico_actas`
    (inmune a futuros recálculos o recosteos), y si hay diferencia real:
      1. Genera el movimiento en Kardex (_mov_directo)
      2. Asienta en contabilidad (_contabilizar_ajuste_item) si corresponde
      3. Ejecuta el recosteo (_recostear_producto)
    Si no hay diferencia (conteo conforme), congela el conteo físico en el acta inmutable.
    """
    try:
        centro_utilidad_id = int(centro_utilidad_id or 1)
    except (ValueError, TypeError):
        centro_utilidad_id = 1

    if not usuario_id:
        try:
            from flask import session
            usuario_id = session.get("usuario_id")
        except Exception:
            usuario_id = None

    if not usuario_nombre:
        try:
            from flask import session
            usuario_nombre = session.get("nombre") or session.get("nombre_usuario")
        except Exception:
            pass
        if not usuario_nombre and usuario_id:
            u = conn.execute("SELECT nombre FROM usuarios WHERE id = %s", (usuario_id,)).fetchone()
            if u:
                usuario_nombre = u["nombre"]

    # 0. Recosteo previo obligatorio del item: el ajuste se calcula sobre base
    # limpia. Sin esto, el acta snapshotea un stock_sistema posiblemente sucio.
    _s_pre = conn.execute(
        "SELECT stock, costo_und FROM saldos_inventario WHERE negocio_id=%s AND producto_id=%s AND bodega=%s",
        (negocio_id, producto_id, centro_utilidad_id)).fetchone()
    _stk_antes = float(_s_pre['stock'] or 0) if _s_pre else 0.0
    _cto_antes = float(_s_pre['costo_und'] or 0) if _s_pre else 0.0
    _res_pre = _recostear_producto(
        conn, negocio_id, producto_id, bodega=centro_utilidad_id,
        origen='previo_conteo_fisico',
        doc_tipo=str(tipo_doc_codigo) if tipo_doc_codigo is not None else None,
        doc_num=str(documento_numero) if documento_numero is not None else None,
        usuario_id=usuario_id, usuario_nombre=usuario_nombre)
    _s_post = conn.execute(
        "SELECT stock, costo_und FROM saldos_inventario WHERE negocio_id=%s AND producto_id=%s AND bodega=%s",
        (negocio_id, producto_id, centro_utilidad_id)).fetchone()
    _stk_desp = float(_s_post['stock'] or 0) if _s_post else 0.0
    _cto_desp = float(_s_post['costo_und'] or 0) if _s_post else 0.0
    recosteo_previo = {
        'ejecutado': True,
        'stock_antes': _stk_antes,
        'stock_despues': _stk_desp,
        'costo_antes': _cto_antes,
        'costo_despues': _cto_desp,
        'movimientos_ajustados': _res_pre.get('movimientos_ajustados', 0),
        'cambio': bool(abs(_stk_desp - _stk_antes) > 0.000001 or abs(_cto_desp - _cto_antes) > 0.01),
    }

    # 1. Obtener producto y saldo actual en la sede
    prod = conn.execute(
        "SELECT id, nombre, categoria, costo FROM productos WHERE id=%s AND negocio_id=%s",
        (producto_id, negocio_id)
    ).fetchone()
    prod_nombre = prod["nombre"] if prod else f"Producto #{producto_id}"
    prod_costo_base = float(prod["costo"] or 0.0) if prod else 0.0

    saldo = conn.execute(
        "SELECT stock, costo_und, valor_existencia FROM saldos_inventario WHERE negocio_id=%s AND producto_id=%s AND bodega=%s",
        (negocio_id, producto_id, centro_utilidad_id)
    ).fetchone()
    stock_sistema = float(saldo["stock"] if saldo and saldo["stock"] is not None else 0.0)
    costo_promedio_saldo = float(saldo["costo_und"] if saldo and saldo["costo_und"] is not None else prod_costo_base)

    cantidad_contada_float = float(cantidad_contada if cantidad_contada is not None else 0.0)
    diff = cantidad_contada_float - stock_sistema
    es_conforme = abs(diff) < 0.000001

    # 2. Determinar costo unitario definitivo
    if es_conforme:
        costo_definitivo = costo_promedio_saldo
    elif diff > 0:
        if costo_unitario is not None and float(costo_unitario) > 0:
            costo_definitivo = abs(float(costo_unitario))
        else:
            costo_definitivo = costo_promedio_saldo
    else:
        # Faltante: estrictamente al costo promedio ponderado de la bodega
        costo_definitivo = costo_promedio_saldo

    valor_diferencia = round(abs(diff) * costo_definitivo, 2)
    s_doc_num = str(documento_numero) if documento_numero is not None else None
    s_tipo_doc = str(tipo_doc_codigo) if tipo_doc_codigo is not None else None
    f_doc = fecha_doc or date.today()

    # 3. Acta Inmutable (Audit Trail que no se altera con recosteos)
    row_acta = conn.execute("""
        INSERT INTO inventario_fisico_actas
            (negocio_id, centro_utilidad_id, producto_id, producto_nombre,
             usuario_id, usuario_nombre, modulo_origen, metodologia,
             tipo_documento, documento_numero, cantidad_contada, stock_sistema,
             diferencia, costo_unitario, valor_diferencia, notas, fecha_hora)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
        RETURNING id
    """, (
        negocio_id, centro_utilidad_id, producto_id, prod_nombre,
        usuario_id, usuario_nombre or "Operario", str(modulo_origen), str(metodologia),
        s_tipo_doc, s_doc_num, cantidad_contada_float, stock_sistema,
        diff, costo_definitivo, valor_diferencia, notas or ""
    )).fetchone()
    acta_id = row_acta[0] if row_acta else None

    # 4. Movimiento Kardex
    if not es_conforme:
        tipo_mov = "entrada" if diff > 0 else "salida"
        _mov_directo(
            conn, negocio_id, producto_id, abs(diff), tipo_mov, "ajuste",
            registrado_por=usuario_id,
            valor_unitario=costo_definitivo,
            notas=notas or f"Ajuste Físico [{metodologia}]",
            bodega=centro_utilidad_id,
            tipo_documento=s_tipo_doc or "AJUSTE_INV",
            documento_numero=s_doc_num,
            documento_fecha=f_doc,
            tipo_documento_id=tipo_documento_id,
            proveedor_id=tercero_id,
            proveedor_nombre=tercero_nombre
        )
        _recostear_producto(conn, negocio_id, producto_id)
    elif modulo_origen == "inventario_fisico":
        _mov_directo(
            conn, negocio_id, producto_id, 0.0, "entrada", "conteo_conforme",
            registrado_por=usuario_id,
            valor_unitario=costo_definitivo,
            notas=notas or "Conteo físico verificado conforme",
            bodega=centro_utilidad_id,
            tipo_documento=s_tipo_doc or "AJUSTE_INV",
            documento_numero=s_doc_num,
            documento_fecha=f_doc,
            tipo_documento_id=tipo_documento_id,
            proveedor_id=tercero_id,
            proveedor_nombre=tercero_nombre
        )

    # 5. Contabilidad (si aplica y no fue conforme)
    if contabilizar and not es_conforme:
        if not comp_id:
            comp_id = conn.execute("SELECT nextval('seq_comprobante_id')").fetchone()[0]
        desc_asiento = f"Ajuste físico de inventario - {s_doc_num or ''} ({metodologia})"
        _contabilizar_ajuste_item(
            conn, negocio_id, producto_id, diff, costo_definitivo, comp_id,
            s_doc_num, tipo_documento_id, s_tipo_doc or "AJUSTE_INV",
            desc_asiento=desc_asiento,
            usuario_id=usuario_id, tercero_id=tercero_id,
            fecha_doc=f_doc, origen_tipo=f"ajuste_{modulo_origen}",
            centro_utilidad_id=centro_utilidad_id
        )

    return {
        "ok": True,
        "acta_id": acta_id,
        "diferencia": diff,
        "es_conforme": es_conforme,
        "stock_sistema": stock_sistema,
        "cantidad_contada": cantidad_contada_float,
        "costo_definitivo": costo_definitivo,
        "valor_diferencia": valor_diferencia,
        "documento_numero": s_doc_num,
        "tipo_documento": s_tipo_doc,
        "comp_id": comp_id,
        "recosteo_previo": recosteo_previo
    }


@bp.route('/api/inventario/<int:negocio_id>/mantenimiento/ajuste-rapido', methods=['POST'])
def api_tienda_ajuste_rapido(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
        
    data = request.get_json() or {}
    adjustments = data.get('adjustments', [])
    if not adjustments:
        return jsonify({'ok': False, 'error': 'No se enviaron ajustes'}), 400

    centro_utilidad_id = _int_o_none(data.get('centro_utilidad_id') or data.get('bodega')) or session.get('centro_utilidad_id') or 1
    try:
        centro_utilidad_id = int(centro_utilidad_id)
    except (ValueError, TypeError):
        centro_utilidad_id = 1
        
    conn = get_db_connection()
    try:
        # 1. Resolve or create document type AJUSTE_INV
        td = conn.execute("""
            SELECT id, codigo, consecutivo FROM tipos_documento_negocio
            WHERE negocio_id = %s AND (UPPER(codigo) = 'AJUSTE_INV' OR UPPER(nombre) = 'AJUSTE DE INVENTARIO')
            LIMIT 1
        """, (negocio_id,)).fetchone()
        
        if not td:
            conn.execute("""
                INSERT INTO tipos_documento_negocio (negocio_id, nombre, codigo, tipo_movimiento, consecutivo, numero_inicio, activo, predeterminado)
                VALUES (%s, 'Ajuste de Inventario', 'AJUSTE_INV', 'ajuste', 0, 1, TRUE, FALSE)
            """, (negocio_id,))
            td = conn.execute("""
                SELECT id, codigo, consecutivo FROM tipos_documento_negocio
                WHERE negocio_id = %s AND UPPER(codigo) = 'AJUSTE_INV'
                LIMIT 1
            """, (negocio_id,)).fetchone()
            
        # 2. Get consecutive number using the standard generator
        res_num, es_interno = obtener_siguiente_consecutivo(conn, negocio_id, td['id'])
        if not res_num:
            res_num = str((td['consecutivo'] or 0) + 1)
            conn.execute("UPDATE tipos_documento_negocio SET consecutivo = %s WHERE id = %s", (int(res_num), td['id']))
            
        try:
            doc_num = str(int(res_num))
        except (ValueError, TypeError):
            doc_num = str(res_num)
            
        # 3. Preparar comprobante contable unificado para el documento
        comp_id = conn.execute("SELECT nextval('seq_comprobante_id')").fetchone()[0]
        desc_asiento = f"Ajuste de inventario físico - {doc_num}"
        
        adjusted_products = []
        for adj in adjustments:
            prod_id = int(adj.get('producto_id') or 0)
            qty_physical = float(adj.get('cantidad_fisica') or 0.0)
            cost_unit = abs(float(adj.get('costo_unitario') or 0.0))
            
            if not prod_id:
                continue
                
            # Get current stock
            saldo = conn.execute(
                "SELECT stock, costo_und FROM saldos_inventario WHERE negocio_id = %s AND producto_id = %s AND bodega = %s",
                (negocio_id, prod_id, centro_utilidad_id)
            ).fetchone()
            qty_system = float(saldo['stock'] if saldo else 0.0)
            
            diff = qty_physical - qty_system
            if abs(diff) < 0.000001:
                continue
                
            tipo_doc_code = td['codigo'] or 'AJUSTE ENTRADA'
            if diff > 0:
                costo_definitivo = cost_unit
                _mov_directo(conn, negocio_id, prod_id, diff, 'entrada', 'ajuste',
                             registrado_por=session.get('usuario_id'),
                             valor_unitario=costo_definitivo,
                             bodega=centro_utilidad_id,
                             tipo_documento=tipo_doc_code,
                             documento_numero=doc_num,
                             tipo_documento_id=td['id'])
            else:
                costo_definitivo = abs(float(saldo['costo_und'] if saldo and saldo['costo_und'] is not None else 0.0))
                _mov_directo(conn, negocio_id, prod_id, abs(diff), 'salida', 'ajuste',
                             registrado_por=session.get('usuario_id'),
                             valor_unitario=costo_definitivo,
                             bodega=centro_utilidad_id,
                             tipo_documento=tipo_doc_code,
                             documento_numero=doc_num,
                             tipo_documento_id=td['id'])

            # Contabilización automática mediante motor centralizado
            _contabilizar_ajuste_item(
                conn, negocio_id, prod_id, diff, costo_definitivo, comp_id,
                doc_num, td['id'], tipo_doc_code, desc_asiento=desc_asiento,
                usuario_id=session.get('usuario_id'), origen_tipo='ajuste_rapido',
                centro_utilidad_id=centro_utilidad_id
            )
                             
            adjusted_products.append(prod_id)
            
        # 4. Recalculate cost/stock for all affected products
        for p_id in adjusted_products:
            _recostear_producto(conn, negocio_id, p_id, bodega=centro_utilidad_id)
            
        conn.commit()
        return jsonify({'ok': True, 'mensaje': 'Ajuste de inventario realizado con éxito', 'numero_documento': doc_num, 'centro_utilidad_id': centro_utilidad_id})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# ── NUEVOS ENDPOINTS: INVENTARIO FISICO Y CONTABILIZACION INDIVIDUAL ───────────────────

@bp.route('/admin/inventario-distribuido/<int:negocio_id>')
def admin_inventario_distribuido(negocio_id):
    if 'usuario_id' not in session:
        return redirect(url_for('auth.admin_login'))
    conn = get_db_connection()
    try:
        contexto = _contexto_negocio(conn, negocio_id)
        if not contexto:
            return "Negocio no encontrado", 404
        if not _puede_gestionar_negocio(contexto):
            return "No autorizado para este negocio", 403

        # Obtener centros de utilidad
        centros = conn.execute("""
            SELECT id, nombre, codigo, tipo
            FROM centros_utilidad
            WHERE negocio_id = %s AND activo = TRUE
            ORDER BY codigo ASC
        """, (negocio_id,)).fetchall()
        
        centro_activo_id = session.get('centro_utilidad_id')
        if not centro_activo_id or str(centro_activo_id).lower() in ('consolidado', 'todas', 'all', 'none'):
            centro_activo_id = centros[0]['id'] if centros else 1
        else:
            try:
                centro_activo_id = int(centro_activo_id)
            except Exception:
                centro_activo_id = centros[0]['id'] if centros else 1

        return render_template('inventario_distribuido.html',
                               negocio_id=negocio_id,
                               negocio_nombre=contexto.get('negocio_nombre', ''),
                               centros_utilidad=[dict(c) for c in centros],
                               centro_activo_id=centro_activo_id)
    finally:
        conn.close()

@bp.route('/admin/inventario-fisico/<int:negocio_id>')
def admin_inventario_fisico(negocio_id):
    if 'usuario_id' not in session:
        return redirect(url_for('auth.admin_login'))
    conn = get_db_connection()
    try:
        contexto = _contexto_negocio(conn, negocio_id)
        if not contexto:
            return "Negocio no encontrado", 404
        if not _puede_gestionar_negocio(contexto):
            return "No autorizado para este negocio", 403
            
        # Obtener los tipos de documento activos de tipo 'ajuste'
        tipos_doc = conn.execute("""
            SELECT id, nombre, codigo, predeterminado
            FROM tipos_documento_negocio
            WHERE negocio_id = %s AND activo = TRUE AND tipo_movimiento = 'ajuste'
            ORDER BY nombre
        """, (negocio_id,)).fetchall()
        
        # Si no existe ninguno, creamos uno predeterminado 'AJUSTE_INV'
        if not tipos_doc:
            td = conn.execute("""
                SELECT id, nombre, codigo, predeterminado
                FROM tipos_documento_negocio
                WHERE negocio_id = %s AND (UPPER(codigo) = 'AJUSTE_INV' OR UPPER(nombre) = 'AJUSTE DE INVENTARIO')
                LIMIT 1
            """, (negocio_id,)).fetchone()
            
            if not td:
                conn.execute("""
                    INSERT INTO tipos_documento_negocio (negocio_id, nombre, codigo, tipo_movimiento, consecutivo, numero_inicio, activo, predeterminado)
                    VALUES (%s, 'Ajuste de Inventario', 'AJUSTE_INV', 'ajuste', 0, 1, TRUE, TRUE)
                """, (negocio_id,))
                conn.commit()
                td = conn.execute("""
                    SELECT id, nombre, codigo, predeterminado
                    FROM tipos_documento_negocio
                    WHERE negocio_id = %s AND UPPER(codigo) = 'AJUSTE_INV'
                    LIMIT 1
                """, (negocio_id,)).fetchone()
            tipos_doc = [td]

        # Obtener los centros de utilidad del negocio
        centros = conn.execute("""
            SELECT id, nombre, codigo, tipo
            FROM centros_utilidad
            WHERE negocio_id = %s AND activo = TRUE
            ORDER BY codigo ASC
        """, (negocio_id,)).fetchall()
        
        centro_activo_id = session.get('centro_utilidad_id')
        if not centro_activo_id or str(centro_activo_id).lower() in ('consolidado', 'todas', 'all', 'none'):
            centro_activo_id = centros[0]['id'] if centros else 1
        else:
            try:
                centro_activo_id = int(centro_activo_id)
            except Exception:
                centro_activo_id = centros[0]['id'] if centros else 1
            
        return render_template('inventario_fisico.html',
                               negocio_id=negocio_id,
                               negocio_nombre=contexto['negocio_nombre'],
                               volver_url=url_for('inventarios.admin_inventario', negocio_id=negocio_id),
                               volver_label='Inventario',
                               tipos_doc=[dict(t) for t in tipos_doc],
                               centros_utilidad=[dict(c) for c in centros],
                               centro_activo_id=centro_activo_id)
    except Exception as e:
        return f"Error: {e}", 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/ajuste-fisico/siguiente-documento')
def api_ajuste_siguiente_documento(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    tipo_doc_id = request.args.get('tipo_doc_id')
    if not tipo_doc_id:
        return jsonify({'ok': False, 'error': 'tipo_doc_id es requerido'}), 400
    conn = get_db_connection()
    try:
        td = conn.execute("""
            SELECT id, codigo, consecutivo, numero_inicio
            FROM tipos_documento_negocio
            WHERE negocio_id = %s AND id = %s
        """, (negocio_id, int(tipo_doc_id))).fetchone()
        
        if not td:
            return jsonify({'ok': False, 'error': 'Tipo de documento no encontrado'}), 404
            
        next_num = max((td['consecutivo'] or 0) + 1, (td['numero_inicio'] or 1))
        doc_num = str(next_num)
        
        return jsonify({'ok': True, 'documento_numero': doc_num, 'consecutivo': next_num})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/ajuste-fisico/guardar-item', methods=['POST'])
def api_ajuste_guardar_item(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
        
    data = request.get_json() or {}
    tipo_documento_id = data.get('tipo_documento_id')
    documento_numero = data.get('documento_numero')
    producto_id = data.get('producto_id')
    cantidad_fisica = data.get('cantidad_fisica')
    costo_unitario = data.get('costo_unitario')
    notas = data.get('notas') or ''
    tercero_id = _int_o_none(data.get('tercero_id'))
    tercero_nombre = data.get('tercero_nombre') or None
    
    # Resolver y validar sede física (Centro de Utilidad)
    centro_utilidad_id = data.get('centro_utilidad_id') or data.get('bodega') or session.get('centro_utilidad_id')
    if not centro_utilidad_id or str(centro_utilidad_id).strip().lower() in ('consolidado', 'todas', 'all', 'none'):
        return jsonify({
            'ok': False,
            'error': 'No se puede realizar un ajuste físico en la vista Consolidada. Seleccione una sede o bodega física específica.'
        }), 400
    try:
        centro_utilidad_id = int(centro_utilidad_id)
    except Exception:
        return jsonify({'ok': False, 'error': 'Identificador de sede/centro inválido'}), 400
    
    if not tipo_documento_id or not documento_numero or not producto_id or cantidad_fisica is None or costo_unitario is None:
        return jsonify({'ok': False, 'error': 'Todos los campos son requeridos'}), 400
        
    conn = get_db_connection()
    try:
        # Validar existencia de la sede física
        chk_cu = conn.execute("SELECT id, nombre, codigo FROM centros_utilidad WHERE id = %s AND negocio_id = %s AND activo = TRUE", (centro_utilidad_id, negocio_id)).fetchone()
        if not chk_cu:
            return jsonify({'ok': False, 'error': 'La sede seleccionada no existe o no pertenece a este negocio'}), 400

        # Normalizar documento_numero contra codigo del tipo doc
        td_raw = conn.execute("SELECT codigo FROM tipos_documento_negocio WHERE id=%s AND negocio_id=%s", (tipo_documento_id, negocio_id)).fetchone() if tipo_documento_id else None
        cod_t = (td_raw['codigo'] if td_raw and td_raw['codigo'] else 'AJUSTE_INV') or ''
        s_doc = str(documento_numero).strip()
        if s_doc.upper().startswith(str(cod_t).strip().upper() + '-'):
            documento_numero = s_doc[len(str(cod_t).strip()) + 1:].strip()
        elif s_doc.upper().startswith('AJUSTE_INV-'):
            documento_numero = s_doc[len('AJUSTE_INV'):].lstrip('-').strip()
    
        # 1. Obtener producto y stock actual en la sede específica
        prod = conn.execute("SELECT nombre, categoria FROM productos WHERE id=%s AND negocio_id=%s", (producto_id, negocio_id)).fetchone()
        if not prod:
            return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404
            
        saldo = conn.execute("SELECT stock, costo_und, valor_existencia FROM saldos_inventario WHERE negocio_id=%s AND producto_id=%s AND bodega=%s", (negocio_id, producto_id, centro_utilidad_id)).fetchone()
        stock_sistema = float(saldo['stock'] if saldo else 0.0)
        diff = float(cantidad_fisica) - stock_sistema
        es_conforme = abs(diff) < 0.000001
            
        # Verificar si el periodo está cerrado
        _verificar_periodo_cerrado(conn, negocio_id, date.today())

        # 2. Verificar si existe el agrupador de movimientos en esta sesión
        tipo_doc = conn.execute("SELECT id, codigo, consecutivo, numero_inicio FROM tipos_documento_negocio WHERE id=%s AND negocio_id=%s", (tipo_documento_id, negocio_id)).fetchone()
        if not tipo_doc:
            return jsonify({'ok': False, 'error': 'Tipo de documento no válido'}), 400
            
        tipo_code = tipo_doc['codigo'] or 'AJUSTE_INV'

        comp = conn.execute("""
            SELECT DISTINCT comprobante_id AS id FROM movimientos_contables 
            WHERE negocio_id=%s AND numero_documento=%s AND tipo_documento=%s
            LIMIT 1
        """, (negocio_id, str(documento_numero), tipo_code)).fetchone()
        
        doc_num_final = documento_numero
        comp_id = None
        consecutivo_actualizado = False
        
        if comp:
            comp_id = comp['id']
            desc_asiento = f"Ajuste físico de inventario - {documento_numero} ({chk_cu['codigo']})"
        else:
            # Es el primer item: consumimos el consecutivo en la base de datos de manera atómica
            res_num, _ = obtener_siguiente_consecutivo(conn, negocio_id, tipo_documento_id)
            if not res_num:
                res_num = str(max((tipo_doc['consecutivo'] or 0) + 1, (tipo_doc['numero_inicio'] or 1)))
                conn.execute("UPDATE tipos_documento_negocio SET consecutivo = %s WHERE id = %s", (int(res_num), tipo_documento_id))
            
            doc_num_final = str(int(res_num))
            desc_asiento = f"Ajuste físico de inventario - {doc_num_final} ({chk_cu['codigo']})"
            comp_id = conn.execute("SELECT nextval('seq_comprobante_id')").fetchone()[0]
            consecutivo_actualizado = True

        # 3. Ejecutar ajuste mediante motor unificado (genera acta inmutable, kardex, recosteo y contabilidad)
        modalidad_conteo = data.get('modalidad') or 'completo'
        res_ajuste = registrar_conteo_fisico_unificado(
            conn, negocio_id, producto_id, cantidad_fisica,
            centro_utilidad_id=centro_utilidad_id,
            usuario_id=session.get('usuario_id'),
            usuario_nombre=session.get('nombre') or session.get('nombre_usuario'),
            modulo_origen='inventario_fisico',
            metodologia=modalidad_conteo,
            notas=notas,
            costo_unitario=costo_unitario,
            documento_numero=doc_num_final,
            tipo_documento_id=tipo_documento_id,
            tipo_doc_codigo=tipo_code,
            tercero_id=tercero_id,
            tercero_nombre=tercero_nombre,
            comp_id=comp_id,
            contabilizar=True
        )
        costo_definitivo = res_ajuste['costo_definitivo']
        diff = res_ajuste['diferencia']
        es_conforme = res_ajuste['es_conforme']
        
        # 5. Auto-guardar cotización de compra si hay proveedor y costo en entrada
        cotizacion_creada = False
        if not es_conforme and tercero_id and costo_definitivo > 0 and diff > 0:
            from datetime import timedelta
            f_cot = date.today()
            f_vence = f_cot + timedelta(days=180)
            # Buscar presentación "Unidad" por defecto
            pres_unidad = conn.execute("SELECT id FROM presentaciones WHERE LOWER(nombre) = 'unidad' LIMIT 1").fetchone()
            pres_id_default = pres_unidad['id'] if pres_unidad else None
            precio_cot = float(costo_definitivo)
            
            cot_row = conn.execute("""
                SELECT id FROM cotizaciones_compras
                WHERE tercero_id = %s AND item_id = %s
                  AND (presentacion_id = %s OR (presentacion_id IS NULL AND %s IS NULL))
                LIMIT 1
            """, (tercero_id, producto_id, pres_id_default, pres_id_default)).fetchone()
            
            if cot_row:
                conn.execute("""
                    UPDATE cotizaciones_compras
                    SET precio = %s, fecha_cotizacion = %s, fecha_vencimiento = %s,
                        validada_proveedor = TRUE, updated_at = NOW()
                    WHERE id = %s
                """, (precio_cot, f_cot, f_vence, cot_row['id']))
            else:
                conn.execute("""
                    INSERT INTO cotizaciones_compras
                        (negocio_id, tercero_id, item_id, fecha_cotizacion, fecha_vencimiento,
                         descripcion_presentacion, unidades_item, precio, origen,
                         validada_proveedor, updated_at, presentacion_id)
                    VALUES (%s, %s, %s, %s, %s, 'Unidad', 1, %s, 'ajuste_fisico', TRUE, NOW(), %s)
                """, (negocio_id, tercero_id, producto_id, f_cot, f_vence, precio_cot, pres_id_default))
            cotizacion_creada = True
        
# Contabilización ejecutada dentro de registrar_conteo_fisico_unificado
            
        conn.commit()
        return jsonify({
            'ok': True,
            'mensaje': f'{"Conteo verificado (sin diferencias)" if es_conforme else "Ajuste"} en {chk_cu["codigo"]} registrado y contabilizado con éxito',
            'es_conforme': es_conforme,
            'documento_numero': doc_num_final,
            'consecutivo_actualizado': consecutivo_actualizado,
            'cotizacion_creada': cotizacion_creada,
            'recosteo_previo': res_ajuste['recosteo_previo'],
            'warnings': [],
            'centro_utilidad_id': centro_utilidad_id
        })
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/ajuste-fisico/documento/<documento_numero>/items')
def api_ajuste_documento_items(negocio_id, documento_numero):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    conn = get_db_connection()
    try:
        rows = conn.execute("""
            SELECT m.id, m.producto_id, m.nombre_producto, m.cantidad, m.tipo, m.costo_und, m.valor_total,
                   m.stock_anterior, m.stock_nuevo, m.created_at, m.bodega AS centro_utilidad_id,
                   cu.nombre AS centro_nombre, cu.codigo AS centro_codigo,
                   p.categoria
            FROM movimientos_inventario m
            JOIN productos p ON p.id = m.producto_id
            LEFT JOIN centros_utilidad cu ON cu.id = m.bodega AND cu.negocio_id = m.negocio_id
            WHERE m.negocio_id = %s AND m.documento_numero = %s AND m.motivo IN ('ajuste', 'conteo_conforme')
            ORDER BY m.id DESC
        """, (negocio_id, documento_numero)).fetchall()
        return jsonify({'ok': True, 'items': [dict(r) for r in rows]})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/ajuste-fisico/historial')
def api_ajuste_historial(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    conn = get_db_connection()
    try:
        centro_id_filtro = request.args.get('centro_utilidad_id')
        where_extra = ""
        params = [negocio_id, negocio_id]
        if centro_id_filtro and str(centro_id_filtro).lower() not in ('consolidado', 'todas', 'all', 'none'):
            where_extra = " AND m.bodega = %s"
            params.append(int(centro_id_filtro))

        # Agrupar documentos de ajuste físico estrictamente por número de documento
        rows = conn.execute(f"""
            WITH cont AS (
                SELECT numero_documento,
                       SUM(CASE WHEN tipo IN ('debito', 'D') THEN monto ELSE 0 END) AS total_debitos
                FROM movimientos_contables
                WHERE negocio_id = %s AND (origen_tipo IN ('ajuste_fisico', 'ajuste_inventario') OR concepto ILIKE '%%ajuste%%' OR concepto ILIKE '%%conteo%%')
                GROUP BY numero_documento
            )
            SELECT m.documento_numero, 
                   MAX(m.created_at) AS fecha, 
                   COALESCE(MAX(c.total_debitos), SUM(m.valor_total), 0) AS total_debitos, 
                   COUNT(DISTINCT m.producto_id) AS total_items,
                   m.bodega AS centro_utilidad_id,
                   cu.nombre AS centro_nombre, 
                   cu.codigo AS centro_codigo
            FROM movimientos_inventario m
            LEFT JOIN cont c ON c.numero_documento = m.documento_numero
            LEFT JOIN centros_utilidad cu ON cu.id = m.bodega AND cu.negocio_id = m.negocio_id
            WHERE m.negocio_id = %s AND m.motivo IN ('ajuste', 'conteo_conforme') {where_extra}
            GROUP BY m.documento_numero, m.bodega, cu.nombre, cu.codigo
            ORDER BY fecha DESC
        """, tuple(params)).fetchall()
        return jsonify({'ok': True, 'historial': [dict(r) for r in rows]})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/ajuste-fisico/documento/<documento_numero>/detalles')
def api_ajuste_documento_detalles(negocio_id, documento_numero):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    conn = get_db_connection()
    try:
        # Obtener los items del Kardex
        items = conn.execute("""
            SELECT m.producto_id, m.nombre_producto, m.cantidad, m.tipo, m.costo_und, m.valor_total,
                   m.stock_anterior, m.stock_nuevo, m.bodega AS centro_utilidad_id,
                   cu.nombre AS centro_nombre, cu.codigo AS centro_codigo,
                   p.categoria
            FROM movimientos_inventario m
            JOIN productos p ON p.id = m.producto_id
            LEFT JOIN centros_utilidad cu ON cu.id = m.bodega AND cu.negocio_id = m.negocio_id
            WHERE m.negocio_id = %s AND m.documento_numero = %s AND m.motivo IN ('ajuste', 'conteo_conforme')
            ORDER BY m.id
        """, (negocio_id, documento_numero)).fetchall()
        
        # Obtener el asiento contable individualizado filtrado por ajuste
        asiento = conn.execute("""
            SELECT mc.cuenta, c.nombre AS cuenta_nombre, mc.concepto, mc.tipo, mc.monto, p.nombre AS producto_nombre,
                   mc.centro_utilidad_id, cu.nombre AS centro_nombre, cu.codigo AS centro_codigo
            FROM movimientos_contables mc
            JOIN cuentas_puc c ON c.id = mc.cuenta_id
            LEFT JOIN productos p ON p.id = mc.producto_id
            LEFT JOIN centros_utilidad cu ON cu.id = mc.centro_utilidad_id AND cu.negocio_id = mc.negocio_id
            WHERE mc.negocio_id = %s AND mc.numero_documento = %s
              AND (mc.origen_tipo IN ('ajuste_fisico', 'ajuste_inventario') OR mc.concepto ILIKE '%%ajuste%%')
            ORDER BY mc.id
        """, (negocio_id, documento_numero)).fetchall()
        
        return jsonify({
            'ok': True,
            'items': [dict(i) for i in items],
            'asiento': [dict(a) for a in asiento]
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def _pdf_tabla(pdf, col_w, headers, filas, aligns=None, wrap_col=0, alto_linea=5.5):
    pdf.set_font('Helvetica', 'B', 7.5)
    pdf.set_fill_color(230, 230, 230)
    for i, h in enumerate(headers):
        pdf.cell(col_w[i], 6, h, border=1, align='C', fill=True)
    pdf.ln()
    pdf.set_font('Helvetica', '', 7.5)
    for fila in filas:
        txt = fila[wrap_col]
        lineas = pdf.multi_cell(col_w[wrap_col], alto_linea, txt, split_only=True)
        alto_fila = max(len(lineas) * alto_linea, alto_linea)
        if pdf.get_y() + alto_fila > pdf.page_break_trigger:
            pdf.add_page()
            pdf.set_font('Helvetica', 'B', 7.5)
            pdf.set_fill_color(230, 230, 230)
            for i, h in enumerate(headers):
                pdf.cell(col_w[i], 6, h, border=1, align='C', fill=True)
            pdf.ln()
            pdf.set_font('Helvetica', '', 7.5)
        x0 = pdf.get_x()
        y0 = pdf.get_y()
        x_cur = x0
        for i, val in enumerate(fila):
            if i == wrap_col:
                pdf.set_xy(x_cur, y0)
                pdf.multi_cell(col_w[i], alto_linea, val, border=1, align='L')
            else:
                pdf.set_xy(x_cur, y0)
                pdf.cell(col_w[i], alto_fila, val, border=1, align=(aligns[i] if aligns else 'C'))
            x_cur += col_w[i]
        pdf.set_xy(pdf.l_margin, y0 + alto_fila)


def _pdf_documento_ajuste(nombre_negocio, doc_num, fecha_str, items, asiento, sede_str=None):
    pdf = FPDF(format='letter', unit='mm')
    pdf.set_auto_page_break(auto=True, margin=14)
    pdf.add_page()

    pdf.set_font('Helvetica', 'B', 15)
    pdf.cell(0, 9, _pdf_sanitize(nombre_negocio), ln=1, align='C')
    pdf.set_font('Helvetica', 'B', 11)
    pdf.cell(0, 6, 'Inventario Físico', ln=1, align='C')
    if sede_str:
        pdf.set_font('Helvetica', 'B', 9)
        pdf.cell(0, 5, f'Sede / Centro: {_pdf_sanitize(sede_str)}', ln=1, align='C')
    pdf.set_font('Helvetica', '', 9)
    pdf.cell(0, 5, f'Documento: {_pdf_sanitize(doc_num)}', ln=1, align='C')
    if fecha_str:
        pdf.cell(0, 5, f'Fecha: {_pdf_sanitize(fecha_str)}', ln=1, align='C')

    sobr_cant = sum(float(it['cantidad'] or 0) for it in items if it['tipo'] == 'entrada')
    sobr_valor = sum(float(it['valor_total'] or 0) for it in items if it['tipo'] == 'entrada')
    falt_cant = sum(abs(float(it['cantidad'] or 0)) for it in items if it['tipo'] != 'entrada')
    falt_valor = sum(float(it['valor_total'] or 0) for it in items if it['tipo'] != 'entrada')

    pdf.ln(2)
    pdf.set_font('Helvetica', 'B', 10)
    pdf.cell(0, 6, f"Total ítems: {len(items)}    Sobrantes: {_pdf_money(sobr_cant)} und / ${_pdf_money(sobr_valor)}    Faltantes: {_pdf_money(falt_cant)} und / ${_pdf_money(falt_valor)}", ln=1)
    pdf.ln(2)

    pdf.set_font('Helvetica', 'B', 10)
    pdf.cell(0, 6, 'Movimientos de Inventario (Kardex)', ln=1)
    kardex = []
    for it in items:
        nombre = _pdf_sanitize(it['nombre_producto'])[:70]
        if it.get('categoria'):
            nombre += ' - ' + _pdf_sanitize(it['categoria'])
        kardex.append([
            nombre,
            'Sobrante' if it['tipo'] == 'entrada' else 'Faltante',
            _pdf_money(it['cantidad']),
            _pdf_money(it['costo_und']),
            _pdf_money(it['valor_total']),
        ])
    _pdf_tabla(pdf, [62, 16, 16, 22, 24],
               ['Insumo', 'Tipo', 'Cant.', 'Costo Und', 'Valor'],
               kardex, aligns=['L', 'C', 'C', 'R', 'R'])

    pdf.ln(3)
    pdf.set_font('Helvetica', 'B', 10)
    pdf.cell(0, 6, 'Asiento Contable Detallado', ln=1)
    if asiento:
        filas_asiento = []
        for a in asiento:
            nombre_cuenta = _pdf_sanitize(a['cuenta_nombre'])
            if a.get('concepto'):
                nombre_cuenta += '\nConcepto: ' + _pdf_sanitize(a['concepto'])
            filas_asiento.append([
                _pdf_sanitize(a['cuenta']),
                nombre_cuenta,
                _pdf_sanitize(a['tipo']),
                _pdf_money(a['monto']),
            ])
        _pdf_tabla(pdf, [22, 82, 14, 30],
                   ['Cuenta', 'Nombre / Concepto', 'T', 'Monto'],
                   filas_asiento, aligns=['C', 'L', 'C', 'R'], wrap_col=1)
        total_d = sum(float(a['monto'] or 0) for a in asiento if a['tipo'] in ('D', 'debito'))
        total_c = sum(float(a['monto'] or 0) for a in asiento if a['tipo'] in ('C', 'credito'))
        pdf.set_font('Helvetica', 'B', 8)
        pdf.cell(0, 6, f'Débitos totales: ${_pdf_money(total_d)}    Créditos totales: ${_pdf_money(total_c)}', ln=1)
    else:
        pdf.set_font('Helvetica', 'I', 8)
        pdf.cell(0, 6, 'Este documento no generó movimientos contables (sin parametrización).', ln=1)

    _pdf_firma_tuctuc(pdf)

    return pdf


@bp.route('/api/inventario/<int:negocio_id>/ajuste-fisico/documento/<documento_numero>/pdf')
def api_ajuste_documento_pdf(negocio_id, documento_numero):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    if FPDF is None:
        return jsonify({'ok': False, 'error': 'PDF no disponible (falta fpdf2)'}), 500
    conn = get_db_connection()
    try:
        contexto = _contexto_negocio(conn, negocio_id)
        nombre_negocio = (contexto.get('negocio_nombre') or 'Negocio') if contexto else 'Negocio'
        fecha_row = conn.execute("""
            SELECT MAX(m.created_at) AS fecha, m.bodega, cu.nombre AS centro_nombre, cu.codigo AS centro_codigo
            FROM movimientos_inventario m
            LEFT JOIN centros_utilidad cu ON cu.id = m.bodega AND cu.negocio_id = m.negocio_id
            WHERE m.negocio_id = %s AND m.documento_numero = %s AND m.motivo IN ('ajuste', 'conteo_conforme')
            GROUP BY m.bodega, cu.nombre, cu.codigo
        """, (negocio_id, documento_numero)).fetchone()
        fecha_str = fecha_row['fecha'].strftime('%Y-%m-%d %H:%M') if fecha_row and fecha_row['fecha'] else ''
        sede_str = f"{fecha_row['centro_codigo']} - {fecha_row['centro_nombre']}" if (fecha_row and fecha_row['centro_nombre']) else None
        items = conn.execute("""
            SELECT m.producto_id, m.nombre_producto, m.cantidad, m.tipo, m.costo_und, m.valor_total,
                   m.stock_anterior, m.stock_nuevo, p.categoria
            FROM movimientos_inventario m
            JOIN productos p ON p.id = m.producto_id
            WHERE m.negocio_id = %s AND m.documento_numero = %s AND m.motivo IN ('ajuste', 'conteo_conforme')
            ORDER BY m.id
        """, (negocio_id, documento_numero)).fetchall()
        asiento = conn.execute("""
            SELECT mc.cuenta, c.nombre AS cuenta_nombre, mc.concepto, mc.tipo, mc.monto, p.nombre AS producto_nombre
            FROM movimientos_contables mc
            JOIN cuentas_puc c ON c.id = mc.cuenta_id
            LEFT JOIN productos p ON p.id = mc.producto_id
            WHERE mc.negocio_id = %s AND mc.numero_documento = %s
              AND (mc.origen_tipo IN ('ajuste_fisico', 'ajuste_inventario') OR mc.concepto ILIKE '%%ajuste%%')
            ORDER BY mc.id
        """, (negocio_id, documento_numero)).fetchall()
        pdf = _pdf_documento_ajuste(
            nombre_negocio, documento_numero, fecha_str,
            [dict(i) for i in items], [dict(a) for a in asiento], sede_str=sede_str)
        resp = Response(bytes(pdf.output()), mimetype='application/pdf')
        resp.headers['Content-Disposition'] = f"inline; filename=ajuste_fisico_{documento_numero}.pdf"
        return resp
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()

def api_mantenimiento_modificar_documento(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
        
    data = request.get_json() or {}
    tipo_documento = data.get('tipo_documento')
    documento_numero = data.get('documento_numero')
    nueva_fecha = data.get('nueva_fecha')
    nuevo_tercero_id = data.get('nuevo_tercero_id')
    
    if not tipo_documento or not documento_numero:
        return jsonify({'ok': False, 'error': 'tipo_documento y documento_numero son requeridos'}), 400
        
    if not nueva_fecha and nuevo_tercero_id is None:
        return jsonify({'ok': False, 'error': 'Se requiere al menos un atributo a modificar (nueva_fecha o nuevo_tercero_id)'}), 400
        
    conn = get_db_connection()
    try:
        # 1. Resolver tercero si nuevo_tercero_id es provisto
        tercero_nombre = None
        if nuevo_tercero_id is not None:
            tercero = conn.execute("SELECT nombre FROM terceros WHERE id = %s", (int(nuevo_tercero_id),)).fetchone()
            if not tercero:
                return jsonify({'ok': False, 'error': f'Tercero con ID {nuevo_tercero_id} no encontrado'}), 404
            tercero_nombre = tercero['nombre']
            
        # 2. Buscar si existe pedido relacionado
        pedido_row = None
        try:
            pedido_id = int(documento_numero)
            pedido_row = conn.execute("SELECT id, tipo_documento_id FROM pedidos WHERE id = %s AND negocio_id = %s", (pedido_id, negocio_id)).fetchone()
        except ValueError:
            pass
            
        if not pedido_row:
            pedido_row = conn.execute("SELECT id, tipo_documento_id FROM pedidos WHERE UPPER(numero_documento) = UPPER(%s) AND negocio_id = %s", (documento_numero, negocio_id)).fetchone()

        # 3. Resolver tipo_documento_id de forma robusta
        tipo_documento_id = None
        try:
            tipo_documento_id = int(tipo_documento)
        except ValueError:
            row_td = conn.execute("""
                SELECT id FROM tipos_documento_negocio 
                WHERE negocio_id = %s AND (LOWER(codigo) = LOWER(%s) OR LOWER(nombre) = LOWER(%s))
            """, (negocio_id, tipo_documento, tipo_documento)).fetchone()
            if row_td:
                tipo_documento_id = row_td['id']

        if pedido_row and not tipo_documento_id:
            tipo_documento_id = pedido_row['tipo_documento_id']
            
        # 4. Determinar cláusula WHERE para movimientos_inventario
        if tipo_documento_id:
            where_inv = "negocio_id = %s AND tipo_documento_id = %s AND documento_numero = %s"
            params_inv = [negocio_id, tipo_documento_id, documento_numero]
        else:
            # Fallback legacy
            if pedido_row:
                where_inv = """
                    negocio_id = %s AND (
                        (referencia_tipo IN ('pedido', 'pedido_tienda', 'pedido_restaurante') AND referencia_id = %s)
                        OR (LOWER(tipo_documento) = LOWER(%s) AND LOWER(documento_numero) = LOWER(%s))
                    )
                """
                params_inv = [negocio_id, pedido_row['id'], tipo_documento, documento_numero]
            else:
                where_inv = "negocio_id = %s AND LOWER(tipo_documento) = LOWER(%s) AND LOWER(documento_numero) = LOWER(%s)"
                params_inv = [negocio_id, tipo_documento, documento_numero]
            
        # 5. Obtener productos afectados ANTES de cualquier modificación para poder recostearlos
        productos_afectados = [r['producto_id'] for r in conn.execute(f"SELECT DISTINCT producto_id FROM movimientos_inventario WHERE {where_inv}", tuple(params_inv)).fetchall()]
        
        # 6. Aplicar modificaciones en movimientos_inventario (Kardex)
        if nueva_fecha:
            conn.execute(f"""
                UPDATE movimientos_inventario
                SET documento_fecha = %s,
                    created_at = %s::date + (created_at::time)
                WHERE {where_inv}
            """, [nueva_fecha, nueva_fecha] + params_inv)
            
        if nuevo_tercero_id is not None:
            conn.execute(f"""
                UPDATE movimientos_inventario
                SET proveedor_id = %s,
                    proveedor_nombre = %s
                WHERE {where_inv}
            """, [int(nuevo_tercero_id), tercero_nombre] + params_inv)
            
        # 7. Aplicar modificaciones en comprobantes_contables
        if tipo_documento_id:
            where_comp = "negocio_id = %s AND tipo_documento_id = %s AND numero_documento = %s"
            params_comp = [negocio_id, tipo_documento_id, documento_numero]
        else:
            # Fallback legacy
            origen_id_str = f"{tipo_documento}:{documento_numero}"
            pedido_id_str = str(pedido_row['id']) if pedido_row else None
            where_comp = """
                negocio_id = %s AND (
                    (origen_tipo = 'pedido' AND origen_id = %s)
                    OR (origen_tipo IS NOT NULL AND LOWER(origen_id) = LOWER(%s))
                    OR (numero_documento ILIKE %s)
                )
            """
            params_comp = [negocio_id, pedido_id_str, origen_id_str, f'%{documento_numero}%']
        
        if nueva_fecha:
            conn.execute(f"""
                UPDATE movimientos_contables
                SET fecha = %s,
                    created_at = %s::date + (created_at::time)
                WHERE {where_comp}
            """, [nueva_fecha, nueva_fecha] + params_comp)
            
        if nuevo_tercero_id is not None:
            conn.execute(f"""
                UPDATE movimientos_contables
                SET tercero_id = %s
                WHERE {where_comp}
            """, [int(nuevo_tercero_id)] + params_comp)
            
        # 8. Aplicar modificaciones en pedidos (ventas)
        if pedido_row:
            if nueva_fecha:
                conn.execute("""
                    UPDATE pedidos
                    SET fecha = %s,
                        created_at = %s::date + (created_at::time)
                    WHERE id = %s AND negocio_id = %s
                """, (nueva_fecha, nueva_fecha, pedido_row['id'], negocio_id))
            if nuevo_tercero_id is not None:
                update_fields = ["id_tercero = %s"]
                update_params = [int(nuevo_tercero_id)]
                
                # Obtener columnas de tabla pedidos de manera segura
                ped_cols = [c['column_name'] for c in conn.execute("""
                    SELECT column_name FROM information_schema.columns 
                    WHERE table_name = 'pedidos'
                """).fetchall()]
                
                if 'cliente_id' in ped_cols:
                    update_fields.append("cliente_id = %s")
                    update_params.append(int(nuevo_tercero_id))
                if 'nombre_cliente' in ped_cols:
                    update_fields.append("nombre_cliente = %s")
                    update_params.append(tercero_nombre)
                    
                query_ped = f"UPDATE pedidos SET {', '.join(update_fields)} WHERE id = %s AND negocio_id = %s"
                conn.execute(query_ped, tuple(update_params + [pedido_row['id'], negocio_id]))
                
        # 9. Aplicar modificaciones en saldo_por_documentos
        if tipo_documento_id:
            where_saldo = "negocio_id = %s AND tipo_documento_id = %s AND numero_documento = %s"
            params_saldo = [negocio_id, tipo_documento_id, documento_numero]
        else:
            # Fallback legacy
            where_saldo = """
                negocio_id = %s AND (
                    (tipo_documento = %s AND numero_documento = %s)
                    OR (tipo_documento_id IS NOT NULL AND numero_documento = %s)
                )
            """
            params_saldo = [negocio_id, tipo_documento, documento_numero, documento_numero]
        
        if nueva_fecha:
            conn.execute(f"""
                UPDATE saldo_por_documentos
                SET fecha_hora = %s::date + (fecha_hora::time),
                    created_at = %s::date + (created_at::time)
                WHERE {where_saldo}
            """, [nueva_fecha, nueva_fecha] + params_saldo)
            
        if nuevo_tercero_id is not None:
            conn.execute(f"""
                UPDATE saldo_por_documentos
                SET tercero_id = %s
                WHERE {where_saldo}
            """, [int(nuevo_tercero_id)] + params_saldo)
            
        # 10. Recosteo retroactivo de todos los productos afectados
        for p_id in productos_afectados:
            _recostear_producto(conn, negocio_id, p_id)
            
        conn.commit()
        return jsonify({'ok': True, 'mensaje': 'Documento modificado y propagado con éxito en todo el sistema.'})
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()

@bp.route('/api/inventario/<int:negocio_id>/libro-actas')
def api_libro_actas(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _, err = _validar_negocio_json(conn, negocio_id)
        if err:
            return err
        rows = conn.execute("""
            SELECT a.id, a.producto_id, a.producto_nombre,
                   TO_CHAR(a.fecha_hora, 'DD/MM/YYYY HH24:MI') AS fecha_txt,
                   a.usuario_nombre, a.modulo_origen, a.metodologia,
                   a.tipo_documento, a.documento_numero,
                   a.cantidad_contada, a.stock_sistema, a.diferencia,
                   a.costo_unitario, a.valor_diferencia, a.notas,
                   COALESCE(cu.nombre, '') AS sede_nombre
            FROM inventario_fisico_actas a
            LEFT JOIN centros_utilidad cu ON cu.id = a.centro_utilidad_id
            WHERE a.negocio_id = %s
            ORDER BY a.fecha_hora DESC NULLS LAST, a.id DESC
            LIMIT 500
        """, (negocio_id,)).fetchall()
        actas = []
        for r in rows:
            actas.append({
                'id': r['id'],
                'producto_id': r['producto_id'],
                'producto_nombre': r['producto_nombre'] or '',
                'fecha_txt': r['fecha_txt'] or '',
                'usuario_nombre': r['usuario_nombre'] or '',
                'modulo_origen': r['modulo_origen'] or '',
                'metodologia': r['metodologia'] or '',
                'tipo_documento': r['tipo_documento'] or '',
                'documento_numero': r['documento_numero'] or '',
                'cantidad_contada': float(r['cantidad_contada'] or 0),
                'stock_sistema': float(r['stock_sistema'] or 0),
                'diferencia': float(r['diferencia'] or 0),
                'costo_unitario': float(r['costo_unitario'] or 0),
                'valor_diferencia': float(r['valor_diferencia'] or 0),
                'notas': r['notas'] or '',
                'sede_nombre': r['sede_nombre'] or '',
            })
        return jsonify({'ok': True, 'actas': actas})
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/configuracion-mod', methods=['GET', 'POST'])
def api_configuracion_mod(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        if request.method == 'POST':
            data = request.get_json(silent=True) or {}
            try:
                costo_hora = max(0.0, float(data.get('costo_hora_mod', 0)))
            except (ValueError, TypeError):
                costo_hora = 0.0
            try:
                horas_semana = max(1.0, float(data.get('horas_semana_mod', 42.0)))
            except (ValueError, TypeError):
                horas_semana = 42.0
            try:
                dias_semana = max(1.0, float(data.get('dias_semana_mod', 6.0)))
            except (ValueError, TypeError):
                dias_semana = 6.0
            try:
                personas = max(1.0, float(data.get('personas_mod', 1.0)))
            except (ValueError, TypeError):
                personas = 1.0
            mod_activo = data.get('mod_activo_mod', True)
            mod_activo = False if mod_activo in (False, 0, '0', 'false', 'False') else True

            conn.execute("""
                INSERT INTO config_negocio (tercero_id, costo_hora_mod, horas_semana_mod, dias_semana_mod, personas_mod, mod_activo_mod, updated_at)
                VALUES (%s, %s, %s, %s, %s, %s, NOW())
                ON CONFLICT (tercero_id) DO UPDATE
                SET costo_hora_mod = EXCLUDED.costo_hora_mod,
                    horas_semana_mod = EXCLUDED.horas_semana_mod,
                    dias_semana_mod = EXCLUDED.dias_semana_mod,
                    personas_mod = EXCLUDED.personas_mod,
                    mod_activo_mod = EXCLUDED.mod_activo_mod,
                    updated_at = NOW()
            """, (negocio_id, costo_hora, horas_semana, dias_semana, personas, mod_activo))
            conn.commit()
            return jsonify({
                'ok': True,
                'costo_hora_mod': costo_hora,
                'horas_semana_mod': horas_semana,
                'dias_semana_mod': dias_semana,
                'personas_mod': personas,
                'mod_activo_mod': mod_activo
            })
        else:
            row = conn.execute("SELECT costo_hora_mod, horas_semana_mod, dias_semana_mod, personas_mod, mod_activo_mod FROM config_negocio WHERE tercero_id = %s", (negocio_id,)).fetchone()
            costo_hora = float(row['costo_hora_mod']) if row and row['costo_hora_mod'] is not None else 0.0
            horas_semana = float(row['horas_semana_mod']) if row and row.get('horas_semana_mod') is not None else 42.0
            dias_semana = float(row['dias_semana_mod']) if row and row.get('dias_semana_mod') is not None else 6.0
            personas = float(row['personas_mod']) if row and row.get('personas_mod') is not None else 1.0
            mod_activo = bool(row['mod_activo_mod']) if row and row.get('mod_activo_mod') is not None else True
            return jsonify({
                'ok': True,
                'costo_hora_mod': costo_hora,
                'horas_semana_mod': horas_semana,
                'dias_semana_mod': dias_semana,
                'personas_mod': personas,
                'mod_activo_mod': mod_activo
            })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/producto/<int:producto_id>/tiempos-mod', methods=['POST'])
def api_producto_tiempos_mod(negocio_id, producto_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    from ..db import get_db_connection
    data = request.get_json(silent=True) or {}
    prep = data.get('tiempo_preparacion_min')
    ens = data.get('tiempo_ensamble_min')
    conn = get_db_connection()
    try:
        sets = []
        params = []
        if prep is not None:
            sets.append("tiempo_preparacion_min = %s")
            params.append(max(0.0, float(prep)))
        if ens is not None:
            sets.append("tiempo_ensamble_min = %s")
            params.append(max(0.0, float(ens)))
        if not sets:
            return jsonify({'ok': False, 'error': 'No se enviaron tiempos para actualizar'}), 400
        params.extend([producto_id, negocio_id])
        conn.execute(f"""
            UPDATE productos
            SET {', '.join(sets)}
            WHERE id = %s AND negocio_id = %s
        """, tuple(params))
        conn.commit()
        return jsonify({'ok': True})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/reporte-ventas-costos')
def api_reporte_ventas_costos(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    
    desde = request.args.get('desde')
    hasta = request.args.get('hasta')
    centro_utilidad_id = request.args.get('centro_utilidad_id')
    if not desde or not hasta:
        return jsonify({'ok': False, 'error': 'Debe especificar las fechas desde y hasta'}), 400
    try:
        hora_desde = _validar_hora(request.args.get('hora_desde'))
        hora_hasta = _validar_hora(request.args.get('hora_hasta'))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
        
    conn = get_db_connection()
    try:
        cfg_row = conn.execute("SELECT costo_hora_mod, horas_semana_mod, dias_semana_mod, personas_mod, mod_activo_mod FROM config_negocio WHERE tercero_id = %s", (negocio_id,)).fetchone()
        costo_hora_mod = float(cfg_row['costo_hora_mod']) if cfg_row and cfg_row['costo_hora_mod'] is not None else 0.0
        horas_semana_mod = float(cfg_row['horas_semana_mod']) if cfg_row and cfg_row.get('horas_semana_mod') is not None else 42.0
        dias_semana_mod = float(cfg_row['dias_semana_mod']) if cfg_row and cfg_row.get('dias_semana_mod') is not None else 6.0
        personas_mod = float(cfg_row['personas_mod']) if cfg_row and cfg_row.get('personas_mod') is not None else 1.0
        mod_activo_mod = bool(cfg_row['mod_activo_mod']) if cfg_row and cfg_row.get('mod_activo_mod') is not None else True
        costo_hora_ef = costo_hora_mod if mod_activo_mod else 0.0

        datos = _query_reporte_ventas_costos(conn, negocio_id, desde, hasta, centro_utilidad_id=centro_utilidad_id, costo_hora_mod=costo_hora_ef, personas_mod=personas_mod, hora_desde=hora_desde, hora_hasta=hora_hasta)

        # Resumen de alertas de auditoría
        alertas = {
            'total_con_desfase': sum(1 for d in datos if d.get('tiene_desfase')),
            'total_con_costo_cero': sum(1 for d in datos if d.get('tiene_costo_cero')),
            'total_con_margen_neg': sum(1 for d in datos if d.get('tiene_margen_negativo')),
            'desfase_neto_total': sum(d.get('desfase_kardex', 0) for d in datos if d.get('tiene_desfase')),
            'desfase_abs_total': sum(abs(d.get('desfase_kardex', 0)) for d in datos if d.get('tiene_desfase')),
        }

        return jsonify({
            'ok': True,
            'reporte': datos,
            'costo_hora_mod': costo_hora_mod,
            'horas_semana_mod': horas_semana_mod,
            'dias_semana_mod': dias_semana_mod,
            'personas_mod': personas_mod,
            'mod_activo_mod': mod_activo_mod,
            'alertas': alertas
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def _validar_hora(valor):
    """HH:MM 24h validada o None si vacia. ValueError si malformada."""
    import re
    if valor is None:
        return None
    v = str(valor).strip()
    if not v:
        return None
    if not re.match(r'^([01]\d|2[0-3]):[0-5]\d$', v):
        raise ValueError('hora invalida: %r (use HH:MM 24h)' % (valor,))
    return v


def _fin_minuto(hh):
    """Minuto siguiente a HH:MM, o None si es 23:59 (nada que recortar).

    El tope se calcula en Python porque PG envuelve la aritmetica de time:
    '23:59'::time + interval '1 minute' da 00:00, no 24:00 (verificado
    2026-11-22: ese wrapage dejaba el reporte vacio).
    """
    tot = int(hh[:2]) * 60 + int(hh[3:5]) + 1
    if tot >= 24 * 60:
        return None
    return '%02d:%02d' % (tot // 60, tot % 60)


def _cond_horas_ventas(hora_desde, hora_hasta):
    """(sql, params) filtro horario sobre created_at::time.

    Vacias = sin filtro. Solo una = cota abierta. desde > hasta =
    ventana trasnoche (OR). El hasta incluye el minuto completo (< min
    siguiente). La fecha de negocio sigue mandando en fechas;
    la hora sale de created_at (ped.fecha es DATE, sin hora).
    """
    base = 'COALESCE(ped.created_at, ped.fecha::timestamp)::time'
    lo = base + ' >= %s'
    fin = _fin_minuto(hora_hasta) if hora_hasta else None
    hi = base + ' < %s' if fin else None
    if hora_desde and hora_hasta:
        if hora_desde <= hora_hasta:
            if hi:
                return (' AND ' + lo + ' AND ' + hi, [hora_desde, fin])
            return (' AND ' + lo, [hora_desde])
        if hi:
            return (' AND (' + lo + ' OR ' + hi + ')', [hora_desde, fin])
        return (' AND ' + lo, [hora_desde])
    if hora_desde:
        return (' AND ' + lo, [hora_desde])
    if hora_hasta:
        if hi:
            return (' AND ' + hi, [fin])
        return ('', [])
    return ('', [])


def _query_reporte_ventas_costos(conn, negocio_id, desde, hasta, centro_utilidad_id=None, costo_hora_mod=0.0, personas_mod=1.0, hora_desde=None, hora_hasta=None):
    cond_cu = ""
    params = [negocio_id, desde, hasta]
    if centro_utilidad_id is not None:
        try:
            c_id = int(centro_utilidad_id)
            if c_id > 0:
                cond_cu = " AND ped.centro_utilidad_id = %s"
                params.append(c_id)
        except (ValueError, TypeError):
            pass

    cond_horas, params_horas = _cond_horas_ventas(hora_desde, hora_hasta)
    params.extend(params_horas)

    # Agregar negocio_id para costos_kardex
    params.append(negocio_id)

    rows = conn.execute(f"""
        WITH pedidos_periodo AS (
            SELECT ped.id, ped.numero_documento
            FROM pedidos ped
            WHERE ped.negocio_id = %s
              AND (ped.estado IS NULL OR ped.estado = '' OR ped.estado NOT IN ('anulado', 'premontado'))
              AND ped.numero_documento IS NOT NULL AND ped.numero_documento != ''
              AND COALESCE(ped.fecha, ped.created_at::date) >= %s::date
              AND COALESCE(ped.fecha, ped.created_at::date) <= %s::date
              {cond_cu}
              {cond_horas}
        ),
        costos_kardex AS (
            SELECT 
                COALESCE(mi.producto_padre_id, mi.producto_id) AS producto_id,
                SUM(mi.valor_total) AS costo_kardex_total
            FROM movimientos_inventario mi
            JOIN pedidos_periodo pp ON (mi.referencia_id = pp.id OR mi.numero_documento = pp.numero_documento)
            WHERE mi.negocio_id = %s
              AND mi.tipo = 'salida'
            GROUP BY COALESCE(mi.producto_padre_id, mi.producto_id)
        )
        SELECT 
            pi.producto_id,
            p.nombre AS nombre_producto,
            COALESCE(p.tiempo_preparacion_min, 0) AS tiempo_preparacion_min,
            COALESCE(p.tiempo_ensamble_min, 0) AS tiempo_ensamble_min,
            SUM(pi.cantidad) AS cantidad_vendida,
            SUM(pi.cantidad * pi.precio_unitario) AS total_ventas_pesos,
            SUM(pi.cantidad * pi.costo_unitario) AS total_costo_pesos,
            COALESCE(ck.costo_kardex_total, 0) AS total_costo_kardex
        FROM pedido_items pi
        JOIN pedidos ped ON ped.id = pi.pedido_id
        JOIN productos p ON p.id = pi.producto_id
        LEFT JOIN costos_kardex ck ON ck.producto_id = pi.producto_id
        WHERE ped.id IN (SELECT id FROM pedidos_periodo)
        GROUP BY pi.producto_id, p.nombre, p.tiempo_preparacion_min, p.tiempo_ensamble_min, ck.costo_kardex_total
        ORDER BY total_ventas_pesos DESC
    """, tuple(params)).fetchall()

    nper = float(personas_mod or 1.0)
    if nper <= 0:
        nper = 1.0
    costo_minuto = (float(costo_hora_mod) / 60.0 * nper) if float(costo_hora_mod) > 0 else 0.0

    datos = []
    for r in rows:
        cant = float(r['cantidad_vendida'])
        ventas_tot = float(r['total_ventas_pesos'])
        costos_insumos_tot = float(r['total_costo_pesos'])
        costos_kardex_tot = float(r['total_costo_kardex'] or 0.0)

        tiempo_prep = float(r['tiempo_preparacion_min'] or 0.0)
        tiempo_ens = float(r['tiempo_ensamble_min'] or 0.0)
        minutos_totales = tiempo_prep + tiempo_ens
        mod_unitario = minutos_totales * costo_minuto
        total_mod = mod_unitario * cant

        costo_primo_tot = costos_insumos_tot + total_mod

        px_prom = ventas_tot / cant if cant > 0 else 0.0
        cx_insumos_prom = costos_insumos_tot / cant if cant > 0 else 0.0
        cx_total_prom = costo_primo_tot / cant if cant > 0 else 0.0

        margen_unitario = px_prom - cx_total_prom
        margen_total = ventas_tot - costo_primo_tot
        margen_porcentual = (margen_total / ventas_tot * 100.0) if ventas_tot > 0 else 0.0

        # Análisis comparativo con Kardex
        desfase_kardex = costos_insumos_tot - costos_kardex_tot
        abs_desfase = abs(desfase_kardex)
        tiene_desfase = abs_desfase > 100.0 and cant > 0
        tiene_costo_cero = costos_insumos_tot <= 0 and cant > 0
        tiene_margen_negativo = margen_total < 0

        datos.append({
            'producto_id': r['producto_id'],
            'nombre_producto': r['nombre_producto'],
            'cantidad': cant,
            'precio_unitario': px_prom,
            'total_venta': ventas_tot,
            'costo_insumos_unitario': cx_insumos_prom,
            'total_costo_insumos': costos_insumos_tot,
            'total_costo_kardex': costos_kardex_tot,
            'desfase_kardex': round(desfase_kardex, 2),
            'tiene_desfase': tiene_desfase,
            'tiene_costo_cero': tiene_costo_cero,
            'tiene_margen_negativo': tiene_margen_negativo,
            'tiempo_preparacion_min': tiempo_prep,
            'tiempo_ensamble_min': tiempo_ens,
            'mod_unitario': mod_unitario,
            'total_mod': total_mod,
            'costo_unitario': cx_total_prom,
            'total_costo': costo_primo_tot,
            'margen_unitario': margen_unitario,
            'margen_total': margen_total,
            'margen_porcentual': margen_porcentual
        })
    return datos


_MESES_ES_CORTO = ['Ene', 'Feb', 'Mar', 'Abr', 'May', 'Jun', 'Jul', 'Ago', 'Sep', 'Oct', 'Nov', 'Dic']


def _meses_rango(desde, hasta):
    """Lista ['YYYY-MM', ...] cubriendo desde..hasta inclusive. Pura (pin)."""
    try:
        y0, m0 = int(desde[:4]), int(desde[5:7])
        y1, m1 = int(hasta[:4]), int(hasta[5:7])
    except (ValueError, TypeError, IndexError):
        return []
    if (y0, m0) > (y1, m1):
        return []
    out = []
    y, m = y0, m0
    while (y, m) <= (y1, m1):
        out.append('%04d-%02d' % (y, m))
        m += 1
        if m > 12:
            m = 1
            y += 1
    return out


def _etiqueta_mes(yyyymm):
    try:
        return '%s %s' % (_MESES_ES_CORTO[int(yyyymm[5:7]) - 1], yyyymm[:4])
    except (ValueError, TypeError, IndexError):
        return yyyymm


def _otros_pyg_mensual(conn, negocio_id, desde, hasta, centro_utilidad_id=None):
    """{mes: (otros, noop_ing)} con la extraccion del PyG (api_estado_resultados_get).

    otros = costos operativos 6/7 (sin 614x, que ya va en costo directo) +
    gastos operacionales 5 (sin 53/54/59) + gastos no operacionales 53/54/59.
    noop_ing = ingresos no operacionales 42/48.
    """
    cond_cu = ""
    params = [negocio_id, desde, hasta]
    if centro_utilidad_id is not None:
        try:
            c_id = int(centro_utilidad_id)
            if c_id > 0:
                cond_cu = " AND mc.centro_utilidad_id = %s"
                params.append(c_id)
        except (ValueError, TypeError):
            pass
    rows = conn.execute(f"""
        SELECT to_char(mc.fecha, 'YYYY-MM') AS mes, mc.cuenta AS cuenta,
            COALESCE(SUM(CASE WHEN mc.tipo IN ('debito', 'D') THEN mc.monto ELSE 0 END), 0) AS deb,
            COALESCE(SUM(CASE WHEN mc.tipo IN ('credito', 'C') THEN mc.monto ELSE 0 END), 0) AS cre
        FROM movimientos_contables mc
        WHERE mc.negocio_id = %s
          AND mc.fecha >= %s AND mc.fecha <= %s
          AND (mc.origen_tipo != 'cierre' OR mc.origen_tipo IS NULL)
          AND SUBSTRING(mc.cuenta, 1, 1) IN ('4', '5', '6', '7')
          {cond_cu}
        GROUP BY 1, 2
    """, tuple(params)).fetchall()
    out = {}
    for r in rows:
        cod = str(r['cuenta'] or '').strip()
        deb = float(r['deb'] or 0.0)
        cre = float(r['cre'] or 0.0)
        if cod.startswith('42') or cod.startswith('48'):
            out.setdefault(str(r['mes']), [0.0, 0.0])[1] += cre - deb
        elif cod.startswith('6140') or cod.startswith('6141'):
            continue
        elif cod.startswith('6') or cod.startswith('7') or cod.startswith('5'):
            out.setdefault(str(r['mes']), [0.0, 0.0])[0] += deb - cre
    return out


def _query_reporte_ventas_costos_mensual(conn, negocio_id, desde, hasta, centro_utilidad_id=None, costo_hora_mod=0.0, personas_mod=1.0, hora_desde=None, hora_hasta=None):
    """Agregado mensual ventas/costo/MOD/margen + proyeccion mes en curso.

    Doctrina Rafa (2026-12-12): promedio diario = real / dias del 1o (o desde)
    al ultimo dia facturado con ventas > 0; los ceros intermedios SI cuentan.
    Los dias en cero despues del ultimo facturado se consideran sin meter y
    se proyectan (promedio x dias faltantes a fin de mes). Solo el mes en curso.
    """
    cond_cu = ""
    params = [negocio_id, desde, hasta]
    if centro_utilidad_id is not None:
        try:
            c_id = int(centro_utilidad_id)
            if c_id > 0:
                cond_cu = " AND ped.centro_utilidad_id = %s"
                params.append(c_id)
        except (ValueError, TypeError):
            pass

    cond_horas, params_horas = _cond_horas_ventas(hora_desde, hora_hasta)
    params.extend(params_horas)

    rows = conn.execute(f"""
        WITH pedidos_periodo AS (
            SELECT ped.id, COALESCE(ped.fecha, ped.created_at::date) AS fecha_neg
            FROM pedidos ped
            WHERE ped.negocio_id = %s
              AND (ped.estado IS NULL OR ped.estado = '' OR ped.estado NOT IN ('anulado', 'premontado'))
              AND ped.numero_documento IS NOT NULL AND ped.numero_documento != ''
              AND COALESCE(ped.fecha, ped.created_at::date) >= %s::date
              AND COALESCE(ped.fecha, ped.created_at::date) <= %s::date
              {cond_cu}
              {cond_horas}
        )
        SELECT
            pp.fecha_neg::date AS dia,
            SUM(pi.cantidad * pi.precio_unitario) AS ventas,
            SUM(pi.cantidad * pi.costo_unitario) AS insumos,
            SUM(pi.cantidad * (COALESCE(p.tiempo_preparacion_min, 0) + COALESCE(p.tiempo_ensamble_min, 0))) AS minutos
        FROM pedido_items pi
        JOIN pedidos_periodo pp ON pp.id = pi.pedido_id
        JOIN productos p ON p.id = pi.producto_id
        GROUP BY 1
        ORDER BY 1
    """, tuple(params)).fetchall()

    import calendar as _cal
    import datetime as _dti
    try:
        from zoneinfo import ZoneInfo as _ZI
        from datetime import datetime as _dt
        _hoy = _dt.now(_ZI('America/Bogota')).date()
    except Exception:
        _hoy = _dti.date.today()
    _mes_actual = '%04d-%02d' % (_hoy.year, _hoy.month)
    _hasta_cubre_hoy = str(hasta) >= _hoy.isoformat()

    nper = float(personas_mod or 1.0)
    if nper <= 0:
        nper = 1.0
    costo_minuto = (float(costo_hora_mod) / 60.0 * nper) if float(costo_hora_mod) > 0 else 0.0

    def _iso(v):
        return (v.isoformat() if hasattr(v, 'isoformat') else str(v))[:10]

    por_dia = {}
    for r in rows:
        _e = por_dia.setdefault(_iso(r['dia']), {'ventas': 0.0, 'insumos': 0.0, 'minutos': 0.0})
        _e['ventas'] += float(r['ventas'] or 0.0)
        _e['insumos'] += float(r['insumos'] or 0.0)
        _e['minutos'] += float(r['minutos'] or 0.0)

    _otros = _otros_pyg_mensual(conn, negocio_id, desde, hasta, centro_utilidad_id=centro_utilidad_id)

    def _d(iso):
        return _dti.date(int(iso[:4]), int(iso[5:7]), int(iso[8:10]))

    _desde_d = _d(str(desde)[:10])
    mensual = []
    for mm in _meses_rango(desde, hasta):
        _ini = _dti.date(int(mm[:4]), int(mm[5:7]), 1)
        _dm = _cal.monthrange(_ini.year, _ini.month)[1]
        _fin = _dti.date(_ini.year, _ini.month, _dm)
        _base0 = max(_ini, _desde_d)
        ventas = insumos = minutos = 0.0
        ultimo = None
        _dcur = _base0
        while _dcur <= _fin:
            _k = _dcur.isoformat()
            if _k in por_dia:
                ventas += por_dia[_k]['ventas']
                insumos += por_dia[_k]['insumos']
                minutos += por_dia[_k]['minutos']
                if por_dia[_k]['ventas'] > 0:
                    ultimo = _dcur
            _dcur += _dti.timedelta(days=1)
        mod = minutos * costo_minuto
        costo = insumos + mod
        margen = ventas - costo
        _ot, _ni = _otros.get(mm, (0.0, 0.0))
        resultado = margen - _ot + _ni
        dias_base = ((ultimo - _base0).days + 1) if ultimo else 0
        es_proy = (mm == _mes_actual and _hasta_cubre_hoy and ultimo is not None and ultimo < _fin)
        faltan = ((_fin - ultimo).days) if es_proy else 0
        if es_proy and dias_base > 0:
            p_ventas = ventas / dias_base * faltan
            p_insumos = insumos / dias_base * faltan
            p_mod = mod / dias_base * faltan
            p_costo = p_insumos + p_mod
            p_margen = p_ventas - p_costo
            p_resultado = p_margen
        else:
            p_ventas = p_insumos = p_mod = p_costo = p_margen = 0.0
            p_resultado = 0.0
        mensual.append({
            'mes': mm, 'etiqueta': _etiqueta_mes(mm),
            'ventas': ventas, 'insumos': insumos, 'minutos': minutos,
            'dias_base': dias_base, 'dias_faltan': faltan, 'dias_mes': _dm,
            'ultimo_dia': ultimo.isoformat() if ultimo else None,
            'mod': mod, 'costo': costo, 'margen': margen,
            'otros': _ot, 'noop_ing': _ni, 'resultado': resultado,
            'margen_pct': (margen / ventas * 100.0) if ventas > 0 else 0.0,
            'es_proyeccion': es_proy,
            'proy_ventas': p_ventas, 'proy_insumos': p_insumos, 'proy_mod': p_mod,
            'proy_costo': p_costo, 'proy_margen': p_margen, 'proy_resultado': p_resultado,
        })
    return mensual


@bp.route('/api/inventario/<int:negocio_id>/reporte-ventas-costos/mensual')
def api_reporte_ventas_costos_mensual(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401

    desde = request.args.get('desde')
    hasta = request.args.get('hasta')
    centro_utilidad_id = request.args.get('centro_utilidad_id')
    if not desde or not hasta:
        return jsonify({'ok': False, 'error': 'Debe especificar las fechas desde y hasta'}), 400
    try:
        hora_desde = _validar_hora(request.args.get('hora_desde'))
        hora_hasta = _validar_hora(request.args.get('hora_hasta'))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400

    conn = get_db_connection()
    try:
        cfg_row = conn.execute("SELECT costo_hora_mod, horas_semana_mod, dias_semana_mod, personas_mod, mod_activo_mod FROM config_negocio WHERE tercero_id = %s", (negocio_id,)).fetchone()
        costo_hora_mod = float(cfg_row['costo_hora_mod']) if cfg_row and cfg_row['costo_hora_mod'] is not None else 0.0
        personas_mod = float(cfg_row['personas_mod']) if cfg_row and cfg_row.get('personas_mod') is not None else 1.0
        mod_activo_mod = bool(cfg_row['mod_activo_mod']) if cfg_row and cfg_row.get('mod_activo_mod') is not None else True
        costo_hora_ef = costo_hora_mod if mod_activo_mod else 0.0

        mensual = _query_reporte_ventas_costos_mensual(conn, negocio_id, desde, hasta, centro_utilidad_id=centro_utilidad_id, costo_hora_mod=costo_hora_ef, personas_mod=personas_mod, hora_desde=hora_desde, hora_hasta=hora_hasta)
        tot = {'ventas': 0.0, 'insumos': 0.0, 'minutos': 0.0, 'mod': 0.0, 'costo': 0.0, 'margen': 0.0, 'otros': 0.0, 'noop_ing': 0.0, 'resultado': 0.0}
        for m in mensual:
            for k in tot:
                tot[k] += m[k]
        tot['margen_pct'] = (tot['margen'] / tot['ventas'] * 100.0) if tot['ventas'] > 0 else 0.0

        return jsonify({
            'ok': True,
            'mensual': mensual,
            'totales': tot,
            'costo_hora_mod': costo_hora_mod,
            'personas_mod': personas_mod,
            'mod_activo_mod': mod_activo_mod,
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/reporte-ventas-costos/detalle')
def api_reporte_ventas_costos_detalle(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    desde = request.args.get('desde')
    hasta = request.args.get('hasta')
    producto_id = request.args.get('producto_id')
    centro_utilidad_id = request.args.get('centro_utilidad_id')
    if not desde or not hasta or not producto_id:
        return jsonify({'ok': False, 'error': 'Fechas y producto_id requeridos'}), 400
    try:
        producto_id = int(producto_id)
    except ValueError:
        return jsonify({'ok': False, 'error': 'producto_id inválido'}), 400
    try:
        hora_desde = _validar_hora(request.args.get('hora_desde'))
        hora_hasta = _validar_hora(request.args.get('hora_hasta'))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        cond_cu = ""
        params_det = [producto_id, negocio_id, desde, hasta]
        if centro_utilidad_id:
            try:
                c_id = int(centro_utilidad_id)
                if c_id > 0:
                    cond_cu = " AND ped.centro_utilidad_id = %s"
                    params_det.append(c_id)
            except (ValueError, TypeError):
                pass

        cond_horas_det, params_horas_det = _cond_horas_ventas(hora_desde, hora_hasta)
        params_det.extend(params_horas_det)

        rows = conn.execute(f"""
            WITH items_agrupados AS (
                SELECT 
                    pi.pedido_id,
                    pi.producto_id,
                    SUM(pi.cantidad) AS cantidad,
                    SUM(pi.cantidad * pi.precio_unitario) AS total_venta,
                    SUM(pi.cantidad * pi.costo_unitario) AS total_costo,
                    CASE 
                        WHEN SUM(pi.cantidad) > 0 THEN SUM(pi.cantidad * pi.precio_unitario) / SUM(pi.cantidad) 
                        ELSE 0 
                    END AS precio_unitario,
                    CASE 
                        WHEN SUM(pi.cantidad) > 0 THEN SUM(pi.cantidad * pi.costo_unitario) / SUM(pi.cantidad) 
                        ELSE 0 
                    END AS costo_unitario
                FROM pedido_items pi
                WHERE pi.producto_id = %s
                GROUP BY pi.pedido_id, pi.producto_id
            )
            SELECT 
                ped.id AS pedido_id,
                COALESCE(ped.fecha, ped.created_at::date) AS fecha,
                COALESCE(ped.created_at, ped.fecha::timestamp)::time AS hora,
                ped.numero_documento,
                ped.tipo_documento_id,
                COALESCE(ped.cliente_id, ped.id_tercero) AS cliente_tercero_id,
                ped.nombre_cliente,
                ped.estado,
                ia.cantidad,
                ia.precio_unitario,
                ia.costo_unitario,
                ia.total_venta,
                ia.total_costo,
                COALESCE(kardex.costo_kardex, 0) AS total_costo_kardex,
                (COALESCE(kardex.costo_kardex, 0) - ia.total_costo) AS desfase_kardex,
                ped.metodo_pago
            FROM items_agrupados ia
            JOIN pedidos ped ON ped.id = ia.pedido_id
            LEFT JOIN LATERAL (
                SELECT SUM(mi.valor_total) AS costo_kardex
                FROM movimientos_inventario mi
                WHERE mi.negocio_id = ped.negocio_id
                  AND (mi.referencia_id = ped.id OR mi.numero_documento = ped.numero_documento)
                  AND mi.tipo = 'salida'
                  AND COALESCE(mi.producto_padre_id, mi.producto_id) = ia.producto_id
            ) kardex ON true
            WHERE ped.negocio_id = %s
              AND (ped.estado IS NULL OR ped.estado = '' OR ped.estado NOT IN ('anulado', 'premontado'))
              AND ped.numero_documento IS NOT NULL AND ped.numero_documento != ''
              AND COALESCE(ped.fecha, ped.created_at::date) >= %s::date
              AND COALESCE(ped.fecha, ped.created_at::date) <= %s::date
              {cond_cu}
              {cond_horas_det}
            ORDER BY COALESCE(ped.fecha, ped.created_at::date) DESC, ped.id DESC
        """, tuple(params_det)).fetchall()
        documentos = []
        for r in rows:
            d = dict(r)
            if d.get('fecha'):
                d['fecha'] = d['fecha'].strftime('%Y-%m-%d') if hasattr(d['fecha'], 'strftime') else str(d['fecha'])
            if d.get('hora'):
                d['hora'] = d['hora'].strftime('%H:%M') if hasattr(d['hora'], 'strftime') else str(d['hora'])[:5]
            for k in ('cantidad', 'precio_unitario', 'costo_unitario', 'total_venta', 'total_costo', 'total_costo_kardex', 'desfase_kardex'):
                d[k] = float(d[k]) if d.get(k) is not None else 0.0
            d['tiene_desfase'] = abs(d['desfase_kardex']) > 100
            documentos.append(d)
        conn.close()
        return jsonify({'ok': True, 'documentos': documentos})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


def _pdf_sanitize(txt):
    out = []
    for ch in str(txt):
        out.append(ch if ord(ch) <= 255 else '?')
    return ''.join(out)


def _pdf_money(valor):
    try:
        return f'{float(valor):,.0f}'
    except Exception:
        return '0'


def _pdf_firma_tuctuc(pdf):
    """Firma de la herramienta al final del reporte — pequeña y discreta."""
    pdf.ln(6)
    pdf.set_font('Helvetica', '', 7)
    pdf.set_text_color(170, 170, 170)
    pdf.cell(0, 4, 'Generado con TUC TUC', ln=1, align='C')
    pdf.set_text_color(0, 0, 0)


def _timestamp_pdf():
    from datetime import datetime
    return datetime.now().strftime('%d/%m/%Y %H:%M')


def _pdf_fila_wrap(pdf, col_w, field, aligns, wrap_cols, alto_linea=4.0):
    """Fila de tabla con wrap real por columna. El alto de la fila es el maximo
    de lineas entre columnas de texto, evitando que el contenido se monte sobre
    columnas vecinas. wrap_cols = indices de columnas que admiten multiple linea."""
    n_max = 1
    for i, txt in enumerate(field):
        t = str(txt or '')
        if i in wrap_cols and t:
            ls = pdf.multi_cell(max(col_w[i] - 1.6, 4), alto_linea, t, split_only=True)
            n_max = max(n_max, len(ls))
    alto_fila = n_max * alto_linea + 1.0
    if pdf.get_y() + alto_fila > pdf.page_break_trigger:
        pdf.add_page()
    x0 = pdf.l_margin
    y0 = pdf.get_y()
    ancho_total = sum(col_w)
    # Separadores de columna: casi imperceptibles
    pdf.set_draw_color(240, 240, 240)
    x_cur = x0
    for i in range(1, len(col_w)):
        x_cur += col_w[i - 1]
        pdf.line(x_cur, y0, x_cur, y0 + alto_fila)
    # Separador de fila: sutil
    pdf.set_draw_color(208, 208, 208)
    pdf.line(x0, y0 + alto_fila, x0 + ancho_total, y0 + alto_fila)
    pdf.set_draw_color(0, 0, 0)
    for i, txt in enumerate(field):
        t = str(txt or '')
        x_cur = x0 + sum(col_w[:i]) + 0.8
        w_cur = col_w[i] - 1.6
        align = aligns[i] if i < len(aligns) else 'L'
        if i in wrap_cols:
            if t:
                pdf.set_xy(x_cur, y0 + 0.4)
                pdf.multi_cell(w_cur, alto_linea, t, border=0, align=align)
        else:
            pdf.set_xy(x_cur, y0)
            pdf.cell(w_cur, alto_fila, t, border=0, align=align)
    pdf.set_xy(x0, y0 + alto_fila)


def _pdf_kardex_producto(nombre_negocio, nombre_producto, codigo_producto,
                         stock_actual, costo_actual, valor_existencia, movimientos, usuario, sede_str=None):

    col_w = [22, 54, 14, 14, 14, 16, 16, 20, 24]
    headers = ['Fecha', 'Documento / Proveedor', 'Entradas', 'Salidas',
               'Saldo', 'Transac.', 'Promedio', 'Total Línea', 'Total Stock']
    aligns = ['L', 'L', 'R', 'R', 'R', 'R', 'R', 'R', 'R']
    wrap_cols = {0, 1}

    class KardexPDF(FPDF):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self._pie_usuario = ''
            self._negocio_hdr = ''
            self._sede_hdr = ''
            self._sub_hdr = ''
            self._col_w = []
            self._headers = []
            try:
                self.alias_nb_pages()
            except AttributeError:
                pass

        def header(self):
            if not self._negocio_hdr:
                return
            w_util = self.w - self.l_margin - self.r_margin
            self.set_y(self.t_margin)
            self.set_font('Helvetica', 'B', 8.5)
            self.set_text_color(20, 20, 20)
            self.cell(w_util - 34, 3.2, _pdf_sanitize(self._negocio_hdr), align='L')
            self.set_font('Helvetica', '', 6.5)
            self.set_text_color(120, 120, 120)
            self.cell(34, 3.2, f'Página {self.page_no()} de {{nb}}', align='R', ln=1)

            if self._sede_hdr:
                self.set_font('Helvetica', 'B', 6.8)
                self.set_text_color(30, 64, 175)
                self.cell(w_util, 3.0, f"Sede / Centro de Utilidad: {_pdf_sanitize(self._sede_hdr)}", ln=1, align='L')

            self.set_font('Helvetica', 'B', 6.5)
            self.set_text_color(90, 90, 90)
            self.cell(w_util, 3.0, _pdf_sanitize(self._sub_hdr), ln=1, align='L')
            self.set_fill_color(240, 240, 240)
            self.set_text_color(80, 80, 80)
            self.set_font('Helvetica', 'B', 5.8)
            for i, h in enumerate(self._headers):
                self.cell(self._col_w[i], 4, h, border=0, align='C', fill=True)
            self.ln(4)

        def footer(self):
            self.set_y(-7)
            self.set_font('Helvetica', '', 6.5)
            self.set_text_color(130, 130, 130)
            self.cell(0, 3.5, 'TUC TUC  ·  Impreso: ' + _pdf_sanitize(
                _timestamp_pdf()) + '  ·  Usuario: ' + _pdf_sanitize(self._pie_usuario),
                align='C')
            self.set_text_color(0, 0, 0)

    pdf = KardexPDF(format='letter', unit='mm')
    pdf._pie_usuario = usuario
    pdf._negocio_hdr = nombre_negocio
    pdf._sede_hdr = sede_str or ''
    titulo = nombre_producto + (f'  (Cód: {codigo_producto})' if codigo_producto else '')
    pdf._sub_hdr = (f'Kardex - {titulo}   Stock: {_pdf_money(stock_actual)}   '
                    f'C.Prom: ${_pdf_money(costo_actual)}   Valor: ${_pdf_money(valor_existencia)}   '
                    f'Movs: {len(movimientos)}')
    pdf._col_w = col_w
    pdf._headers = headers
    pdf.set_auto_page_break(auto=True, margin=11)
    pdf.set_margins(8, 5, 8)
    pdf.add_page()

    pdf.set_font('Helvetica', '', 6.5)
    pdf.set_text_color(40, 40, 40)
    ancho_tabla = sum(col_w)
    for m in movimientos:
        doc_tipo_raw = (m.get('tipo_documento_nombre') or m.get('tipo_documento') or '').strip()
        doc_num_raw = str(m.get('documento_numero') or '').strip()
        
        import re
        m_num = re.match(r'^[A-Za-z0-9_]+[-_](\d+)$', doc_num_raw)
        clean_num = m_num.group(1) if m_num else doc_num_raw
        
        clean_type = re.sub(r'[_-]+', ' ', doc_tipo_raw).strip()
        if not clean_type and re.match(r'^[A-Za-z_]+[-_]', doc_num_raw):
            clean_type = re.sub(r'[_-]+', ' ', re.sub(r'[-_]\d+$', '', doc_num_raw)).strip()

        if clean_type and clean_num:
            if clean_type.lower().endswith(clean_num.lower()):
                doc = clean_type.lower()
            else:
                doc = f"{clean_type.lower()} {clean_num}"
        elif clean_type:
            doc = clean_type.lower()
        elif clean_num:
            doc = clean_num
        elif m.get('motivo') == 'ajuste' or m.get('tipo') == 'ajuste':
            doc = 'ajuste de inventario'
        else:
            doc = ''

        prov = m.get('proveedor_nombre') or ''
        if prov:
            doc = (doc + ' / ' + str(prov)).strip() if doc else str(prov)

        origen = m.get('producto_padre_nombre') or ''
        if not origen and (m.get('motivo') == 'ajuste' or m.get('tipo') == 'ajuste'):
            is_ajuste_venta = ('factura' in doc_tipo_raw.lower()) or ('factura' in doc_num_raw.lower()) or ('caja' in (m.get('notas') or '').lower())
            origen = 'Ajuste en venta' if is_ajuste_venta else 'Ajuste de inventario'

        cant = float(m['cantidad'] or 0)
        entrada = f"{cant:,.0f}" if m['tipo'] == 'entrada' else '-'
        salida = f"{cant:,.0f}" if m['tipo'] == 'salida' else '-'
        saldo = m.get('stock_nuevo', 0)
        costo_prom = float(m.get('costo_und') or 0)
        total_stock = float(saldo or 0) * costo_prom
        field = [
            _pdf_sanitize(m.get('fecha') or ''),
            _pdf_sanitize(doc),
            entrada,
            salida,
            _pdf_money(saldo),
            _pdf_money(m.get('valor_unitario')),
            _pdf_money(m.get('costo_und')),
            _pdf_money(m.get('valor_total')),
            _pdf_money(total_stock),
        ]
        _pdf_fila_wrap(pdf, col_w, field, aligns, wrap_cols)
        segmentos = []
        if origen:
            segmentos.append('Origen: ' + _pdf_sanitize(origen))
        pres_nom = m.get('presentacion_nombre')
        if pres_nom and pres_nom.lower() != 'unidad':
            equiv = float(m.get('presentacion_equivalencia') or 1)
            cant_emp = (cant / equiv) if (equiv > 0 and cant) else None
            cant_emp_str = f"{cant_emp:g} " if cant_emp else ''
            segmentos.append(f'Empaque: {cant_emp_str}{_pdf_sanitize(pres_nom)}')
        nota_txt = _pdf_sanitize(m.get('notas') or '').strip()
        if nota_txt:
            segmentos.append('Nota: ' + nota_txt)
        if segmentos:
            pdf.set_font('Helvetica', 'I', 6)
            pdf.set_text_color(130, 130, 130)
            texto_extra = '     -     '.join(segmentos)
            nls = pdf.multi_cell(ancho_tabla - 8, 3.4, texto_extra, split_only=True)
            alto_nota = max(len(nls), 1) * 3.4 + 0.6
            if pdf.get_y() + alto_nota > pdf.page_break_trigger:
                pdf.add_page()
            y_nota = pdf.get_y()
            pdf.set_xy(pdf.l_margin + 5, y_nota + 0.3)
            pdf.multi_cell(ancho_tabla - 8, 3.4, texto_extra, border=0, align='L')
            pdf.set_draw_color(208, 208, 208)
            pdf.line(pdf.l_margin, y_nota + alto_nota, pdf.l_margin + ancho_tabla, y_nota + alto_nota)
            pdf.set_draw_color(0, 0, 0)
            pdf.set_text_color(40, 40, 40)
            pdf.set_font('Helvetica', '', 6.5)
            pdf.set_xy(pdf.l_margin, y_nota + alto_nota)

    # ── Totales ──
    pdf.ln(1)
    total_entradas = sum(float(m['cantidad'] or 0) for m in movimientos if m['tipo'] == 'entrada')
    total_salidas = sum(float(m['cantidad'] or 0) for m in movimientos if m['tipo'] == 'salida')
    pdf.set_font('Helvetica', 'B', 7)
    pdf.cell(0, 5, f"Totales - Entradas: {_pdf_money(total_entradas)}  ·  "
                  f"Salidas: {_pdf_money(total_salidas)}",
             ln=1, align='L')

    return pdf


def _pdf_reporte_ventas_costos(nombre_negocio, desde, hasta, datos, centro_info=None, costo_hora_mod=0.0, personas_mod=1.0, hora_desde=None, hora_hasta=None):
    pdf = FPDF(format='letter', unit='mm')
    pdf.set_auto_page_break(auto=True, margin=14)
    pdf.add_page()

    pdf.set_font('Helvetica', 'B', 15)
    pdf.cell(0, 9, _pdf_sanitize(nombre_negocio), ln=1, align='C')
    pdf.set_font('Helvetica', 'B', 11)
    sub_title = f"Informe de Ventas y Costos — {centro_info['codigo']} ({centro_info['nombre']})" if centro_info else "Informe de Ventas y Costos (Consolidado)"
    pdf.cell(0, 6, _pdf_sanitize(sub_title), ln=1, align='C')
    pdf.set_font('Helvetica', '', 9)
    rango_txt = f'Rango: {desde} al {hasta}'
    _hd = hora_desde or '00:00'
    _hh = hora_hasta or '23:59'
    if (hora_desde or hora_hasta) and not (_hd == '00:00' and _hh == '23:59'):
        rango_txt += f' ({_hd} - {_hh})'
    pdf.cell(0, 5, rango_txt, ln=1, align='C')

    total_ventas = sum(d['total_venta'] for d in datos)
    total_costos = sum(d['total_costo'] for d in datos)
    total_insumos = sum(d.get('total_costo_insumos', 0) for d in datos)
    total_mod = sum(d.get('total_mod', 0) for d in datos)
    total_margen = total_ventas - total_costos
    pct = (total_margen / total_ventas * 100.0) if total_ventas else 0.0

    pdf.ln(2)
    pdf.set_font('Helvetica', 'B', 8.5)
    if float(costo_hora_mod or 0) > 0 or total_mod > 0:
        npdf = float(personas_mod or 1.0)
        if npdf <= 0:
            npdf = 1.0
        eq_txt = '' if npdf == 1 else f" (eq. {npdf:g})"
        resumen_txt = f"Ventas: ${_pdf_money(total_ventas)}   |   Insumos: ${_pdf_money(total_insumos)}   |   MOD (Est{eq_txt}): ${_pdf_money(total_mod)}   |   Costo Total: ${_pdf_money(total_costos)}   |   Margen: ${_pdf_money(total_margen)} ({pct:.1f}%)"
    else:
        resumen_txt = f"Ventas: ${_pdf_money(total_ventas)}   |   Costos: ${_pdf_money(total_costos)}   |   Margen: ${_pdf_money(total_margen)} ({pct:.1f}%)"
    pdf.cell(0, 6, resumen_txt, ln=1, align='C')
    pdf.ln(2)

    has_mod = (float(costo_hora_mod or 0) > 0 or total_mod > 0)
    if has_mod:
        col_w = [48, 12, 17, 17, 17, 21, 16, 21, 21, 13]
        headers = ['Producto', 'Cant', 'P.Unit', 'C.Unit', 'Marg.Unit', 'Venta Tot', 'MOD Est.', 'Costo Tot', 'Margen Tot', '%']
    else:
        col_w = [52, 14, 18, 18, 18, 22, 22, 22, 14]
        headers = ['Producto', 'Cant', 'P.Unit', 'C.Unit', 'Marg.Unit', 'Venta Tot', 'Costo Tot', 'Margen Tot', '%']

    pdf.set_font('Helvetica', 'B', 7.5)
    pdf.set_fill_color(230, 230, 230)
    for i, h in enumerate(headers):
        pdf.cell(col_w[i], 6, h, border=1, align='C', fill=True)
    pdf.ln()

    pdf.set_font('Helvetica', '', 7.5)
    alto_linea = 5.5
    for d in datos:
        nombre = _pdf_sanitize(d['nombre_producto'])[:80]
        if has_mod:
            fila = [
                nombre,
                f"{d['cantidad']:.0f}",
                _pdf_money(d['precio_unitario']),
                _pdf_money(d['costo_unitario']),
                _pdf_money(d['margen_unitario']),
                _pdf_money(d['total_venta']),
                _pdf_money(d.get('total_mod', 0)),
                _pdf_money(d['total_costo']),
                _pdf_money(d['margen_total']),
                f"{d['margen_porcentual']:.1f}",
            ]
        else:
            fila = [
                nombre,
                f"{d['cantidad']:.0f}",
                _pdf_money(d['precio_unitario']),
                _pdf_money(d['costo_unitario']),
                _pdf_money(d['margen_unitario']),
                _pdf_money(d['total_venta']),
                _pdf_money(d['total_costo']),
                _pdf_money(d['margen_total']),
                f"{d['margen_porcentual']:.1f}",
            ]
        lineas = pdf.multi_cell(col_w[0], alto_linea, nombre, split_only=True)
        alto_fila = max(len(lineas) * alto_linea, alto_linea)
        if pdf.get_y() + alto_fila > pdf.page_break_trigger:
            pdf.add_page()
        x_fila = pdf.get_x()
        y_fila = pdf.get_y()
        pdf.multi_cell(col_w[0], alto_linea, nombre, border=1, align='L')
        pdf.set_xy(x_fila + col_w[0], y_fila)
        for i in range(1, len(fila)):
            pdf.cell(col_w[i], alto_fila, fila[i], border=1, align='C')
        pdf.set_xy(pdf.l_margin, y_fila + alto_fila)

    pdf.set_font('Helvetica', 'B', 7.5)
    pdf.set_fill_color(235, 245, 235)
    total_cant = sum(d['cantidad'] for d in datos)
    prom_p = (total_ventas / total_cant) if total_cant else 0.0
    prom_c = (total_costos / total_cant) if total_cant else 0.0
    prom_m = prom_p - prom_c
    if has_mod:
        foot = ['TOTALES', f"{total_cant:.0f}", _pdf_money(prom_p), _pdf_money(prom_c), _pdf_money(prom_m),
                _pdf_money(total_ventas), _pdf_money(total_mod), _pdf_money(total_costos),
                _pdf_money(total_margen), f"{pct:.1f}"]
    else:
        foot = ['TOTALES', f"{total_cant:.0f}", _pdf_money(prom_p), _pdf_money(prom_c), _pdf_money(prom_m),
                _pdf_money(total_ventas), _pdf_money(total_costos),
                _pdf_money(total_margen), f"{pct:.1f}"]
    for i, val in enumerate(foot):
        align = 'C' if i > 0 else 'L'
        pdf.cell(col_w[i], 6, val, border=1, align=align, fill=True)
    pdf.ln()

    _pdf_firma_tuctuc(pdf)

    return pdf


@bp.route('/api/inventario/<int:negocio_id>/reporte-ventas-costos/pdf')
def api_reporte_ventas_costos_pdf(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    if FPDF is None:
        return jsonify({'ok': False, 'error': 'PDF no disponible (falta fpdf2)'}), 500

    desde = request.args.get('desde')
    hasta = request.args.get('hasta')
    centro_utilidad_id = request.args.get('centro_utilidad_id')
    if not desde or not hasta:
        return jsonify({'ok': False, 'error': 'Debe especificar las fechas desde y hasta'}), 400
    try:
        hora_desde = _validar_hora(request.args.get('hora_desde'))
        hora_hasta = _validar_hora(request.args.get('hora_hasta'))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400

    conn = get_db_connection()
    try:
        contexto = _contexto_negocio(conn, negocio_id)
        nombre_negocio = (contexto.get('negocio_nombre') or 'Negocio') if contexto else 'Negocio'

        cfg_row = conn.execute("SELECT costo_hora_mod, personas_mod, mod_activo_mod FROM config_negocio WHERE tercero_id = %s", (negocio_id,)).fetchone()
        personas_mod_pdf = float(cfg_row['personas_mod']) if cfg_row and cfg_row.get('personas_mod') is not None else 1.0
        costo_hora_mod = float(cfg_row['costo_hora_mod']) if cfg_row and cfg_row['costo_hora_mod'] is not None else 0.0
        mod_activo_pdf = bool(cfg_row['mod_activo_mod']) if cfg_row and cfg_row.get('mod_activo_mod') is not None else True
        costo_hora_mod = costo_hora_mod if mod_activo_pdf else 0.0

        modo_pdf = (request.args.get('modo') or 'producto').strip().lower()
        if modo_pdf == 'mensual':
            datos_mensual = _query_reporte_ventas_costos_mensual(conn, negocio_id, desde, hasta, centro_utilidad_id=centro_utilidad_id, costo_hora_mod=costo_hora_mod, personas_mod=personas_mod_pdf, hora_desde=hora_desde, hora_hasta=hora_hasta)
            datos = []
        else:
            datos = _query_reporte_ventas_costos(conn, negocio_id, desde, hasta, centro_utilidad_id=centro_utilidad_id, costo_hora_mod=costo_hora_mod, personas_mod=personas_mod_pdf, hora_desde=hora_desde, hora_hasta=hora_hasta)
        
        centro_info = None
        if centro_utilidad_id:
            try:
                c_id = int(centro_utilidad_id)
                if c_id > 0:
                    cu_row = conn.execute("SELECT id, codigo, nombre FROM centros_utilidad WHERE id = %s AND negocio_id = %s", (c_id, negocio_id)).fetchone()
                    if cu_row:
                        centro_info = dict(cu_row)
            except (ValueError, TypeError):
                pass

        conn.close()
        if modo_pdf == 'mensual':
            pdf = _pdf_reporte_ventas_costos_mensual(nombre_negocio, desde, hasta, datos_mensual, centro_info=centro_info, costo_hora_mod=costo_hora_mod, personas_mod=personas_mod_pdf, hora_desde=hora_desde, hora_hasta=hora_hasta)
        else:
            pdf = _pdf_reporte_ventas_costos(nombre_negocio, desde, hasta, datos, centro_info=centro_info, costo_hora_mod=costo_hora_mod, personas_mod=personas_mod_pdf, hora_desde=hora_desde, hora_hasta=hora_hasta)
        resp = Response(bytes(pdf.output()), mimetype='application/pdf')
        _pref = 'reporte_ventas_mensual' if modo_pdf == 'mensual' else 'reporte_ventas_costos'
        filename = f"{_pref}_{centro_info['codigo']}.pdf" if centro_info else f"{_pref}_consolidado.pdf"
        resp.headers['Content-Disposition'] = f'inline; filename={filename}'
        return resp
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ---------------------------------------------------------------------------
def _pdf_reporte_ventas_costos_mensual(nombre_negocio, desde, hasta, mensual, centro_info=None, costo_hora_mod=0.0, personas_mod=1.0, hora_desde=None, hora_hasta=None):
    pdf = FPDF(format='letter', unit='mm')
    pdf.set_auto_page_break(auto=True, margin=14)
    pdf.add_page()

    pdf.set_font('Helvetica', 'B', 15)
    pdf.cell(0, 9, _pdf_sanitize(nombre_negocio), ln=1, align='C')
    pdf.set_font('Helvetica', 'B', 11)
    sub_title = f"Ventas, Costos y Margen por Mes — {centro_info['codigo']} ({centro_info['nombre']})" if centro_info else "Ventas, Costos y Margen por Mes (Consolidado)"
    pdf.cell(0, 6, _pdf_sanitize(sub_title), ln=1, align='C')
    pdf.set_font('Helvetica', '', 9)
    rango_txt = f'Rango: {desde} al {hasta}'
    _hd = hora_desde or '00:00'
    _hh = hora_hasta or '23:59'
    if (hora_desde or hora_hasta) and not (_hd == '00:00' and _hh == '23:59'):
        rango_txt += f' ({_hd} - {_hh})'
    pdf.cell(0, 5, rango_txt, ln=1, align='C')

    tot_v = sum(m['ventas'] for m in mensual)
    tot_i = sum(m['insumos'] for m in mensual)
    tot_d = sum(m['mod'] for m in mensual)
    tot_c = sum(m['costo'] for m in mensual)
    tot_m = tot_v - tot_c
    tot_o = sum(m.get('otros', 0) for m in mensual)
    tot_r = tot_m - tot_o + sum(m.get('noop_ing', 0) for m in mensual)
    pct = (tot_m / tot_v * 100.0) if tot_v else 0.0
    pct_r = (tot_r / tot_v * 100.0) if tot_v else 0.0
    _pm = next((x for x in mensual if x.get('es_proyeccion')), None)
    if _pm is not None:
        tot_v += _pm.get('proy_ventas', 0)
        tot_i += _pm.get('proy_insumos', 0)
        tot_d += _pm.get('proy_mod', 0)
        tot_c += _pm.get('proy_costo', 0)
        tot_m = tot_v - tot_c
        tot_r = tot_m - tot_o + sum(m.get('noop_ing', 0) for m in mensual)
        pct = (tot_m / tot_v * 100.0) if tot_v else 0.0
        pct_r = (tot_r / tot_v * 100.0) if tot_v else 0.0

    pdf.ln(2)
    pdf.set_font('Helvetica', 'B', 8)
    if float(costo_hora_mod or 0) > 0 or tot_d > 0:
        npdf = float(personas_mod or 1.0)
        if npdf <= 0:
            npdf = 1.0
        eq_txt = '' if npdf == 1 else f" (eq. {npdf:g})"
        resumen_txt = f"Ventas: ${_pdf_money(tot_v)} | Insumos: ${_pdf_money(tot_i)} | MOD{eq_txt}: ${_pdf_money(tot_d)} | Costo: ${_pdf_money(tot_c)} | Margen: ${_pdf_money(tot_m)} ({pct:.1f}%) | Otros: ${_pdf_money(tot_o)} | Resultado: ${_pdf_money(tot_r)}"
    else:
        resumen_txt = f"Ventas: ${_pdf_money(tot_v)} | Costos: ${_pdf_money(tot_c)} | Margen: ${_pdf_money(tot_m)} ({pct:.1f}%) | Otros: ${_pdf_money(tot_o)} | Resultado: ${_pdf_money(tot_r)}"
    pdf.cell(0, 6, resumen_txt, ln=1, align='C')
    pdf.ln(2)

    has_mod = (float(costo_hora_mod or 0) > 0 or tot_d > 0)
    if has_mod:
        col_w = [18, 18, 14, 12, 15, 15, 9, 16, 16, 9]
        headers = ['Mes', 'Ventas', 'Insumos', 'MOD', 'Costo', 'Margen', '%', 'Otros', 'Result', '%R']
    else:
        col_w = [22, 22, 20, 18, 9, 20, 20, 9]
        headers = ['Mes', 'Ventas', 'Costo', 'Margen', '%', 'Otros', 'Result', '%R']

    pdf.set_font('Helvetica', 'B', 7.5)
    pdf.set_fill_color(230, 230, 230)
    for i, h in enumerate(headers):
        pdf.cell(col_w[i], 6, h, border=1, align='C', fill=True)
    pdf.ln()

    pdf.set_font('Helvetica', '', 7.5)
    for m in mensual:
        fila = [_pdf_sanitize(m['etiqueta']), _pdf_money(m['ventas'])]
        if has_mod:
            fila += [_pdf_money(m['insumos']), _pdf_money(m['mod'])]
        _pr = (m.get('resultado', 0) / m['ventas'] * 100.0) if m['ventas'] else 0.0
        fila += [_pdf_money(m['costo']), _pdf_money(m['margen']), f"{m['margen_pct']:.1f}",
                 _pdf_money(m.get('otros', 0)), _pdf_money(m.get('resultado', 0)), f"{_pr:.1f}"]
        for i, val in enumerate(fila):
            pdf.cell(col_w[i], 6, val, border=1, align='C' if i > 0 else 'L')
        pdf.ln()

    if _pm is not None:
        _pv_v = _pm['ventas'] + _pm.get('proy_ventas', 0)
        _pv_c = _pm['costo'] + _pm.get('proy_costo', 0)
        _pv_m = _pv_v - _pv_c
        _pv_p = (_pv_m / _pv_v * 100.0) if _pv_v else 0.0
        _pv_r = _pv_m - _pm.get('otros', 0) + _pm.get('noop_ing', 0)
        _pv_rp = (_pv_r / _pv_v * 100.0) if _pv_v else 0.0
        pdf.set_fill_color(255, 250, 235)
        _prow = [_pdf_sanitize(_pm['etiqueta'] + ' proyectado'), '~' + _pdf_money(_pv_v)]
        if has_mod:
            _prow += ['~' + _pdf_money(_pm['insumos'] + _pm.get('proy_insumos', 0)), '~' + _pdf_money(_pm['mod'] + _pm.get('proy_mod', 0))]
        _prow += ['~' + _pdf_money(_pv_c), '~' + _pdf_money(_pv_m), f"{_pv_p:.1f}",
                  _pdf_money(_pm.get('otros', 0)), '~' + _pdf_money(_pv_r), f"{_pv_rp:.1f}"]
        for i, val in enumerate(_prow):
            pdf.cell(col_w[i], 6, val, border=1, align='C' if i > 0 else 'L', fill=True)
        pdf.ln()
    pdf.set_font('Helvetica', 'B', 7.5)
    pdf.set_fill_color(235, 245, 235)
    foot = [('TOTAL CON PROYECTADO' if _pm is not None else 'TOTALES'), _pdf_money(tot_v)]
    if has_mod:
        foot += [_pdf_money(tot_i), _pdf_money(tot_d)]
    foot += [_pdf_money(tot_c), _pdf_money(tot_m), f"{pct:.1f}",
             _pdf_money(tot_o), _pdf_money(tot_r), f"{pct_r:.1f}"]
    for i, val in enumerate(foot):
        pdf.cell(col_w[i], 6, val, border=1, align='C' if i > 0 else 'L', fill=True)
    pdf.ln()

    _pdf_firma_tuctuc(pdf)

    return pdf


# Reporte ventas por cliente (2026-11-22, pedido Rafa): espejo del reporte
# por producto agrupado por cliente. Detalle por documento con columna
# Producto (no Cliente).
# ---------------------------------------------------------------------------

def _query_reporte_ventas_clientes(conn, negocio_id, desde, hasta, centro_utilidad_id=None, costo_hora_mod=0.0, personas_mod=1.0, hora_desde=None, hora_hasta=None):
    cond_cu = ""
    params = [negocio_id, desde, hasta]
    if centro_utilidad_id is not None:
        try:
            c_id = int(centro_utilidad_id)
            if c_id > 0:
                cond_cu = " AND ped.centro_utilidad_id = %s"
                params.append(c_id)
        except (ValueError, TypeError):
            pass

    cond_horas, params_horas = _cond_horas_ventas(hora_desde, hora_hasta)
    params.extend(params_horas)

    # Agregar negocio_id para costos_kardex
    params.append(negocio_id)

    rows = conn.execute(f"""
        WITH pedidos_periodo AS (
            SELECT ped.id, ped.numero_documento,
                   COALESCE(ped.cliente_id, ped.id_tercero) AS cli_id,
                   COALESCE(t.nombre, ped.nombre_cliente, 'Mostrador') AS cli_nombre
            FROM pedidos ped
            LEFT JOIN terceros t ON t.id = COALESCE(ped.cliente_id, ped.id_tercero)
            WHERE ped.negocio_id = %s
              AND (ped.estado IS NULL OR ped.estado = '' OR ped.estado NOT IN ('anulado', 'premontado'))
              AND ped.numero_documento IS NOT NULL AND ped.numero_documento != ''
              AND COALESCE(ped.fecha, ped.created_at::date) >= %s::date
              AND COALESCE(ped.fecha, ped.created_at::date) <= %s::date
              {cond_cu}
              {cond_horas}
        ),
        costos_kardex AS (
            SELECT
                pp.cli_id AS cli_id,
                pp.cli_nombre AS cli_nombre,
                SUM(mi.valor_total) AS costo_kardex_total
            FROM movimientos_inventario mi
            JOIN pedidos_periodo pp ON (mi.referencia_id = pp.id OR mi.numero_documento = pp.numero_documento)
            WHERE mi.negocio_id = %s
              AND mi.tipo = 'salida'
            GROUP BY pp.cli_id, pp.cli_nombre
        )
        SELECT
            pp.cli_id AS cli_id,
            pp.cli_nombre AS cli_nombre,
            COUNT(DISTINCT ped.id) AS docs,
            SUM(pi.cantidad) AS cantidad_vendida,
            SUM(pi.cantidad * pi.precio_unitario) AS total_ventas_pesos,
            SUM(pi.cantidad * pi.costo_unitario) AS total_costo_pesos,
            SUM(COALESCE(p.tiempo_preparacion_min, 0) * pi.cantidad) AS minutos_prep_pond,
            SUM(COALESCE(p.tiempo_ensamble_min, 0) * pi.cantidad) AS minutos_ens_pond,
            COALESCE(ck.costo_kardex_total, 0) AS total_costo_kardex
        FROM pedido_items pi
        JOIN pedidos ped ON ped.id = pi.pedido_id
        JOIN pedidos_periodo pp ON pp.id = ped.id
        JOIN productos p ON p.id = pi.producto_id
        LEFT JOIN costos_kardex ck ON (ck.cli_id IS NOT DISTINCT FROM pp.cli_id AND ck.cli_nombre = pp.cli_nombre)
        GROUP BY pp.cli_id, pp.cli_nombre, ck.costo_kardex_total
        ORDER BY total_ventas_pesos DESC
    """, tuple(params)).fetchall()

    nper = float(personas_mod or 1.0)
    if nper <= 0:
        nper = 1.0
    costo_minuto = (float(costo_hora_mod) / 60.0 * nper) if float(costo_hora_mod) > 0 else 0.0

    datos = []
    for r in rows:
        docs = int(r['docs'] or 0)
        cant = float(r['cantidad_vendida'] or 0)
        ventas_tot = float(r['total_ventas_pesos'] or 0)
        costos_insumos_tot = float(r['total_costo_pesos'] or 0)
        costos_kardex_tot = float(r['total_costo_kardex'] or 0.0)
        min_prep = float(r['minutos_prep_pond'] or 0.0)
        min_ens = float(r['minutos_ens_pond'] or 0.0)
        total_mod = (min_prep + min_ens) * costo_minuto
        costo_primo_tot = costos_insumos_tot + total_mod
        ticket = ventas_tot / docs if docs > 0 else 0.0
        margen_total = ventas_tot - costo_primo_tot
        margen_porcentual = (margen_total / ventas_tot * 100.0) if ventas_tot > 0 else 0.0

        desfase_kardex = costos_insumos_tot - costos_kardex_tot
        abs_desfase = abs(desfase_kardex)
        tiene_desfase = abs_desfase > 100.0 and cant > 0
        tiene_costo_cero = costos_insumos_tot <= 0 and cant > 0
        tiene_margen_negativo = margen_total < 0

        datos.append({
            'cliente_id': r['cli_id'],
            'nombre_cliente': r['cli_nombre'],
            'docs': docs,
            'cantidad': cant,
            'ticket_promedio': ticket,
            'total_venta': ventas_tot,
            'total_costo_insumos': costos_insumos_tot,
            'total_costo_kardex': costos_kardex_tot,
            'desfase_kardex': round(desfase_kardex, 2),
            'tiene_desfase': tiene_desfase,
            'tiene_costo_cero': tiene_costo_cero,
            'tiene_margen_negativo': tiene_margen_negativo,
            'minutos_prep': min_prep,
            'minutos_ens': min_ens,
            'total_mod': total_mod,
            'total_costo': costo_primo_tot,
            'margen_total': margen_total,
            'margen_porcentual': margen_porcentual
        })
    return datos


@bp.route('/api/inventario/<int:negocio_id>/reporte-ventas-clientes')
def api_reporte_ventas_clientes(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401

    desde = request.args.get('desde')
    hasta = request.args.get('hasta')
    centro_utilidad_id = request.args.get('centro_utilidad_id')
    if not desde or not hasta:
        return jsonify({'ok': False, 'error': 'Debe especificar las fechas desde y hasta'}), 400
    try:
        hora_desde = _validar_hora(request.args.get('hora_desde'))
        hora_hasta = _validar_hora(request.args.get('hora_hasta'))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400

    conn = get_db_connection()
    try:
        cfg_row = conn.execute("SELECT costo_hora_mod, horas_semana_mod, dias_semana_mod, personas_mod, mod_activo_mod FROM config_negocio WHERE tercero_id = %s", (negocio_id,)).fetchone()
        costo_hora_mod = float(cfg_row['costo_hora_mod']) if cfg_row and cfg_row['costo_hora_mod'] is not None else 0.0
        horas_semana_mod = float(cfg_row['horas_semana_mod']) if cfg_row and cfg_row.get('horas_semana_mod') is not None else 42.0
        dias_semana_mod = float(cfg_row['dias_semana_mod']) if cfg_row and cfg_row.get('dias_semana_mod') is not None else 6.0
        personas_mod = float(cfg_row['personas_mod']) if cfg_row and cfg_row.get('personas_mod') is not None else 1.0
        mod_activo_mod = bool(cfg_row['mod_activo_mod']) if cfg_row and cfg_row.get('mod_activo_mod') is not None else True
        costo_hora_ef = costo_hora_mod if mod_activo_mod else 0.0

        datos = _query_reporte_ventas_clientes(conn, negocio_id, desde, hasta, centro_utilidad_id=centro_utilidad_id, costo_hora_mod=costo_hora_ef, personas_mod=personas_mod, hora_desde=hora_desde, hora_hasta=hora_hasta)

        alertas = {
            'total_con_desfase': sum(1 for d in datos if d.get('tiene_desfase')),
            'total_con_costo_cero': sum(1 for d in datos if d.get('tiene_costo_cero')),
            'total_con_margen_neg': sum(1 for d in datos if d.get('tiene_margen_negativo')),
            'desfase_neto_total': sum(d.get('desfase_kardex', 0) for d in datos if d.get('tiene_desfase')),
            'desfase_abs_total': sum(abs(d.get('desfase_kardex', 0)) for d in datos if d.get('tiene_desfase')),
        }

        return jsonify({
            'ok': True,
            'reporte': datos,
            'costo_hora_mod': costo_hora_mod,
            'horas_semana_mod': horas_semana_mod,
            'dias_semana_mod': dias_semana_mod,
            'personas_mod': personas_mod,
            'mod_activo_mod': mod_activo_mod,
            'alertas': alertas
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/reporte-ventas-clientes/detalle')
def api_reporte_ventas_clientes_detalle(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    desde = request.args.get('desde')
    hasta = request.args.get('hasta')
    cliente_id = request.args.get('cliente_id') or ''
    cliente_nombre = request.args.get('cliente_nombre') or ''
    centro_utilidad_id = request.args.get('centro_utilidad_id')
    if not desde or not hasta:
        return jsonify({'ok': False, 'error': 'Fechas requeridas'}), 400
    if not cliente_id and not cliente_nombre:
        return jsonify({'ok': False, 'error': 'cliente_id o cliente_nombre requerido'}), 400
    try:
        hora_desde = _validar_hora(request.args.get('hora_desde'))
        hora_hasta = _validar_hora(request.args.get('hora_hasta'))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        cond_cu = ""
        params_det = [negocio_id, desde, hasta]
        if centro_utilidad_id:
            try:
                c_id = int(centro_utilidad_id)
                if c_id > 0:
                    cond_cu = " AND ped.centro_utilidad_id = %s"
                    params_det.append(c_id)
            except (ValueError, TypeError):
                pass

        cond_horas_det, params_horas_det = _cond_horas_ventas(hora_desde, hora_hasta)
        params_det.extend(params_horas_det)

        cond_cli = ""
        if cliente_id:
            try:
                cli_int = int(cliente_id)
            except ValueError:
                return jsonify({'ok': False, 'error': 'cliente_id invalido'}), 400
            cond_cli = " AND COALESCE(ped.cliente_id, ped.id_tercero) = %s"
            params_det.append(cli_int)
        else:
            cond_cli = " AND COALESCE(ped.cliente_id, ped.id_tercero) IS NULL AND COALESCE(ped.nombre_cliente, 'Mostrador') = %s"
            params_det.append(cliente_nombre)

        rows = conn.execute(f"""
            WITH items_agrupados AS (
                SELECT
                    pi.pedido_id,
                    pi.producto_id,
                    p.nombre AS nombre_producto,
                    SUM(pi.cantidad) AS cantidad,
                    SUM(pi.cantidad * pi.precio_unitario) AS total_venta,
                    SUM(pi.cantidad * pi.costo_unitario) AS total_costo,
                    CASE
                        WHEN SUM(pi.cantidad) > 0 THEN SUM(pi.cantidad * pi.precio_unitario) / SUM(pi.cantidad)
                        ELSE 0
                    END AS precio_unitario,
                    CASE
                        WHEN SUM(pi.cantidad) > 0 THEN SUM(pi.cantidad * pi.costo_unitario) / SUM(pi.cantidad)
                        ELSE 0
                    END AS costo_unitario
                FROM pedido_items pi
                JOIN productos p ON p.id = pi.producto_id
                GROUP BY pi.pedido_id, pi.producto_id, p.nombre
            )
            SELECT
                ped.id AS pedido_id,
                COALESCE(ped.fecha, ped.created_at::date) AS fecha,
                COALESCE(ped.created_at, ped.fecha::timestamp)::time AS hora,
                ped.numero_documento,
                ped.tipo_documento_id,
                ia.producto_id,
                ia.nombre_producto,
                ia.cantidad,
                ia.precio_unitario,
                ia.costo_unitario,
                ia.total_venta,
                ia.total_costo,
                COALESCE(kardex.costo_kardex, 0) AS total_costo_kardex,
                (COALESCE(kardex.costo_kardex, 0) - ia.total_costo) AS desfase_kardex,
                ped.metodo_pago
            FROM items_agrupados ia
            JOIN pedidos ped ON ped.id = ia.pedido_id
            LEFT JOIN LATERAL (
                SELECT SUM(mi.valor_total) AS costo_kardex
                FROM movimientos_inventario mi
                WHERE mi.negocio_id = ped.negocio_id
                  AND (mi.referencia_id = ped.id OR mi.numero_documento = ped.numero_documento)
                  AND mi.tipo = 'salida'
                  AND COALESCE(mi.producto_padre_id, mi.producto_id) = ia.producto_id
            ) kardex ON true
            WHERE ped.negocio_id = %s
              AND (ped.estado IS NULL OR ped.estado = '' OR ped.estado NOT IN ('anulado', 'premontado'))
              AND ped.numero_documento IS NOT NULL AND ped.numero_documento != ''
              AND COALESCE(ped.fecha, ped.created_at::date) >= %s::date
              AND COALESCE(ped.fecha, ped.created_at::date) <= %s::date
              {cond_cu}
              {cond_horas_det}
              {cond_cli}
            ORDER BY COALESCE(ped.fecha, ped.created_at::date) DESC, ped.id DESC, ia.nombre_producto ASC
        """, tuple(params_det)).fetchall()
        documentos = []
        for r in rows:
            d = dict(r)
            if d.get('fecha'):
                d['fecha'] = d['fecha'].strftime('%Y-%m-%d') if hasattr(d['fecha'], 'strftime') else str(d['fecha'])
            if d.get('hora'):
                d['hora'] = d['hora'].strftime('%H:%M') if hasattr(d['hora'], 'strftime') else str(d['hora'])[:5]
            for k in ('cantidad', 'precio_unitario', 'costo_unitario', 'total_venta', 'total_costo', 'total_costo_kardex', 'desfase_kardex'):
                d[k] = float(d[k]) if d.get(k) is not None else 0.0
            d['tiene_desfase'] = abs(d['desfase_kardex']) > 100
            documentos.append(d)
        conn.close()
        return jsonify({'ok': True, 'documentos': documentos})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


def _pdf_reporte_ventas_clientes(nombre_negocio, desde, hasta, datos, centro_info=None, costo_hora_mod=0.0, personas_mod=1.0, hora_desde=None, hora_hasta=None):
    pdf = FPDF(format='letter', unit='mm')
    pdf.set_auto_page_break(auto=True, margin=14)
    pdf.add_page()

    pdf.set_font('Helvetica', 'B', 15)
    pdf.cell(0, 9, _pdf_sanitize(nombre_negocio), ln=1, align='C')
    pdf.set_font('Helvetica', 'B', 11)
    sub_title = f"Ventas por Cliente — {centro_info['codigo']} ({centro_info['nombre']})" if centro_info else "Ventas por Cliente (Consolidado)"
    pdf.cell(0, 6, _pdf_sanitize(sub_title), ln=1, align='C')
    pdf.set_font('Helvetica', '', 9)
    rango_txt = f'Rango: {desde} al {hasta}'
    _hd = hora_desde or '00:00'
    _hh = hora_hasta or '23:59'
    if (hora_desde or hora_hasta) and not (_hd == '00:00' and _hh == '23:59'):
        rango_txt += f' ({_hd} - {_hh})'
    pdf.cell(0, 5, rango_txt, ln=1, align='C')

    total_ventas = sum(d['total_venta'] for d in datos)
    total_costos = sum(d['total_costo'] for d in datos)
    total_insumos = sum(d.get('total_costo_insumos', 0) for d in datos)
    total_mod = sum(d.get('total_mod', 0) for d in datos)
    total_margen = total_ventas - total_costos
    pct = (total_margen / total_ventas * 100.0) if total_ventas else 0.0

    pdf.ln(2)
    pdf.set_font('Helvetica', 'B', 8.5)
    if float(costo_hora_mod or 0) > 0 or total_mod > 0:
        npdf = float(personas_mod or 1.0)
        if npdf <= 0:
            npdf = 1.0
        eq_txt = '' if npdf == 1 else f" (eq. {npdf:g})"
        resumen_txt = f"Ventas: ${_pdf_money(total_ventas)}   |   Insumos: ${_pdf_money(total_insumos)}   |   MOD (Est{eq_txt}): ${_pdf_money(total_mod)}   |   Costo Total: ${_pdf_money(total_costos)}   |   Margen: ${_pdf_money(total_margen)} ({pct:.1f}%)"
    else:
        resumen_txt = f"Ventas: ${_pdf_money(total_ventas)}   |   Costos: ${_pdf_money(total_costos)}   |   Margen: ${_pdf_money(total_margen)} ({pct:.1f}%)"
    pdf.cell(0, 6, resumen_txt, ln=1, align='C')
    pdf.ln(2)

    has_mod = (float(costo_hora_mod or 0) > 0 or total_mod > 0)
    if has_mod:
        col_w = [62, 12, 14, 24, 18, 24, 24, 14]
        headers = ['Cliente', 'Docs', 'Cant', 'Venta Tot', 'MOD Est.', 'Costo Tot', 'Margen Tot', '%']
    else:
        col_w = [70, 14, 16, 26, 26, 26, 14]
        headers = ['Cliente', 'Docs', 'Cant', 'Venta Tot', 'Costo Tot', 'Margen Tot', '%']
    pdf.set_font('Helvetica', 'B', 7.5)
    for i, h in enumerate(headers):
        pdf.cell(col_w[i], 6, h, border=1, align='C' if i else 'L')
    pdf.ln()
    pdf.set_font('Helvetica', '', 7.5)
    for d in datos:
        fila = [d['nombre_cliente'][:32], str(d['docs']), _pdf_money(d['cantidad']),
                _pdf_money(d['total_venta'])]
        if has_mod:
            fila.append(_pdf_money(d.get('total_mod', 0)))
        fila += [_pdf_money(d['total_costo']), _pdf_money(d['margen_total']),
                 '%.1f%%' % d['margen_porcentual']]
        for i, v in enumerate(fila):
            pdf.cell(col_w[i], 5, _pdf_sanitize(v), border=1, align='R' if i else 'L')
        pdf.ln()
    pdf.set_font('Helvetica', 'B', 8)
    tot = ['TOTAL', '', _pdf_money(sum(d['cantidad'] for d in datos)),
           _pdf_money(total_ventas)]
    if has_mod:
        tot.append(_pdf_money(total_mod))
    tot += [_pdf_money(total_costos), _pdf_money(total_margen), '%.1f%%' % pct]
    for i, v in enumerate(tot):
        pdf.cell(col_w[i], 6, _pdf_sanitize(v), border=1, align='R' if i else 'L')
    pdf.ln()
    return pdf


@bp.route('/api/inventario/<int:negocio_id>/reporte-ventas-clientes/pdf')
def api_reporte_ventas_clientes_pdf(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    if FPDF is None:
        return jsonify({'ok': False, 'error': 'PDF no disponible (falta fpdf2)'}), 500

    desde = request.args.get('desde')
    hasta = request.args.get('hasta')
    centro_utilidad_id = request.args.get('centro_utilidad_id')
    if not desde or not hasta:
        return jsonify({'ok': False, 'error': 'Debe especificar las fechas desde y hasta'}), 400
    try:
        hora_desde = _validar_hora(request.args.get('hora_desde'))
        hora_hasta = _validar_hora(request.args.get('hora_hasta'))
    except ValueError as e:
        return jsonify({'ok': False, 'error': str(e)}), 400

    conn = get_db_connection()
    try:
        contexto = _contexto_negocio(conn, negocio_id)
        nombre_negocio = (contexto.get('negocio_nombre') or 'Negocio') if contexto else 'Negocio'

        cfg_row = conn.execute("SELECT costo_hora_mod, personas_mod, mod_activo_mod FROM config_negocio WHERE tercero_id = %s", (negocio_id,)).fetchone()
        personas_mod_pdf = float(cfg_row['personas_mod']) if cfg_row and cfg_row.get('personas_mod') is not None else 1.0
        costo_hora_mod = float(cfg_row['costo_hora_mod']) if cfg_row and cfg_row['costo_hora_mod'] is not None else 0.0
        mod_activo_pdf = bool(cfg_row['mod_activo_mod']) if cfg_row and cfg_row.get('mod_activo_mod') is not None else True
        costo_hora_mod = costo_hora_mod if mod_activo_pdf else 0.0

        datos = _query_reporte_ventas_clientes(conn, negocio_id, desde, hasta, centro_utilidad_id=centro_utilidad_id, costo_hora_mod=costo_hora_mod, personas_mod=personas_mod_pdf, hora_desde=hora_desde, hora_hasta=hora_hasta)

        centro_info = None
        if centro_utilidad_id:
            try:
                c_id = int(centro_utilidad_id)
                if c_id > 0:
                    cu_row = conn.execute("SELECT id, codigo, nombre FROM centros_utilidad WHERE id = %s AND negocio_id = %s", (c_id, negocio_id)).fetchone()
                    if cu_row:
                        centro_info = dict(cu_row)
            except (ValueError, TypeError):
                pass

        conn.close()
        pdf = _pdf_reporte_ventas_clientes(nombre_negocio, desde, hasta, datos, centro_info=centro_info, costo_hora_mod=costo_hora_mod, personas_mod=personas_mod_pdf, hora_desde=hora_desde, hora_hasta=hora_hasta)
        resp = Response(bytes(pdf.output()), mimetype='application/pdf')
        filename = f"reporte_ventas_clientes_{centro_info['codigo']}.pdf" if centro_info else "reporte_ventas_clientes_consolidado.pdf"
        resp.headers['Content-Disposition'] = f'inline; filename={filename}'
        return resp
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


def _extraer_unidad_generica(nombre):
    """Extrae de manera genérica la unidad de medida a partir de sufijos o palabras clave estándar."""
    nom = (nombre or '').upper().strip()
    if re.search(r'\b(GRS|GRAMOS|GR|G)\b', nom):
        return 'Gr'
    elif re.search(r'\b(ML|MILILITROS|CC)\b', nom):
        return 'Ml'
    elif re.search(r'\b(KG|KILOS|KILO)\b', nom):
        return 'Kg'
    elif re.search(r'\b(LT|LTS|LITROS|L)\b', nom):
        return 'Lt'
    elif re.search(r'\b(MLGR|MLGRS|MILIGRAMO|MILIGRAMOS|MICROLITRO|MICROLITROS)\b', nom):
        return 'Mlgr'
    elif re.search(r'\b(TAJADA|TAJADAS)\b', nom):
        return 'Tajada'
    elif re.search(r'\b(PORCION|PORCIONES)\b', nom):
        return 'Porción'
    return 'Und'


def _query_reporte_costos_unitarios(conn, negocio_id):
    # 1. Traer solo productos ACTIVOS (disponible IS TRUE)
    prods = conn.execute("""
        SELECT p.id, p.nombre, p.categoria, p.precio, p.codigo_barra,
               COALESCE(s.costo_und, p.costo, 0) AS costo_base,
               p.disponible
        FROM productos p
        LEFT JOIN (
            SELECT producto_id, negocio_id,
                   CASE WHEN SUM(stock) > 0 THEN SUM(valor_existencia)/SUM(stock) ELSE AVG(costo_und) END as costo_und
            FROM saldos_inventario
            WHERE negocio_id = %s
            GROUP BY producto_id, negocio_id
        ) s ON s.producto_id = p.id
        WHERE p.negocio_id = %s AND (p.disponible = TRUE OR p.disponible IS NULL)
        ORDER BY p.nombre
    """, (negocio_id, negocio_id)).fetchall()

    # 2. Historial de compras con empaque y presentación de la base de datos
    compras_rows = conn.execute("""
        SELECT m.producto_id,
               COALESCE(NULLIF(m.valor_unitario, 0), m.costo_und, 0) as valor_unitario,
               COALESCE(m.costo_und, 0) as costo_und,
               m.cantidad, m.valor_total,
               COALESCE(pres.equivalencia, 1.0) as pres_equivalencia,
               pres.nombre as pres_nombre,
               m.proveedor_nombre, m.documento_fecha, m.documento_numero, m.id
        FROM movimientos_inventario m
        LEFT JOIN presentaciones pres ON pres.id = m.presentacion_id
        WHERE m.negocio_id = %s AND m.tipo = 'entrada' AND (m.valor_unitario > 0 OR m.costo_und > 0)
        ORDER BY m.producto_id, m.documento_fecha DESC, m.id DESC
    """, (negocio_id,)).fetchall()

    compras_by_prod = {}
    for c in compras_rows:
        pid = c['producto_id']
        if pid not in compras_by_prod:
            compras_by_prod[pid] = []
        compras_by_prod[pid].append(c)

    # 3. Relaciones de receta (tarjeta estándar)
    te_rows = conn.execute("""
        SELECT te.producto_id, te.componente_id, te.cantidad,
               comp.nombre AS componente_nombre,
               COALESCE(s.costo_und, comp.costo, 0) AS comp_costo
        FROM tarjeta_estandar te
        JOIN productos p ON p.id = te.producto_id AND (p.disponible = TRUE OR p.disponible IS NULL)
        JOIN productos comp ON comp.id = te.componente_id
        LEFT JOIN (
            SELECT producto_id, negocio_id,
                   CASE WHEN SUM(stock) > 0 THEN SUM(valor_existencia)/SUM(stock) ELSE AVG(costo_und) END as costo_und
            FROM saldos_inventario
            GROUP BY producto_id, negocio_id
        ) s ON s.producto_id = te.componente_id AND s.negocio_id = p.negocio_id
        WHERE p.negocio_id = %s
        ORDER BY te.id ASC
    """, (negocio_id,)).fetchall()

    padres_con_receta = set(r['producto_id'] for r in te_rows)
    componentes_usados = set(r['componente_id'] for r in te_rows)

    recipe_costs = {}
    for r in te_rows:
        pid = r['producto_id']
        c_cost = float(r['cantidad'] or 0) * float(r['comp_costo'] or 0)
        recipe_costs[pid] = recipe_costs.get(pid, 0.0) + c_cost

    # 4. Construcción genérica y dinámica de productos
    items = []
    for p in prods:
        pid = p['id']
        p_nom = p['nombre']
        tiene_receta = pid in padres_con_receta
        es_componente = pid in componentes_usados

        unidad = _extraer_unidad_generica(p_nom)
        costo_unitario_base = float(p['costo_base'])

        # Revisar historial de compras para obtener presentación y factor comercial
        c_list = compras_by_prod.get(pid, [])
        first_comp = c_list[0] if c_list else None

        if first_comp and first_comp['pres_nombre'] and float(first_comp['pres_equivalencia'] or 1.0) > 1.0:
            empaque_label = first_comp['pres_nombre']
            factor_empaque = float(first_comp['pres_equivalencia'])
        else:
            factor_empaque = 1.0
            empaque_label = f"Unidad ({unidad})"

        costo_empaque = costo_unitario_base * factor_empaque

        # Clasificación por estructura de receta
        if tiene_receta and es_componente:
            tipo = 'intermedio'
            tipo_label = 'Intermedio Producido'
            costo_actual = recipe_costs.get(pid, costo_unitario_base)
            costo_empaque = costo_actual
            empaque_label = f"Batch Receta ({unidad})"
        elif tiene_receta and not es_componente:
            tipo = 'venta'
            tipo_label = 'Plato de Venta'
            costo_actual = recipe_costs.get(pid, costo_unitario_base)
            costo_empaque = costo_actual
            empaque_label = "Porción / Plato"
        elif not tiene_receta and es_componente:
            tipo = 'materia_prima'
            tipo_label = 'Materia Prima'
            costo_actual = costo_unitario_base
        else:
            if (p['precio'] or 0) > 0:
                tipo = 'venta'
                tipo_label = 'Plato / Venta Directa'
                costo_actual = costo_unitario_base
                empaque_label = "Porción / Plato"
            else:
                tipo = 'materia_prima'
                tipo_label = 'Materia Prima'
                costo_actual = costo_unitario_base

        # Construir compras
        def _build_comp_obj(c_row):
            if not c_row: return None
            u_cost = float(c_row['valor_unitario'])
            eq = float(c_row['pres_equivalencia'] or 1.0)
            emp_cost = u_cost * eq

            return {
                'costo': round(u_cost, 4),
                'costo_empaque': round(emp_cost, 2),
                'proveedor': c_row['proveedor_nombre'] or 'Proveedor Registrado',
                'fecha': str(c_row['documento_fecha'])[:10] if c_row['documento_fecha'] else ''
            }

        ult_compra = _build_comp_obj(c_list[0]) if c_list else None

        best_c = None
        if c_list:
            sorted_c = sorted(c_list, key=lambda x: float(x['valor_unitario']))
            best_c = _build_comp_obj(sorted_c[0])

        items.append({
            'id': pid,
            'nombre': p_nom,
            'categoria': p['categoria'] or 'General',
            'codigo': p['codigo_barra'] or '',
            'unidad': unidad,
            'factor_empaque': factor_empaque,
            'empaque_label': empaque_label,
            'costo_empaque': round(costo_empaque, 2),
            'tipo': tipo,
            'tipo_label': tipo_label,
            'costo_actual': round(costo_actual, 4),
            'ultima_compra': ult_compra if tipo == 'materia_prima' else None,
            'mejor_compra': best_c if tipo == 'materia_prima' else None
        })

    tipo_order = {'materia_prima': 1, 'intermedio': 2, 'venta': 3}
    items.sort(key=lambda x: (tipo_order.get(x['tipo'], 99), x['nombre']))

    totales = {
        'total': len(items),
        'materias_primas': sum(1 for x in items if x['tipo'] == 'materia_prima'),
        'intermedios': sum(1 for x in items if x['tipo'] == 'intermedio'),
        'platos_venta': sum(1 for x in items if x['tipo'] == 'venta')
    }

    return {'totales': totales, 'productos': items}


def _pdf_reporte_costos_unitarios(nombre_negocio, datos):
    class CostosUnitariosPDF(FPDF):
        def __init__(self, *args, **kwargs):
            super().__init__(format='letter', unit='mm', *args, **kwargs)
            self.set_auto_page_break(auto=True, margin=15)
            self.alias_nb_pages()
            self._negocio = nombre_negocio

        def header(self):
            # Línea superior de acento corporativo muy sutil (Slate 800)
            self.set_draw_color(30, 41, 59)
            self.set_line_width(0.8)
            self.line(14, 10, 202, 10)
            self.set_line_width(0.2)

            # Nombre de la empresa
            self.set_xy(14, 13)
            self.set_font('Helvetica', 'B', 13)
            self.set_text_color(15, 23, 42)
            self.cell(110, 5.5, _pdf_sanitize(self._negocio).upper(), align='L')

            # Título del Reporte
            self.set_xy(126, 12.5)
            self.set_font('Helvetica', 'B', 10.5)
            self.set_text_color(15, 23, 42)
            self.cell(76, 4.5, "REPORTE DE COSTOS UNITARIOS", align='R')

            self.set_xy(126, 17.5)
            self.set_font('Helvetica', '', 7.5)
            self.set_text_color(100, 116, 139)
            emision_str = f"Emision: {_timestamp_pdf()}"
            self.cell(76, 3.5, _pdf_sanitize(emision_str), align='R')

            # Subtítulo con resumen de totales
            tot = datos.get('totales', {})
            resumen_str = f"Total Catalogo Activo: {tot.get('total', 0)}  |  Materias Primas: {tot.get('materias_primas', 0)}  |  Intermedios: {tot.get('intermedios', 0)}  |  Platos Venta: {tot.get('platos_venta', 0)}"
            self.set_xy(14, 19.5)
            self.set_font('Helvetica', '', 8)
            self.set_text_color(71, 85, 105)
            self.cell(110, 4, _pdf_sanitize(resumen_str), align='L')

            # Línea divisoria sutil
            self.set_draw_color(226, 232, 240)
            self.line(14, 26, 202, 26)
            self.set_y(28)

        def footer(self):
            self.set_y(-12)
            self.set_font('Helvetica', '', 7)
            self.set_text_color(148, 163, 184)
            self.cell(90, 4, "TUC TUC Inventarios  |  Matriz de Costos Unitarios y Empaques", align='L')
            self.cell(98, 4, f"Pagina {self.page_no()} de {{nb}}", align='R')

    pdf = CostosUnitariosPDF()
    pdf.add_page()

    grupos = [
        ('materia_prima', 'MATERIAS PRIMAS / INSUMOS BASE'),
        ('intermedio', 'PRODUCTOS INTERMEDIOS / PRODUCCION PROPIA'),
        ('venta', 'PLATOS DE VENTA / ENSAMBLES')
    ]

    col_w = [52, 26, 34, 38, 38] # Total = 188 mm
    aligns = ['L', 'R', 'L', 'L', 'L']

    def _draw_table_header(p):
        p.set_fill_color(248, 250, 252) # Slate 50
        p.set_text_color(15, 23, 42)
        p.set_font('Helvetica', 'B', 7.5)
        p.set_draw_color(203, 213, 225)
        headers = ['PRODUCTO / DESCRIPCION', 'COSTO RECETA', 'EMPAQUE / COMPRA', 'ULTIMA COMPRA', 'MEJOR COMPRA']
        for i, h in enumerate(headers):
            pad = " " if aligns[i] == 'L' else ""
            p.cell(col_w[i], 6.0, pad + h, border='B', align=aligns[i], fill=True)
        p.ln(6.0)

    for g_key, g_title in grupos:
        prods_grupo = [p for p in datos.get('productos', []) if p['tipo'] == g_key]
        if not prods_grupo:
            continue

        if pdf.get_y() + 20 > 250:
            pdf.add_page()

        pdf.ln(3)
        g_y = pdf.get_y()
        pdf.set_draw_color(203, 213, 225)
        pdf.line(14, g_y, 202, g_y)
        
        pdf.set_xy(14, g_y + 1)
        pdf.set_font('Helvetica', 'B', 9.5)
        pdf.set_text_color(15, 23, 42)
        pdf.cell(188, 5.5, _pdf_sanitize(f"{g_title} ({len(prods_grupo)} productos)"), align='L')
        pdf.ln(6.5)

        _draw_table_header(pdf)

        for idx, prod in enumerate(prods_grupo):
            c_act = float(prod.get('costo_actual') or 0)
            c_act_str = f"${c_act:,.2f}/{prod.get('unidad', 'Und')}" if c_act >= 1 else f"${c_act:,.4f}/{prod.get('unidad', 'Und')}"
            
            # Formato empaque
            emp_lbl = prod.get('empaque_label') or '-'
            c_emp = float(prod.get('costo_empaque') or 0)
            if c_emp > 0 and prod.get('factor_empaque', 1.0) > 1.0:
                emp_str = f"{emp_lbl}\n(${c_emp:,.0f}/emp)"
            else:
                emp_str = emp_lbl

            uc = prod.get('ultima_compra')
            if uc and uc.get('costo'):
                uc_cost = float(uc['costo'])
                uc_cost_str = f"${uc_cost:,.2f}/{prod.get('unidad', 'Und')}" if uc_cost >= 1 else f"${uc_cost:,.4f}/{prod.get('unidad', 'Und')}"
                uc_emp_cost = float(uc.get('costo_empaque') or 0)
                if uc_emp_cost > 0 and prod.get('factor_empaque', 1.0) > 1.0:
                    uc_str = f"${uc_emp_cost:,.0f} ({uc_cost_str})\n{_pdf_sanitize(uc.get('proveedor', ''))}"
                else:
                    uc_str = f"{uc_cost_str}\n{_pdf_sanitize(uc.get('proveedor', ''))}"
            elif g_key == 'intermedio':
                uc_str = "Produccion Propia"
            elif g_key == 'venta':
                uc_str = "Ensamble Receta"
            else:
                uc_str = "-"

            mc = prod.get('mejor_compra')
            if mc and mc.get('costo'):
                mc_cost = float(mc['costo'])
                mc_cost_str = f"${mc_cost:,.2f}/{prod.get('unidad', 'Und')}" if mc_cost >= 1 else f"${mc_cost:,.4f}/{prod.get('unidad', 'Und')}"
                mc_emp_cost = float(mc.get('costo_empaque') or 0)
                if mc_emp_cost > 0 and prod.get('factor_empaque', 1.0) > 1.0:
                    mc_str = f"${mc_emp_cost:,.0f} ({mc_cost_str})\n{_pdf_sanitize(mc.get('proveedor', ''))}"
                else:
                    mc_str = f"{mc_cost_str}\n{_pdf_sanitize(mc.get('proveedor', ''))}"
            elif g_key == 'intermedio':
                mc_str = "Produccion Propia"
            elif g_key == 'venta':
                mc_str = "Ensamble Receta"
            else:
                mc_str = "-"

            row_fields = [
                _pdf_sanitize(prod['nombre']),
                c_act_str,
                _pdf_sanitize(emp_str),
                _pdf_sanitize(uc_str),
                _pdf_sanitize(mc_str)
            ]

            pdf.set_font('Helvetica', '', 8.0)
            ls0 = pdf.multi_cell(col_w[0] - 2.0, 3.8, row_fields[0], split_only=True)
            ls2 = pdf.multi_cell(col_w[2] - 2.0, 3.8, row_fields[2], split_only=True)
            ls3 = pdf.multi_cell(col_w[3] - 2.0, 3.8, row_fields[3], split_only=True)
            ls4 = pdf.multi_cell(col_w[4] - 2.0, 3.8, row_fields[4], split_only=True)
            n_max = max(len(ls0), len(ls2), len(ls3), len(ls4), 1)
            alto_fila = max(n_max * 3.8 + 1.8, 5.6)

            if pdf.get_y() + alto_fila > 252:
                pdf.add_page()
                _draw_table_header(pdf)

            x0 = 14
            y0 = pdf.get_y()

            x_cur = x0
            for i, val in enumerate(row_fields):
                w_col = col_w[i]
                al = aligns[i]
                
                if i in (0, 1):
                    pdf.set_font('Helvetica', 'B', 8.0)
                    pdf.set_text_color(15, 23, 42)
                elif i in (2, 3, 4):
                    pdf.set_font('Helvetica', '', 7.5)
                    pdf.set_text_color(71, 85, 105)
                else:
                    pdf.set_font('Helvetica', '', 8.0)
                    pdf.set_text_color(51, 65, 85)

                if i in (0, 2, 3, 4):
                    pdf.set_xy(x_cur + 0.8, y0 + 0.8)
                    pdf.multi_cell(w_col - 1.6, 3.8, val, border=0, align=al)
                else:
                    pdf.set_xy(x_cur, y0)
                    pdf.cell(w_col - 1.0 if al == 'R' else w_col, alto_fila, val, border=0, align=al)
                
                x_cur += w_col

            pdf.set_draw_color(245, 247, 250)
            pdf.line(x0, y0 + alto_fila, x0 + 188, y0 + alto_fila)
            pdf.set_xy(x0, y0 + alto_fila)

    _pdf_firma_tuctuc(pdf)
    return pdf


@bp.route('/api/inventario/<int:negocio_id>/reporte-costos-unitarios')
def api_reporte_costos_unitarios(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        data = _query_reporte_costos_unitarios(conn, negocio_id)
        conn.close()
        return jsonify({'ok': True, **data})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/inventario/<int:negocio_id>/reporte-costos-unitarios/pdf')
def api_reporte_costos_unitarios_pdf(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    if FPDF is None:
        return jsonify({'ok': False, 'error': 'PDF no disponible (falta fpdf2)'}), 500

    conn = get_db_connection()
    try:
        contexto = _contexto_negocio(conn, negocio_id)
        nombre_negocio = (contexto.get('negocio_nombre') or 'Negocio') if contexto else 'Negocio'
        datos = _query_reporte_costos_unitarios(conn, negocio_id)
        conn.close()

        pdf = _pdf_reporte_costos_unitarios(nombre_negocio, datos)
        resp = Response(bytes(pdf.output()), mimetype='application/pdf')
        resp.headers['Content-Disposition'] = 'inline; filename=reporte_costos_unitarios.pdf'
        return resp
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/inventario/<int:negocio_id>/mantenimiento/conciliar-cuentas-14')
def api_conciliar_cuentas_14(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    
    conn = get_db_connection()
    try:
        # 1. Total Inventario en Contabilidad (Cuentas 14)
        c_bal_row = conn.execute("""
            SELECT SUM(CASE WHEN mc.tipo = 'debito' THEN mc.monto ELSE -mc.monto END) AS balance
            FROM movimientos_contables mc
            JOIN cuentas_puc cp ON cp.id = mc.cuenta_id
            WHERE mc.negocio_id = %s AND cp.codigo LIKE '14%%'
        """, (negocio_id,)).fetchone()
        total_contab = float(c_bal_row['balance'] or 0)

        # 2. Total Inventario en Kardex (Saldos actuales)
        k_bal_row = conn.execute("""
            SELECT SUM(valor_existencia) AS total
            FROM saldos_inventario
            WHERE negocio_id = %s
        """, (negocio_id,)).fetchone()
        total_kardex = float(k_bal_row['total'] or 0)

        # 3. Movimientos detallados agrupados por documento en Kardex
        kardex_rows = conn.execute("""
            SELECT m.documento_numero, m.tipo_documento_id, tdn.nombre AS tipo_documento_nombre,
                   SUM(CASE WHEN m.tipo = 'entrada' THEN COALESCE(m.valor_total, m.cantidad * m.costo_und, 0) 
                            ELSE -COALESCE(m.valor_total, m.cantidad * m.costo_und, 0) END) AS total_kardex,
                   MAX(m.created_at) as fecha
            FROM movimientos_inventario m
            LEFT JOIN tipos_documento_negocio tdn ON tdn.id = m.tipo_documento_id
            WHERE m.negocio_id = %s AND m.documento_numero IS NOT NULL
            GROUP BY m.documento_numero, m.tipo_documento_id, tdn.nombre
        """, (negocio_id,)).fetchall()

        # 4. Movimientos detallados agrupados por comprobante en Contabilidad (Cuentas 14)
        contab_rows = conn.execute("""
            SELECT CASE WHEN mc.tipo_documento IS NOT NULL AND mc.tipo_documento <> '' AND POSITION('-' IN mc.numero_documento) = 0 THEN mc.tipo_documento || '-' || mc.numero_documento ELSE mc.numero_documento END AS numero_comprobante,
                   mc.tipo_documento_id, tdn.nombre AS tipo_documento_nombre,
                   SUM(CASE WHEN mc.tipo IN ('debito', 'D') THEN mc.monto ELSE -mc.monto END) AS total_contab,
                   MAX(mc.fecha) as fecha
            FROM movimientos_contables mc
            JOIN cuentas_puc cp ON cp.id = mc.cuenta_id
            LEFT JOIN tipos_documento_negocio tdn ON tdn.id = mc.tipo_documento_id
            WHERE mc.negocio_id = %s AND cp.codigo LIKE '14%%'
            GROUP BY mc.numero_documento, mc.tipo_documento, mc.tipo_documento_id, tdn.nombre
        """, (negocio_id,)).fetchall()

        # Agrupar mapas usando números normalizados
        kardex_map = {}
        for r in kardex_rows:
            num_orig = r['documento_numero']
            num_norm = normalizar_numero(num_orig)
            if num_norm not in kardex_map:
                kardex_map[num_norm] = []
            kardex_map[num_norm].append({
                'documento_numero': num_orig,
                'tipo_documento_id': r['tipo_documento_id'],
                'tipo_documento_nombre': r['tipo_documento_nombre'],
                'total_kardex': float(r['total_kardex']),
                'fecha': r['fecha']
            })

        contab_map = {}
        for r in contab_rows:
            num_orig = r['numero_comprobante']
            num_norm = normalizar_numero(num_orig)
            if num_norm not in contab_map:
                contab_map[num_norm] = []
            contab_map[num_norm].append({
                'numero_comprobante': num_orig,
                'tipo_documento_id': r['tipo_documento_id'],
                'tipo_documento_nombre': r['tipo_documento_nombre'],
                'total_contab': float(r['total_contab']),
                'fecha': r['fecha']
            })

        discrepancias_a = []  # Kardex sin Contabilidad
        discrepancias_b = []  # Contabilidad sin Kardex
        discrepancias_c = []  # Diferencias de monto

        # Comparar Kardex contra Contabilidad
        for norm_num, k_list in kardex_map.items():
            total_k = sum(item['total_kardex'] for item in k_list)
            if abs(total_k) < 0.01:
                continue
            if norm_num not in contab_map:
                for item in k_list:
                    discrepancias_a.append({
                        'documento': item['documento_numero'],
                        'tipo_documento': item['tipo_documento_nombre'] or 'Desconocido',
                        'valor_kardex': item['total_kardex'],
                        'fecha': item['fecha'].isoformat() if item['fecha'] else None
                    })
            else:
                total_c = sum(item['total_contab'] for item in contab_map[norm_num])
                if abs(total_k - total_c) > 0.01:
                    discrepancias_c.append({
                        'documento': k_list[0]['documento_numero'],
                        'tipo_documento': k_list[0]['tipo_documento_nombre'] or 'Desconocido',
                        'valor_kardex': total_k,
                        'valor_contabilidad': total_c,
                        'diferencia': total_k - total_c,
                        'fecha': k_list[0]['fecha'].isoformat() if k_list[0]['fecha'] else None
                    })

        # Comparar Contabilidad contra Kardex
        for norm_num, c_list in contab_map.items():
            total_c = sum(item['total_contab'] for item in c_list)
            if abs(total_c) < 0.01:
                continue
            if norm_num not in kardex_map:
                for item in c_list:
                    discrepancias_b.append({
                        'documento': item['numero_comprobante'],
                        'tipo_documento': item['tipo_documento_nombre'] or 'Desconocido',
                        'valor_contabilidad': item['total_contab'],
                        'fecha': item['fecha'].isoformat() if item['fecha'] else None
                    })

        # Sort helper key
        def get_fecha(x):
            return x['fecha'] or ''

        reporte = {
            'ok': True,
            'totales': {
                'total_kardex': total_kardex,
                'total_contabilidad': total_contab,
                'diferencia': total_kardex - total_contab
            },
            'kardex_sin_contabilidad': sorted(discrepancias_a, key=get_fecha, reverse=True),
            'contabilidad_sin_kardex': sorted(discrepancias_b, key=get_fecha, reverse=True),
            'diferencias_valor': sorted(discrepancias_c, key=get_fecha, reverse=True)
        }

        # Guardar en archivo local del servidor para soporte
        import json
        import os
        report_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), 'reconciliation_report.json')
        try:
            with open(report_path, 'w', encoding='utf-8') as f:
                json.dump(reporte, f, indent=2, ensure_ascii=False)
        except Exception:
            pass

        return jsonify(reporte)
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/reporte-ensambles')
def api_reporte_ensambles(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    
    prod_padre_id = _int_o_none(request.args.get('producto_padre_id'))
    fecha_desde = request.args.get('fecha_desde', '').strip()
    fecha_hasta = request.args.get('fecha_hasta', '').strip()
    
    if not prod_padre_id or not fecha_desde or not fecha_hasta:
        return jsonify({'ok': False, 'error': 'Filtros incompletos (producto padre y fechas requeridos)'}), 400
        
    conn = get_db_connection()
    try:
        contexto = _contexto_negocio(conn, negocio_id)
        if not contexto or not _puede_gestionar_negocio(contexto):
            return jsonify({'ok': False, 'error': 'No autorizado'}), 403
            
        # Get parent product info
        padre = conn.execute("SELECT id, nombre, categoria FROM productos WHERE id = %s AND negocio_id = %s", (prod_padre_id, negocio_id)).fetchone()
        if not padre:
            return jsonify({'ok': False, 'error': 'Producto padre no encontrado'}), 404
            
        # Query output movements in movimientos_inventario associated with the parent product
        movements = conn.execute("""
            SELECT 
                m.id, 
                m.producto_id, 
                m.nombre_producto, 
                m.documento_numero, 
                COALESCE(m.documento_fecha, m.created_at::date) AS fecha, 
                m.cantidad, 
                m.costo_und AS costo_unitario, 
                COALESCE(m.valor_total, m.cantidad * m.costo_und, 0.0) AS costo_total,
                m.tipo_documento
            FROM movimientos_inventario m
            WHERE m.negocio_id = %s
              AND m.producto_padre_id = %s
              AND m.tipo = 'salida'
              AND COALESCE(m.documento_fecha, m.created_at::date) >= %s
              AND COALESCE(m.documento_fecha, m.created_at::date) <= %s
            ORDER BY m.nombre_producto, fecha, m.documento_numero, m.id
        """, (negocio_id, prod_padre_id, fecha_desde, fecha_hasta)).fetchall()
        
        # Unique documents inside movements to pull their accounting COGS cost
        docs = list(set([ (m['documento_numero'], m['tipo_documento'] or 'FACTURA_DE_VENTA') for m in movements if m['documento_numero'] ]))
        
        # Build accounting COGS map & parent quantities map
        cogs_map = {}
        parent_qty_map = {}
        for doc_num, doc_type in docs:
            consecutive = doc_num
            if '-' in doc_num:
                consecutive = doc_num.split('-')[-1].strip()
                
            # Query sum of COGS entries in movimientos_contables with normalized document type check
            cogs_row = conn.execute("""
                SELECT SUM(monto) AS total_cogs
                FROM movimientos_contables
                WHERE negocio_id = %s
                  AND (numero_documento = %s OR numero_documento = %s)
                  AND REPLACE(UPPER(tipo_documento), '_', ' ') = REPLACE(UPPER(%s), '_', ' ')
                  AND LEFT(cuenta, 2) = '61'
                  AND (
                      UPPER(concepto) = 'COSTO VENTA: ' || UPPER(%s)
                      OR UPPER(concepto) = 'COSTO DE VENTA: ' || UPPER(%s)
                      OR producto_id = %s
                  )
            """, (negocio_id, consecutive, doc_num, doc_type, padre['nombre'], padre['nombre'], prod_padre_id)).fetchone()
            
            total_cogs = float(cogs_row['total_cogs']) if (cogs_row and cogs_row['total_cogs'] is not None) else 0.0
            cogs_map[doc_num] = total_cogs
            
            # Find parent product quantity for this document (Kardex output details or Pedido items)
            ref_row = conn.execute("""
                SELECT DISTINCT referencia_tipo, referencia_id 
                FROM movimientos_inventario 
                WHERE negocio_id = %s AND producto_padre_id = %s AND documento_numero = %s
                LIMIT 1
            """, (negocio_id, prod_padre_id, doc_num)).fetchone()
            
            ref_type = ref_row['referencia_tipo'] if ref_row else None
            ref_id = ref_row['referencia_id'] if ref_row else None
            ref_id_int = _int_o_none(ref_id)
            
            qty = 0.0
            if ref_type == 'produccion':
                qty_row = conn.execute("""
                    SELECT SUM(cantidad) FROM movimientos_inventario
                    WHERE negocio_id = %s AND producto_id = %s AND tipo = 'entrada'
                      AND referencia_tipo = 'produccion' AND (documento_numero = %s OR referencia_id = %s)
                """, (negocio_id, prod_padre_id, doc_num, ref_id)).fetchone()
                qty = float(qty_row[0]) if (qty_row and qty_row[0] is not None) else 0.0
            else:
                qty_row = conn.execute("""
                    SELECT SUM(pi.cantidad) 
                    FROM pedido_items pi
                    JOIN pedidos p ON p.id = pi.pedido_id
                    WHERE p.negocio_id = %s AND pi.producto_id = %s
                      AND (p.numero_documento = %s OR p.numero_documento = %s OR p.id = %s)
                """, (negocio_id, prod_padre_id, consecutive, doc_num, ref_id_int)).fetchone()
                qty = float(qty_row[0]) if (qty_row and qty_row[0] is not None) else 0.0
                
            parent_qty_map[doc_num] = qty
            
        res_movements = []
        for m in movements:
            res_movements.append({
                'id': m['id'],
                'producto_id': m['producto_id'],
                'nombre_producto': m['nombre_producto'],
                'documento_numero': m['documento_numero'],
                'tipo_documento': m['tipo_documento'] or 'FACTURA_DE_VENTA',
                'fecha': m['fecha'].isoformat() if m['fecha'] else '',
                'cantidad': float(m['cantidad']),
                'costo_unitario': float(m['costo_unitario'] or 0.0),
                'costo_total': float(m['costo_total'] or 0.0)
            })
            
        return jsonify({
            'ok': True,
            'producto_padre': {
                'id': padre['id'],
                'nombre': padre['nombre'],
                'categoria': padre['categoria']
            },
            'movements': res_movements,
            'cogs_map': cogs_map,
            'parent_qty_map': parent_qty_map
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/produccion/sugerencias')
def api_produccion_sugerencias(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
        

        
    conn = get_db_connection()
    try:
        # Unimotor: params solo de BD (contrato FINAL 2026-11-18)
        dias_historial, growth_window, max_growth, min_growth = _motor_params_demanda(conn, negocio_id)
        # 1. Buscar todos los productos con receta estándar en este negocio
        produced_products = conn.execute("""
            SELECT DISTINCT p.id, p.nombre, COALESCE(s.stock, 0) AS stock_actual
            FROM tarjeta_estandar t
            JOIN productos p ON p.id = t.producto_id
            LEFT JOIN saldos_inventario s ON s.producto_id = p.id AND s.negocio_id = %s AND s.bodega = 1
            WHERE p.negocio_id = %s AND p.disponible = TRUE
            ORDER BY p.nombre
        """, (negocio_id, negocio_id)).fetchall()
        
        sugerencias = []
        for prod in produced_products:
            p_id = prod['id']
            p_nombre = prod['nombre']
            stock_actual = float(prod['stock_actual'])
            
            # --- VALIDACIÓN DE INCONSISTENCIAS ---
            has_prod_entries = conn.execute("""
                SELECT 1 FROM movimientos_inventario 
                WHERE negocio_id = %s AND producto_id = %s AND tipo = 'entrada' AND referencia_tipo = 'produccion'
                LIMIT 1
            """, (negocio_id, p_id)).fetchone()
            
            has_exits = conn.execute("""
                SELECT 1 FROM movimientos_inventario 
                WHERE negocio_id = %s AND producto_id = %s AND tipo = 'salida'
                LIMIT 1
            """, (negocio_id, p_id)).fetchone()
            
            if has_exits and not has_prod_entries:
                continue
            
            # Calcular demanda, ciclo (frecuencia) y crecimiento
            ddp, frecuencia, growth_rate = _calcular_demanda_y_ciclo(
                conn, negocio_id, p_id, stock_actual, *_motor_params_demanda(conn, negocio_id))
            
            if ddp < 0.0001:
                # Excluir productos con consumo cero
                continue
            
            # Demanda diaria proyectada
            demanda_proyectada = ddp * (1.0 + growth_rate)
            
            # 1. Calcular días de cobertura
            if stock_actual <= 0.0001:
                cobertura_dias = 0.0
            elif demanda_proyectada < 0.0001:
                cobertura_dias = 9999.0
            else:
                cobertura_dias = stock_actual / demanda_proyectada
                
            # 2. Calcular fecha probable
            import datetime
            if cobertura_dias == 0.0:
                fecha_probable = "Inmediato"
            elif cobertura_dias == 9999.0:
                fecha_probable = "Sin consumo"
            else:
                dias_red = int(round(cobertura_dias))
                fecha_probable = (datetime.date.today() + datetime.timedelta(days=dias_red)).strftime('%d-%b-%Y')
                
            # 3. Calcular cantidad recomendada (para cubrir el ciclo completo)
            cantidad_sugerida = (demanda_proyectada * frecuencia) - stock_actual
            if cantidad_sugerida < 0.0001:
                cantidad_sugerida = demanda_proyectada * frecuencia
                
            if cantidad_sugerida < 0.0001:
                cantidad_sugerida = 0.0
                
            # Validar disponibilidad de materias primas/ingredientes
            componentes = conn.execute("""
                SELECT t.componente_id, t.cantidad, p.nombre, COALESCE(s.stock, 0) AS stock_ingrediente
                FROM tarjeta_estandar t
                JOIN productos p ON p.id = t.componente_id
                LEFT JOIN saldos_inventario s ON s.producto_id = p.id AND s.negocio_id = %s AND s.bodega = 1
                WHERE t.producto_id = %s
            """, (negocio_id, p_id)).fetchall()
            
            factible = True
            max_produccion_posible = 999999.0
            
            for comp in componentes:
                qty_por_unidad = float(comp['cantidad'])
                stock_ingrediente = float(comp['stock_ingrediente'])
                
                qty_requerida = qty_por_unidad * cantidad_sugerida
                if stock_ingrediente < qty_requerida:
                    factible = False
                    
                if qty_por_unidad > 0:
                    posible = stock_ingrediente / qty_por_unidad
                    if posible < max_produccion_posible:
                        max_produccion_posible = posible
                        
            if max_produccion_posible == 999999.0:
                max_produccion_posible = 0.0
                
            cantidad_factible = cantidad_sugerida if factible else max_produccion_posible
            
            sugerencias.append({
                'producto_id': p_id,
                'producto_nombre': p_nombre,
                'stock_actual': stock_actual,
                'demanda_diaria': round(ddp, 3),
                'frecuencia_dias': int(frecuencia),
                'growth_rate_pct': round(growth_rate * 100, 1),
                'cobertura_dias': round(cobertura_dias, 1),
                'fecha_probable': fecha_probable,
                'cantidad_sugerida': round(cantidad_sugerida, 2),
                'factible': factible,
                'cantidad_factible': round(cantidad_factible, 2)
            })
            
        # Ordenar por cobertura
        sugerencias.sort(key=lambda x: x['cobertura_dias'])
        
        return jsonify({
            'ok': True,
            'sugerencias': sugerencias
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/ensambles/sugerencias')
def api_ensambles_sugerencias(negocio_id):
    """Proyecta ventas facturadas y traduce el resultado a necesidades de ensamble."""
    import datetime
    import math

    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401

    def _param_int(nombre, defecto, minimo, maximo):
        try:
            return max(minimo, min(maximo, int(request.args.get(nombre, defecto))))
        except (ValueError, TypeError):
            return defecto

    dias_historial = _param_int('dias_historial', 60, 7, 365)
    dias_recientes = _param_int('dias_recientes', 14, 3, 90)
    dias_defecto = _param_int('dias_defecto', 7, 1, 90)
    max_growth = _param_int('max_growth', 100, 0, 500)
    min_growth = _param_int('min_growth', -50, -100, 0)
    seguridad = _param_int('seguridad', 0, 0, 100)

    conn = get_db_connection()
    try:
        contexto = _contexto_negocio(conn, negocio_id)
        if not contexto or not _puede_gestionar_negocio(contexto):
            return jsonify({'ok': False, 'error': 'No autorizado'}), 403

        hoy = datetime.date.today()
        fecha_desde = hoy - datetime.timedelta(days=dias_historial - 1)
        fecha_hasta = hoy
        dias_semana = ['lunes', 'martes', 'miércoles', 'jueves', 'viernes', 'sábado', 'domingo']

        productos = conn.execute("""
            SELECT DISTINCT p.id, p.nombre
            FROM productos p
            JOIN tarjeta_estandar te ON te.producto_id = p.id
            WHERE p.negocio_id = %s AND p.disponible = TRUE
            ORDER BY p.nombre
        """, (negocio_id,)).fetchall()

        ventas = conn.execute("""
            SELECT pi.producto_id,
                   COALESCE(pi.nombre_producto, p.nombre) AS nombre_producto,
                   COALESCE(ped.fecha::date, ped.created_at::date) AS fecha,
                   SUM(pi.cantidad) AS cantidad
            FROM pedido_items pi
            JOIN pedidos ped ON ped.id = pi.pedido_id
            JOIN productos p ON p.id = pi.producto_id
            JOIN tipos_documento_negocio td ON td.id = ped.tipo_documento_id
            WHERE ped.negocio_id = %s
              AND td.tipo_movimiento = 'venta'
              AND ped.numero_documento IS NOT NULL
              AND TRIM(ped.numero_documento) <> ''
              AND (ped.estado IS NULL OR LOWER(ped.estado) NOT IN ('anulado', 'cancelado'))
              AND COALESCE(ped.fecha::date, ped.created_at::date) BETWEEN %s::date AND %s::date
            GROUP BY pi.producto_id, COALESCE(pi.nombre_producto, p.nombre), COALESCE(ped.fecha::date, ped.created_at::date)
            ORDER BY pi.producto_id, fecha
        """, (negocio_id, fecha_desde, fecha_hasta)).fetchall()

        ventas_por_producto = {}
        for venta in ventas:
            ventas_por_producto.setdefault(venta['producto_id'], []).append({
                'fecha': venta['fecha'],
                'cantidad': float(venta['cantidad'] or 0)
            })

        componentes = conn.execute("""
            SELECT te.producto_id, te.componente_id, te.cantidad,
                   cp.nombre AS componente_nombre,
                   COALESCE(si.stock, 0) AS stock_actual
            FROM tarjeta_estandar te
            JOIN productos cp ON cp.id = te.componente_id
            JOIN productos padre ON padre.id = te.producto_id
            LEFT JOIN saldos_inventario si
              ON si.producto_id = te.componente_id
             AND si.negocio_id = %s AND si.bodega = 1
            WHERE padre.negocio_id = %s
            ORDER BY te.producto_id, cp.nombre
        """, (negocio_id, negocio_id)).fetchall()

        componentes_por_producto = {}
        for componente in componentes:
            componentes_por_producto.setdefault(componente['producto_id'], []).append(componente)

        sugerencias = []
        consolidado = {}
        for producto in productos:
            p_id = producto['id']
            registros = ventas_por_producto.get(p_id, [])
            if not registros:
                continue

            por_fecha = {r['fecha']: r['cantidad'] for r in registros}
            fechas_venta = sorted(por_fecha)
            total_vendido = sum(por_fecha.values())
            dias_venta = len(fechas_venta)
            frecuencia = dias_historial  # unimotor: sin defecto mágico (decisión 5)
            if len(fechas_venta) > 1:
                diferencias = [(fechas_venta[i] - fechas_venta[i - 1]).days for i in range(1, len(fechas_venta))]
                frecuencia = max(1, round(sum(diferencias) / len(diferencias)))

            dias_por_semana = {i: 0.0 for i in range(7)}
            ocurrencias_por_semana = {i: 0 for i in range(7)}
            for i in range(dias_historial):
                dia = fecha_desde + datetime.timedelta(days=i)
                ocurrencias_por_semana[dia.weekday()] += 1
                dias_por_semana[dia.weekday()] += por_fecha.get(dia, 0.0)

            promedios_semana = {
                dia: (dias_por_semana[dia] / ocurrencias_por_semana[dia])
                for dia in range(7)
            }
            contemplados = [dias_semana[dia] for dia in range(7) if dias_por_semana[dia] > 0]
            demanda_dia_venta = total_vendido / dias_venta if dias_venta else 0.0

            reciente_desde = hoy - datetime.timedelta(days=dias_recientes - 1)
            anterior_desde = reciente_desde - datetime.timedelta(days=dias_recientes)
            reciente = sum(c for f, c in por_fecha.items() if f >= reciente_desde)
            anterior = sum(c for f, c in por_fecha.items() if anterior_desde <= f < reciente_desde)
            growth = ((reciente - anterior) / anterior) if anterior > 0 else 0.0
            growth = max(min_growth / 100.0, min(max_growth / 100.0, growth))

            fecha_proxima = hoy + datetime.timedelta(days=1)
            for offset in range(1, 15):
                candidata = hoy + datetime.timedelta(days=offset)
                if promedios_semana[candidata.weekday()] > 0:
                    fecha_proxima = candidata
                    break
            cantidad_base = promedios_semana[fecha_proxima.weekday()] or demanda_dia_venta
            cantidad_recomendada = max(0.0, cantidad_base * (1 + growth) * (1 + seguridad / 100.0))
            cantidad_recomendada = math.ceil(cantidad_recomendada)

            detalle = []
            for componente in componentes_por_producto.get(p_id, []):
                por_unidad = float(componente['cantidad'] or 0)
                requerida = round(por_unidad * cantidad_recomendada, 4)
                stock = float(componente['stock_actual'] or 0)
                diferencia = round(stock - requerida, 4)
                detalle.append({
                    'componente_id': componente['componente_id'],
                    'componente_nombre': componente['componente_nombre'],
                    'cantidad_por_unidad': por_unidad,
                    'cantidad_requerida': requerida,
                    'stock_actual': stock,
                    'diferencia': diferencia
                })
                resumen = consolidado.setdefault(componente['componente_id'], {
                    'componente_id': componente['componente_id'],
                    'componente_nombre': componente['componente_nombre'],
                    'stock_actual': stock,
                    'cantidad_requerida': 0.0
                })
                resumen['cantidad_requerida'] += requerida

            sugerencias.append({
                'producto_id': p_id,
                'producto_nombre': producto['nombre'],
                'ultima_venta': fechas_venta[-1].isoformat(),
                'proxima_venta': fecha_proxima.isoformat(),
                'dia_proxima_venta': dias_semana[fecha_proxima.weekday()],
                'dias_semana_contemplados': contemplados,
                'ventas_total': round(total_vendido, 2),
                'dias_con_venta': dias_venta,
                'frecuencia_dias': frecuencia,
                'demanda_por_dia_venta': round(demanda_dia_venta, 2),
                'growth_rate_pct': round(growth * 100, 1),
                'cantidad_recomendada': cantidad_recomendada,
                'cantidad_final': cantidad_recomendada,
                'componentes': detalle
            })

        for resumen in consolidado.values():
            resumen['cantidad_requerida'] = round(resumen['cantidad_requerida'], 4)
            resumen['diferencia'] = round(resumen['stock_actual'] - resumen['cantidad_requerida'], 4)

        sugerencias.sort(key=lambda item: (item['proxima_venta'], item['producto_nombre']))
        return jsonify({
            'ok': True,
            'configuracion': {
                'fecha_desde': fecha_desde.isoformat(),
                'fecha_hasta': fecha_hasta.isoformat(),
                'dias_historial': dias_historial,
                'dias_recientes': dias_recientes,
                'dias_defecto': dias_defecto,
                'max_growth': max_growth,
                'min_growth': min_growth,
                'seguridad': seguridad,
                'descripcion_periodo': f"Ventas facturadas del {fecha_desde.strftime('%d/%m/%Y')} al {fecha_hasta.strftime('%d/%m/%Y')}"
            },
            'sugerencias': sugerencias,
            'materias_primas': sorted(consolidado.values(), key=lambda item: item['componente_nombre'])
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def _calcular_demanda_y_ciclo(conn, negocio_id, producto_id, current_stock,
                              dias_historial, growth_window, max_growth, min_growth):
    import datetime
    
    # 1. Obtener todos los movimientos de los últimos X días
    limite_fecha = datetime.datetime.now() - datetime.timedelta(days=dias_historial)
    movs = conn.execute("""
        SELECT tipo, cantidad, created_at 
        FROM movimientos_inventario
        WHERE negocio_id = %s AND producto_id = %s AND created_at >= %s
        ORDER BY created_at DESC
    """, (negocio_id, producto_id, limite_fecha)).fetchall()
    
    # 2. Reconstruir stock diario hacia atrás
    total_salidas = 0.0
    for m in movs:
        if m['tipo'] == 'salida':
            total_salidas += float(m['cantidad'])
            
    # Demanda diaria promedio (unimotor: denominador calendario, decisión 3)
    dias_div = max(1, dias_historial)
    ddp = total_salidas / dias_div
    
    # 3. Frecuencia de producción
    prod_dates = conn.execute("""
        SELECT DISTINCT DATE(created_at) AS fecha
        FROM movimientos_inventario
        WHERE negocio_id = %s AND producto_id = %s AND tipo = 'entrada' AND referencia_tipo = 'produccion'
        ORDER BY fecha DESC
        LIMIT 10
    """, (negocio_id, producto_id)).fetchall()
    
    if len(prod_dates) >= 2:
        diffs = []
        for j in range(len(prod_dates) - 1):
            d1 = prod_dates[j]['fecha']
            d2 = prod_dates[j+1]['fecha']
            diffs.append((d1 - d2).days)
        frecuencia = sum(diffs) / len(diffs)
    else:
        frecuencia = float(dias_historial)  # unimotor: sin defecto mágico (decisión 5)
        
    frecuencia = max(1.0, round(frecuencia))
    
    # 4. Calcular tasa de crecimiento real
    limite_w1 = datetime.datetime.now() - datetime.timedelta(days=growth_window)
    limite_w2 = datetime.datetime.now() - datetime.timedelta(days=growth_window * 2)
    
    w1_salidas = conn.execute("""
        SELECT COALESCE(SUM(cantidad), 0) AS total 
        FROM movimientos_inventario
        WHERE negocio_id = %s AND producto_id = %s AND tipo = 'salida' AND created_at >= %s
    """, (negocio_id, producto_id, limite_w1)).fetchone()['total']
    
    w2_salidas = conn.execute("""
        SELECT COALESCE(SUM(cantidad), 0) AS total 
        FROM movimientos_inventario
        WHERE negocio_id = %s AND producto_id = %s AND tipo = 'salida' AND created_at >= %s AND created_at < %s
    """, (negocio_id, producto_id, limite_w2, limite_w1)).fetchone()['total']
    
    w1_val = float(w1_salidas)
    w2_val = float(w2_salidas)
    
    if w2_val > 0.0001:
        growth_rate = (w1_val - w2_val) / w2_val
    else:
        growth_rate = 0.0
        
    growth_rate = max(min_growth, min(max_growth, growth_rate))
    
    return ddp, frecuencia, growth_rate


@bp.route('/api/producto/<int:producto_id>/update-max-stock', methods=['POST'])
@bp.route('/api/producto/<int:producto_id>/update-stock-params', methods=['POST'])
def api_update_product_max_stock(producto_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    
    data = request.get_json() or {}
    updates = []
    params = []
    
    if 'dias_max_stock' in data:
        val = data.get('dias_max_stock')
        if val is not None and str(val).strip() != '':
            try: val = int(val)
            except: val = None
        else:
            val = None
        updates.append("dias_max_stock = %s")
        params.append(val)

    if 'dias_min_stock' in data:
        val = data.get('dias_min_stock')
        if val is not None and str(val).strip() != '':
            try: val = int(val)
            except: val = None
        else:
            val = None
        updates.append("dias_min_stock = %s")
        params.append(val)


    if not updates:
        return jsonify({'ok': True, 'mensaje': 'Sin cambios'})

    params.append(producto_id)
    conn = get_db_connection()
    try:
        conn.execute(f"UPDATE productos SET {', '.join(updates)} WHERE id = %s", params)
        conn.commit()
        return jsonify({'ok': True, 'mensaje': 'Parámetros de stock actualizados correctamente'})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/parametro', methods=['POST'])
def api_guardar_parametro_negocio(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    
    data = request.get_json() or {}
    nombre = data.get('nombre', '').strip()
    valor = data.get('valor', '')
    
    if not nombre:
        return jsonify({'ok': False, 'error': 'Falta nombre del parametro'}), 400
    
    conn = get_db_connection()
    try:
        existing = conn.execute("""
            SELECT id, tipo FROM parametros_sistema 
            WHERE nombre = %s AND negocio_id = %s
        """, (nombre, negocio_id)).fetchone()
        
        es_booleano = (existing and existing[1] == 'booleano') or str(valor).lower() in ('true', 'false')
        
        if es_booleano:
            valor_bool = str(valor).lower() == 'true'
            if existing:
                conn.execute("""
                    UPDATE parametros_sistema 
                    SET valor_booleano = %s, valor_texto = NULL, fecha_actualizacion = NOW()
                    WHERE nombre = %s AND negocio_id = %s
                """, (str(valor_bool), nombre, negocio_id))
            else:
                conn.execute("""
                    INSERT INTO parametros_sistema (nombre, valor_booleano, tipo, descripcion, negocio_id, fecha_actualizacion)
                    VALUES (%s, %s, 'booleano', NULL, %s, NOW())
                """, (nombre, str(valor_bool), negocio_id))
        else:
            if existing:
                conn.execute("""
                    UPDATE parametros_sistema 
                    SET valor_texto = %s, fecha_actualizacion = NOW()
                    WHERE nombre = %s AND negocio_id = %s
                """, (str(valor), nombre, negocio_id))
            else:
                conn.execute("""
                    INSERT INTO parametros_sistema (nombre, valor_texto, tipo, descripcion, negocio_id, fecha_actualizacion)
                    VALUES (%s, %s, 'numerico', NULL, %s, NOW())
                """, (nombre, str(valor), negocio_id))
        
        conn.commit()
        return jsonify({'ok': True, 'mensaje': 'Parametro guardado'})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/compras/sugerencias')
def api_compras_sugerencias(negocio_id):
    import datetime
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
        
    conn = get_db_connection()
    try:
        # Unimotor: params solo de BD (contrato FINAL 2026-11-18)
        dias_historial, growth_window, max_growth, min_growth = _motor_params_demanda(conn, negocio_id)
        dias_stock_max_global = _motor_param_int(conn, negocio_id, 'inventario_stock_max_dias', 15, 1, 365)
        dias_entrega_global = _motor_param_int(conn, negocio_id, 'inventario_dias_entrega', 2, 0, 365)
        dias_stock_min_global = _motor_param_int(conn, negocio_id, 'inventario_stock_min_dias', 8, 1, 365)

        # Alertas activas de ítems agotados para esta sede
        alertas_rows = conn.execute("""
            SELECT a.id AS alerta_id, a.producto_id, p.nombre, a.stock_alerta, a.stock_minimo, a.primer_aviso_at, a.veces_avisado,
                   COALESCE(s.stock, 0) as stock_actual
            FROM inventario_alertas_agotados a
            JOIN productos p ON p.id = a.producto_id
            LEFT JOIN saldos_inventario s ON s.producto_id = a.producto_id AND s.negocio_id = a.negocio_id AND s.bodega = 1
            WHERE a.negocio_id = %s AND a.bodega = 1 AND a.estado = 'agotado'
            ORDER BY a.primer_aviso_at DESC
        """, (negocio_id,)).fetchall()
        alertas_map = {r['producto_id']: dict(r) for r in alertas_rows}
        alertas_pids = set(alertas_map.keys())
        _caidos = _motor_depurar_sin_historia(conn, negocio_id, 1, [
            {'id': r['alerta_id'], 'producto_id': r['producto_id'], 'stock_actual': r['stock_actual']}
            for r in alertas_rows])
        if _caidos:
            alertas_rows = [r for r in alertas_rows if r['producto_id'] not in _caidos]
            alertas_map = {r['producto_id']: dict(r) for r in alertas_rows}
            alertas_pids = set(alertas_map.keys())
            conn.commit()

        # 1. Obtener todos los productos comprados (sin receta)
        purchased_products = conn.execute("""
            SELECT p.id, p.nombre, COALESCE(p.costo, 0) AS costo, p.dias_max_stock, p.dias_min_stock,
                   COALESCE(s.stock, 0) AS stock_actual,
                   COALESCE(p.iva_pct, 0) AS iva_pct,
                   COALESCE(p.peso_variable, FALSE) AS peso_variable,
                   COALESCE(p.tolerancia_peso_pct, 10.0) AS tolerancia_peso_pct
            FROM productos p
            LEFT JOIN saldos_inventario s ON s.producto_id = p.id AND s.negocio_id = %s AND s.bodega = 1
            WHERE p.negocio_id = %s AND p.disponible = TRUE
              AND p.id NOT IN (SELECT DISTINCT producto_id FROM tarjeta_estandar)
            ORDER BY p.nombre
        """, (negocio_id, negocio_id)).fetchall()
        
        proveedores_map = {}
        productos_sugeridos_info = {}
        
        for prod in purchased_products:
            p_id = prod['id']
            p_nombre = prod['nombre']
            p_costo = float(prod['costo'])
            p_dias_max_stock = prod['dias_max_stock']
            stock_actual = float(prod['stock_actual'])
            
            # Unimotor: veredicto + cantidades (contrato FINAL 2026-11-18)
            v = _motor_evaluar(conn, negocio_id, p_id, stock_actual)
            if v['veredicto'] == 'sin_historia':
                # Sin historia = sin recomendación (decisión 5)
                continue
            ddp = v['demanda_diaria']
            demanda_proyectada = v['demanda_proyectada']
            frecuencia = v['frecuencia_dias']
            growth_rate = v['growth_rate']
                
            stock_min_calculado = v['stock_min_unidades']
                
            esta_agotado = (v['veredicto'] == 'agotado') or (p_id in alertas_pids)
            
            # Obtener cotizaciones activas para este producto (globales)
            # Priorizar empaques comerciales (> 1 und y no 'unidad') sobre registros genéricos de 1 unidad
            quotes = conn.execute("""
                SELECT c.id, c.tercero_id, t.nombre AS proveedor_nombre, t.telefono AS proveedor_telefono,
                       t.forma_pago_defecto, t.dias_credito, t.modalidad_entrega_defecto, t.direccion_recogida,
                       COALESCE(c.unidades_item, 1) AS unidades_item, COALESCE(c.precio, 0) AS precio,
                       COALESCE(c.descripcion_presentacion, 'Unidad') AS descripcion_presentacion,
                       c.presentacion_id, c.fecha_cotizacion
                FROM cotizaciones_compras c
                JOIN terceros t ON t.id = c.tercero_id
                WHERE c.item_id = %s
                  AND (c.fecha_vencimiento >= CURRENT_DATE OR c.fecha_vencimiento IS NULL)
                ORDER BY 
                    CASE WHEN COALESCE(c.unidades_item, 1) > 1.0001 AND LOWER(COALESCE(c.descripcion_presentacion, '')) NOT IN ('unidad', 'unid') THEN 0 ELSE 1 END ASC,
                    (c.precio / COALESCE(c.unidades_item, 1)) ASC,
                    c.fecha_cotizacion DESC NULLS LAST,
                    c.id DESC
            """, (p_id,)).fetchall()
            
            # Obtener el último proveedor histórico como respaldo
            last_purchase = conn.execute("""
                SELECT m.proveedor_id, m.proveedor_nombre, t.telefono AS proveedor_telefono,
                       t.forma_pago_defecto, t.dias_credito, t.modalidad_entrega_defecto, t.direccion_recogida
                FROM movimientos_inventario m
                LEFT JOIN terceros t ON t.id = m.proveedor_id
                WHERE m.negocio_id = %s AND m.producto_id = %s AND m.tipo = 'entrada' AND m.proveedor_id IS NOT NULL
                ORDER BY m.id DESC LIMIT 1
            """, (negocio_id, p_id)).fetchone()
            
            # Determinar días máximos de stock para este producto
            dias_max = v['dias_max']
            max_comprar = demanda_proyectada * dias_max
            
            # Piso de reposición de seguridad para ítems agotados / bajo mínimo
            if esta_agotado:
                piso_reposicion = stock_min_calculado + (demanda_proyectada * dias_entrega_global)
                stock_objetivo = max(max_comprar, piso_reposicion)
            else:
                stock_objetivo = max_comprar
                
            capacidad_compra = max(max_comprar, stock_objetivo)
            
            # Clasificar cotizaciones entre elegibles y descartadas
            eligible_quotes = []
            discarded_quotes = []
            
            for q in quotes:
                unidades = float(q['unidades_item'])
                if unidades <= capacidad_compra or capacidad_compra <= 0.0001:
                    eligible_quotes.append(q)
                else:
                    discarded_quotes.append(q)
                    
            # Seleccionar la cotización y proveedor correspondientes
            selected_quote = None
            oportunidad_ahorro = None
            
            if eligible_quotes:
                selected_quote = eligible_quotes[0]
            elif discarded_quotes:
                mejor_descartada = discarded_quotes[0]
                unidades_desc = float(mejor_descartada['unidades_item'])
                precio_desc = float(mejor_descartada['precio'])
                
                # Calcular cuántos días de stock se requieren para desbloquearla
                dias_necesarios = int(round(unidades_desc / demanda_proyectada)) if demanda_proyectada > 0 else 999
                costo_unitario_desc = precio_desc / unidades_desc
                
                oportunidad_ahorro = {
                    'proveedor_nombre': mejor_descartada['proveedor_nombre'],
                    'descripcion_presentacion': mejor_descartada['descripcion_presentacion'],
                    'unidades_item': unidades_desc,
                    'costo_unitario': round(costo_unitario_desc, 2),
                    'dias_necesarios': dias_necesarios
                }
                
            # Establecer proveedor y costo unitario sugeridos
            prov_id = 0
            prov_nombre = "Sin Proveedor Registrado"
            prov_telefono = ""
            prov_forma_pago = "contado"
            prov_dias_credito = 15
            prov_modalidad = "sede"
            prov_direccion_recogida = ""
            costo_unitario = p_costo
            presentacion_nombre = "Unidad"
            unidades_presentacion = 1.0
            precio_presentacion = p_costo
            
            if selected_quote:
                prov_id = selected_quote['tercero_id']
                prov_nombre = selected_quote['proveedor_nombre']
                prov_telefono = selected_quote['proveedor_telefono'] or ""
                prov_forma_pago = selected_quote['forma_pago_defecto'] or "contado"
                prov_dias_credito = selected_quote['dias_credito'] or 15
                prov_modalidad = selected_quote['modalidad_entrega_defecto'] or "sede"
                prov_direccion_recogida = selected_quote['direccion_recogida'] or ""
                unidades_presentacion = float(selected_quote['unidades_item'])
                precio_presentacion = float(selected_quote['precio'])
                costo_unitario = precio_presentacion / unidades_presentacion
                presentacion_nombre = selected_quote['descripcion_presentacion']
            elif last_purchase:
                prov_id = last_purchase['proveedor_id']
                prov_nombre = last_purchase['proveedor_nombre']
                prov_telefono = last_purchase['proveedor_telefono'] or ""
                prov_forma_pago = last_purchase['forma_pago_defecto'] or "contado"
                prov_dias_credito = last_purchase['dias_credito'] or 15
                prov_modalidad = last_purchase['modalidad_entrega_defecto'] or "sede"
                prov_direccion_recogida = last_purchase['direccion_recogida'] or ""
                
            # Calcular cantidad a comprar
            cantidad_comprar_neta = stock_objetivo - stock_actual
            if not esta_agotado and cantidad_comprar_neta < 0.0001:
                continue
            if esta_agotado and cantidad_comprar_neta < 0.0001:
                cantidad_comprar_neta = max(
                    0.0,
                    stock_min_calculado - stock_actual + (demanda_proyectada * dias_entrega_global)
                )
                if cantidad_comprar_neta < 0.0001:
                    cantidad_comprar_neta = demanda_proyectada * max(dias_entrega_global, 1)
            cantidad_comprar = cantidad_comprar_neta
                
            # Convertir cantidad sugerida a paquetes
            import math
            paquetes = math.ceil(cantidad_comprar / unidades_presentacion) if unidades_presentacion > 0 else 0
            cantidad_comprar_unidades = paquetes * unidades_presentacion
            total_costo = paquetes * precio_presentacion
            
            # Cobertura y fecha límite
            if stock_actual <= 0.0001:
                cobertura_dias = 0.0
            elif demanda_proyectada < 0.0001:
                cobertura_dias = 9999.0
            else:
                cobertura_dias = stock_actual / demanda_proyectada
                
            dias_para_reorden = cobertura_dias - dias_entrega_global
            
            if esta_agotado or dias_para_reorden <= 0.0001:
                fecha_limite = "Inmediato"
            elif dias_para_reorden == 9999.0:
                fecha_limite = "Sin consumo"
            else:
                dias_red = int(round(dias_para_reorden))
                fecha_limite = (datetime.date.today() + datetime.timedelta(days=dias_red)).strftime('%d-%b-%Y')
                
            if prov_id not in proveedores_map:
                proveedores_map[prov_id] = {
                    'proveedor_id': prov_id,
                    'proveedor_nombre': prov_nombre,
                    'proveedor_telefono': prov_telefono,
                    'forma_pago_defecto': prov_forma_pago,
                    'dias_credito': prov_dias_credito,
                    'modalidad_entrega_defecto': prov_modalidad,
                    'direccion_recogida': prov_direccion_recogida,
                    'total_compras': 0.0,
                    'fecha_limite': 'Sin límite',
                    'fecha_limite_comparable': 99999.0,
                    'productos': []
                }
                
            item_data = {
                'producto_id': p_id,
                'producto_nombre': p_nombre,
                'stock_actual': round(stock_actual, 2),
                'demanda_diaria': round(ddp, 3),
                'demanda_proyectada': round(demanda_proyectada, 3),
                'frecuencia_dias': int(frecuencia),
                'growth_rate_pct': round(growth_rate * 100, 1),
                'dias_max_stock': p_dias_max_stock,
                'dias_max_stock_aplicado': dias_max,
                'dias_min_stock': prod['dias_min_stock'],
                'dias_min_stock_aplicado': prod['dias_min_stock'] if prod['dias_min_stock'] is not None else dias_stock_min_global,
                'cobertura_dias': round(cobertura_dias, 1),
                'dias_entrega_global': dias_entrega_global,
                'fecha_limite': fecha_limite,
                'cantidad_sugerida_unidades': round(cantidad_comprar_unidades, 2),
                'presentacion_nombre': presentacion_nombre,
                'unidades_presentacion': unidades_presentacion,
                'paquetes_sugeridos': paquetes,
                'costo_unitario': round(costo_unitario, 2),
                'precio_presentacion': round(precio_presentacion, 2),
                'total_costo': round(total_costo, 2),
                'oportunidad_ahorro': oportunidad_ahorro,
                'iva_pct': float(prod['iva_pct'] or 0.0),
                'peso_variable': bool(prod.get('peso_variable', False)),
                'tolerancia_peso_pct': float(prod.get('tolerancia_peso_pct') or 10.0),
                'presentacion_id': selected_quote['presentacion_id'] if (selected_quote and selected_quote['presentacion_id']) else None,
                'selected_quote_id': selected_quote['id'] if selected_quote else None,
                'cotizaciones': [
                    {
                        'id': q['id'],
                        'tercero_id': q['tercero_id'],
                        'proveedor_nombre': q['proveedor_nombre'],
                        'descripcion_presentacion': q['descripcion_presentacion'],
                        'unidades_item': float(q['unidades_item']),
                        'precio': float(q['precio']),
                        'costo_unitario': round(float(q['precio']) / float(q['unidades_item']), 4) if float(q['unidades_item']) > 0 else 0.0,
                        'presentacion_id': q['presentacion_id']
                    }
                    for q in quotes
                ]
            }
            
            proveedores_map[prov_id]['productos'].append(item_data)
            proveedores_map[prov_id]['total_compras'] += total_costo

            productos_sugeridos_info[p_id] = {
                'proveedor_id': prov_id,
                'proveedor_nombre': prov_nombre,
                'proveedor_telefono': prov_telefono,
                'presentacion_nombre': presentacion_nombre,
                'unidades_presentacion': unidades_presentacion,
                'precio_presentacion': precio_presentacion,
                'costo_unitario': round(costo_unitario, 2),
                'paquetes_sugeridos': paquetes,
                'cantidad_sugerida_unidades': round(cantidad_comprar_unidades, 2)
            }
            
            if fecha_limite == 'Inmediato':
                proveedores_map[prov_id]['fecha_limite'] = 'Inmediato'
                proveedores_map[prov_id]['fecha_limite_comparable'] = -1.0
            elif fecha_limite != 'Sin consumo':
                dias_num = dias_para_reorden
                if dias_num < proveedores_map[prov_id]['fecha_limite_comparable']:
                    proveedores_map[prov_id]['fecha_limite_comparable'] = dias_num
                    proveedores_map[prov_id]['fecha_limite'] = fecha_limite
                    
        proveedores_lista = list(proveedores_map.values())
        
        for p in proveedores_lista:
            p['total_compras'] = round(p['total_compras'], 2)
            p['productos'].sort(key=lambda x: x['cobertura_dias'])
            p['productos_resumen'] = [
                {
                    'producto_id': x['producto_id'],
                    'producto_nombre': x['producto_nombre'],
                    'presentacion_nombre': x['presentacion_nombre'],
                    'unidades_presentacion': x['unidades_presentacion']
                }
                for x in p['productos']
            ]
            
        proveedores_lista.sort(key=lambda x: x['fecha_limite_comparable'])

        # Enriquecer alertas activas de ítems agotados con cotización preferida y proveedor
        alertas_activas = []
        for al in alertas_rows:
            al_dict = dict(al)
            al_dict['primer_aviso_str'] = _formatear_tiempo_transcurrido(al_dict.get('primer_aviso_at'))
            al_dict['es_produccion'] = _es_producto_preparado(conn, al_dict['producto_id'])

            sug_info = productos_sugeridos_info.get(al_dict['producto_id'])
            if sug_info:
                al_dict['proveedor_id'] = sug_info['proveedor_id']
                al_dict['proveedor_nombre'] = sug_info['proveedor_nombre']
                al_dict['proveedor_telefono'] = sug_info['proveedor_telefono']
                al_dict['presentacion_nombre'] = sug_info['presentacion_nombre']
                al_dict['unidades_presentacion'] = sug_info['unidades_presentacion']
                al_dict['precio_presentacion'] = sug_info['precio_presentacion']
                al_dict['costo_unitario'] = sug_info['costo_unitario']
                al_dict['paquetes_sugeridos'] = sug_info['paquetes_sugeridos']
                al_dict['cantidad_sugerida_unidades'] = sug_info['cantidad_sugerida_unidades']
            else:
                q_backup = conn.execute("""
                    SELECT c.tercero_id, t.nombre AS proveedor_nombre, t.telefono AS proveedor_telefono,
                           COALESCE(c.unidades_item, 1) AS unidades_item, COALESCE(c.precio, 0) AS precio,
                           COALESCE(c.descripcion_presentacion, 'Unidad') AS descripcion_presentacion
                    FROM cotizaciones_compras c
                    JOIN terceros t ON t.id = c.tercero_id
                    WHERE c.item_id = %s
                      AND (c.fecha_vencimiento >= CURRENT_DATE OR c.fecha_vencimiento IS NULL)
                    ORDER BY 
                        CASE WHEN COALESCE(c.unidades_item, 1) > 1.0001 AND LOWER(COALESCE(c.descripcion_presentacion, '')) NOT IN ('unidad', 'unid') THEN 0 ELSE 1 END ASC,
                        (c.precio / COALESCE(c.unidades_item, 1)) ASC,
                        c.fecha_cotizacion DESC NULLS LAST,
                        c.id DESC
                    LIMIT 1
                """, (al_dict['producto_id'],)).fetchone()
                if q_backup:
                    al_dict['proveedor_id'] = q_backup['tercero_id']
                    al_dict['proveedor_nombre'] = q_backup['proveedor_nombre']
                    al_dict['proveedor_telefono'] = q_backup['proveedor_telefono'] or ''
                    al_dict['presentacion_nombre'] = q_backup['descripcion_presentacion']
                    al_dict['unidades_presentacion'] = float(q_backup['unidades_item'])
                    al_dict['precio_presentacion'] = float(q_backup['precio'])
                    al_dict['costo_unitario'] = round(float(q_backup['precio']) / float(q_backup['unidades_item']), 2) if float(q_backup['unidades_item']) > 0 else 0.0
                    al_dict['paquetes_sugeridos'] = 1
                    al_dict['cantidad_sugerida_unidades'] = float(q_backup['unidades_item'])
                else:
                    al_dict['proveedor_id'] = None
                    al_dict['proveedor_nombre'] = None
                    al_dict['proveedor_telefono'] = ''
                    al_dict['presentacion_nombre'] = 'Unidad'
                    al_dict['unidades_presentacion'] = 1.0
                    al_dict['precio_presentacion'] = 0.0
                    al_dict['costo_unitario'] = 0.0
                    al_dict['paquetes_sugeridos'] = 0
                    al_dict['cantidad_sugerida_unidades'] = 0.0
            alertas_activas.append(al_dict)
        
        return jsonify({
            'ok': True,
            'proveedores': proveedores_lista,
            'alertas_activas': alertas_activas,
            'parametros': {
                'dias_stock_max_global': dias_stock_max_global,
                'dias_stock_min_global': dias_stock_min_global,
                'dias_entrega_global': dias_entrega_global,
                'dias_historial': dias_historial,
                'growth_window': growth_window,
                'max_growth': round(max_growth * 100, 2),
                'min_growth': round(min_growth * 100, 2)
            }
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════════════════════
# INVENTARIO DISTRIBUIDO — Configuración y endpoints
# ═══════════════════════════════════════════════════════════════════════════════

_PARAM_DEFAULTS_INV_DIST = {
    'inv_distribuido_activo':              {'tipo': 'booleano', 'valor': 'false', 'desc': 'Activa inventario distribuido por ítems'},
    'inv_distribuido_modalidad':           {'tipo': 'texto',   'valor': 'rafaga', 'desc': 'Modalidad: rafaga (ronda rápida por sesión) / distribuido (pausas continuas)'},
    'inv_distribuido_cuota_sesion':        {'tipo': 'numerico', 'valor': '3',      'desc': 'Cantidad de ítems a contar por ronda/sesión'},
    'inv_distribuido_dias_ciclo':          {'tipo': 'numerico', 'valor': '15',     'desc': 'Días de duración del ciclo de conteo'},
    'inv_distribuido_reiniciar':           {'tipo': 'booleano', 'valor': 'true',   'desc': 'Reiniciar ciclo automáticamente al terminar'},
    'inv_distribuido_recordar_min':        {'tipo': 'numerico', 'valor': '15',     'desc': 'Minutos para recordar al usuario que canceló'},
    'inv_distribuido_orden':               {'tipo': 'texto',   'valor': 'valor_rotacion', 'desc': 'Orden: valor_total / rotacion / costo_unitario / valor_rotacion / alfabetico'},
    'inv_distribuido_filtro_items':        {'tipo': 'texto',   'valor': 'con_kardex',     'desc': 'Filtro de ítems: con_kardex / stock_positivo / materias_primas / todos'},
    'inv_distribuido_ignorar_ceros':       {'tipo': 'booleano', 'valor': 'true',   'desc': 'Excluir ítems con saldo cero repetido sin nuevas entradas'},
    'inv_distribuido_horario_inicio':      {'tipo': 'texto',   'valor': '08:00',   'desc': 'Hora inicio permitida para conteos'},
    'inv_distribuido_horario_fin':         {'tipo': 'texto',   'valor': '17:00',   'desc': 'Hora fin permitida para conteos'},
    'inv_distribuido_dias_semana':         {'tipo': 'texto',   'valor': '1,2,3,4,5', 'desc': 'Días hábiles (1=Lun..7=Dom)'},
    'inv_distribuido_modulos':             {'tipo': 'texto',   'valor': 'dashboard,inventario,contabilidad,caja,gastos', 'desc': 'Módulos donde se invoca el conteo'},
    'inv_distribuido_pausa_seg':          {'tipo': 'numerico', 'valor': '20',     'desc': 'Segundos de pausa antes de mostrar modal'},
}


def _sembrar_parametros_inv_dist(conn, negocio_id):
    """Inserta parámetros default de inventario distribuido si no existen."""
    for nombre, cfg in _PARAM_DEFAULTS_INV_DIST.items():
        exists = conn.execute(
            "SELECT 1 FROM parametros_sistema WHERE nombre = %s AND negocio_id = %s",
            (nombre, negocio_id)
        ).fetchone()
        if not exists:
            if cfg['tipo'] == 'booleano':
                conn.execute("""
                    INSERT INTO parametros_sistema (nombre, valor_numerico, valor_texto, valor_booleano, tipo, descripcion, negocio_id, fecha_actualizacion)
                    VALUES (%s, NULL, NULL, %s, 'booleano', %s, %s, NOW())
                """, (nombre, cfg['valor'].lower(), cfg['desc'], negocio_id))
            else:
                # En Postgres valor_numerico es TEXT y valor_texto es INTEGER, por lo que guardamos cadenas en valor_numerico
                conn.execute("""
                    INSERT INTO parametros_sistema (nombre, valor_numerico, valor_texto, valor_booleano, tipo, descripcion, negocio_id, fecha_actualizacion)
                    VALUES (%s, %s, NULL, NULL, %s, %s, %s, NOW())
                """, (nombre, str(cfg['valor']), cfg['tipo'], cfg['desc'], negocio_id))


def _obtener_filtro_productos_sql(conn, negocio_id, alias='p'):
    """Genera la cláusula WHERE y parámetros para el universo de productos según el filtro configurado."""
    filtro_row = conn.execute(
        "SELECT valor_numerico FROM parametros_sistema WHERE nombre = 'inv_distribuido_filtro_items' AND negocio_id = %s",
        (negocio_id,)
    ).fetchone()
    filtro = filtro_row['valor_numerico'] if filtro_row and filtro_row['valor_numerico'] else 'con_kardex'

    conds = [f"{alias}.negocio_id = %s", f"{alias}.disponible = TRUE"]
    params = [negocio_id]

    if filtro == 'con_kardex':
        conds.append(f"{alias}.id IN (SELECT DISTINCT producto_id FROM movimientos_inventario WHERE negocio_id = %s)")
        params.append(negocio_id)
    elif filtro == 'stock_positivo':
        conds.append(f"{alias}.id IN (SELECT producto_id FROM saldos_inventario WHERE negocio_id = %s AND stock > 0)")
        params.append(negocio_id)
    elif filtro == 'materias_primas':
        conds.append(f"(UPPER({alias}.categoria) LIKE '%%MATERIA%%' OR UPPER({alias}.categoria) LIKE '%%INSUMO%%' OR UPPER({alias}.categoria) LIKE '%%SALSA%%')")

    return " AND ".join(conds), params


@bp.route('/api/inventario/<int:negocio_id>/inv-dist/config', methods=['GET'])
def inv_dist_config_get(negocio_id):
    """Retorna la configuración de inventario distribuido para un negocio."""
    try:
        conn = get_db_connection()
        _sembrar_parametros_inv_dist(conn, negocio_id)
        conn.commit()
        rows = conn.execute("""
            SELECT nombre, valor_numerico, valor_texto, valor_booleano, tipo, descripcion
            FROM parametros_sistema
            WHERE nombre LIKE 'inv_distribuido%%' AND negocio_id = %s
        """, (negocio_id,)).fetchall()
        config = {}
        for r in rows:
            if r['tipo'] == 'booleano':
                val = (r['valor_booleano'] == 'true' or r['valor_booleano'] == 't')
            else:
                val = r['valor_numerico']
            config[r['nombre']] = {'valor': val, 'tipo': r['tipo'], 'descripcion': r['descripcion']}
        from .contabilidad import obtener_o_crear_tipo_doc_distribuido
        tipo_doc = obtener_o_crear_tipo_doc_distribuido(conn, negocio_id)
        doc_info = {
            'id': tipo_doc['id'],
            'nombre': tipo_doc['nombre'],
            'codigo': tipo_doc['codigo'],
            'consecutivo': tipo_doc['consecutivo'] or 0,
            'numero_inicio': tipo_doc['numero_inicio'] or 1
        } if tipo_doc else None
        conn.close()
        return jsonify({'ok': True, 'config': config, 'documento': doc_info})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/inventario/<int:negocio_id>/inv-dist/config', methods=['POST'])
def inv_dist_config_set(negocio_id):
    """Guarda configuración de inventario distribuido de forma segura."""
    try:
        data = request.get_json() or {}
        conn = get_db_connection()
        for nombre, valor in data.items():
            if not nombre.startswith('inv_distribuido'):
                continue
            cfg = _PARAM_DEFAULTS_INV_DIST.get(nombre)
            if not cfg:
                continue
            existing = conn.execute(
                "SELECT 1 FROM parametros_sistema WHERE nombre = %s AND negocio_id = %s",
                (nombre, negocio_id)
            ).fetchone()
            if cfg['tipo'] == 'booleano':
                val_str = str(valor).lower()
                if existing:
                    conn.execute("UPDATE parametros_sistema SET valor_booleano = %s, fecha_actualizacion = NOW() WHERE nombre = %s AND negocio_id = %s",
                                 (val_str, nombre, negocio_id))
                else:
                    conn.execute("INSERT INTO parametros_sistema (nombre, valor_numerico, valor_texto, valor_booleano, tipo, descripcion, negocio_id, fecha_actualizacion) VALUES (%s, NULL, NULL, %s, 'booleano', %s, %s, NOW())",
                                 (nombre, val_str, cfg['desc'], negocio_id))
            else:
                # Guardar en valor_numerico (tipo TEXT en DB)
                val_str = str(valor)
                if existing:
                    conn.execute("UPDATE parametros_sistema SET valor_numerico = %s, fecha_actualizacion = NOW() WHERE nombre = %s AND negocio_id = %s",
                                 (val_str, nombre, negocio_id))
                else:
                    conn.execute("INSERT INTO parametros_sistema (nombre, valor_numerico, valor_texto, valor_booleano, tipo, descripcion, negocio_id, fecha_actualizacion) VALUES (%s, %s, NULL, NULL, %s, %s, %s, NOW())",
                                 (nombre, val_str, cfg['tipo'], cfg['desc'], negocio_id))
        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'mensaje': 'Configuración guardada correctamente'})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/inventario/<int:negocio_id>/inv-dist/siguiente', methods=['GET'])
def inv_dist_siguiente(negocio_id):
    """Retorna el siguiente ítem a contar según prioridad y filtro de catálogo para la sede indicada."""
    try:
        conn = get_db_connection()
        usuario_id = request.args.get('usuario_id', type=int)
        centro_id_raw = request.args.get('centro_utilidad_id') or request.args.get('bodega') or session.get('centro_utilidad_id') or 1
        try:
            centro_id = int(centro_id_raw)
        except Exception:
            centro_id = 1

        # Obtener ciclo activo para este centro
        ciclo = conn.execute("""
            SELECT MIN(ciclo_inicio) AS inicio, MAX(ciclo_fin) AS fin
            FROM inventario_distribuido_estado
            WHERE negocio_id = %s AND (centro_utilidad_id = %s OR centro_utilidad_id IS NULL) AND ciclo_inicio IS NOT NULL
        """, (negocio_id, centro_id)).fetchone()

        ciclo_inicio = ciclo['inicio'] if ciclo and ciclo['inicio'] else None

        # Obtener criterio de orden
        orden_row = conn.execute(
            "SELECT valor_numerico FROM parametros_sistema WHERE nombre = 'inv_distribuido_orden' AND negocio_id = %s",
            (negocio_id,)
        ).fetchone()
        orden = orden_row['valor_numerico'] if orden_row and orden_row['valor_numerico'] else 'valor_rotacion'

        # Construir ORDER BY
        order_sql = {
            'valor_total': '(COALESCE(si.costo_und, p.costo, p.precio, 0) * COALESCE(si.stock, 0)) DESC',
            'rotacion': '(SELECT COUNT(*) FROM movimientos_inventario m2 WHERE m2.producto_id = p.id AND m2.bodega = %s AND m2.created_at >= NOW() - INTERVAL \'30 days\') DESC',
            'costo_unitario': 'COALESCE(si.costo_und, p.costo, p.precio, 0) DESC',
            'valor_rotacion': '(COALESCE(si.costo_und, p.costo, p.precio, 0) * COALESCE(si.stock, 0)) * (1 + (SELECT COUNT(*) FROM movimientos_inventario m2 WHERE m2.producto_id = p.id AND m2.bodega = %s AND m2.created_at >= NOW() - INTERVAL \'30 days\')) DESC',
            'alfabetico': 'p.nombre ASC',
        }.get(orden, '(COALESCE(si.costo_und, p.costo, p.precio, 0) * COALESCE(si.stock, 0)) DESC')

        if '%s' in order_sql:
            order_sql = order_sql.replace('%s', str(centro_id))

        # Filtro de productos aplicable (ej. con_kardex para excluir platos preparados)
        filtro_where, filtro_params = _obtener_filtro_productos_sql(conn, negocio_id, 'p')

        query_params = [centro_id, centro_id]
        ciclo_join = ""
        if ciclo_inicio:
            ciclo_join = "AND est.ciclo_inicio IS NOT DISTINCT FROM %s"
            query_params.append(ciclo_inicio)

        query_params.extend(filtro_params)

        excl = ""
        if usuario_id:
            excl = "AND (est.estado IS NULL OR est.estado != 'saltado' OR est.usuario_id != %s OR est.ciclo_inicio IS NOT DISTINCT FROM %s)"
            query_params.extend([usuario_id, ciclo_inicio])

        row = conn.execute(f"""
            SELECT p.id AS producto_id, p.nombre, p.categoria, p.precio,
                   COALESCE(si.costo_und, p.costo, 0) AS costo, p.codigo_barra,
                   COALESCE(si.stock, 0) AS stock_sistema
            FROM productos p
            LEFT JOIN saldos_inventario si ON si.producto_id = p.id AND si.negocio_id = p.negocio_id AND si.bodega = %s
            LEFT JOIN inventario_distribuido_estado est ON est.producto_id = p.id AND est.negocio_id = p.negocio_id AND (est.centro_utilidad_id = %s OR est.centro_utilidad_id IS NULL)
                {ciclo_join}
            WHERE {filtro_where}
                AND (est.estado IS NULL OR est.estado = 'saltado')
                {excl}
            ORDER BY {order_sql}
            LIMIT 1
        """, tuple(query_params)).fetchone()

        conn.close()
        if not row:
            return jsonify({'ok': True, 'item': None, 'mensaje': 'No hay ítems pendientes en este ciclo para esta sede'})
        return jsonify({
            'ok': True,
            'item': {
                'producto_id': row['producto_id'],
                'nombre': row['nombre'],
                'categoria': row['categoria'],
                'precio': float(row['precio'] or 0),
                'costo': float(row['costo'] or 0),
                'stock_sistema': float(row['stock_sistema'] or 0),
                'codigo_barra': row['codigo_barra'],
                'centro_utilidad_id': centro_id
            }
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/inventario/<int:negocio_id>/inv-dist/conteo', methods=['POST'])
def inv_dist_conteo(negocio_id):
    """Registra un conteo físico (el operario ingresa la cantidad)."""
    try:
        data = request.get_json() or {}
        producto_id = data.get('producto_id')
        cantidad_fisica = data.get('cantidad_fisica')
        usuario_id = data.get('usuario_id')
        usuario_nombre = data.get('usuario_nombre', '')
        centro_id_raw = data.get('centro_utilidad_id') or data.get('bodega') or session.get('centro_utilidad_id') or 1
        try:
            centro_id = int(centro_id_raw)
        except Exception:
            centro_id = 1

        if not producto_id or cantidad_fisica is None:
            return jsonify({'ok': False, 'error': 'Faltan datos'}), 400

        conn = get_db_connection()

        # Stock actual del sistema en la sede (NO se expone al operario)
        sal = conn.execute(
            "SELECT stock, costo_und FROM saldos_inventario WHERE negocio_id = %s AND producto_id = %s AND bodega = %s",
            (negocio_id, producto_id, centro_id)
        ).fetchone()
        stock_sistema = float(sal['stock'] or 0) if sal else 0
        diff = float(cantidad_fisica) - stock_sistema

        # Obtener ciclo activo
        ciclo = conn.execute(
            "SELECT MIN(ciclo_inicio) AS inicio FROM inventario_distribuido_estado WHERE negocio_id = %s AND (centro_utilidad_id = %s OR centro_utilidad_id IS NULL) AND ciclo_inicio IS NOT NULL",
            (negocio_id, centro_id)
        ).fetchone()
        ciclo_inicio = ciclo['inicio'] if ciclo and ciclo['inicio'] else None

        # Upsert estado
        exists = conn.execute(
            "SELECT id FROM inventario_distribuido_estado WHERE negocio_id = %s AND producto_id = %s AND centro_utilidad_id = %s AND ciclo_inicio IS NOT DISTINCT FROM %s",
            (negocio_id, producto_id, centro_id, ciclo_inicio)
        ).fetchone()

        if exists:
            conn.execute("""
                UPDATE inventario_distribuido_estado
                SET estado = 'contado', fecha_ultimo_conteo = NOW(), conteos_total = conteos_total + 1,
                    quién_contó = %s, usuario_id = %s
                WHERE id = %s
            """, (usuario_nombre, usuario_id, exists['id']))
        else:
            conn.execute("""
                INSERT INTO inventario_distribuido_estado (negocio_id, producto_id, usuario_id, estado, fecha_ultimo_conteo, conteos_total, quién_contó, ciclo_inicio, centro_utilidad_id)
                VALUES (%s, %s, %s, 'contado', NOW(), 1, %s, %s, %s)
            """, (negocio_id, producto_id, usuario_id, usuario_nombre, ciclo_inicio, centro_id))

        # Resolver consecutivo oficial de IFD si hay diferencia
        ajuste_monto = 0
        doc_num_final = None
        tipo_doc_id = None
        tipo_code = 'IFD'
        notas_conteo = data.get('notas') or f"Inventario Distribuido - Contado por {usuario_nombre or 'Operario'}"
        if abs(diff) > 0.0001:
            from .contabilidad import obtener_o_crear_tipo_doc_distribuido
            tipo_doc = obtener_o_crear_tipo_doc_distribuido(conn, negocio_id)
            tipo_doc_id = tipo_doc['id']
            tipo_code = tipo_doc['codigo'] or 'IFD'
            
            # Consumo atómico del consecutivo oficial
            nuevo_consecutivo = max((tipo_doc['consecutivo'] or 0) + 1, (tipo_doc['numero_inicio'] or 1))
            conn.execute("UPDATE tipos_documento_negocio SET consecutivo = %s WHERE id = %s", (nuevo_consecutivo, tipo_doc_id))
            doc_num_final = str(nuevo_consecutivo)
            
        # Ejecutar ajuste físico y registrar acta inmutable (tanto si hay diferencia como si es conforme)
        res_dist = registrar_conteo_fisico_unificado(
            conn, negocio_id, producto_id, cantidad_fisica,
            centro_utilidad_id=centro_id,
            usuario_id=usuario_id,
            usuario_nombre=usuario_nombre,
            modulo_origen='inventario_distribuido',
            metodologia='distribuido_rotativo',
            notas=notas_conteo,
            documento_numero=doc_num_final,
            tipo_documento_id=tipo_doc_id,
            tipo_doc_codigo=tipo_code,
            contabilizar=True
        )
        ajuste_monto = res_dist['valor_diferencia']
        diff = res_dist['diferencia']

        conn.commit()
        conn.close()
        msg = f"Conteo registrado. Diferencia: {diff:+g} (Doc #{doc_num_final})" if doc_num_final else "Conteo registrado. Sin diferencia."
        return jsonify({
            'ok': True,
            'diferencia': diff,
            'ajuste_monto': round(ajuste_monto, 2),
            'consecutivo': doc_num_final,
            'mensaje': msg,
            'centro_utilidad_id': centro_id
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/inventario/<int:negocio_id>/inv-dist/saltar', methods=['POST'])
def inv_dist_saltar(negocio_id):
    """El operario salta un ítem (reporta como problemático)."""
    try:
        data = request.get_json() or {}
        producto_id = data.get('producto_id')
        usuario_id = data.get('usuario_id')
        usuario_nombre = data.get('usuario_nombre', '')
        motivo = data.get('motivo', '')
        centro_id_raw = data.get('centro_utilidad_id') or data.get('bodega') or session.get('centro_utilidad_id') or 1
        try:
            centro_id = int(centro_id_raw)
        except Exception:
            centro_id = 1

        if not producto_id:
            return jsonify({'ok': False, 'error': 'Faltan datos'}), 400

        conn = get_db_connection()
        ciclo = conn.execute(
            "SELECT MIN(ciclo_inicio) AS inicio FROM inventario_distribuido_estado WHERE negocio_id = %s AND (centro_utilidad_id = %s OR centro_utilidad_id IS NULL) AND ciclo_inicio IS NOT NULL",
            (negocio_id, centro_id)
        ).fetchone()
        ciclo_inicio = ciclo['inicio'] if ciclo and ciclo['inicio'] else None

        exists = conn.execute(
            "SELECT id FROM inventario_distribuido_estado WHERE negocio_id = %s AND producto_id = %s AND centro_utilidad_id = %s AND ciclo_inicio IS NOT DISTINCT FROM %s",
            (negocio_id, producto_id, centro_id, ciclo_inicio)
        ).fetchone()

        if exists:
            conn.execute("""
                UPDATE inventario_distribuido_estado
                SET estado = 'saltado', usuario_id = %s, quién_contó = %s, fecha_ultimo_conteo = NOW()
                WHERE id = %s
            """, (usuario_id, usuario_nombre, exists['id']))
        else:
            conn.execute("""
                INSERT INTO inventario_distribuido_estado (negocio_id, producto_id, usuario_id, estado, quién_contó, fecha_ultimo_conteo, ciclo_inicio, centro_utilidad_id)
                VALUES (%s, %s, %s, 'saltado', %s, NOW(), %s, %s)
            """, (negocio_id, producto_id, usuario_id, usuario_nombre, ciclo_inicio, centro_id))

        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'mensaje': 'Ítem saltado', 'centro_utilidad_id': centro_id})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/inventario/<int:negocio_id>/inv-dist/cancelar', methods=['POST'])
def inv_dist_cancelar(negocio_id):
    """El operario cancela la sesión de conteo."""
    try:
        data = request.get_json() or {}
        usuario_id = data.get('usuario_id')
        recordar_min = data.get('recordar_min', 15)

        # Solo retorna OK — el frontend deja de mostrar modales por el tiempo configurado
        return jsonify({'ok': True, 'mensaje': f'Sesión cancelada. Recordar en {recordar_min} minutos'})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/inventario/<int:negocio_id>/inv-dist/resumen', methods=['GET'])
def inv_dist_resumen(negocio_id):
    """Resumen del ciclo para el parametrizador."""
    try:
        conn = get_db_connection()
        centro_id_raw = request.args.get('centro_utilidad_id') or request.args.get('bodega') or session.get('centro_utilidad_id') or 1
        try:
            centro_id = int(centro_id_raw)
        except Exception:
            centro_id = 1

        ciclo = conn.execute(
            "SELECT MIN(ciclo_inicio) AS inicio FROM inventario_distribuido_estado WHERE negocio_id = %s AND (centro_utilidad_id = %s OR centro_utilidad_id IS NULL) AND ciclo_inicio IS NOT NULL",
            (negocio_id, centro_id)
        ).fetchone()
        ciclo_inicio = ciclo['inicio'] if ciclo and ciclo['inicio'] else None

        # Filtro de catálogo configurado (por defecto solo ítems con movimientos en Kardex)
        filtro_where, filtro_params = _obtener_filtro_productos_sql(conn, negocio_id, 'p')

        # Total productos que aplican al ciclo según el filtro
        total = conn.execute(
            f"SELECT COUNT(*) AS n FROM productos p WHERE {filtro_where}",
            tuple(filtro_params)
        ).fetchone()['n']

        # Estados en este centro
        estados = conn.execute("""
            SELECT estado, COUNT(*) AS n
            FROM inventario_distribuido_estado
            WHERE negocio_id = %s AND (centro_utilidad_id = %s OR centro_utilidad_id IS NULL) AND ciclo_inicio IS NOT DISTINCT FROM %s
            GROUP BY estado
        """, (negocio_id, centro_id, ciclo_inicio)).fetchall()
        resumen_estados = {r['estado']: r['n'] for r in estados}

        # Detalle items contados o pendientes que cumplen el filtro
        items = conn.execute(f"""
            SELECT p.id AS producto_id, p.nombre, p.categoria, p.precio, p.costo,
                   est.estado, est.fecha_ultimo_conteo, est.quién_contó, est.conteos_total,
                   COALESCE(si.stock, 0) AS stock_sistema
            FROM productos p
            LEFT JOIN saldos_inventario si ON si.producto_id = p.id AND si.negocio_id = p.negocio_id AND si.bodega = %s
            LEFT JOIN inventario_distribuido_estado est ON est.producto_id = p.id AND est.negocio_id = p.negocio_id AND (est.centro_utilidad_id = %s OR est.centro_utilidad_id IS NULL)
                {'AND est.ciclo_inicio IS NOT DISTINCT FROM %s' if ciclo_inicio else ''}
            WHERE {filtro_where}
            ORDER BY est.fecha_ultimo_conteo DESC NULLS LAST, (COALESCE(p.costo, p.precio, 0) * COALESCE(si.stock, 0)) DESC
        """, tuple([centro_id, centro_id] + ([ciclo_inicio] if ciclo_inicio else []) + filtro_params)).fetchall()

        # Configuración del ciclo
        dias_ciclo_row = conn.execute(
            "SELECT valor_numerico FROM parametros_sistema WHERE nombre = 'inv_distribuido_dias_ciclo' AND negocio_id = %s",
            (negocio_id,)
        ).fetchone()
        dias_ciclo = int(dias_ciclo_row['valor_numerico'] or 15) if dias_ciclo_row and dias_ciclo_row['valor_numerico'] else 15

        modalidad_row = conn.execute(
            "SELECT valor_numerico FROM parametros_sistema WHERE nombre = 'inv_distribuido_modalidad' AND negocio_id = %s",
            (negocio_id,)
        ).fetchone()
        modalidad = modalidad_row['valor_numerico'] if modalidad_row and modalidad_row['valor_numerico'] else 'rafaga'

        filtro_row = conn.execute(
            "SELECT valor_numerico FROM parametros_sistema WHERE nombre = 'inv_distribuido_filtro_items' AND negocio_id = %s",
            (negocio_id,)
        ).fetchone()
        filtro_items = filtro_row['valor_numerico'] if filtro_row and filtro_row['valor_numerico'] else 'con_kardex'

        cuota_row = conn.execute(
            "SELECT valor_numerico FROM parametros_sistema WHERE nombre = 'inv_distribuido_cuota_sesion' AND negocio_id = %s",
            (negocio_id,)
        ).fetchone()
        cuota_sesion = int(cuota_row['valor_numerico'] or 3) if cuota_row and cuota_row['valor_numerico'] else 3

        # Cálculo de fechas y ritmo del ciclo
        from datetime import datetime, timedelta, date
        hoy = date.today()

        if ciclo_inicio:
            fecha_inicio_date = ciclo_inicio.date() if isinstance(ciclo_inicio, datetime) else ciclo_inicio
        else:
            fecha_inicio_date = hoy

        dias_transcurridos = max(1, (hoy - fecha_inicio_date).days + 1)
        fecha_fin_estimada = fecha_inicio_date + timedelta(days=dias_ciclo)

        n_contados = sum(1 for it in items if it['estado'] == 'contado')
        n_saltados = sum(1 for it in items if it['estado'] == 'saltado')
        n_pendientes = max(0, total - n_contados - n_saltados)

        pct_tiempo = min(100.0, round((dias_transcurridos / max(1, dias_ciclo)) * 100, 1))
        pct_inventario = min(100.0, round((n_contados / max(1, total)) * 100, 1)) if total > 0 else 0

        # Meta matemática esperada acumulada al día de hoy
        meta_esperada_a_hoy = min(total, int(round((dias_transcurridos / max(1, dias_ciclo)) * total)))
        rezago = max(0, meta_esperada_a_hoy - n_contados)
        meta_diaria = round(total / max(1, dias_ciclo), 1)

        if rezago == 0:
            estado_ritmo = 'optimo'
            mensaje_ritmo = '¡Excelente ritmo! Estás al día con la meta del ciclo.'
        elif rezago <= 3:
            estado_ritmo = 'alerta'
            mensaje_ritmo = f'Leve rezago: llevas {rezago} ítems pendientes frente al ritmo esperado para el día {dias_transcurridos}.'
        else:
            estado_ritmo = 'atrasado'
            mensaje_ritmo = f'Atención: llevas {rezago} ítems de rezago acumulado. Te sugerimos una ronda rápida hoy para desatrasarte.'

        # Siguiente ítem recomendado en cola según prioridad
        sig_row = conn.execute(f"""
            SELECT p.id, p.nombre, p.categoria, p.precio, p.costo, p.codigo_barra,
                   COALESCE(si.stock, 0) AS stock_sistema
            FROM productos p
            LEFT JOIN saldos_inventario si ON si.producto_id = p.id AND si.negocio_id = p.negocio_id AND si.bodega = %s
            LEFT JOIN inventario_distribuido_estado est ON est.producto_id = p.id AND est.negocio_id = p.negocio_id AND (est.centro_utilidad_id = %s OR est.centro_utilidad_id IS NULL)
            WHERE {filtro_where}
                AND (est.estado IS NULL OR est.estado = 'saltado')
            ORDER BY (COALESCE(p.costo, p.precio, 0) * COALESCE(si.stock, 0)) DESC
            LIMIT 1
        """, tuple([centro_id, centro_id] + filtro_params)).fetchone()

        sig_item = {
            'producto_id': sig_row['id'],
            'nombre': sig_row['nombre'],
            'categoria': sig_row['categoria'],
            'precio': float(sig_row['precio'] or 0),
            'costo': float(sig_row['costo'] or 0),
            'stock_sistema': float(sig_row['stock_sistema'] or 0),
            'codigo_barra': sig_row['codigo_barra']
        } if sig_row else None

        conn.close()
        return jsonify({
            'ok': True,
            'ciclo_inicio': str(fecha_inicio_date),
            'fecha_fin_estimada': str(fecha_fin_estimada),
            'dias_ciclo': dias_ciclo,
            'dias_transcurridos': dias_transcurridos,
            'modalidad': modalidad,
            'cuota_sesion': cuota_sesion,
            'total_productos': total,
            'pct_tiempo': pct_tiempo,
            'pct_inventario': pct_inventario,
            'meta_esperada_a_hoy': meta_esperada_a_hoy,
            'meta_diaria': meta_diaria,
            'rezago': rezago,
            'estado_ritmo': estado_ritmo,
            'mensaje_ritmo': mensaje_ritmo,
            'siguiente_item': sig_item,
            'resumen': {
                'contados': n_contados,
                'saltados': n_saltados,
                'pendientes': n_pendientes,
            },
            'items': [{
                'producto_id': it['producto_id'],
                'nombre': it['nombre'],
                'categoria': it['categoria'],
                'estado': it['estado'],
                'fecha': str(it['fecha_ultimo_conteo']) if it['fecha_ultimo_conteo'] else None,
                'quien': it['quién_contó'],
                'stock_sistema': float(it['stock_sistema'] or 0),
                'conteos_total': it['conteos_total'],
            } for it in items]
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500


# ==============================================================================
# ── AUDITORÍA DE PRODUCTOS (TABLA RESUMEN vs KARDEX vs CONTABILIDAD) ──────────
# ==============================================================================

def _limpiar_nombre_match(txt):
    if not txt:
        return ""
    t = txt.upper()
    for prefijo in ['INV:', 'BAJA INV:', 'AJUSTE FISICO (+):', 'AJUSTE FISICO (-):', 'PRODUCCIÓN', 'PRODUCCION', 'AJUSTE INV:']:
        t = t.replace(prefijo, '')
    t = t.replace(' X ', ' ').replace('  ', ' ').strip()
    return t


def _obtener_huerfanos_por_producto(conn, negocio_id, prods):
    """Mapea asientos contables de cuentas 14 sin producto_id o con enlaces incompletos hacia su producto_id correspondiente."""
    huerfanos = conn.execute("""
        SELECT mc.id, mc.concepto, mc.monto, mc.tipo, mc.numero_documento, mc.tipo_documento, mc.tipo_documento_id,
               COALESCE(mc.fecha, mc.created_at::date) as fecha, 
               COALESCE(cp.codigo, mc.cuenta) as cuenta_codigo, mc.comprobante_id,
               mc.producto_id, mc.cuenta_id
        FROM movimientos_contables mc
        LEFT JOIN cuentas_puc cp ON cp.id = mc.cuenta_id
        WHERE mc.negocio_id = %s 
          AND (cp.codigo LIKE '14%%' OR mc.cuenta LIKE '14%%') 
          AND (mc.producto_id IS NULL OR mc.cuenta_id IS NULL OR mc.tipo_documento_id IS NULL)
    """, (negocio_id,)).fetchall()

    valid_prod_ids = {p['id'] for p in prods}
    huerfanos_por_prod = {}
    for h in huerfanos:
        matched_id = h['producto_id']
        if not matched_id:
            c_norm = _limpiar_nombre_match(h['concepto'])
            if c_norm:
                for p in prods:
                    p_norm = _limpiar_nombre_match(p['nombre'])
                    if p_norm and (p_norm == c_norm or p_norm in c_norm or c_norm in p_norm):
                        matched_id = p['id']
                        break

        # Si no hubo match por concepto, intentar asociar por número de documento cotejado con Kardex
        if not matched_id and h.get('numero_documento'):
            doc_norm = normalizar_numero(h['numero_documento'])
            if doc_norm:
                km = conn.execute("""
                    SELECT producto_id FROM movimientos_inventario
                    WHERE negocio_id = %s AND (documento_numero = %s OR regexp_replace(documento_numero, '^0+', '') = %s)
                    LIMIT 1
                """, (negocio_id, h['numero_documento'], doc_norm)).fetchone()
                if km and km['producto_id'] in valid_prod_ids:
                    matched_id = km['producto_id']

        if matched_id and matched_id in valid_prod_ids:
            if matched_id not in huerfanos_por_prod:
                huerfanos_por_prod[matched_id] = []
            huerfanos_por_prod[matched_id].append(h)

    total_desvinculados = sum(len(v) for v in huerfanos_por_prod.values())
    return huerfanos_por_prod, total_desvinculados


@bp.route('/api/inventario/<int:negocio_id>/auditoria-productos')
def api_auditoria_productos(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error

        prods = conn.execute("""
            SELECT p.id, p.nombre, p.categoria, p.costo, p.precio, p.disponible,
                   COALESCE(s.stock, 0) as stock_tabla,
                   COALESCE(s.costo_und, p.costo, 0) as costo_tabla,
                   COALESCE(s.valor_existencia, 0) as valor_tabla
            FROM productos p
            LEFT JOIN saldos_inventario s ON s.producto_id = p.id AND s.negocio_id = p.negocio_id AND s.bodega = 1
            WHERE p.negocio_id = %s
            ORDER BY p.categoria, p.nombre
        """, (negocio_id,)).fetchall()

        kardex_res = conn.execute("""
            SELECT producto_id,
                   SUM(CASE WHEN tipo = 'entrada' THEN cantidad ELSE -cantidad END) as stock_kardex,
                   SUM(CASE WHEN tipo = 'entrada' THEN COALESCE(valor_total, cantidad * costo_und, 0)
                            ELSE -COALESCE(valor_total, cantidad * costo_und, 0) END) as neto_kardex,
                   COUNT(*) as total_movimientos
            FROM movimientos_inventario
            WHERE negocio_id = %s
            GROUP BY producto_id
        """, (negocio_id,)).fetchall()
        k_map = {r['producto_id']: r for r in kardex_res}

        contab_res = conn.execute("""
            SELECT mc.producto_id,
                   SUM(CASE WHEN mc.tipo = 'debito' THEN mc.monto ELSE -mc.monto END) as saldo_contab,
                   COUNT(*) as lineas_contab
            FROM movimientos_contables mc
            LEFT JOIN cuentas_puc cp ON cp.id = mc.cuenta_id
            WHERE mc.negocio_id = %s AND (cp.codigo LIKE '14%%' OR mc.cuenta LIKE '14%%') AND mc.producto_id IS NOT NULL
            GROUP BY mc.producto_id
        """, (negocio_id,)).fetchall()
        c_map = {r['producto_id']: r for r in contab_res}

        # Movimientos de Kardex que no tienen ningún asiento contable en Cta 14 (ni vinculado ni desvinculado)
        sin_asiento_res = conn.execute("""
            SELECT mi.producto_id, COUNT(DISTINCT COALESCE(mi.documento_numero, mi.numero_documento, mi.id::text)) as docs_sin_asiento
            FROM movimientos_inventario mi
            LEFT JOIN (
                SELECT DISTINCT mc.producto_id, mc.numero_documento, mc.negocio_id
                FROM movimientos_contables mc
                LEFT JOIN cuentas_puc cp ON cp.id = mc.cuenta_id
                WHERE mc.negocio_id = %s AND (cp.codigo LIKE '14%%' OR mc.cuenta LIKE '14%%') AND mc.producto_id IS NOT NULL
            ) ac ON ac.producto_id = mi.producto_id 
                 AND (ac.numero_documento = mi.documento_numero 
                      OR ac.numero_documento = mi.numero_documento
                      OR ac.numero_documento = regexp_replace(mi.documento_numero, '^.*-', '')
                      OR mi.documento_numero = regexp_replace(ac.numero_documento, '^.*-', '')
                      OR ltrim(mi.documento_numero, '0') = ltrim(ac.numero_documento, '0')
                      OR ltrim(regexp_replace(mi.documento_numero, '^.*-', ''), '0') = ltrim(regexp_replace(ac.numero_documento, '^.*-', ''), '0'))
            WHERE mi.negocio_id = %s AND ac.producto_id IS NULL
            GROUP BY mi.producto_id
        """, (negocio_id, negocio_id)).fetchall()
        sin_asiento_map = {r['producto_id']: r['docs_sin_asiento'] for r in sin_asiento_res}

        huerfanos_map, total_huerfanos = _obtener_huerfanos_por_producto(conn, negocio_id, prods)

        items = []
        for p in prods:
            pid = p['id']
            k = k_map.get(pid, {'stock_kardex': Decimal('0'), 'neto_kardex': Decimal('0'), 'total_movimientos': 0})
            c = c_map.get(pid, {'saldo_contab': Decimal('0'), 'lineas_contab': 0})
            h_list = huerfanos_map.get(pid, [])
            docs_sin_asiento = sin_asiento_map.get(pid, 0)

            stock_tabla = Decimal(str(p['stock_tabla'] or 0))
            costo_tabla = Decimal(str(p['costo_tabla'] or 0))
            valor_tabla = Decimal(str(p['valor_tabla'] or 0))
            if valor_tabla == Decimal('0') and stock_tabla > Decimal('0'):
                valor_tabla = stock_tabla * costo_tabla

            stock_kardex = Decimal(str(k['stock_kardex'] or 0))
            neto_kardex = Decimal(str(k['neto_kardex'] or 0))
            saldo_contab = Decimal(str(c['saldo_contab'] or 0))

            dif_stock = stock_tabla - stock_kardex
            dif_valor = neto_kardex - saldo_contab
            dif_tabla_kardex = valor_tabla - neto_kardex

            estado = 'OK'
            if len(h_list) > 0:
                estado = 'REQUIERE_VINCULAR_IDS'
            elif docs_sin_asiento > 0:
                estado = 'DOCS_SIN_ASIENTO'
            elif abs(dif_stock) >= Decimal('0.001'):
                estado = 'DIF_STOCK'
            elif abs(dif_valor) >= Decimal('1.0') or abs(dif_tabla_kardex) >= Decimal('1.0'):
                estado = 'DIF_VALOR'

            items.append({
                'id': pid,
                'nombre': p['nombre'],
                'categoria': p['categoria'] or 'Sin categoría',
                'stock_tabla': float(stock_tabla),
                'costo_tabla': float(costo_tabla),
                'valor_tabla': float(valor_tabla),
                'stock_kardex': float(stock_kardex),
                'valor_kardex': float(neto_kardex),
                'saldo_contab': float(saldo_contab),
                'dif_stock': float(dif_stock),
                'dif_valor': float(dif_valor),
                'dif_kardex_contab': float(dif_valor),
                'dif_tabla_kardex': float(dif_tabla_kardex),
                'lineas_sin_id': len(h_list),
                'docs_sin_asiento': docs_sin_asiento,
                'huerfanos': [{
                    'id': h['id'],
                    'concepto': h['concepto'],
                    'monto': float(h['monto'] or 0),
                    'tipo': h['tipo'],
                    'documento': h['numero_documento'],
                    'fecha': str(h['fecha']) if h['fecha'] else None
                } for h in h_list],
                'lineas_con_id': c['lineas_contab'],
                'total_movimientos_kardex': k['total_movimientos'],
                'estado': estado
            })

        return jsonify({
            'ok': True,
            'totales': {
                'total_productos': len(prods),
                'total_huerfanos': total_huerfanos,
                'productos_ok': sum(1 for x in items if x['estado'] == 'OK'),
                'productos_con_huerfanos': sum(1 for x in items if x['lineas_sin_id'] > 0),
                'productos_con_docs_sin_asiento': sum(1 for x in items if x['docs_sin_asiento'] > 0),
                'total_docs_sin_asiento': sum(x['docs_sin_asiento'] for x in items),
                'productos_con_dif_stock': sum(1 for x in items if abs(x['dif_stock']) >= 0.001),
                'productos_con_dif_valor': sum(1 for x in items if abs(x['dif_valor']) >= 1.0)
            },
            'productos': items
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/auditoria-productos/vincular-ids', methods=['POST'])
def api_auditoria_vincular_ids(negocio_id):
    """FASE 1: Vincula producto_id a asientos contables de cuentas 14 huérfanos."""
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    producto_id = data.get('producto_id')
    if producto_id is not None:
        try:
            producto_id = int(producto_id)
        except (ValueError, TypeError):
            return jsonify({'ok': False, 'error': 'producto_id inválido'}), 400

    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error

        where_prod = "AND p.id = %s" if producto_id else ""
        params_prods = (negocio_id, producto_id) if producto_id else (negocio_id,)
        prods = conn.execute(f"""
            SELECT p.id, p.nombre FROM productos p WHERE p.negocio_id = %s {where_prod}
        """, params_prods).fetchall()

        huerfanos_map, _ = _obtener_huerfanos_por_producto(conn, negocio_id, prods)

        vinculadas = 0
        puc_cache = {}
        td_cache = {}
        for pid, h_list in huerfanos_map.items():
            if producto_id and pid != producto_id:
                continue
            for h in h_list:
                cuenta_id_val = h.get('cuenta_id')
                if not cuenta_id_val:
                    cod = h.get('cuenta_codigo') or '140505'
                    if cod not in puc_cache:
                        rp = conn.execute("SELECT id FROM cuentas_puc WHERE codigo = %s LIMIT 1", (cod,)).fetchone()
                        puc_cache[cod] = rp['id'] if rp else None
                    cuenta_id_val = puc_cache[cod]
                    if not cuenta_id_val:
                        if 'def' not in puc_cache:
                            rp_def = conn.execute("SELECT id FROM cuentas_puc WHERE codigo LIKE '14%%' LIMIT 1").fetchone()
                            puc_cache['def'] = rp_def['id'] if rp_def else None
                        cuenta_id_val = puc_cache['def']

                td_id_val = h.get('tipo_documento_id')
                if not td_id_val and h.get('tipo_documento'):
                    td_str = str(h['tipo_documento']).upper().strip()
                    if td_str not in td_cache:
                        rtd = conn.execute("SELECT id FROM tipos_documento_negocio WHERE negocio_id = %s AND (UPPER(nombre) = %s OR UPPER(nombre) LIKE %s) LIMIT 1", (negocio_id, td_str, f"%{td_str}%")).fetchone()
                        td_cache[td_str] = rtd['id'] if rtd else None
                    td_id_val = td_cache[td_str]

                conn.execute("""
                    UPDATE movimientos_contables
                    SET producto_id = COALESCE(producto_id, %s),
                        cuenta_id = COALESCE(cuenta_id, %s),
                        tipo_documento_id = COALESCE(tipo_documento_id, %s),
                        fecha = COALESCE(fecha, created_at::date)
                    WHERE id = %s
                """, (pid, cuenta_id_val, td_id_val, h['id']))
                vinculadas += 1

        conn.commit()

        return jsonify({
            'ok': True,
            'vinculadas': vinculadas,
            'mensaje': f'Se vincularon {vinculadas} línea(s) contable(s) exitosamente.'
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/auditoria-productos/<int:producto_id>/detalle-cotejo')
def api_auditoria_detalle_cotejo(negocio_id, producto_id):
    """FASE 2: Desglose documento a documento entre Kardex y Contabilidad Cta 14."""
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error

        prod = conn.execute("""
            SELECT id, nombre, COALESCE(categoria, 'Sin categoría') as categoria
            FROM productos
            WHERE id = %s AND negocio_id = %s
        """, (producto_id, negocio_id)).fetchone()
        if not prod:
            return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404

        td_rows = conn.execute("""
            SELECT id, codigo, nombre FROM tipos_documento_negocio WHERE negocio_id = %s
        """, (negocio_id,)).fetchall()
        td_por_id = {r['id']: r['nombre'] for r in td_rows}
        td_por_cod = {r['codigo'].upper(): r['nombre'] for r in td_rows if r['codigo']}

        def _resolver_tipo_doc(tipo_id, tipo_str):
            if tipo_id and tipo_id in td_por_id:
                return td_por_id[tipo_id]
            if tipo_str:
                s = str(tipo_str).strip().upper()
                if s in td_por_cod:
                    return td_por_cod[s]
                try:
                    tid = int(s)
                    if tid in td_por_id:
                        return td_por_id[tid]
                except ValueError:
                    pass
                return tipo_str
            return 'Documento'

        kmovs = conn.execute("""
            SELECT id, tipo, cantidad, costo_und, COALESCE(valor_total, cantidad * costo_und, 0) as valor_total,
                   documento_numero, tipo_documento, tipo_documento_id, COALESCE(documento_fecha, created_at::date) as fecha
            FROM movimientos_inventario
            WHERE negocio_id = %s AND producto_id = %s
            ORDER BY COALESCE(documento_fecha, created_at::date) ASC, id ASC
        """, (negocio_id, producto_id)).fetchall()

        cmovs = conn.execute("""
            SELECT mc.id, mc.comprobante_id, mc.tipo, mc.monto, mc.numero_documento, mc.tipo_documento, mc.tipo_documento_id,
                   COALESCE(mc.fecha, mc.created_at::date) as fecha, mc.concepto, 
                   COALESCE(cp.codigo, mc.cuenta) as cuenta_codigo,
                   (mc.cuenta_id IS NULL OR mc.tipo_documento_id IS NULL) as pendiente_vinculo
            FROM movimientos_contables mc
            LEFT JOIN cuentas_puc cp ON cp.id = mc.cuenta_id
            WHERE mc.negocio_id = %s AND (cp.codigo LIKE '14%%' OR mc.cuenta LIKE '14%%') AND mc.producto_id = %s
            ORDER BY COALESCE(mc.fecha, mc.created_at::date) ASC, mc.id ASC
        """, (negocio_id, producto_id)).fetchall()

        huerfanos_map, _ = _obtener_huerfanos_por_producto(conn, negocio_id, [prod])
        h_list = huerfanos_map.get(producto_id, [])

        cmovs_ids = {c['id'] for c in cmovs}
        cmovs_todos = []
        for c in cmovs:
            cd = dict(c)
            cd['pendiente_vinculo'] = bool(c['pendiente_vinculo'])
            cmovs_todos.append(cd)

        for h in h_list:
            if h['id'] not in cmovs_ids:
                hd = dict(h)
                hd['pendiente_vinculo'] = True
                cmovs_todos.append(hd)

        def _norm_tipo(t_id, t_str, doc_num=''):
            if t_id:
                try:
                    tid = int(t_id)
                    if tid in (1, 2):
                        return 'COMPRA'
                    if tid == 6:
                        return 'VENTA'
                    if tid == 5:
                        return 'PRODUCCION'
                    if tid in (3, 13):
                        return 'AJUSTE'
                    if tid == 4:
                        return 'DEVOLUCION'
                except (ValueError, TypeError):
                    pass
            doc_s = str(doc_num or '').upper()
            if 'FACTURA_DE_VENTA' in doc_s or 'VENTA' in doc_s:
                return 'VENTA'
            res = _resolver_tipo_doc(t_id, t_str)
            s = str(res or t_str or '').strip().upper()
            if 'PROVEEDOR' in s or 'COMPRA' in s:
                return 'COMPRA'
            if 'PROD' in s:
                return 'PRODUCCION'
            if 'AJUST' in s:
                return 'AJUSTE'
            if 'VENT' in s:
                return 'VENTA'
            if 'FAC' in s:
                return 'COMPRA' if 'PROV' in s else 'VENTA'
            if 'TRAS' in s:
                return 'TRASLADO'
            if not s or s == 'DOCUMENTO':
                return 'DOC'
            return s

        docs_k = {}
        for k in kmovs:
            t_norm = _norm_tipo(k.get('tipo_documento_id'), k.get('tipo_documento'), k.get('documento_numero'))
            num_norm = normalizar_numero(k['documento_numero']) or f"k_{k['id']}"
            key = f"{t_norm}__{num_norm}"
            if key not in docs_k:
                docs_k[key] = []
            docs_k[key].append(k)

        docs_c = {}
        for c in cmovs_todos:
            t_norm = _norm_tipo(c.get('tipo_documento_id'), c.get('tipo_documento'), c.get('numero_documento'))
            num_norm = normalizar_numero(c['numero_documento']) or f"c_{c['id']}"
            key = f"{t_norm}__{num_norm}"
            if key not in docs_c:
                docs_c[key] = []
            docs_c[key].append(c)

        todos_docs = list(dict.fromkeys(list(docs_k.keys()) + list(docs_c.keys())))

        cotejo = []
        for key in todos_docs:
            k_items = docs_k.get(key, [])
            c_items = docs_c.get(key, [])

            # Calcular valores de Kardex
            k_total_ent = sum(float(x['valor_total']) for x in k_items if x['tipo'] == 'entrada')
            k_total_sal = sum(float(x['valor_total']) for x in k_items if x['tipo'] == 'salida')
            k_neto = round(k_total_ent - k_total_sal, 2)

            # Calcular valores de Contabilidad (Cta 14)
            c_total_deb = sum(float(x['monto']) for x in c_items if str(x['tipo']).lower() in ('debito', 'd'))
            c_total_cred = sum(float(x['monto']) for x in c_items if str(x['tipo']).lower() in ('credito', 'c'))
            c_neto = round(c_total_deb - c_total_cred, 2)

            # Para visualización: si el documento es principalmente de salida (ventas/consumos),
            # mostrar el valor absoluto de la salida tanto en Kardex como en Contabilidad
            if (k_total_sal > k_total_ent) or (c_total_cred > c_total_deb and k_total_ent == 0):
                k_disp = round(k_total_sal - k_total_ent, 2)
                c_disp = round(c_total_cred - c_total_deb, 2)
                dif = round(k_disp - c_disp, 2)
            else:
                k_disp = round(k_total_ent - k_total_sal, 2)
                c_disp = round(c_total_deb - c_total_cred, 2)
                dif = round(k_disp - c_disp, 2)

            fecha_doc = None
            num_doc_display = key.split('__')[-1]
            if k_items:
                fecha_doc = str(k_items[0]['fecha'])
                num_doc_display = k_items[0]['documento_numero'] or num_doc_display
            elif c_items:
                fecha_doc = str(c_items[0]['fecha'])
                num_doc_display = c_items[0]['numero_documento'] or num_doc_display

            tipo_doc_k = _resolver_tipo_doc(k_items[0].get('tipo_documento_id'), k_items[0].get('tipo_documento')) if k_items else None
            tipo_doc_c = _resolver_tipo_doc(c_items[0].get('tipo_documento_id'), c_items[0].get('tipo_documento')) if c_items else None

            tipo_doc_nombre = tipo_doc_k or tipo_doc_c or 'Documento'
            if tipo_doc_nombre == 'Documento' and tipo_doc_c and tipo_doc_c != 'Documento':
                tipo_doc_nombre = tipo_doc_c

            tiene_huerfanos = any(x.get('pendiente_vinculo') for x in c_items)
            es_sin_asiento = (len(k_items) > 0 and len(c_items) == 0)
            tipo_doc_id_val = k_items[0].get('tipo_documento_id') if k_items else (c_items[0].get('tipo_documento_id') if c_items else None)
            tipo_doc_raw = k_items[0].get('tipo_documento') if k_items else (c_items[0].get('tipo_documento') if c_items else None)

            cotejo.append({
                'documento': num_doc_display,
                'tipo_documento_nombre': tipo_doc_nombre,
                'tipo_documento_id': tipo_doc_id_val,
                'tipo_documento_raw': tipo_doc_raw,
                'fecha': fecha_doc,
                'tiene_huerfanos': tiene_huerfanos,
                'sin_asiento': es_sin_asiento,
                'kardex': [{
                    'id': x['id'],
                    'tipo': x['tipo'],
                    'cantidad': float(x['cantidad']),
                    'costo_und': float(x['costo_und'] or 0),
                    'valor_total': float(x['valor_total'] or 0)
                } for x in k_items],
                'contabilidad': [{
                    'id': x['id'],
                    'tipo': x['tipo'],
                    'monto': float(x['monto']),
                    'cuenta': x['cuenta_codigo'],
                    'concepto': x['concepto'],
                    'pendiente_vinculo': x.get('pendiente_vinculo', False)
                } for x in c_items],
                'kardex_total': k_disp,
                'contab_total': c_disp,
                'diferencia': dif,
                'ok': abs(dif) <= 0.05 and len(k_items) > 0 and len(c_items) > 0 and not tiene_huerfanos
            })

        # Resumen consolidado para el pie del modal
        k_ent_total = sum(sum(x['valor_total'] for x in c['kardex'] if x['tipo'] == 'entrada') for c in cotejo)
        k_sal_total = sum(sum(x['valor_total'] for x in c['kardex'] if x['tipo'] == 'salida') for c in cotejo)
        k_saldo_neto = k_ent_total - k_sal_total

        c_deb_total = sum(sum(x['monto'] for x in c['contabilidad'] if str(x['tipo']).lower() in ('debito', 'd')) for c in cotejo)
        c_cred_total = sum(sum(x['monto'] for x in c['contabilidad'] if str(x['tipo']).lower() in ('credito', 'c')) for c in cotejo)
        c_saldo_neto = c_deb_total - c_cred_total

        dif_existencia = k_saldo_neto - c_saldo_neto

        resumen = {
            'entradas': {
                'kardex': round(k_ent_total, 2),
                'contabilidad': round(c_deb_total, 2),
                'diferencia': round(k_ent_total - c_deb_total, 2)
            },
            'salidas': {
                'kardex': round(k_sal_total, 2),
                'contabilidad': round(c_cred_total, 2),
                'diferencia': round(k_sal_total - c_cred_total, 2)
            },
            'existencia': {
                'kardex': round(k_saldo_neto, 2),
                'contabilidad': round(c_saldo_neto, 2),
                'diferencia': round(dif_existencia, 2)
            },
            'total_sin_asiento': sum(1 for c in cotejo if c.get('sin_asiento'))
        }

        return jsonify({
            'ok': True,
            'producto': {'id': prod['id'], 'nombre': prod['nombre'], 'categoria': prod['categoria']},
            'total_huerfanos': len(h_list),
            'cotejo': cotejo,
            'resumen': resumen
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/auditoria-productos/generar-asiento-faltante', methods=['GET', 'POST'])
def api_auditoria_generar_asiento_faltante(negocio_id):
    """
    Genera dinámicamente el comprobante y asientos contables faltantes para un documento de Kardex,
    buscando las cuentas en grupos_inventario y reclasificando según el tipo de documento.
    """
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error

        if request.method == 'GET':
            producto_id = request.args.get('producto_id', type=int)
            documento_numero = request.args.get('documento_numero')
            tipo_doc = request.args.get('tipo_documento')
            tipo_doc_id = request.args.get('tipo_documento_id', type=int)
        else:
            payload = request.get_json() or {}
            producto_id = payload.get('producto_id')
            documento_numero = payload.get('documento_numero')
            tipo_doc = payload.get('tipo_documento')
            tipo_doc_id = payload.get('tipo_documento_id')
            fecha_seleccionada = payload.get('fecha')

        if not producto_id or not documento_numero:
            return jsonify({'ok': False, 'error': 'producto_id y documento_numero son requeridos'}), 400

        prod = conn.execute("SELECT id, nombre, categoria FROM productos WHERE id = %s AND negocio_id = %s", (producto_id, negocio_id)).fetchone()
        if not prod:
            return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404

        # Buscar el movimiento principal en kardex
        doc_str = str(documento_numero).strip()
        query_km = """
            SELECT mi.*, 
                   (SELECT COUNT(*) FROM movimientos_contables mc 
                    JOIN cuentas_puc cp ON cp.id = mc.cuenta_id AND cp.codigo LIKE '14%%'
                    WHERE mc.negocio_id = mi.negocio_id AND mc.producto_id = mi.producto_id 
                      AND (mc.numero_documento = mi.documento_numero OR mc.numero_documento = mi.numero_documento)) as tiene_asientos
            FROM movimientos_inventario mi
            WHERE mi.negocio_id = %s AND mi.producto_id = %s 
              AND (mi.documento_numero = %s OR mi.numero_documento = %s)
        """
        params_km = [negocio_id, producto_id, doc_str, doc_str]
        if tipo_doc_id:
            query_km += " AND mi.tipo_documento_id = %s"
            params_km.append(tipo_doc_id)
        elif tipo_doc:
            query_km += " AND (UPPER(mi.tipo_documento) = %s OR UPPER(mi.tipo_documento) LIKE %s)"
            params_km.append(str(tipo_doc).upper().strip())
            params_km.append(f"%{str(tipo_doc).upper().strip()}%")

        # Priorizar el movimiento que NO tiene asientos contables
        query_km += " ORDER BY tiene_asientos ASC, mi.id ASC LIMIT 1"
        km = conn.execute(query_km, tuple(params_km)).fetchone()

        if not km:
            # Fallback por normalización
            todos_km = conn.execute("""
                SELECT mi.*,
                       (SELECT COUNT(*) FROM movimientos_contables mc 
                        JOIN cuentas_puc cp ON cp.id = mc.cuenta_id AND cp.codigo LIKE '14%%'
                        WHERE mc.negocio_id = mi.negocio_id AND mc.producto_id = mi.producto_id 
                          AND (mc.numero_documento = mi.documento_numero OR mc.numero_documento = mi.numero_documento)) as tiene_asientos
                FROM movimientos_inventario mi
                WHERE mi.negocio_id = %s AND mi.producto_id = %s
                ORDER BY tiene_asientos ASC, mi.id ASC
            """, (negocio_id, producto_id)).fetchall()
            for row in todos_km:
                if normalizar_numero(row['documento_numero']) == normalizar_numero(doc_str) or normalizar_numero(row['numero_documento']) == normalizar_numero(doc_str):
                    if tipo_doc_id and row.get('tipo_documento_id') != tipo_doc_id:
                        continue
                    km = row
                    break

        if not km:
            return jsonify({'ok': False, 'error': f'No se encontró el movimiento de Kardex para el documento #{doc_str}'}), 404

        fecha_original = str(km['documento_fecha'] or (km['created_at'].date() if km.get('created_at') else date.today()))
        fecha_hoy = str(date.today())

        # Función auxiliar para buscar cuenta PUC según grupo_inventario
        def _get_grupo_cuentas(categoria):
            if not categoria:
                categoria = 'MATERIA PRIMA'
            g = conn.execute("""
                SELECT gi.*, 
                       ci.codigo as cod_inve, ci.nombre as nom_inve,
                       cc.codigo as cod_cos, cc.nombre as nom_cos,
                       cf.codigo as cod_aj_fav, cf.nombre as nom_aj_fav,
                       ca.codigo as cod_aj_con, ca.nombre as nom_aj_con
                FROM grupos_inventario gi
                LEFT JOIN cuentas_puc ci ON ci.id = gi.cuenta_inve_id
                LEFT JOIN cuentas_puc cc ON cc.id = gi.cuenta_cos_id
                LEFT JOIN cuentas_puc cf ON cf.id = gi.cuenta_ajuste_favor_id
                LEFT JOIN cuentas_puc ca ON ca.id = gi.cuenta_ajuste_contra_id
                WHERE gi.negocio_id = %s AND UPPER(TRIM(gi.nombre)) = UPPER(TRIM(%s))
            """, (negocio_id, categoria)).fetchone()
            if not g:
                g = conn.execute("""
                    SELECT gi.*, 
                           ci.codigo as cod_inve, ci.nombre as nom_inve,
                           cc.codigo as cod_cos, cc.nombre as nom_cos,
                           cf.codigo as cod_aj_fav, cf.nombre as nom_aj_fav,
                           ca.codigo as cod_aj_con, ca.nombre as nom_aj_con
                    FROM grupos_inventario gi
                    LEFT JOIN cuentas_puc ci ON ci.id = gi.cuenta_inve_id
                    LEFT JOIN cuentas_puc cc ON cc.id = gi.cuenta_cos_id
                    LEFT JOIN cuentas_puc cf ON cf.id = gi.cuenta_ajuste_favor_id
                    LEFT JOIN cuentas_puc ca ON ca.id = gi.cuenta_ajuste_contra_id
                    WHERE gi.negocio_id = %s AND gi.cuenta_inve_id IS NOT NULL
                    ORDER BY gi.id ASC LIMIT 1
                """, (negocio_id,)).fetchone()
            return g

        # Determinar naturaleza del documento
        motivo = str(km.get('motivo') or '').lower()
        td_desc = str(km.get('tipo_documento') or '').upper()
        td_id = km.get('tipo_documento_id')

        es_produccion = (motivo == 'produccion' or 'PRODUCC' in td_desc or td_id == 5)
        es_compra = (motivo == 'compra' or 'PROVEEDOR' in td_desc or 'COMPRA' in td_desc or td_id in (1, 2) or (km['tipo'] == 'entrada' and ('FACTURA' in td_desc and 'VENTA' not in td_desc)))
        es_venta = (motivo == 'venta' or 'VENTA' in td_desc or td_id == 6 or (km['tipo'] == 'salida' and 'FACTURA' in td_desc))
        es_ajuste = (motivo == 'ajuste' or 'AJUSTE' in td_desc or td_id == 3)

        val_mov = round(float(km['valor_total'] or (float(km['cantidad']) * float(km.get('costo_und') or 0))), 2)
        grp_prod = _get_grupo_cuentas(prod['categoria'])

        lineas_propuestas = []
        tipo_comprobante = 'PRODUCCION' if es_produccion else ('FACTURA_PROVEEDOR' if es_compra else ('COSTO_VENTA' if es_venta else 'AJUSTE_INVENTARIO'))

        if es_produccion:
            # Reclasificación interna: Débito al producto elaborado
            lineas_propuestas.append({
                'cuenta_id': grp_prod['cuenta_inve_id'],
                'cuenta_codigo': grp_prod['cod_inve'] or '140505',
                'cuenta_nombre': grp_prod['nom_inve'] or 'Inventario',
                'concepto': f"Producción: {prod['nombre']} x{float(km['cantidad']):.2f}",
                'tipo': 'debito',
                'monto': val_mov,
                'producto_id': producto_id,
                'producto_padre_id': None
            })

            # Buscar componentes en Kardex enlazados a esta producción
            comps = []
            if km.get('referencia_id'):
                comps = conn.execute("""
                    SELECT mi.*, p.nombre as comp_nombre, p.categoria as comp_categoria
                    FROM movimientos_inventario mi
                    JOIN productos p ON p.id = mi.producto_id
                    WHERE mi.negocio_id = %s AND mi.tipo = 'salida' AND mi.referencia_id = %s
                """, (negocio_id, km['referencia_id'])).fetchall()

            if not comps and km.get('documento_numero'):
                comps = conn.execute("""
                    SELECT mi.*, p.nombre as comp_nombre, p.categoria as comp_categoria
                    FROM movimientos_inventario mi
                    JOIN productos p ON p.id = mi.producto_id
                    WHERE mi.negocio_id = %s AND mi.tipo = 'salida' 
                      AND (mi.documento_numero = %s OR mi.numero_documento = %s)
                      AND mi.producto_padre_id = %s
                """, (negocio_id, doc_str, doc_str, producto_id)).fetchall()

            tot_comps = 0
            for c in comps:
                grp_c = _get_grupo_cuentas(c['comp_categoria']) or grp_prod
                monto_c = round(float(c['valor_total'] or (float(c['cantidad']) * float(c.get('costo_und') or 0))), 2)
                tot_comps += monto_c
                lineas_propuestas.append({
                    'cuenta_id': grp_c['cuenta_inve_id'],
                    'cuenta_codigo': grp_c['cod_inve'] or '140505',
                    'cuenta_nombre': grp_c['nom_inve'] or 'Inventario Materia Prima',
                    'concepto': f"Consumo: {c['comp_nombre']} x{float(c['cantidad']):.2f}",
                    'tipo': 'credito',
                    'monto': monto_c,
                    'producto_id': c['producto_id'],
                    'producto_padre_id': producto_id
                })

            # Si no hubo componentes desglosados en kardex, acreditar inventario general
            if not comps:
                lineas_propuestas.append({
                    'cuenta_id': grp_prod['cuenta_inve_id'],
                    'cuenta_codigo': grp_prod['cod_inve'] or '140505',
                    'cuenta_nombre': grp_prod['nom_inve'] or 'Inventario Materia Prima',
                    'concepto': f"Consumo materias primas para: {prod['nombre']}",
                    'tipo': 'credito',
                    'monto': val_mov,
                    'producto_id': producto_id,
                    'producto_padre_id': None
                })
            elif abs(tot_comps - val_mov) >= 0.01:
                dif_cent = round(val_mov - tot_comps, 2)
                lineas_propuestas[-1]['monto'] = round(lineas_propuestas[-1]['monto'] + dif_cent, 2)

        elif es_compra:
            # Buscar todos los productos que entraron en esta misma factura de proveedor
            items_compra = conn.execute("""
                SELECT mi.*, p.nombre as prod_nombre, p.categoria as prod_categoria,
                       (SELECT COUNT(*) FROM movimientos_contables mc 
                        JOIN cuentas_puc cp ON cp.id = mc.cuenta_id AND cp.codigo LIKE '14%%'
                        WHERE mc.negocio_id = mi.negocio_id AND mc.producto_id = mi.producto_id 
                          AND (mc.numero_documento = mi.documento_numero OR mc.numero_documento = mi.numero_documento)) as tiene_asientos
                FROM movimientos_inventario mi
                JOIN productos p ON p.id = mi.producto_id
                WHERE mi.negocio_id = %s 
                  AND mi.tipo = 'entrada'
                  AND (mi.documento_numero = %s OR mi.numero_documento = %s)
            """, (negocio_id, doc_str, doc_str)).fetchall()

            items_sin_asiento = [it for it in items_compra if it['tiene_asientos'] == 0]
            if not items_sin_asiento:
                items_sin_asiento = items_compra or [km]

            mp_codigo = str(km.get('metodo_pago') or 'efectivo').lower().strip()
            pm_row = conn.execute("""
                SELECT pmp.cuenta_pago_id, cp.codigo as cuenta_codigo, cp.nombre as cuenta_nombre
                FROM parametros_metodos_pago_negocio pmp
                JOIN cuentas_puc cp ON cp.id = pmp.cuenta_pago_id
                WHERE pmp.negocio_id = %s AND LOWER(pmp.metodo_codigo) = %s
            """, (negocio_id, mp_codigo)).fetchone()

            if not pm_row:
                pm_row = conn.execute("""
                    SELECT id as cuenta_pago_id, codigo as cuenta_codigo, nombre as cuenta_nombre
                    FROM cuentas_puc
                    WHERE codigo = '110505'
                    LIMIT 1
                """).fetchone()

            tot_compra = 0
            for item in items_sin_asiento:
                grp_i = _get_grupo_cuentas(item.get('prod_categoria') or prod['categoria'])
                monto_i = round(float(item['valor_total'] or (float(item['cantidad']) * float(item.get('costo_und') or 0))), 2)
                tot_compra += monto_i

                lineas_propuestas.append({
                    'cuenta_id': grp_i['cuenta_inve_id'] if grp_i else 131,
                    'cuenta_codigo': (grp_i['cod_inve'] if grp_i else None) or '140505',
                    'cuenta_nombre': (grp_i['nom_inve'] if grp_i else None) or 'Materias primas',
                    'concepto': f"Inv: {item.get('prod_nombre') or prod['nombre']}",
                    'tipo': 'debito',
                    'monto': monto_i,
                    'producto_id': item['producto_id'],
                    'producto_padre_id': None,
                    'tercero_id': item.get('proveedor_id') or km.get('proveedor_id')
                })

            val_mov = round(tot_compra, 2)
            lineas_propuestas.append({
                'cuenta_id': pm_row['cuenta_pago_id'] if pm_row else 126,
                'cuenta_codigo': pm_row['cuenta_codigo'] if pm_row else '110505',
                'cuenta_nombre': pm_row['cuenta_nombre'] if pm_row else 'Caja general',
                'concepto': f"{pm_row['cuenta_nombre'] if pm_row else 'Caja general'} - Factura Proveedor #{doc_str}",
                'tipo': 'credito',
                'monto': round(tot_compra, 2),
                'producto_id': None,
                'producto_padre_id': None,
                'tercero_id': km.get('proveedor_id')
            })

        elif es_venta:
            if km['tipo'] == 'entrada':
                # Devolución / Reingreso de venta: Débito a Inventario, Crédito a Costo de Ventas
                lineas_propuestas.append({
                    'cuenta_id': grp_prod['cuenta_inve_id'],
                    'cuenta_codigo': grp_prod['cod_inve'] or '140505',
                    'cuenta_nombre': grp_prod['nom_inve'] or 'Inventario',
                    'concepto': f"Reingreso inventario (Devolución): {prod['nombre']}",
                    'tipo': 'debito',
                    'monto': val_mov,
                    'producto_id': producto_id,
                    'producto_padre_id': None
                })
                lineas_propuestas.append({
                    'cuenta_id': grp_prod['cuenta_cos_id'],
                    'cuenta_codigo': grp_prod['cod_cos'] or '614005',
                    'cuenta_nombre': grp_prod['nom_cos'] or 'Costo de Ventas',
                    'concepto': f"Costo devuelto venta: {prod['nombre']} x{float(km['cantidad']):.2f}",
                    'tipo': 'credito',
                    'monto': val_mov,
                    'producto_id': producto_id,
                    'producto_padre_id': None
                })
            else:
                lineas_propuestas.append({
                    'cuenta_id': grp_prod['cuenta_cos_id'],
                    'cuenta_codigo': grp_prod['cod_cos'] or '614005',
                    'cuenta_nombre': grp_prod['nom_cos'] or 'Costo de Ventas',
                    'concepto': f"Costo de venta: {prod['nombre']} x{float(km['cantidad']):.2f}",
                    'tipo': 'debito',
                    'monto': val_mov,
                    'producto_id': producto_id,
                    'producto_padre_id': None
                })
                lineas_propuestas.append({
                    'cuenta_id': grp_prod['cuenta_inve_id'],
                    'cuenta_codigo': grp_prod['cod_inve'] or '140505',
                    'cuenta_nombre': grp_prod['nom_inve'] or 'Inventario',
                    'concepto': f"Salida inventario: {prod['nombre']}",
                    'tipo': 'credito',
                    'monto': val_mov,
                    'producto_id': producto_id,
                    'producto_padre_id': None
                })

        else: # Ajuste u otro
            if km['tipo'] == 'entrada':
                lineas_propuestas.append({
                    'cuenta_id': grp_prod['cuenta_inve_id'],
                    'cuenta_codigo': grp_prod['cod_inve'] or '140505',
                    'cuenta_nombre': grp_prod['nom_inve'] or 'Inventario',
                    'concepto': f"Ajuste entrada (+): {prod['nombre']}",
                    'tipo': 'debito',
                    'monto': val_mov,
                    'producto_id': producto_id,
                    'producto_padre_id': None
                })
                lineas_propuestas.append({
                    'cuenta_id': grp_prod['cuenta_ajuste_favor_id'] or grp_prod['cuenta_cos_id'],
                    'cuenta_codigo': grp_prod['cod_aj_fav'] or grp_prod['cod_cos'] or '414101',
                    'cuenta_nombre': grp_prod['nom_aj_fav'] or 'Ajuste de inventario sobrante',
                    'concepto': f"Contrapartida ajuste (+): {prod['nombre']}",
                    'tipo': 'credito',
                    'monto': val_mov,
                    'producto_id': producto_id,
                    'producto_padre_id': None
                })
            else:
                lineas_propuestas.append({
                    'cuenta_id': grp_prod['cuenta_ajuste_contra_id'] or grp_prod['cuenta_cos_id'],
                    'cuenta_codigo': grp_prod['cod_aj_con'] or grp_prod['cod_cos'] or '614101',
                    'cuenta_nombre': grp_prod['nom_aj_con'] or 'Ajuste de inventario faltante',
                    'concepto': f"Contrapartida ajuste (-): {prod['nombre']}",
                    'tipo': 'debito',
                    'monto': val_mov,
                    'producto_id': producto_id,
                    'producto_padre_id': None
                })
                lineas_propuestas.append({
                    'cuenta_id': grp_prod['cuenta_inve_id'],
                    'cuenta_codigo': grp_prod['cod_inve'] or '140505',
                    'cuenta_nombre': grp_prod['nom_inve'] or 'Inventario',
                    'concepto': f"Ajuste salida (-): {prod['nombre']}",
                    'tipo': 'credito',
                    'monto': val_mov,
                    'producto_id': producto_id,
                    'producto_padre_id': None
                })

        total_debito = sum(l['monto'] for l in lineas_propuestas if l['tipo'] == 'debito')
        total_credito = sum(l['monto'] for l in lineas_propuestas if l['tipo'] == 'credito')

        if request.method == 'GET':
            return jsonify({
                'ok': True,
                'producto': {'id': prod['id'], 'nombre': prod['nombre'], 'categoria': prod['categoria']},
                'documento': {
                    'numero': doc_str,
                    'tipo_nombre': km.get('tipo_documento') or ('Reporte de Producción' if es_produccion else 'Documento'),
                    'tipo_id': km.get('tipo_documento_id'),
                    'tipo_comprobante': tipo_comprobante,
                    'fecha_original': fecha_original,
                    'fecha_hoy': fecha_hoy,
                    'valor_total': val_mov
                },
                'lineas': lineas_propuestas,
                'total_debito': round(total_debito, 2),
                'total_credito': round(total_credito, 2),
                'cuadrado': abs(total_debito - total_credito) < 0.01
            })

        # POST: Crear comprobante virtual y asientos directos en movimientos_contables
        fecha_asiento = str(fecha_seleccionada or fecha_original).strip()
        if not fecha_asiento:
            fecha_asiento = fecha_original

        desc_comp = f"Generación asiento auditoría: Doc #{doc_str} - {prod['nombre']}"
        comprobante_id = conn.execute("SELECT nextval('seq_comprobante_id')").fetchone()[0]

        tipo_doc_final_id = km.get('tipo_documento_id')
        tipo_doc_final_str = km.get('tipo_documento') or tipo_comprobante
        tercero_id_doc = km.get('proveedor_id') or None

        # Verificar si ya existen movimientos_contables huérfanos o desvinculados para este documento
        # (ej. creados sin cuenta_id o sin fecha al restaurar backups o en versiones anteriores)
        movs_desvinculados = conn.execute("""
            SELECT id, tipo, monto, cuenta, concepto, producto_id, producto_padre_id, tercero_id
            FROM movimientos_contables
            WHERE negocio_id = %s 
              AND (numero_documento = %s OR numero_documento = %s)
              AND (UPPER(tipo_documento) = %s OR UPPER(tipo_documento) = 'PRODUCCION' OR UPPER(tipo_documento) = 'REPORTE DE PRODUCCION')
              AND (cuenta_id IS NULL OR fecha IS NULL)
        """, (negocio_id, doc_str, normalizar_numero(doc_str), str(tipo_doc_final_str).upper())).fetchall()

        if movs_desvinculados and len(movs_desvinculados) > 0:
            # Reutilizar y enriquecer los movimientos existentes para vincularlos y no duplicar
            ids_usados = set()
            for lp in lineas_propuestas:
                match_id = None
                for md in movs_desvinculados:
                    if md['id'] in ids_usados:
                        continue
                    if md['tipo'] == lp['tipo'] and abs(float(md['monto']) - float(lp['monto'])) < 0.05:
                        match_id = md['id']
                        break
                if match_id:
                    ids_usados.add(match_id)
                    conn.execute("""
                        UPDATE movimientos_contables
                        SET comprobante_id = %s,
                            cuenta_id = %s,
                            cuenta = %s,
                            tipo_documento_id = %s,
                            fecha = %s,
                            producto_id = COALESCE(producto_id, %s),
                            producto_padre_id = COALESCE(producto_padre_id, %s),
                            tipo_documento = %s,
                            origen_tipo = COALESCE(origen_tipo, %s),
                            origen_id = COALESCE(origen_id, %s),
                            tercero_id = COALESCE(tercero_id, %s)
                        WHERE id = %s
                    """, (
                        comprobante_id, lp['cuenta_id'], lp['cuenta_codigo'],
                        tipo_doc_final_id, fecha_asiento, lp['producto_id'],
                        lp['producto_padre_id'], tipo_doc_final_str,
                        km.get('referencia_tipo') or 'auditoria_reparacion',
                        str(km.get('referencia_id') or km['id']),
                        tercero_id_doc, match_id
                    ))
                else:
                    conn.execute("""
                        INSERT INTO movimientos_contables (
                            negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto,
                            registrado_por, producto_id, producto_padre_id, tipo_documento_id,
                            numero_documento, fecha, tipo_documento, origen_tipo, origen_id,
                            descripcion_general, tercero_id
                        ) VALUES (
                            %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s,
                            %s, %s, %s, %s, %s,
                            %s, %s
                        )
                    """, (
                        negocio_id, comprobante_id, lp['cuenta_id'], lp['cuenta_codigo'], lp['concepto'],
                        lp['tipo'], lp['monto'], session.get('usuario_id'), lp['producto_id'],
                        lp['producto_padre_id'], tipo_doc_final_id, doc_str, fecha_asiento,
                        tipo_doc_final_str, km.get('referencia_tipo') or 'auditoria_reparacion',
                        str(km.get('referencia_id') or km['id']), desc_comp, lp.get('tercero_id') or tercero_id_doc
                    ))
        else:
            for lp in lineas_propuestas:
                conn.execute("""
                    INSERT INTO movimientos_contables (
                        negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto,
                        registrado_por, producto_id, producto_padre_id, tipo_documento_id,
                        numero_documento, fecha, tipo_documento, origen_tipo, origen_id,
                        descripcion_general, tercero_id
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s,
                        %s, %s, %s, %s, %s,
                        %s, %s
                    )
                """, (
                    negocio_id, comprobante_id, lp['cuenta_id'], lp['cuenta_codigo'], lp['concepto'],
                    lp['tipo'], lp['monto'], session.get('usuario_id'), lp['producto_id'],
                    lp['producto_padre_id'], tipo_doc_final_id, doc_str, fecha_asiento,
                    tipo_doc_final_str, km.get('referencia_tipo') or 'auditoria_reparacion',
                    str(km.get('referencia_id') or km['id']), desc_comp, lp.get('tercero_id') or tercero_id_doc
                ))

        conn.commit()

        return jsonify({
            'ok': True,
            'comprobante_id': comprobante_id,
            'numero_comprobante': str(comprobante_id),
            'fecha_aplicada': fecha_asiento,
            'mensaje': f'Asiento contable #{comprobante_id} generado exitosamente con {len(lineas_propuestas)} líneas.'
        })

    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/auditoria-productos/<int:producto_id>/reparar-valores', methods=['GET', 'POST'])
def api_auditoria_reparar_valores(negocio_id, producto_id):
    """FASE 2: GET=Previsualizar reparación de tabla saldos y asientos contables. POST=Ejecutar la reparación."""
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error

        prod = conn.execute("SELECT id, nombre, costo FROM productos WHERE id = %s AND negocio_id = %s", (producto_id, negocio_id)).fetchone()
        if not prod:
            return jsonify({'ok': False, 'error': 'Producto no encontrado'}), 404

        k_row = conn.execute("""
            SELECT SUM(CASE WHEN tipo = 'entrada' THEN cantidad ELSE -cantidad END) as stock_real,
                   SUM(CASE WHEN tipo = 'entrada' THEN COALESCE(valor_total, cantidad * costo_und, 0)
                            ELSE -COALESCE(valor_total, cantidad * costo_und, 0) END) as neto_real
            FROM movimientos_inventario
            WHERE negocio_id = %s AND producto_id = %s
        """, (negocio_id, producto_id)).fetchone()

        stock_real = float(k_row['stock_real'] or 0)
        neto_real = float(k_row['neto_real'] or 0)

        last_mov = conn.execute("""
            SELECT costo_und FROM movimientos_inventario
            WHERE negocio_id = %s AND producto_id = %s AND costo_und > 0
            ORDER BY COALESCE(documento_fecha, created_at::date) DESC, id DESC
            LIMIT 1
        """, (negocio_id, producto_id)).fetchone()
        costo_real = float(last_mov['costo_und']) if last_mov else float(prod['costo'] or 0)
        val_existencia_real = round(stock_real * costo_real, 2) if stock_real > 0 else 0.0

        saldo_existente = conn.execute("""
            SELECT id, stock, costo_und, valor_existencia
            FROM saldos_inventario
            WHERE negocio_id = %s AND producto_id = %s AND bodega = 1
        """, (negocio_id, producto_id)).fetchone()

        stock_actual = float(saldo_existente['stock'] or 0) if saldo_existente else 0.0
        costo_actual = float(saldo_existente['costo_und'] or prod['costo'] or 0) if saldo_existente else float(prod['costo'] or 0)
        valor_actual = float(saldo_existente['valor_existencia'] or 0) if saldo_existente else 0.0

        # 1. Traer movimientos de Kardex para este producto (entradas y salidas con documento_numero)
        kmovs = conn.execute("""
            SELECT id, tipo, motivo, cantidad, costo_und, COALESCE(valor_total, cantidad * costo_und, 0) as valor_total,
                   documento_numero, tipo_documento, tipo_documento_id, producto_padre_id,
                   COALESCE(documento_fecha, created_at::date) as fecha
            FROM movimientos_inventario
            WHERE negocio_id = %s AND producto_id = %s AND documento_numero IS NOT NULL
            ORDER BY COALESCE(documento_fecha, created_at::date) ASC, id ASC
        """, (negocio_id, producto_id)).fetchall()

        # 2. Traer movimientos contables asociados a la cuenta 14* para este producto
        cmovs = conn.execute("""
            SELECT mc.id, mc.comprobante_id, mc.tipo, mc.monto, mc.numero_documento, mc.tipo_documento, mc.tipo_documento_id,
                   COALESCE(mc.fecha, mc.created_at::date) as fecha, mc.concepto, cp.codigo as cuenta_codigo,
                   mc.cuenta_id, mc.producto_padre_id, mc.tercero_id
            FROM movimientos_contables mc
            JOIN cuentas_puc cp ON cp.id = mc.cuenta_id
            WHERE mc.negocio_id = %s AND (cp.codigo LIKE '14%%' OR mc.cuenta LIKE '14%%') AND mc.producto_id = %s
            ORDER BY COALESCE(mc.fecha, mc.created_at::date) ASC, mc.id ASC
        """, (negocio_id, producto_id)).fetchall()

        td_rows = conn.execute("""
            SELECT id, codigo, nombre FROM tipos_documento_negocio WHERE negocio_id = %s
        """, (negocio_id,)).fetchall()
        td_por_id = {r['id']: r['nombre'] for r in td_rows}
        td_por_cod = {r['codigo'].upper(): r['nombre'] for r in td_rows if r['codigo']}

        def _resolver_td_nombre(tipo_id, tipo_str):
            if tipo_id and tipo_id in td_por_id:
                return td_por_id[tipo_id]
            if tipo_str:
                s = str(tipo_str).strip().upper()
                if s in td_por_cod:
                    return td_por_cod[s]
                try:
                    tid = int(s)
                    if tid in td_por_id:
                        return td_por_id[tid]
                except ValueError:
                    pass
                return tipo_str
            return 'Documento'

        def _norm_tipo(t_id, t_str):
            res = _resolver_td_nombre(t_id, t_str)
            s = str(res or t_str or '').strip().upper()
            if 'AJUST' in s:
                return 'AJUSTE'
            if 'PROD' in s:
                return 'PRODUCCION'
            if 'VENT' in s or 'FAC' in s:
                return 'VENTA'
            if 'COMP' in s:
                return 'COMPRA'
            if 'TRAS' in s:
                return 'TRASLADO'
            return s or 'DOC'

        # Agrupar Kardex y Contabilidad por clave de documento unificada
        docs_k = {}
        for k in kmovs:
            t_norm = _norm_tipo(k.get('tipo_documento_id'), k.get('tipo_documento'))
            num_norm = normalizar_numero(k['documento_numero']) or f"k_{k['id']}"
            key = f"{t_norm}__{num_norm}"
            docs_k.setdefault(key, []).append(k)

        docs_c = {}
        for c in cmovs:
            t_norm = _norm_tipo(c.get('tipo_documento_id'), c.get('tipo_documento'))
            num_norm = normalizar_numero(c['numero_documento']) or f"c_{c['id']}"
            key = f"{t_norm}__{num_norm}"
            docs_c.setdefault(key, []).append(c)

        todos_docs = list(dict.fromkeys(list(docs_k.keys()) + list(docs_c.keys())))

        asientos_a_modificar = []
        asientos_a_insertar = []

        for key in todos_docs:
            k_items = docs_k.get(key, [])
            c_items = docs_c.get(key, [])

            if not k_items:
                continue

            c_disponibles = list(c_items)
            c_usados = set()

            for k in k_items:
                val_k = round(float(k['valor_total']), 2)
                padre_k = k.get('producto_padre_id')
                tipo_esperado = 'credito' if k['tipo'] == 'salida' else 'debito'

                match_c = None

                # Prioridad 1: Coincidencia exacta por producto_padre_id
                if padre_k:
                    for c in c_disponibles:
                        if c['id'] not in c_usados and c.get('producto_padre_id') == padre_k:
                            match_c = c
                            break

                # Prioridad 2: Coincidencia por monto exacto y mismo tipo
                if not match_c:
                    for c in c_disponibles:
                        if c['id'] not in c_usados and abs(float(c['monto']) - val_k) < 0.01:
                            if str(c['tipo']).lower() in (tipo_esperado, tipo_esperado[0]):
                                match_c = c
                                break

                # Prioridad 3: Primer asiento disponible del mismo tipo (debito/credito)
                if not match_c:
                    for c in c_disponibles:
                        if c['id'] not in c_usados and str(c['tipo']).lower() in (tipo_esperado, tipo_esperado[0]):
                            match_c = c
                            break

                # Prioridad 4: Cualquier asiento disponible en este documento
                if not match_c and len(c_disponibles) > len(c_usados):
                    for c in c_disponibles:
                        if c['id'] not in c_usados:
                            match_c = c
                            break

                if match_c:
                    c_usados.add(match_c['id'])
                    monto_c = round(float(match_c['monto']), 2)
                    dif = round(monto_c - val_k, 2)
                    cambio_monto = abs(dif) >= 0.01
                    cambio_padre = bool(padre_k and match_c.get('producto_padre_id') != padre_k)

                    if cambio_monto or cambio_padre:
                        es_ajuste = (
                            'ajust' in str(k.get('tipo_documento') or '').lower() or
                            'ajust' in str(match_c.get('tipo_documento') or '').lower() or
                            'ajust' in str(match_c.get('concepto') or '').lower()
                        )
                        asientos_a_modificar.append({
                            'asiento_id': match_c['id'],
                            'comprobante_id': match_c['comprobante_id'],
                            'documento': match_c['numero_documento'] or k['documento_numero'],
                            'tipo_documento_nombre': _resolver_td_nombre(match_c['tipo_documento_id'], match_c['tipo_documento']),
                            'concepto': match_c['concepto'],
                            'cuenta': match_c['cuenta_codigo'],
                            'fecha': str(match_c['fecha']) if match_c['fecha'] else None,
                            'monto_actual': monto_c,
                            'monto_nuevo': val_k,
                            'diferencia': dif,
                            'padre_id_nuevo': padre_k,
                            'es_ajuste': es_ajuste
                        })
                else:
                    # Falta asiento contable para esta línea de Kardex
                    primer_c = c_items[0] if c_items else None
                    cid = primer_c['comprobante_id'] if primer_c else None
                    cta_id = primer_c['cuenta_id'] if primer_c else None
                    cta_cod = primer_c['cuenta_codigo'] if primer_c else '140505'
                    
                    asientos_a_insertar.append({
                        'kardex_id': k['id'],
                        'comprobante_id': cid,
                        'cuenta_id': cta_id,
                        'cuenta_codigo': cta_cod,
                        'documento': k['documento_numero'],
                        'tipo_documento': k['tipo_documento'],
                        'tipo_documento_id': k.get('tipo_documento_id'),
                        'monto': val_k,
                        'producto_padre_id': padre_k,
                        'tipo_mov': tipo_esperado,
                        'fecha': str(k['fecha']),
                        'concepto': f"Baja Inv: {prod['nombre']}" if tipo_esperado == 'credito' else f"Inv: {prod['nombre']}"
                    })

        requiere_actualizacion_tabla = (
            abs(stock_actual - stock_real) >= 0.001 or
            abs(valor_actual - val_existencia_real) >= 0.01 or
            not saldo_existente
        )

        # Si la petición es solo GET (Previsualización antes de reparar)
        if request.method == 'GET':
            items_visuales = list(asientos_a_modificar)
            for ins in asientos_a_insertar:
                items_visuales.append({
                    'asiento_id': 'Nuevo',
                    'comprobante_id': ins.get('comprobante_id'),
                    'documento': ins['documento'],
                    'tipo_documento_nombre': _resolver_td_nombre(ins.get('tipo_documento_id'), ins.get('tipo_documento')),
                    'concepto': f"{ins['concepto']} (Línea Faltante)",
                    'cuenta': ins['cuenta_codigo'],
                    'fecha': ins['fecha'],
                    'monto_actual': 0.0,
                    'monto_nuevo': ins['monto'],
                    'diferencia': -ins['monto']
                })

            return jsonify({
                'ok': True,
                'producto': {'id': prod['id'], 'nombre': prod['nombre']},
                'tabla_resumen': {
                    'stock_actual': stock_actual,
                    'stock_nuevo': stock_real,
                    'costo_actual': costo_actual,
                    'costo_nuevo': costo_real,
                    'valor_actual': valor_actual,
                    'valor_nuevo': val_existencia_real,
                    'requiere_actualizacion': requiere_actualizacion_tabla
                },
                'asientos_a_modificar': items_visuales,
                'total_asientos': len(items_visuales)
            })

        # Si es POST -> Ejecutar la sincronización y reparación
        if saldo_existente:
            conn.execute("""
                UPDATE saldos_inventario
                SET stock = %s, costo_und = %s, valor_existencia = %s, updated_at = NOW()
                WHERE id = %s
            """, (stock_real, costo_real, val_existencia_real, saldo_existente['id']))
        else:
            conn.execute("""
                INSERT INTO saldos_inventario (negocio_id, producto_id, bodega, stock, costo_und, valor_existencia)
                VALUES (%s, %s, 1, %s, %s, %s)
            """, (negocio_id, producto_id, stock_real, costo_real, val_existencia_real))

        asientos_modificados = 0
        for item_mod in asientos_a_modificar:
            aid = item_mod['asiento_id']
            val_nuevo = item_mod['monto_nuevo']
            cid = item_mod['comprobante_id']
            padre_id = item_mod.get('padre_id_nuevo')
            es_ajuste = item_mod.get('es_ajuste')

            conn.execute("""
                UPDATE movimientos_contables
                SET monto = %s,
                    producto_padre_id = COALESCE(%s, producto_padre_id)
                WHERE id = %s
            """, (val_nuevo, padre_id, aid))
            asientos_modificados += 1

            # Si es ajuste de inventario, actualizar la contrapartida en el mismo comprobante
            if es_ajuste and cid:
                conn.execute("""
                    UPDATE movimientos_contables mc
                    SET monto = %s
                    FROM cuentas_puc cp
                    WHERE cp.id = mc.cuenta_id AND mc.comprobante_id = %s
                      AND mc.id != %s
                      AND (cp.codigo LIKE '61%%' OR cp.codigo LIKE '71%%' OR cp.codigo LIKE '41%%' OR cp.codigo LIKE '14%%')
                """, (val_nuevo, cid, aid))

        # Insertar asientos faltantes si los hubiere
        for ins in asientos_a_insertar:
            cid = ins.get('comprobante_id')
            if not cid:
                cid = conn.execute("SELECT nextval('seq_comprobante_id')").fetchone()[0]
            cta_id = ins.get('cuenta_id')
            if not cta_id:
                cta_row = conn.execute("SELECT id FROM cuentas_puc WHERE negocio_id = %s AND codigo = %s", (negocio_id, ins['cuenta_codigo'])).fetchone()
                cta_id = cta_row['id'] if cta_row else None

            conn.execute("""
                INSERT INTO movimientos_contables (
                    negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto,
                    producto_id, producto_padre_id, tipo_documento_id, numero_documento,
                    fecha, tipo_documento, origen_tipo, origen_id, registrado_por
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, 'auditoria_reparacion', %s, %s
                )
            """, (
                negocio_id, cid, cta_id, ins['cuenta_codigo'], ins['concepto'],
                ins['tipo_mov'], ins['monto'], producto_id, ins.get('producto_padre_id'),
                ins.get('tipo_documento_id'), str(ins['documento']), ins['fecha'],
                ins.get('tipo_documento') or 'Documento', str(ins['kardex_id']),
                session.get('usuario_id') or 1
            ))
            asientos_modificados += 1

        conn.commit()

        return jsonify({
            'ok': True,
            'mensaje': f'Tabla resumen sincronizada (Stock: {stock_real}, Costo: {costo_real}) y {asientos_modificados} asiento(s) contable(s) corregido(s).',
            'stock_reparado': stock_real,
            'costo_reparado': costo_real,
            'valor_reparado': val_existencia_real,
            'asientos_modificados': asientos_modificados,
            'asientos_detalle': asientos_a_modificar
        })
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


# ── CENTROS DE UTILIDAD, DISPOSITIVOS Y TRASLADOS ────────────────────────────

def _tercero_sesion_centros(conn, ses=None):
    """Id de persona (tercero) de la sesión para llaves de centros.

    Reusa el criterio central: chat_tercero_id manda; si falta y
    usuario_id es un tercero válido (magic-link/PIN), vale ese.
    """
    if ses is None:
        ses = session
    try:
        from .core import _tercero_de_sesion
        return _tercero_de_sesion(conn, ses)
    except Exception:
        try:
            return ses.get('chat_tercero_id')
        except Exception:
            return None


def _asegurar_acceso_centros(conn):
    from app.asegurar import asegurar_una_vez
    return asegurar_una_vez('inventarios.acceso_centros', lambda: _asegurar_acceso_centros_impl(conn))


def _asegurar_acceso_centros_impl(conn):
    """Molde bueno: acceso a centros por (tercero_id, negocio_id).

    La tabla nació con usuario_id pelado (ambiguo: fila de usuarios o id
    de tercero) y sin negocio. Se agregan las llaves nuevas y se rellenan
    con lo existente; usuario_id se conserva por compatibilidad.
    Idempotente: segura para correr en cada petición que toca centros.
    """
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS usuarios_centros_utilidad (
            id SERIAL PRIMARY KEY,
            usuario_id INTEGER,
            centro_utilidad_id INTEGER NOT NULL,
            rol_en_centro VARCHAR(50) DEFAULT 'operador',
            es_predeterminado BOOLEAN DEFAULT FALSE,
            tercero_id INTEGER,
            negocio_id INTEGER
        )""")
        conn.execute("ALTER TABLE usuarios_centros_utilidad ADD COLUMN IF NOT EXISTS tercero_id INTEGER")
        conn.execute("ALTER TABLE usuarios_centros_utilidad ADD COLUMN IF NOT EXISTS negocio_id INTEGER")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ucu_tercero_negocio ON usuarios_centros_utilidad (tercero_id, negocio_id)")
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        return
    try:
        conn.execute("""
            UPDATE usuarios_centros_utilidad u SET negocio_id = c.negocio_id
            FROM centros_utilidad c
            WHERE u.centro_utilidad_id = c.id AND u.negocio_id IS NULL
        """)
        conn.execute("""
            UPDATE usuarios_centros_utilidad u SET tercero_id = u.usuario_id
            WHERE u.tercero_id IS NULL AND u.usuario_id IS NOT NULL
              AND EXISTS (SELECT 1 FROM terceros t WHERE t.id = u.usuario_id)
        """)
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass


@bp.route('/api/centros_utilidad/<int:negocio_id>', methods=['GET'])
def api_listar_centros_utilidad(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error

        usuario_id = session.get('usuario_id')
        es_admin = _puede_gestionar_negocio(_contexto)
        _asegurar_acceso_centros(conn)
        tercero_id = _tercero_sesion_centros(conn)

        centros_db = conn.execute("""
            SELECT id, codigo, nombre, tipo, direccion, telefono, imagen_url, color_badge, activo, telegram_chat_id,
                   COALESCE(imprimir_tipo_entrega, TRUE) AS imprimir_tipo_entrega
            FROM centros_utilidad
            WHERE negocio_id = %s AND activo = TRUE
            ORDER BY id ASC
        """, (negocio_id,)).fetchall()

        if not centros_db:
            conn.execute("""
                INSERT INTO centros_utilidad (id, negocio_id, codigo, nombre, tipo, color_badge)
                VALUES (1, %s, 'CENTRO-01', 'Principal / Bodega 1', 'local', '#0284c7')
                ON CONFLICT (id) DO NOTHING
            """, (negocio_id,))
            conn.commit()
            centros_db = conn.execute("""
                SELECT id, codigo, nombre, tipo, direccion, telefono, imagen_url, color_badge, activo, telegram_chat_id
                FROM centros_utilidad
                WHERE negocio_id = %s AND activo = TRUE
                ORDER BY id ASC
            """, (negocio_id,)).fetchall()

        permisos_rows = conn.execute("""
            SELECT centro_utilidad_id, es_predeterminado, rol_en_centro
            FROM usuarios_centros_utilidad u
            JOIN centros_utilidad c ON c.id = u.centro_utilidad_id
            WHERE c.negocio_id = %s
              AND (u.tercero_id = %s OR (u.tercero_id IS NULL AND u.usuario_id = %s))
        """, (negocio_id, tercero_id, usuario_id)).fetchall()
        permisos_map = {r['centro_utilidad_id']: r for r in permisos_rows}

        centro_sesion_id = session.get('centro_utilidad_id')
        centros_res = []
        centro_activo = None

        for c in centros_db:
            cid = c['id']
            autorizado = es_admin or (cid in permisos_map)
            item = dict(c)
            item['autorizado'] = autorizado
            item['es_predeterminado'] = permisos_map.get(cid, {}).get('es_predeterminado', False) if not es_admin else (cid == (centro_sesion_id or 1))
            item['es_activo'] = (str(cid) == str(centro_sesion_id)) if centro_sesion_id else item['es_predeterminado']
            if item['es_activo']:
                centro_activo = item
            centros_res.append(item)

        if not centro_activo and centros_res:
            for item in centros_res:
                if item['autorizado']:
                    item['es_activo'] = True
                    centro_activo = item
                    break

        if centro_activo:
            session['centro_utilidad_id'] = centro_activo['id']
            session['centro_utilidad_nombre'] = centro_activo['nombre']
            session['centro_utilidad_codigo'] = centro_activo['codigo']
            session['centro_utilidad_color'] = centro_activo.get('color_badge', '#0284c7')

        max_centros = _get_max_centros_negocio(conn, negocio_id)
        return jsonify({
            'ok': True,
            'centros': centros_res,
            'centro_activo': centro_activo,
            'es_multisede': len([c for c in centros_res if c['autorizado']]) > 1,
            'max_centros_utilidad': max_centros,
            'total_centros': len(centros_db),
            'puede_crear': len(centros_db) < max_centros
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/contexto/cambiar_centro', methods=['POST'])
def api_cambiar_centro_utilidad():
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    negocio_id = data.get('negocio_id')
    nuevo_id = data.get('centro_utilidad_id')

    if not negocio_id:
        return jsonify({'ok': False, 'error': 'negocio_id requerido'}), 400

    conn = get_db_connection()
    try:
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error

        usuario_id = session.get('usuario_id')
        es_admin = _puede_gestionar_negocio(_contexto)
        _asegurar_acceso_centros(conn)
        tercero_id = _tercero_sesion_centros(conn)

        if str(nuevo_id).lower() == 'consolidado':
            if not es_admin:
                return jsonify({'ok': False, 'error': 'Solo administradores pueden ver consolidado'}), 403
            session['centro_utilidad_id'] = 'consolidado'
            session['centro_utilidad_nombre'] = 'Vista Consolidada'
            session['centro_utilidad_codigo'] = 'TODAS'
            session['centro_utilidad_color'] = '#6366f1'
            return jsonify({
                'ok': True,
                'centro': {
                    'id': 'consolidado',
                    'codigo': 'TODAS',
                    'nombre': 'Vista Consolidada',
                    'color_badge': '#6366f1'
                }
            })

        centro = conn.execute("""
            SELECT id, codigo, nombre, tipo, color_badge, imagen_url
            FROM centros_utilidad
            WHERE id = %s AND negocio_id = %s AND activo = TRUE
        """, (nuevo_id, negocio_id)).fetchone()

        if not centro:
            return jsonify({'ok': False, 'error': 'Centro de utilidad no encontrado'}), 404

        if not es_admin:
            tiene_permiso = conn.execute("""
                SELECT 1 FROM usuarios_centros_utilidad u
                JOIN centros_utilidad c ON c.id = u.centro_utilidad_id
                WHERE u.centro_utilidad_id = %s AND c.negocio_id = %s
                  AND (u.tercero_id = %s OR (u.tercero_id IS NULL AND u.usuario_id = %s))
            """, (nuevo_id, negocio_id, tercero_id, usuario_id)).fetchone()
            if not tiene_permiso:
                return jsonify({'ok': False, 'error': 'No tiene permiso para este centro'}), 403

        session['centro_utilidad_id'] = centro['id']
        session['centro_utilidad_nombre'] = centro['nombre']
        session['centro_utilidad_codigo'] = centro['codigo']
        session['centro_utilidad_color'] = centro['color_badge']

        return jsonify({
            'ok': True,
            'centro': dict(centro)
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/centros_utilidad/<int:centro_id>/editar', methods=['POST'])
def api_editar_centro_utilidad(centro_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    negocio_id = data.get('negocio_id')
    nombre = (data.get('nombre') or '').strip()
    codigo = (data.get('codigo') or '').strip().upper()
    tipo = (data.get('tipo') or 'local').strip().lower()
    color_badge = (data.get('color_badge') or '').strip()
    telegram_chat_id = (data.get('telegram_chat_id') or '').strip() or None
    telefono = (data.get('telefono') or '').strip() or None
    direccion = (data.get('direccion') or '').strip() or None

    if not negocio_id or not nombre or not codigo:
        return jsonify({'ok': False, 'error': 'Nombre y código son obligatorios'}), 400

    conn = get_db_connection()
    try:
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        if not _puede_gestionar_negocio(_contexto):
            return jsonify({'ok': False, 'error': 'Solo administradores pueden editar centros de utilidad'}), 403

        duplicado = conn.execute("""
            SELECT id FROM centros_utilidad
            WHERE negocio_id = %s AND UPPER(codigo) = %s AND id != %s
        """, (negocio_id, codigo, centro_id)).fetchone()
        if duplicado:
            return jsonify({'ok': False, 'error': f'El código "{codigo}" ya está en uso por otro centro'}), 400

        conn.execute("""
            UPDATE centros_utilidad
            SET nombre = %s,
                codigo = %s,
                tipo = %s,
                telefono = %s,
                direccion = %s,
                color_badge = COALESCE(NULLIF(%s, ''), color_badge),
                telegram_chat_id = %s
            WHERE id = %s AND negocio_id = %s
        """, (nombre, codigo, tipo, telefono, direccion, color_badge, telegram_chat_id, centro_id, negocio_id))
        conn.commit()

        if str(session.get('centro_utilidad_id')) == str(centro_id):
            session['centro_utilidad_nombre'] = nombre
            session['centro_utilidad_codigo'] = codigo
            if color_badge:
                session['centro_utilidad_color'] = color_badge

        return jsonify({
            'ok': True,
            'mensaje': f'Centro de utilidad "{nombre}" actualizado exitosamente.',
            'centro': {
                'id': centro_id,
                'nombre': nombre,
                'codigo': codigo,
                'tipo': tipo,
                'telefono': telefono,
                'direccion': direccion,
                'color_badge': color_badge,
                'telegram_chat_id': telegram_chat_id
            }
        })
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()



@bp.route('/api/centros_utilidad/crear', methods=['POST'])
def api_crear_centro_utilidad():
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    negocio_id = data.get('negocio_id')
    nombre = (data.get('nombre') or '').strip()
    codigo = (data.get('codigo') or '').strip().upper()
    tipo = (data.get('tipo') or 'local').strip().lower()
    telefono = (data.get('telefono') or '').strip() or None
    direccion = (data.get('direccion') or '').strip() or None
    color_badge = (data.get('color_badge') or '#0284c7').strip()
    telegram_chat_id = (data.get('telegram_chat_id') or '').strip() or None

    if not negocio_id or not nombre:
        return jsonify({'ok': False, 'error': 'El nombre del centro de utilidad es obligatorio'}), 400

    conn = get_db_connection()
    try:
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        if not _puede_gestionar_negocio(_contexto):
            return jsonify({'ok': False, 'error': 'Solo administradores pueden crear centros de utilidad'}), 403

        # Validar cupo
        max_centros = _get_max_centros_negocio(conn, negocio_id)
        conteo = conn.execute(
            "SELECT COUNT(*) as total FROM centros_utilidad WHERE negocio_id = %s AND activo = TRUE",
            (negocio_id,)
        ).fetchone()['total']

        if conteo >= max_centros:
            return jsonify({
                'ok': False,
                'error': f'Límite alcanzado: Tienes {conteo} de {max_centros} centro(s) permitidos. Solicita a administración ampliar tu cupo.'
            }), 400

        # Si no se pasó código, autogenerar
        if not codigo:
            prefijo = "MOV" if tipo == 'movil' else "SEDE"
            codigo = f"{prefijo}-{conteo + 1:02d}"

        # Validar unicidad de código dentro del negocio
        duplicado = conn.execute("""
            SELECT id FROM centros_utilidad
            WHERE negocio_id = %s AND UPPER(codigo) = %s AND activo = TRUE
        """, (negocio_id, codigo)).fetchone()
        if duplicado:
            return jsonify({'ok': False, 'error': f'El código "{codigo}" ya está registrado para este negocio'}), 400

        # Sincronizar secuencia antes de insertar
        conn.execute("SELECT setval('centros_utilidad_id_seq', (SELECT COALESCE(MAX(id), 1) FROM centros_utilidad))")

        nuevo = conn.execute("""
            INSERT INTO centros_utilidad (negocio_id, codigo, nombre, tipo, telefono, direccion, color_badge, telegram_chat_id, activo)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, TRUE)
            RETURNING id, codigo, nombre, tipo, telefono, direccion, color_badge
        """, (negocio_id, codigo, nombre, tipo, telefono, direccion, color_badge, telegram_chat_id)).fetchone()

        # Asignar permiso al creador (molde bueno: tercero+negocio; usuario_id se conserva)
        _asegurar_acceso_centros(conn)
        u_id = session.get('usuario_id')
        if u_id and nuevo:
            t_id = _tercero_sesion_centros(conn)
            conn.execute("""
                INSERT INTO usuarios_centros_utilidad (usuario_id, tercero_id, negocio_id, centro_utilidad_id, rol_en_centro, es_predeterminado)
                VALUES (%s, %s, %s, %s, 'administrador', FALSE)
            """, (u_id, t_id, negocio_id, nuevo['id']))

        conn.commit()

        return jsonify({
            'ok': True,
            'mensaje': f'Centro de utilidad "{nombre}" creado exitosamente.',
            'centro': dict(nuevo)
        })
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/dispositivos/identificar', methods=['POST'])
def api_dispositivo_identificar():
    data = request.get_json() or {}
    token = (data.get('token_dispositivo') or '').strip()
    negocio_id = data.get('negocio_id')

    if not token or not negocio_id:
        return jsonify({'ok': True, 'registrado': False})

    conn = get_db_connection()
    try:
        disp = conn.execute("""
            SELECT d.id, d.nombre, d.tipo_dispositivo, d.centro_utilidad_id,
                   c.codigo as centro_codigo, c.nombre as centro_nombre, c.color_badge
            FROM dispositivos_pos d
            JOIN centros_utilidad c ON c.id = d.centro_utilidad_id
            WHERE d.token_dispositivo = %s AND d.negocio_id = %s AND d.activo = TRUE
        """, (token, negocio_id)).fetchone()

        if not disp:
            return jsonify({'ok': True, 'registrado': False})

        usuario_id = session.get('usuario_id')
        conn.execute("""
            UPDATE dispositivos_pos 
            SET ultimo_acceso = NOW(), ultimo_usuario_id = COALESCE(%s, ultimo_usuario_id)
            WHERE id = %s
        """, (usuario_id, disp['id']))
        conn.commit()

        if 'centro_utilidad_id' not in session:
            session['centro_utilidad_id'] = disp['centro_utilidad_id']
            session['centro_utilidad_nombre'] = disp['centro_nombre']
            session['centro_utilidad_codigo'] = disp['centro_codigo']
            session['centro_utilidad_color'] = disp['color_badge']

        return jsonify({
            'ok': True,
            'registrado': True,
            'dispositivo': dict(disp)
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/dispositivos/registrar', methods=['POST'])
def api_dispositivo_registrar():
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    negocio_id = data.get('negocio_id')
    token = (data.get('token_dispositivo') or '').strip()
    centro_id = data.get('centro_utilidad_id')
    nombre = (data.get('nombre') or 'Tablet Mostrador').strip()
    tipo = (data.get('tipo_dispositivo') or 'tablet').strip()

    if not token or not negocio_id or not centro_id:
        return jsonify({'ok': False, 'error': 'Faltan parámetros obligatorios'}), 400

    conn = get_db_connection()
    try:
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        if not _puede_gestionar_negocio(_contexto):
            return jsonify({'ok': False, 'error': 'No autorizado'}), 403

        conn.execute("""
            INSERT INTO dispositivos_pos (negocio_id, centro_utilidad_id, token_dispositivo, nombre, tipo_dispositivo, ultimo_usuario_id, ultimo_acceso)
            VALUES (%s, %s, %s, %s, %s, %s, NOW())
            ON CONFLICT (token_dispositivo) DO UPDATE
            SET centro_utilidad_id = EXCLUDED.centro_utilidad_id,
                nombre = EXCLUDED.nombre,
                tipo_dispositivo = EXCLUDED.tipo_dispositivo,
                ultimo_usuario_id = EXCLUDED.ultimo_usuario_id,
                ultimo_acceso = NOW(),
                activo = TRUE
        """, (negocio_id, centro_id, token, nombre, tipo, session.get('usuario_id')))
        conn.commit()

        return jsonify({'ok': True, 'mensaje': f'Dispositivo "{nombre}" vinculado exitosamente.'})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/traslado', methods=['POST'])
def api_inventario_traslado(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    data = request.get_json() or {}
    bodega_origen = data.get('bodega_origen_id')
    bodega_destino = data.get('bodega_destino_id')
    notas = (data.get('notas') or '').strip()
    fecha_raw = (_txt(data.get('fecha')) or '').strip()
    fecha_traslado = _fecha_o_none(fecha_raw) or date.today()

    try:
        bodega_origen = int(bodega_origen)
        bodega_destino = int(bodega_destino)
    except Exception:
        return jsonify({'ok': False, 'error': 'Bodegas origen y destino requeridas y numéricas'}), 400

    if bodega_origen == bodega_destino:
        return jsonify({'ok': False, 'error': 'La bodega origen y destino no pueden ser la misma'}), 400

    lineas_raw = data.get('lineas')
    if not lineas_raw:
        # Fallback para soporte unitario
        pid = data.get('producto_id')
        cant = data.get('cantidad')
        if pid is not None and cant is not None:
            lineas_raw = [{'producto_id': pid, 'cantidad': cant}]
        else:
            return jsonify({'ok': False, 'error': 'Debe incluir al menos un producto a trasladar'}), 400

    lineas = []
    for idx, l in enumerate(lineas_raw):
        try:
            pid = int(l.get('producto_id'))
            cant = Decimal(str(l.get('cantidad')))
            if cant <= 0:
                raise ValueError()
            lineas.append({'producto_id': pid, 'cantidad': cant})
        except Exception:
            return jsonify({'ok': False, 'error': f'Línea {idx+1}: producto y cantidad válida mayor a 0 requeridos'}), 400

    if not lineas:
        return jsonify({'ok': False, 'error': 'Debe incluir al menos un producto a trasladar'}), 400

    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error

        try:
            from .contabilidad import _verificar_periodo_cerrado
            _verificar_periodo_cerrado(conn, negocio_id, fecha_traslado)
        except Exception as exc:
            return jsonify({'ok': False, 'error': str(exc)}), 400

        # Validar existencias de todas las líneas en origen
        items_procesados = []
        for l in lineas:
            pid = l['producto_id']
            cant = l['cantidad']

            prod = conn.execute("SELECT id, nombre, costo FROM productos WHERE id = %s AND negocio_id = %s", (pid, negocio_id)).fetchone()
            if not prod:
                return jsonify({'ok': False, 'error': f'Producto ID {pid} no encontrado en este negocio'}), 404

            saldo_orig = conn.execute("""
                SELECT stock, costo_und, valor_existencia FROM saldos_inventario
                WHERE negocio_id = %s AND producto_id = %s AND bodega = %s
            """, (negocio_id, pid, bodega_origen)).fetchone()

            stock_disponible = Decimal(str(saldo_orig['stock'])) if saldo_orig else Decimal('0')
            costo_unitario = Decimal(str(saldo_orig['costo_und'])) if (saldo_orig and saldo_orig['costo_und']) else Decimal(str(prod['costo'] or '0'))

            if stock_disponible < cant:
                return jsonify({
                    'ok': False,
                    'error': f"Stock insuficiente en bodega origen para '{prod['nombre']}'. Disponible: {stock_disponible}, Solicitado: {cant}"
                }), 400

            valor_linea = cant * costo_unitario
            items_procesados.append({
                'producto_id': pid,
                'producto_nombre': prod['nombre'],
                'cantidad': cant,
                'costo_unitario': costo_unitario,
                'valor_total': valor_linea
            })

        # Resolver tipo de documento y consecutivo atómico único para todo el traslado
        from .contabilidad import obtener_o_crear_tipo_doc_traslado
        tipo_doc = obtener_o_crear_tipo_doc_traslado(conn, negocio_id)
        tipo_doc_id = tipo_doc['id'] if tipo_doc else None
        tipo_code = tipo_doc['codigo'] if tipo_doc else 'TRASLADO'

        doc_num_final = None
        if tipo_doc:
            nuevo_consecutivo = max((tipo_doc['consecutivo'] or 0) + 1, (tipo_doc['numero_inicio'] or 1))
            conn.execute("UPDATE tipos_documento_negocio SET consecutivo = %s WHERE id = %s", (nuevo_consecutivo, tipo_doc_id))
            doc_num_final = str(nuevo_consecutivo)

        # Registrar movimientos para cada ítem
        for item in items_procesados:
            pid = item['producto_id']
            cant = item['cantidad']
            cu = item['costo_unitario']
            vt = item['valor_total']

            # Salida en origen
            _mov_directo(
                conn, negocio_id, pid, cant,
                tipo='salida', motivo='traslado_origen',
                registrado_por=session['usuario_id'],
                valor_unitario=float(cu),
                notas=f"Traslado hacia bodega {bodega_destino}. {notas}".strip(),
                bodega=bodega_origen,
                referencia_tipo='traslado',
                tipo_documento=tipo_code,
                documento_numero=doc_num_final,
                tipo_documento_id=tipo_doc_id,
                documento_fecha=fecha_traslado
            )

            # Entrada en destino
            _mov_directo(
                conn, negocio_id, pid, cant,
                tipo='entrada', motivo='traslado_destino',
                registrado_por=session['usuario_id'],
                valor_unitario=float(cu),
                notas=f"Traslado desde bodega {bodega_origen}. {notas}".strip(),
                bodega=bodega_destino,
                referencia_tipo='traslado',
                valor_total=float(vt),
                tipo_documento=tipo_code,
                documento_numero=doc_num_final,
                tipo_documento_id=tipo_doc_id,
                documento_fecha=fecha_traslado
            )

            # Guardar en traslados_inventario
            conn.execute("""
                INSERT INTO traslados_inventario (
                    negocio_id, bodega_origen_id, bodega_destino_id, producto_id,
                    cantidad, costo_und, valor_total, estado, registrado_por, notas,
                    tipo_documento_id, tipo_documento, documento_numero
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, 'completado', %s, %s, %s, %s, %s)
            """, (
                negocio_id, bodega_origen, bodega_destino, pid,
                float(cant), float(cu), float(vt),
                session['usuario_id'], notas,
                tipo_doc_id, tipo_code, doc_num_final
            ))

        conn.commit()

        return jsonify({
            'ok': True,
            'mensaje': f"Documento TRASLADO #{doc_num_final} con {len(items_procesados)} ítem(s) completado exitosamente.",
            'documento_numero': doc_num_final,
            'total_items': len(items_procesados)
        })
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/<int:negocio_id>/traslados', methods=['GET'])
def api_inventario_traslados_listar(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error

        rows = conn.execute("""
            SELECT t.id, t.created_at, t.cantidad, t.costo_und, t.valor_total, t.notas,
                   t.documento_numero, t.tipo_documento,
                   p.nombre as producto_nombre,
                   co.nombre as origen_nombre, co.codigo as origen_codigo,
                   cd.nombre as destino_nombre, cd.codigo as destino_codigo,
                   u.nombre as usuario_nombre
            FROM traslados_inventario t
            JOIN productos p ON p.id = t.producto_id
            JOIN centros_utilidad co ON co.id = t.bodega_origen_id
            JOIN centros_utilidad cd ON cd.id = t.bodega_destino_id
            LEFT JOIN usuarios u ON u.id = t.registrado_por
            WHERE t.negocio_id = %s
            ORDER BY t.id DESC LIMIT 300
        """, (negocio_id,)).fetchall()

        return jsonify({
            'ok': True,
            'traslados': [dict(r) for r in rows]
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def _pdf_documento_traslado(nombre_negocio, doc_num, fecha_str, origen_str, destino_str, items, usuario, notas=None):
    pdf = FPDF(format='letter', unit='mm')
    pdf.set_auto_page_break(auto=True, margin=14)
    pdf.add_page()

    # Encabezado principal
    pdf.set_font('Helvetica', 'B', 15)
    pdf.cell(0, 9, _pdf_sanitize(nombre_negocio), ln=1, align='C')
    pdf.set_font('Helvetica', 'B', 11)
    pdf.set_text_color(79, 70, 229)
    pdf.cell(0, 6, 'Remisión / Documento de Traslado Interno', ln=1, align='C')
    pdf.set_text_color(0, 0, 0)
    pdf.set_font('Helvetica', 'B', 9.5)
    pdf.cell(0, 5, f'Documento: TRASLADO #{_pdf_sanitize(doc_num)}', ln=1, align='C')
    if fecha_str:
        pdf.set_font('Helvetica', '', 8.5)
        pdf.cell(0, 5, f'Fecha: {_pdf_sanitize(fecha_str)}', ln=1, align='C')

    pdf.ln(3)

    # Cuadro informativo de sedes y responsable
    pdf.set_fill_color(248, 250, 252)
    pdf.set_draw_color(226, 232, 240)
    w_util = pdf.w - pdf.l_margin - pdf.r_margin
    y_box_start = pdf.get_y()
    pdf.rect(pdf.l_margin, y_box_start, w_util, 18, style='DF')
    
    pdf.set_xy(pdf.l_margin + 3, y_box_start + 2.5)
    pdf.set_font('Helvetica', 'B', 8.5)
    pdf.cell(w_util/2 - 4, 4.5, f"Origen: {_pdf_sanitize(origen_str)}", ln=0)
    pdf.cell(w_util/2 - 4, 4.5, f"Destino: {_pdf_sanitize(destino_str)}", ln=1)

    pdf.set_xy(pdf.l_margin + 3, y_box_start + 8)
    pdf.set_font('Helvetica', '', 8)
    pdf.cell(w_util/2 - 4, 4.5, f"Responsable: {_pdf_sanitize(usuario)}", ln=0)
    if notas:
        pdf.cell(w_util/2 - 4, 4.5, f"Observaciones: {_pdf_sanitize(notas)[:65]}", ln=1)
    else:
        pdf.cell(w_util/2 - 4, 4.5, "Estado: Traslado Completado", ln=1)

    pdf.set_xy(pdf.l_margin, y_box_start + 22)

    # Tabla de productos trasladados
    pdf.set_font('Helvetica', 'B', 9.5)
    pdf.cell(0, 6, f"Ítems Trasladados ({len(items)} líneas)", ln=1)
    
    filas_tabla = []
    total_cant = 0
    total_valor = 0
    for idx, it in enumerate(items, 1):
        c = float(it['cantidad'] or 0)
        cu = float(it['costo_und'] or 0)
        vt = float(it['valor_total'] or (c * cu))
        total_cant += c
        total_valor += vt
        filas_tabla.append([
            str(idx),
            _pdf_sanitize(it['producto_nombre']),
            _pdf_money(c),
            f"${_pdf_money(cu)}",
            f"${_pdf_money(vt)}"
        ])

    _pdf_tabla(pdf, [12, 85, 25, 30, 38],
               ['#', 'Producto / Insumo', 'Cantidad', 'Costo Und', 'Subtotal'],
               filas_tabla, aligns=['C', 'L', 'R', 'R', 'R'])

    pdf.ln(2)
    pdf.set_font('Helvetica', 'B', 9)
    pdf.cell(0, 6, f"Total Unidades: {_pdf_money(total_cant)}      Valor Total Traslado: ${_pdf_money(total_valor)}", ln=1, align='R')

    # Firmas de Despacho y Recibo
    pdf.ln(14)
    y_sig = pdf.get_y()
    w_sig = (w_util - 24) / 2
    
    pdf.line(pdf.l_margin, y_sig, pdf.l_margin + w_sig, y_sig)
    pdf.line(pdf.l_margin + w_sig + 24, y_sig, pdf.l_margin + w_util, y_sig)
    
    pdf.set_xy(pdf.l_margin, y_sig + 1.5)
    pdf.set_font('Helvetica', 'B', 8)
    pdf.cell(w_sig, 4, "Despachado / Entregado por:", align='C')
    pdf.set_xy(pdf.l_margin + w_sig + 24, y_sig + 1.5)
    pdf.cell(w_sig, 4, "Recibido a Conformidad por:", align='C')

    pdf.set_xy(pdf.l_margin, y_sig + 5.5)
    pdf.set_font('Helvetica', '', 7.5)
    pdf.cell(w_sig, 3.5, "Nombre y Firma / Cédula", align='C')
    pdf.set_xy(pdf.l_margin + w_sig + 24, y_sig + 5.5)
    pdf.cell(w_sig, 3.5, "Nombre y Firma / Cédula", align='C')

    # Footer
    pdf.set_y(-7)
    pdf.set_font('Helvetica', '', 6.5)
    pdf.set_text_color(130, 130, 130)
    pdf.cell(0, 3.5, 'TUC TUC  ·  Impreso: ' + _pdf_sanitize(_timestamp_pdf()) + '  ·  Usuario: ' + _pdf_sanitize(usuario), align='C')

    return pdf


@bp.route('/api/inventario/<int:negocio_id>/traslado/<documento_numero>/pdf')
def api_inventario_traslado_pdf(negocio_id, documento_numero):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    if FPDF is None:
        return jsonify({'ok': False, 'error': 'PDF no disponible (falta fpdf2)'}), 500

    conn = get_db_connection()
    try:
        _contexto, error = _validar_negocio_json(conn, negocio_id)
        if error:
            return error
        contexto = _contexto_negocio(conn, negocio_id)
        nombre_negocio = (contexto.get('negocio_nombre') or 'Negocio') if contexto else 'Negocio'

        rows = conn.execute("""
            SELECT t.id, t.created_at, t.cantidad, t.costo_und, t.valor_total, t.notas,
                   t.documento_numero, t.tipo_documento,
                   p.nombre as producto_nombre,
                   co.nombre as origen_nombre, co.codigo as origen_codigo,
                   cd.nombre as destino_nombre, cd.codigo as destino_codigo,
                   u.nombre as usuario_nombre
            FROM traslados_inventario t
            JOIN productos p ON p.id = t.producto_id
            JOIN centros_utilidad co ON co.id = t.bodega_origen_id
            JOIN centros_utilidad cd ON cd.id = t.bodega_destino_id
            LEFT JOIN usuarios u ON u.id = t.registrado_por
            WHERE t.negocio_id = %s AND (t.documento_numero = %s OR t.id::text = %s)
            ORDER BY t.id ASC
        """, (negocio_id, str(documento_numero), str(documento_numero))).fetchall()

        if not rows:
            return jsonify({'ok': False, 'error': f'Documento de traslado #{documento_numero} no encontrado'}), 404

        first = rows[0]
        fecha_str = first['created_at'].strftime('%d/%m/%Y %H:%M') if first['created_at'] else ''
        origen_str = f"{first['origen_nombre']} ({first['origen_codigo']})"
        destino_str = f"{first['destino_nombre']} ({first['destino_codigo']})"
        usuario = first['usuario_nombre'] or session.get('nombre') or 'Usuario'
        notas = first['notas'] or ''
        doc_num_val = first['documento_numero'] or str(documento_numero)

        pdf = _pdf_documento_traslado(
            nombre_negocio=nombre_negocio,
            doc_num=doc_num_val,
            fecha_str=fecha_str,
            origen_str=origen_str,
            destino_str=destino_str,
            items=[dict(r) for r in rows],
            usuario=usuario,
            notas=notas
        )

        resp = Response(bytes(pdf.output()), mimetype='application/pdf')
        resp.headers['Content-Disposition'] = f"inline; filename=traslado_{doc_num_val}.pdf"
        return resp
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()





@bp.route('/api/inventario/unidades-medida', methods=['GET', 'POST'])
def api_inventario_unidades_medida():
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        if request.method == 'POST':
            data = request.get_json() or {}
            unidad_id = data.get('id')
            codigo = (data.get('codigo') or '').strip().lower()
            nombre = (data.get('nombre') or '').strip()
            magnitud = (data.get('magnitud') or 'peso').strip().lower()
            es_base = bool(data.get('es_base_sistema', False))
            if not codigo or not nombre:
                return jsonify({'ok': False, 'error': 'Código y nombre son requeridos'}), 400
            if unidad_id:
                dup = conn.execute("SELECT id FROM unidades_medida WHERE codigo = %s AND id != %s", (codigo, unidad_id)).fetchone()
                if dup:
                    return jsonify({'ok': False, 'error': f'Ya existe otra unidad con el código "{codigo}"'}), 400
                row = conn.execute("""
                    UPDATE unidades_medida
                    SET codigo = %s, nombre = %s, magnitud = %s
                    WHERE id = %s
                    RETURNING id, codigo, nombre, magnitud, es_base_sistema
                """, (codigo, nombre, magnitud, unidad_id)).fetchone()
                if not row:
                    return jsonify({'ok': False, 'error': 'Unidad no encontrada'}), 404
            else:
                row = conn.execute("""
                    INSERT INTO unidades_medida (codigo, nombre, magnitud, es_base_sistema)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (codigo) DO UPDATE SET
                        nombre = EXCLUDED.nombre,
                        magnitud = EXCLUDED.magnitud
                    RETURNING id, codigo, nombre, magnitud, es_base_sistema
                """, (codigo, nombre, magnitud, es_base)).fetchone()
            conn.commit()
            return jsonify({'ok': True, 'unidad': dict(row)})

        unidades = conn.execute("""
            SELECT id, codigo, nombre, magnitud, es_base_sistema
            FROM unidades_medida
            ORDER BY magnitud ASC, id ASC
        """).fetchall()
        equivalencias = conn.execute("""
            SELECT eq.id, eq.unidad_origen_id, eq.unidad_destino_id, eq.factor,
                   u1.codigo AS origen_codigo, u1.nombre AS origen_nombre,
                   u2.codigo AS destino_codigo, u2.nombre AS destino_nombre
            FROM equivalencias_unidades eq
            JOIN unidades_medida u1 ON u1.id = eq.unidad_origen_id
            JOIN unidades_medida u2 ON u2.id = eq.unidad_destino_id
            ORDER BY eq.id ASC
        """).fetchall()
        return jsonify({
            'ok': True,
            'unidades': [dict(u) for u in unidades],
            'equivalencias': [dict(e) for e in equivalencias]
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/inventario/equivalencias-unidades', methods=['POST', 'DELETE'])
def api_inventario_equivalencias_unidades():
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autenticado'}), 401
    conn = get_db_connection()
    try:
        _crear_tablas(conn)
        data = request.get_json() or {}
        if request.method == 'DELETE':
            eq_id = data.get('id')
            if not eq_id:
                return jsonify({'ok': False, 'error': 'ID requerido'}), 400
            conn.execute('DELETE FROM equivalencias_unidades WHERE id = %s', (eq_id,))
            conn.commit()
            return jsonify({'ok': True, 'mensaje': 'Equivalencia eliminada'})

        origen_id = int(data.get('unidad_origen_id'))
        destino_id = int(data.get('unidad_destino_id'))
        factor = float(data.get('factor'))
        bidireccional = bool(data.get('bidireccional', True))

        if origen_id == destino_id:
            return jsonify({'ok': False, 'error': 'La unidad origen y destino no pueden ser iguales'}), 400
        if factor <= 0:
            return jsonify({'ok': False, 'error': 'El factor debe ser mayor a 0'}), 400

        conn.execute("""
            INSERT INTO equivalencias_unidades (unidad_origen_id, unidad_destino_id, factor)
            VALUES (%s, %s, %s)
            ON CONFLICT (unidad_origen_id, unidad_destino_id) DO UPDATE SET
                factor = EXCLUDED.factor
        """, (origen_id, destino_id, factor))

        if bidireccional and factor > 0:
            inv_factor = 1.0 / factor
            conn.execute("""
                INSERT INTO equivalencias_unidades (unidad_origen_id, unidad_destino_id, factor)
                VALUES (%s, %s, %s)
                ON CONFLICT (unidad_origen_id, unidad_destino_id) DO UPDATE SET
                    factor = EXCLUDED.factor
            """, (destino_id, origen_id, inv_factor))

        conn.commit()
        return jsonify({'ok': True, 'mensaje': 'Equivalencia guardada correctamente'})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()

@bp.route('/api/inventario/<int:negocio_id>/actas-fisico', methods=['GET'])
def api_inventario_actas_fisico(negocio_id):
    if 'usuario_id' not in session:
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    
    conn = get_db_connection()
    try:
        producto_id = request.args.get('producto_id', type=int)
        centro_id = request.args.get('centro_utilidad_id', type=int)
        modulo = request.args.get('modulo_origen')
        limit = min(request.args.get('limit', default=100, type=int), 500)
        
        q = """
            SELECT a.id, a.fecha_hora, a.producto_id, a.producto_nombre,
                   a.centro_utilidad_id, cu.nombre AS centro_nombre, cu.codigo AS centro_codigo,
                   a.usuario_id, a.usuario_nombre, a.modulo_origen, a.metodologia,
                   a.tipo_documento, a.documento_numero, a.cantidad_contada,
                   a.stock_sistema, a.diferencia, a.costo_unitario, a.valor_diferencia,
                   a.notas
            FROM inventario_fisico_actas a
            LEFT JOIN centros_utilidad cu ON cu.id = a.centro_utilidad_id
            WHERE a.negocio_id = %s
        """
        params = [negocio_id]
        if producto_id:
            q += " AND a.producto_id = %s"
            params.append(producto_id)
        if centro_id:
            q += " AND a.centro_utilidad_id = %s"
            params.append(centro_id)
        if modulo:
            q += " AND a.modulo_origen = %s"
            params.append(modulo)
            
        q += " ORDER BY a.fecha_hora DESC LIMIT %s"
        params.append(limit)
        
        rows = conn.execute(q, tuple(params)).fetchall()
        return jsonify({
            'ok': True,
            'actas': [dict(r) for r in rows]
        })
    finally:
        conn.close()
