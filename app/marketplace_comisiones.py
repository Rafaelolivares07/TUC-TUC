"""Condiciones comerciales, enlaces y comisiones de pedidos del Marketplace."""
import json
import re
from decimal import Decimal, ROUND_HALF_UP
from secrets import token_urlsafe

from .asegurar import asegurar_una_vez
from .db import get_db_connection

COOKIE_CAMPANA = "__Host-tuctuc_campana"
VIGENCIA_CAMPANA = 7 * 86400
COMISION_MINIMA_PCT = Decimal("10")
PARTE_PROMOTOR_PREDETERMINADA = Decimal("80")
CANALES = {
    "tuctuc": "Promoción de Tuc-Tuc",
    "promotor": "Promoción del promotor",
    "pauta_promotor": "Pauta financiada por el promotor",
}


def importe_promotor(base, comision, parte):
    centavo = Decimal("0.01")
    total = (Decimal(str(base)) * comision / 100).quantize(centavo, rounding=ROUND_HALF_UP)
    return (total * parte / 100).quantize(centavo, rounding=ROUND_HALF_UP)


def porcentaje(valor):
    texto = str(valor if valor is not None else "").strip().replace(",", ".")
    if not re.fullmatch(r"[0-9]{1,2}(\.[0-9]{1,2})?", texto) or not Decimal(texto):
        raise ValueError("Indica un porcentaje mayor a 0 y menor a 100.")
    return Decimal(texto)


def porcentaje_comision(valor):
    comision = porcentaje(valor)
    minimo = comision_minima_db(None)
    if comision < minimo:
        raise ValueError(f"La comisión mínima es del {minimo}%.")
    return comision


PARAM_COMISION_MIN = "comision_minima_pct"
PARAM_PARTE_PROMOTOR = "parte_promotor_pct"
PARAM_MARGEN_MIN = "margen_minimo_entrega"
PARAM_DESPACHO_MIN = "despacho_minimo_tuctuc"
PARAM_MINIMO_PREVIAS = "minimo_inhabilita_previas"
PARAM_LOGISTICA = "logistica_propia"


def _leer_param_numerico(conn, nombre):
    try:
        row = conn.execute("SELECT valor_numerico FROM parametros_sistema WHERE nombre = %s",
                           (nombre,)).fetchone()
        if row and row["valor_numerico"] is not None:
            return float(row["valor_numerico"])
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
    return None


def _leer_param_booleano(conn, nombre):
    try:
        row = conn.execute("SELECT valor_booleano FROM parametros_sistema WHERE nombre = %s",
                           (nombre,)).fetchone()
        if row and row["valor_booleano"] is not None:
            # La columna es TEXT en PG real ('true'/'false'); tolera bool en fixtures.
            return str(row["valor_booleano"]).strip().lower() in ("true", "t", "1", "si", "s")
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
    return None


def _param_o_const(conn, nombre, const):
    if conn is None:
        try:
            with get_db_connection() as propia:
                valor = _leer_param_numerico(propia, nombre)
        except Exception:
            return const
        return Decimal(str(valor)) if valor is not None else const
    valor = _leer_param_numerico(conn, nombre)
    return Decimal(str(valor)) if valor is not None else const


def comision_minima_db(conn=None):
    """Minimo desde params (defecto: const). conn None = conexion propia corta."""
    return _param_o_const(conn, PARAM_COMISION_MIN, COMISION_MINIMA_PCT)


def parte_promotor_db(conn=None):
    return _param_o_const(conn, PARAM_PARTE_PROMOTOR, PARTE_PROMOTOR_PREDETERMINADA)


def minimo_inhabilita_previas_db(conn=None):
    """Check retroactivo (defecto: False = previas intactas). conn None = propia corta."""
    if conn is None:
        try:
            with get_db_connection() as propia:
                valor = _leer_param_booleano(propia, PARAM_MINIMO_PREVIAS)
        except Exception:
            return False
        return valor if valor is not None else False
    valor = _leer_param_booleano(conn, PARAM_MINIMO_PREVIAS)
    return valor if valor is not None else False


def _crear_tablas():
    with get_db_connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("marketplace.comisiones.schema",))
        conn.execute("""
            CREATE TABLE IF NOT EXISTS marketplace_condiciones (
                producto_id integer PRIMARY KEY REFERENCES productos(id) ON DELETE CASCADE,
                negocio_id integer NOT NULL REFERENCES terceros(id),
                comision_pct numeric(4,2) NOT NULL CHECK (comision_pct > 0 AND comision_pct < 100),
                parte_promotor_pct numeric(4,2) NOT NULL CHECK (parte_promotor_pct > 50 AND parte_promotor_pct < 100),
                activa boolean NOT NULL DEFAULT TRUE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS marketplace_campanas (
                codigo text PRIMARY KEY,
                producto_id integer NOT NULL REFERENCES marketplace_condiciones(producto_id) ON DELETE CASCADE,
                negocio_id integer NOT NULL REFERENCES terceros(id),
                canal text NOT NULL CHECK (canal IN ('tuctuc','promotor','pauta_promotor')),
                promotor_id integer REFERENCES terceros(id),
                activa boolean NOT NULL DEFAULT TRUE,
                creada_en timestamptz NOT NULL DEFAULT now(),
                CHECK ((canal = 'tuctuc') = (promotor_id IS NULL)),
                CHECK (promotor_id IS DISTINCT FROM negocio_id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS marketplace_comisiones_pedido (
                pedido_id integer NOT NULL REFERENCES pedidos(id) ON DELETE CASCADE,
                producto_id integer NOT NULL,
                negocio_id integer NOT NULL REFERENCES terceros(id),
                canal text NOT NULL CHECK (canal IN ('organico','tuctuc','promotor','pauta_promotor')),
                codigo_campana text,
                promotor_id integer REFERENCES terceros(id),
                base_cop numeric(14,2) NOT NULL,
                comision_pct numeric(4,2) NOT NULL,
                promotor_cop numeric(14,2) NOT NULL,
                tuctuc_cop numeric(14,2) NOT NULL,
                PRIMARY KEY (pedido_id, producto_id)
            )
        """)
        conn.commit()


def _condiciones_p2():
    # P2 (2026-12-01, orden Rafa): todo lo publico sin condicion queda en 10%.
    # Idempotente: solo inserta donde no hay condicion activa; respeta desactivadas.
    with get_db_connection() as conn:
        conn.execute("""
            INSERT INTO marketplace_condiciones (producto_id, negocio_id, comision_pct, parte_promotor_pct)
            SELECT p.id, p.negocio_id, %s, %s
              FROM productos p
              JOIN tiendas t ON t.tercero_id = p.negocio_id
             WHERE t.activo IS TRUE AND (t.fecha_vence IS NULL OR t.fecha_vence >= CURRENT_DATE)
               AND p.disponible IS TRUE AND p.precio > 0 AND COALESCE(p.es_adicion, FALSE) = FALSE
               AND NOT EXISTS (SELECT 1 FROM marketplace_condiciones c
                                WHERE c.producto_id=p.id AND c.negocio_id=p.negocio_id AND c.activa)
            ON CONFLICT (producto_id) DO NOTHING
        """, (COMISION_MINIMA_PCT, PARTE_PROMOTOR_PREDETERMINADA))
        conn.execute("""
            INSERT INTO marketplace_condiciones (producto_id, negocio_id, comision_pct, parte_promotor_pct)
            SELECT p.id, p.negocio_id, %s, %s
              FROM productos p
              JOIN restaurantes r ON r.tercero_id = p.negocio_id
             WHERE r.activo IS TRUE AND COALESCE(r.es_ejemplo, FALSE) = FALSE
               AND r.tipo_restaurante IN ('carta', 'ambos')
               AND p.disponible IS TRUE AND p.precio > 0 AND COALESCE(p.es_adicion, FALSE) = FALSE
               AND (r.tipo_restaurante = 'carta' OR lower(btrim(COALESCE(p.categoria, '')))
                    NOT IN ('sopa', 'proteina', 'proteína', 'principio'))
               AND NOT EXISTS (SELECT 1 FROM marketplace_condiciones c
                                WHERE c.producto_id=p.id AND c.negocio_id=p.negocio_id AND c.activa)
            ON CONFLICT (producto_id) DO NOTHING
        """, (COMISION_MINIMA_PCT, PARTE_PROMOTOR_PREDETERMINADA))
        conn.commit()


def _anulada_p3():
    # P3 (2026-12-02, orden Rafa): anular comisiones de pedidos cancelados.
    with get_db_connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("marketplace.comisiones.p3",))
        conn.execute("ALTER TABLE marketplace_comisiones_pedido"
                     " ADD COLUMN IF NOT EXISTS anulada boolean NOT NULL DEFAULT FALSE")
        conn.commit()


def _seguimiento_p4():
    with get_db_connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('marketplace.comisiones.p4'))")
        conn.execute("ALTER TABLE marketplace_campanas ADD COLUMN IF NOT EXISTS visitas bigint NOT NULL DEFAULT 0")
        conn.execute("""
            ALTER TABLE marketplace_comisiones_pedido
                ADD COLUMN IF NOT EXISTS cobro_verificado_en timestamptz,
                ADD COLUMN IF NOT EXISTS cobro_verificado_por integer,
                ADD COLUMN IF NOT EXISTS liquidada_en timestamptz,
                ADD COLUMN IF NOT EXISTS liquidada_por integer
        """)
        conn.commit()


def _params_p5():
    # P5: params marketplace editables (inicial = consts; NULL = sin definir).
    with get_db_connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("marketplace.comisiones.p5",))
        for nombre, valor in ((PARAM_COMISION_MIN, "10"), (PARAM_PARTE_PROMOTOR, "80")):
            conn.execute("""
                INSERT INTO parametros_sistema (nombre, tipo, valor_numerico)
                SELECT %s, 'numerico', %s
                WHERE NOT EXISTS (SELECT 1 FROM parametros_sistema WHERE nombre = %s)
            """, (nombre, valor, nombre))
        for nombre in (PARAM_MARGEN_MIN, PARAM_DESPACHO_MIN):
            conn.execute("""
                INSERT INTO parametros_sistema (nombre, tipo)
                SELECT %s, 'numerico' WHERE NOT EXISTS (SELECT 1 FROM parametros_sistema WHERE nombre = %s)
            """, (nombre, nombre))
        conn.commit()


def _params_p6():
    # P6: check retroactivo del minimo (off = previas intactas).
    with get_db_connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("marketplace.comisiones.p6",))
        conn.execute("""
            INSERT INTO parametros_sistema (nombre, tipo, valor_booleano)
            SELECT %s, 'booleano', FALSE
            WHERE NOT EXISTS (SELECT 1 FROM parametros_sistema WHERE nombre = %s)
        """, (PARAM_MINIMO_PREVIAS, PARAM_MINIMO_PREVIAS))
        conn.commit()


def _params_p7():
    # P7: logistica propia (off = restaurantes solo con domicilio resuelto).
    with get_db_connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("marketplace.comisiones.p7",))
        conn.execute("""
            INSERT INTO parametros_sistema (nombre, tipo, valor_booleano)
            SELECT %s, 'booleano', FALSE
            WHERE NOT EXISTS (SELECT 1 FROM parametros_sistema WHERE nombre = %s)
        """, (PARAM_LOGISTICA, PARAM_LOGISTICA))
        conn.commit()


def asegurar_comisiones():
    asegurar_una_vez("marketplace.comisiones", _crear_tablas)
    asegurar_una_vez("marketplace.comisiones.p2", _condiciones_p2)
    asegurar_una_vez("marketplace.comisiones.p3", _anulada_p3)
    asegurar_una_vez("marketplace.comisiones.p4", _seguimiento_p4)
    asegurar_una_vez("marketplace.comisiones.p5", _params_p5)
    asegurar_una_vez("marketplace.comisiones.p6", _params_p6)
    asegurar_una_vez("marketplace.comisiones.p7", _params_p7)


def activar_condiciones(conn, producto_id, negocio_id, comision, parte_promotor=None, activa=None):
    # activa None = conserva la vigente (TRUE al insertar); True/False = fuerza.
    conn.execute("""
        INSERT INTO marketplace_condiciones (producto_id, negocio_id, comision_pct, parte_promotor_pct, activa)
        VALUES (%s,%s,%s,%s,COALESCE(%s,TRUE))
        ON CONFLICT (producto_id) DO UPDATE
            SET negocio_id=excluded.negocio_id, comision_pct=excluded.comision_pct,
                parte_promotor_pct=CASE WHEN marketplace_condiciones.negocio_id=excluded.negocio_id
                    THEN COALESCE(%s, marketplace_condiciones.parte_promotor_pct)
                    ELSE excluded.parte_promotor_pct END,
                activa=COALESCE(%s, marketplace_condiciones.activa)
    """, (producto_id, negocio_id, comision,
          parte_promotor or parte_promotor_db(conn), activa,
          parte_promotor, activa))


def crear_campana(conn, producto_id, negocio_id, canal, promotor_id):
    codigo = token_urlsafe(18)
    conn.execute("""
        INSERT INTO marketplace_campanas (codigo, producto_id, negocio_id, canal, promotor_id)
        VALUES (%s,%s,%s,%s,%s)
    """, (codigo, producto_id, negocio_id, canal, promotor_id))
    return codigo


def obtener_o_crear_campana(conn, producto_id, negocio_id, canal, promotor_id):
    # Un enlace activo por promotor+oferta: reutiliza el vigente o crea uno.
    fila = conn.execute("""
        SELECT codigo FROM marketplace_campanas
         WHERE producto_id=%s AND negocio_id=%s AND canal=%s
           AND promotor_id IS NOT DISTINCT FROM %s AND activa
         ORDER BY creada_en DESC LIMIT 1
    """, (producto_id, negocio_id, canal, promotor_id)).fetchone()
    if fila:
        return fila["codigo"], False
    return crear_campana(conn, producto_id, negocio_id, canal, promotor_id), True


def buscar_campana(conn, codigo):
    if not isinstance(codigo, str) or not re.fullmatch(r"[A-Za-z0-9_-]{24}", codigo):
        return None
    return conn.execute("""
        SELECT c.* FROM marketplace_campanas c
         JOIN marketplace_condiciones t ON t.producto_id=c.producto_id AND t.negocio_id=c.negocio_id
         WHERE c.codigo=%s AND c.activa AND t.activa
    """, (codigo,)).fetchone()


def registrar_comisiones(conn, pedido_id, origenes):
    # Usa el precio guardado por el motor de pedidos, sin domicilio ni montos del navegador.
    # La autocompra SI genera comision (veredicto Rafa 2026-11-30): el enlace trae el
    # promotor y la plata cae a el, compre el o su cliente.
    conn.execute("""
        WITH base AS (
            SELECT i.producto_id, p.negocio_id, SUM(i.precio_unitario::numeric * i.cantidad) AS base_cop,
                   t.comision_pct, t.parte_promotor_pct,
                   c.codigo, COALESCE(c.canal,'organico') AS canal, c.promotor_id
              FROM pedido_items i
              JOIN pedidos p ON p.id=i.pedido_id
              JOIN marketplace_condiciones t ON t.producto_id=i.producto_id AND t.negocio_id=p.negocio_id AND t.activa
              LEFT JOIN marketplace_campanas c ON c.codigo=(%s::jsonb ->> i.producto_id::text) AND c.producto_id=t.producto_id
                   AND c.negocio_id=t.negocio_id AND c.activa
             WHERE p.id=%s
             GROUP BY i.producto_id,p.negocio_id,t.comision_pct,t.parte_promotor_pct,c.codigo,c.canal,c.promotor_id
            HAVING SUM(i.precio_unitario::numeric * i.cantidad)>0
        ), importes AS (
            SELECT base.*, ROUND(base_cop * comision_pct / 100, 2) AS total_comision
              FROM base
        ), reparto AS (
            SELECT importes.*, CASE WHEN promotor_id IS NOT NULL
                 THEN ROUND(total_comision * parte_promotor_pct / 100, 2) ELSE 0 END AS parte_promotor
              FROM importes
        )
        INSERT INTO marketplace_comisiones_pedido
            (pedido_id,producto_id,negocio_id,canal,codigo_campana,promotor_id,base_cop,comision_pct,promotor_cop,tuctuc_cop)
        SELECT %s,producto_id,negocio_id,canal,codigo,promotor_id,base_cop,comision_pct,parte_promotor,
               total_comision-parte_promotor
          FROM reparto
        ON CONFLICT (pedido_id,producto_id) DO NOTHING
    """, (json.dumps(origenes), pedido_id, pedido_id))
