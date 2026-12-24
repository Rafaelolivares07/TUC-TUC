from flask import Blueprint, jsonify, request, session, render_template
from decimal import Decimal, ROUND_HALF_UP
import re
from datetime import date as _date, datetime as _dt, timedelta as _td

bp = Blueprint('contabilidad', __name__)

_tablas_listas = False


# ── Tablas ────────────────────────────────────────────────────

def _asegurar_tablas(conn):
    from app.asegurar import asegurar_una_vez
    return asegurar_una_vez('contabilidad.tablas', lambda: _asegurar_tablas_impl(conn))


def _asegurar_tablas_impl(conn):
    global _tablas_listas
    if _tablas_listas:
        return

    conn.execute("""
        CREATE TABLE IF NOT EXISTS cuentas_puc (
            id                SERIAL PRIMARY KEY,
            codigo            VARCHAR(10) UNIQUE NOT NULL,
            nombre            VARCHAR(255) NOT NULL,
            nivel             SMALLINT NOT NULL,
            codigo_padre      VARCHAR(10),
            naturaleza        VARCHAR(10) NOT NULL DEFAULT 'debito',
            acepta_movimiento BOOLEAN DEFAULT FALSE,
            maneja_terceros   BOOLEAN DEFAULT FALSE,
            maneja_documentos BOOLEAN DEFAULT FALSE,
            creada_por_negocio_id INTEGER,
            revisada          BOOLEAN DEFAULT FALSE,
            activo            BOOLEAN DEFAULT TRUE
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_puc_codigo ON cuentas_puc(codigo)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_puc_padre  ON cuentas_puc(codigo_padre)")
    conn.commit()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS tipos_documento_negocio (
            id           SERIAL PRIMARY KEY,
            negocio_id   INTEGER NOT NULL,
            codigo       VARCHAR(20) NOT NULL,
            nombre       VARCHAR(100) NOT NULL,
            activo       BOOLEAN DEFAULT TRUE,
            created_at   TIMESTAMP DEFAULT NOW(),
            UNIQUE(negocio_id, codigo)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tipodoc_neg ON tipos_documento_negocio(negocio_id)")
    conn.commit()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS modulo_variables_contables (
            id          SERIAL PRIMARY KEY,
            modulo      VARCHAR(50) NOT NULL,
            codigo      VARCHAR(50) NOT NULL,
            descripcion VARCHAR(150) NOT NULL,
            activo      BOOLEAN DEFAULT TRUE,
            orden       INTEGER DEFAULT 0,
            UNIQUE(modulo, codigo)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_modvar_mod ON modulo_variables_contables(modulo)")
    conn.commit()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS parametros_contables_negocio (
            id                  SERIAL PRIMARY KEY,
            negocio_id          INTEGER NOT NULL,
            tipo_doc_id         INTEGER NOT NULL REFERENCES tipos_documento_negocio(id) ON DELETE CASCADE,
            descripcion_asiento VARCHAR(255),
            activo              BOOLEAN DEFAULT TRUE,
            UNIQUE(negocio_id, tipo_doc_id)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_paramcont_neg ON parametros_contables_negocio(negocio_id)")
    conn.commit()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS parametros_lineas_contables (
            id            SERIAL PRIMARY KEY,
            parametro_id  INTEGER NOT NULL REFERENCES parametros_contables_negocio(id) ON DELETE CASCADE,
            cuenta_puc_id INTEGER NOT NULL REFERENCES cuentas_puc(id),
            tipo_mov      CHAR(1) NOT NULL CHECK (tipo_mov IN ('D','C')),
            origen        CHAR(1) NOT NULL DEFAULT 'M' CHECK (origen IN ('M','F','C','H')),
            valor_fijo    NUMERIC(14,2),
            formula       VARCHAR(100),
            variable_id   INTEGER REFERENCES modulo_variables_contables(id),
            orden         INTEGER DEFAULT 0,
            activo        BOOLEAN DEFAULT TRUE
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_paramlin_par ON parametros_lineas_contables(parametro_id)")
    conn.commit()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS comprobantes_contables (
            id                 SERIAL PRIMARY KEY,
            negocio_id         INTEGER NOT NULL,
            numero_comprobante VARCHAR(50),
            tipo               VARCHAR(30),
            fecha              DATE NOT NULL DEFAULT CURRENT_DATE,
            descripcion        VARCHAR(255),
            total_debitos      NUMERIC(12,2) DEFAULT 0,
            total_creditos     NUMERIC(12,2) DEFAULT 0,
            registrado_por     INTEGER,
            notas              TEXT,
            origen_tipo        VARCHAR(50),
            origen_id          VARCHAR(100),
            created_at         TIMESTAMP DEFAULT NOW()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_comp_neg ON comprobantes_contables(negocio_id)")
    conn.commit()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS movimientos_contables (
            id             SERIAL PRIMARY KEY,
            negocio_id     INTEGER NOT NULL,
            comprobante_id INTEGER REFERENCES comprobantes_contables(id),
            cuenta_id      INTEGER REFERENCES cuentas_puc(id),
            cuenta         VARCHAR(20),
            concepto       VARCHAR(255),
            tipo           VARCHAR(10),
            monto          NUMERIC(14,2),
            registrado_por INTEGER,
            created_at     TIMESTAMP DEFAULT NOW()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_movcont_comp ON movimientos_contables(comprobante_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_movcont_neg  ON movimientos_contables(negocio_id)")
    conn.commit()

    # grupos_inventario: categoría → cuentas contables (14x inventario + 6x costo ventas + 41x ingresos)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS grupos_inventario (
            id             SERIAL PRIMARY KEY,
            negocio_id     INTEGER NOT NULL,
            nombre         VARCHAR(100) NOT NULL,
            cuenta_inve_id INTEGER REFERENCES cuentas_puc(id),
            cuenta_cos_id  INTEGER REFERENCES cuentas_puc(id),
            cuenta_ingre_id INTEGER REFERENCES cuentas_puc(id),
            UNIQUE(negocio_id, nombre)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_grpinv_neg ON grupos_inventario(negocio_id)")
    conn.commit()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS programaciones_contables (
            id                SERIAL PRIMARY KEY,
            negocio_id        INTEGER NOT NULL,
            tipo_doc_id       INTEGER NOT NULL REFERENCES tipos_documento_negocio(id) ON DELETE CASCADE,
            descripcion       VARCHAR(255),
            frecuencia        VARCHAR(20) NOT NULL DEFAULT 'mensual',
            dia_semana        SMALLINT,
            dia_mes           SMALLINT DEFAULT 1,
            hora              TIME NOT NULL DEFAULT '08:00',
            variables_h       JSONB DEFAULT '{}',
            activo            BOOLEAN DEFAULT TRUE,
            ultimo_ejecutado  TIMESTAMP,
            proximo_ejecutado TIMESTAMP,
            ultimo_resultado  VARCHAR(150),
            created_at        TIMESTAMP DEFAULT NOW()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_prog_neg ON programaciones_contables(negocio_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_prog_activo_prox ON programaciones_contables(activo, proximo_ejecutado)")
    conn.commit()

    # config_contabilidad_negocio: global switches for automated accounting settings
    conn.execute("""
        CREATE TABLE IF NOT EXISTS config_contabilidad_negocio (
            negocio_id                INTEGER PRIMARY KEY,
            contab_entradas_categoria BOOLEAN NOT NULL DEFAULT FALSE,
            contab_costos_categoria   BOOLEAN NOT NULL DEFAULT FALSE,
            contab_produccion         BOOLEAN NOT NULL DEFAULT FALSE,
            exigir_cuenta_compras     BOOLEAN NOT NULL DEFAULT TRUE,
            exigir_cuenta_ventas      BOOLEAN NOT NULL DEFAULT FALSE,
            exigir_cuenta_desembolsos BOOLEAN NOT NULL DEFAULT FALSE,
            exigir_cuenta_saldos      BOOLEAN NOT NULL DEFAULT FALSE
        )
    """)
    conn.execute("""
        ALTER TABLE config_contabilidad_negocio 
        ADD COLUMN IF NOT EXISTS exigir_cuenta_compras BOOLEAN NOT NULL DEFAULT TRUE,
        ADD COLUMN IF NOT EXISTS exigir_cuenta_ventas BOOLEAN NOT NULL DEFAULT FALSE,
        ADD COLUMN IF NOT EXISTS exigir_cuenta_desembolsos BOOLEAN NOT NULL DEFAULT FALSE,
        ADD COLUMN IF NOT EXISTS exigir_cuenta_saldos BOOLEAN NOT NULL DEFAULT FALSE;
    """)
    conn.commit()

    # punto_equilibrio_simulaciones: persistencia de simulaciones por centro de utilidad
    conn.execute("""
        CREATE TABLE IF NOT EXISTS punto_equilibrio_simulaciones (
            id SERIAL PRIMARY KEY,
            negocio_id INTEGER NOT NULL REFERENCES terceros(id) ON DELETE CASCADE,
            centro_utilidad_id INTEGER REFERENCES centros_utilidad(id) ON DELETE CASCADE,
            datos_simulacion JSONB NOT NULL DEFAULT '{}'::jsonb,
            auditoria JSONB DEFAULT '{}'::jsonb,
            ultimo_usuario_id INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
        )
    """)
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS uq_pe_simulaciones_centro 
        ON punto_equilibrio_simulaciones (negocio_id, centro_utilidad_id)
        WHERE centro_utilidad_id IS NOT NULL
    """)
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS uq_pe_simulaciones_consolidado 
        ON punto_equilibrio_simulaciones (negocio_id)
        WHERE centro_utilidad_id IS NULL
    """)
    conn.commit()

    # Columnas nuevas en tipos_documento_negocio y otras tablas
    for sql in [
        "ALTER TABLE tipos_documento_negocio ADD COLUMN IF NOT EXISTS consecutivo    INTEGER DEFAULT 0",
        "ALTER TABLE tipos_documento_negocio ADD COLUMN IF NOT EXISTS numero_inicio  INTEGER DEFAULT 1",
        "ALTER TABLE tipos_documento_negocio ADD COLUMN IF NOT EXISTS predeterminado BOOLEAN DEFAULT FALSE",
        "ALTER TABLE tipos_documento_negocio ADD COLUMN IF NOT EXISTS mueve_inventario BOOLEAN DEFAULT FALSE",
        "ALTER TABLE tipos_documento_negocio ADD COLUMN IF NOT EXISTS tipo_movimiento VARCHAR(20) DEFAULT NULL",
        "ALTER TABLE tipos_documento_negocio ADD COLUMN IF NOT EXISTS es_interno BOOLEAN DEFAULT TRUE",
        "UPDATE tipos_documento_negocio SET es_interno = FALSE WHERE codigo IN ('FACTURA', 'REMISION')",
        # numero_documento en comprobantes_contables para cruce con inventario
        "ALTER TABLE comprobantes_contables  ADD COLUMN IF NOT EXISTS numero_documento INTEGER",
        "ALTER TABLE comprobantes_contables  ADD COLUMN IF NOT EXISTS origen_tipo   VARCHAR(50)",
        "ALTER TABLE comprobantes_contables  ADD COLUMN IF NOT EXISTS origen_id     VARCHAR(100)",
        "ALTER TABLE comprobantes_contables  ADD COLUMN IF NOT EXISTS registrado_por INTEGER",
        "ALTER TABLE comprobantes_contables  ADD COLUMN IF NOT EXISTS centro_utilidad_id INTEGER REFERENCES centros_utilidad(id)",
        # tipo_documento y numero_documento en movimientos_inventario
        "ALTER TABLE movimientos_inventario  ADD COLUMN IF NOT EXISTS tipo_documento   VARCHAR(50)",
        "ALTER TABLE movimientos_inventario  ADD COLUMN IF NOT EXISTS numero_documento INTEGER",
        # cuenta_ingre_id en grupos_inventario
        "ALTER TABLE grupos_inventario       ADD COLUMN IF NOT EXISTS cuenta_ingre_id INTEGER REFERENCES cuentas_puc(id)",
        # cuenta_ajuste_favor_id y cuenta_ajuste_contra_id en grupos_inventario
        "ALTER TABLE grupos_inventario       ADD COLUMN IF NOT EXISTS cuenta_ajuste_favor_id INTEGER REFERENCES cuentas_puc(id)",
        "ALTER TABLE grupos_inventario       ADD COLUMN IF NOT EXISTS cuenta_ajuste_contra_id INTEGER REFERENCES cuentas_puc(id)",
        # producto_id en movimientos_contables
        "ALTER TABLE movimientos_contables   ADD COLUMN IF NOT EXISTS producto_id INTEGER REFERENCES productos(id) ON DELETE SET NULL",
        "ALTER TABLE movimientos_contables   ADD COLUMN IF NOT EXISTS modalidad_amortizacion VARCHAR(20) DEFAULT 'prorrateo'",
        "ALTER TABLE movimientos_contables   ADD COLUMN IF NOT EXISTS cuota_1_monto NUMERIC(15,2)",
    ]:
        try:
            conn.execute(sql)
            conn.commit()
        except Exception:
            try: conn.rollback()
            except Exception: pass

    # politica_grupos_cuentas: politica por columna para autocrear cuentas al nacer una categoria
    conn.execute("""
        CREATE TABLE IF NOT EXISTS politica_grupos_cuentas (
            negocio_id INTEGER NOT NULL,
            columna    VARCHAR(10) NOT NULL,
            modo       VARCHAR(10) NOT NULL DEFAULT 'fija',
            valor      VARCHAR(10),
            PRIMARY KEY (negocio_id, columna)
        )
    """)
    conn.commit()

    _seed_puc(conn)
    _seed_puc_subcuentas(conn)
    conn.execute("""
        UPDATE cuentas_puc
        SET acepta_movimiento = FALSE
        WHERE codigo IN (
            SELECT DISTINCT codigo_padre FROM cuentas_puc WHERE codigo_padre IS NOT NULL
        )
    """)
    conn.commit()

    # Sembrar método de pago 'credito' en metodos_pago_catalogo si no existe
    exists_credito = conn.execute("SELECT 1 FROM metodos_pago_catalogo WHERE codigo='credito'").fetchone()
    if not exists_credito:
        conn.execute("""
            INSERT INTO metodos_pago_catalogo (nombre, codigo, icono, activo, orden)
            VALUES ('Cuenta por cobrar', 'credito', '', TRUE, 9)
        """)
        conn.commit()

    # Crear tabla de asignación de cuentas por método de pago
    conn.execute("""
        CREATE TABLE IF NOT EXISTS parametros_metodos_pago_negocio (
            id SERIAL PRIMARY KEY,
            negocio_id INTEGER NOT NULL REFERENCES terceros(id),
            metodo_codigo VARCHAR(50) NOT NULL,
            cuenta_recaudo_id INTEGER REFERENCES cuentas_puc(id),
            cuenta_pago_id INTEGER REFERENCES cuentas_puc(id),
            created_at TIMESTAMP DEFAULT NOW(),
            UNIQUE(negocio_id, metodo_codigo)
        )
    """)
    conn.commit()

    # Crear tabla de saldos por documento
    conn.execute("""
        CREATE TABLE IF NOT EXISTS saldo_por_documentos (
            id SERIAL PRIMARY KEY,
            negocio_id INTEGER NOT NULL REFERENCES terceros(id),
            cuenta_id INTEGER NOT NULL REFERENCES cuentas_puc(id),
            tercero_id INTEGER NOT NULL REFERENCES terceros(id),
            tipo_documento VARCHAR(50) NOT NULL,
            numero_documento VARCHAR(50) NOT NULL,
            monto_original NUMERIC(15,2) NOT NULL,
            saldo NUMERIC(15,2) NOT NULL,
            usuario_id INTEGER REFERENCES usuarios(id),
            fecha_hora TIMESTAMP NOT NULL DEFAULT NOW(),
            created_at TIMESTAMP DEFAULT NOW(),
            updated_at TIMESTAMP DEFAULT NOW()
        )
    """)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_saldo_doc_unico ON saldo_por_documentos(negocio_id, tercero_id, cuenta_id, tipo_documento, numero_documento)")
    conn.commit()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS preferencias_estado_resultados (
            negocio_id INTEGER PRIMARY KEY REFERENCES terceros(id),
            orden_items JSONB DEFAULT '{}',
            updated_at TIMESTAMP DEFAULT NOW()
        )
    """)
    conn.commit()

    # Alteraciones de columnas
    for sql in [
        "ALTER TABLE movimientos_inventario ADD COLUMN IF NOT EXISTS metodo_pago VARCHAR(50) DEFAULT NULL",
        "ALTER TABLE parametros_lineas_contables ADD COLUMN IF NOT EXISTS cuenta_dinamica VARCHAR(50) DEFAULT NULL",
        "ALTER TABLE movimientos_inventario ADD COLUMN IF NOT EXISTS tipo_documento_id INTEGER REFERENCES tipos_documento_negocio(id)",
        "ALTER TABLE comprobantes_contables  ADD COLUMN IF NOT EXISTS tipo_documento_id INTEGER REFERENCES tipos_documento_negocio(id)",
        "ALTER TABLE saldo_por_documentos    ADD COLUMN IF NOT EXISTS tipo_documento_id INTEGER REFERENCES tipos_documento_negocio(id)",
        "ALTER TABLE saldo_por_documentos ALTER COLUMN tercero_id DROP NOT NULL",
        "ALTER TABLE movimientos_contables ADD COLUMN IF NOT EXISTS tipo_documento_id INTEGER REFERENCES tipos_documento_negocio(id)",
        "ALTER TABLE movimientos_contables ADD COLUMN IF NOT EXISTS numero_documento VARCHAR(50)",
        "ALTER TABLE movimientos_contables ADD COLUMN IF NOT EXISTS fecha DATE DEFAULT CURRENT_DATE",
        "ALTER TABLE movimientos_contables ADD COLUMN IF NOT EXISTS tipo_documento VARCHAR(50)",
        "ALTER TABLE movimientos_contables ADD COLUMN IF NOT EXISTS origen_tipo VARCHAR(50)",
        "ALTER TABLE movimientos_contables ADD COLUMN IF NOT EXISTS origen_id VARCHAR(100)",
        "ALTER TABLE movimientos_contables ADD COLUMN IF NOT EXISTS descripcion_general VARCHAR(500)",
        "ALTER TABLE movimientos_contables ADD COLUMN IF NOT EXISTS tercero_id INTEGER REFERENCES terceros(id)",
        "ALTER TABLE saldo_por_documentos ADD COLUMN IF NOT EXISTS notas TEXT DEFAULT NULL",
        "ALTER TABLE parametros_metodos_pago_negocio ADD COLUMN IF NOT EXISTS cuenta_recaudo_saldos_id INTEGER REFERENCES cuentas_puc(id)",
        "ALTER TABLE parametros_metodos_pago_negocio ADD COLUMN IF NOT EXISTS cuenta_pago_saldos_id INTEGER REFERENCES cuentas_puc(id)",
        "ALTER TABLE parametros_metodos_pago_negocio ADD COLUMN IF NOT EXISTS nombre VARCHAR(100)",
        "ALTER TABLE parametros_metodos_pago_negocio ADD COLUMN IF NOT EXISTS icono VARCHAR(20) DEFAULT '💳'",
        "ALTER TABLE parametros_metodos_pago_negocio ADD COLUMN IF NOT EXISTS cuenta_id INTEGER REFERENCES cuentas_puc(id)",
        "ALTER TABLE parametros_metodos_pago_negocio ADD COLUMN IF NOT EXISTS cuenta_gastos_id INTEGER REFERENCES cuentas_puc(id)",
        "ALTER TABLE parametros_metodos_pago_negocio ADD COLUMN IF NOT EXISTS activo_ventas BOOLEAN DEFAULT FALSE",
        "ALTER TABLE parametros_metodos_pago_negocio ADD COLUMN IF NOT EXISTS activo_compras BOOLEAN DEFAULT FALSE",
        "ALTER TABLE parametros_metodos_pago_negocio ADD COLUMN IF NOT EXISTS activo_desembolsos BOOLEAN DEFAULT FALSE",
        "ALTER TABLE parametros_metodos_pago_negocio ADD COLUMN IF NOT EXISTS activo_saldos BOOLEAN DEFAULT FALSE",
        "ALTER TABLE parametros_metodos_pago_negocio ADD COLUMN IF NOT EXISTS activo BOOLEAN DEFAULT TRUE",
        "ALTER TABLE parametros_metodos_pago_negocio ADD COLUMN IF NOT EXISTS orden INTEGER DEFAULT 0"
    ]:
        try:
            conn.execute(sql)
            conn.commit()
        except Exception:
            try: conn.rollback()
            except Exception: pass

    # Migrar datos históricos para tipo_documento_id si hay registros vacíos
    try:
        conn.execute("""
            UPDATE movimientos_inventario m
            SET tipo_documento_id = t.id
            FROM tipos_documento_negocio t
            WHERE m.tipo_documento_id IS NULL 
              AND t.negocio_id = m.negocio_id 
              AND UPPER(t.codigo) = UPPER(m.tipo_documento)
        """)
        conn.execute("""
            UPDATE comprobantes_contables c
            SET tipo_documento_id = t.id
            FROM tipos_documento_negocio t
            WHERE c.tipo_documento_id IS NULL 
              AND t.negocio_id = c.negocio_id 
              AND UPPER(t.codigo) = UPPER(c.tipo)
        """)
        conn.execute("""
            UPDATE saldo_por_documentos s
            SET tipo_documento_id = t.id
            FROM tipos_documento_negocio t
            WHERE s.tipo_documento_id IS NULL 
              AND t.negocio_id = s.negocio_id 
              AND UPPER(t.codigo) = UPPER(s.tipo_documento)
        """)
        conn.commit()
    except Exception as e:
        print(f"Error en migración de datos tipo_documento_id: {e}")
        try: conn.rollback()
        except: pass

    # Recreación del índice único de saldos por documento
    try:
        conn.execute("DROP INDEX IF EXISTS idx_saldo_doc_unico")
        conn.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_saldo_doc_unico 
            ON saldo_por_documentos(negocio_id, tercero_id, cuenta_id, tipo_documento_id, numero_documento)
        """)
        conn.commit()
    except Exception as e:
        print(f"Error recreando índice idx_saldo_doc_unico: {e}")
        try: conn.rollback()
        except: pass

    _seed_variables(conn)
    _tablas_listas = True


# ── Seeds ─────────────────────────────────────────────────────

def _seed_variables(conn):
    conn.execute("DELETE FROM modulo_variables_contables WHERE modulo IN ('tienda','restaurante')")
    variables = [
        ('ventas_pos',        'subtotal_venta',        'Subtotal venta POS (sin IVA)',              1),
        ('ventas_pos',        'iva_venta',              'IVA venta POS',                            2),
        ('ventas_pos',        'total_venta',            'Total venta POS (con IVA)',                 3),
        ('ventas_domicilio',  'subtotal_venta',        'Subtotal venta domicilio (sin IVA)',          1),
        ('ventas_domicilio',  'iva_venta',              'IVA venta domicilio',                       2),
        ('ventas_domicilio',  'total_venta',            'Total venta domicilio (con IVA)',            3),
        ('compras_inventario','subtotal_compra',        'Subtotal entrada inventario (sin IVA)',      1),
        ('compras_inventario','iva_compra',             'IVA entrada inventario',                    2),
        ('compras_inventario','total_compra',           'Total entrada inventario (con IVA)',         3),
        ('ventas_restaurante','subtotal_venta',        'Subtotal cobrado en mesa (sin IVA)',          1),
        ('ventas_restaurante','iva_venta',              'IVA cobrado en mesa',                       2),
        ('ventas_restaurante','total_venta',            'Total cobrado en mesa (con IVA)',            3),
        ('produccion',        'costo_total',            'Costo total de producción',                 1),
        ('produccion',        'costo_unitario',         'Costo unitario del producto fabricado',     2),
        ('produccion',        'cantidad_producida',     'Cantidad producida',                        3),
        ('nomina',            'sal_ordinario',          'Salario y horas ordinarias',                1),
        ('nomina',            'hextras',                'Horas extras',                              2),
        ('nomina',            'rec_nocturno',           'Recargo nocturno',                          3),
        ('nomina',            'dom_festivos',           'Dominicales y festivos',                    4),
        ('nomina',            'aux_transporte',         'Auxilio de transporte',                     5),
        ('nomina',            'total_nomina',           'Total nomina a pagar (erogacion)',           6),
        ('nomina',            'ss_salud',               'Salud empleador 8.5%',                      7),
        ('nomina',            'ss_pension',             'Pension empleador 12%',                     8),
        ('nomina',            'ss_arl',                 'Riesgos laborales ARL',                     9),
        ('nomina',            'pres_cesantias',         'Cesantias 8.33%',                          10),
        ('nomina',            'pres_intereses',         'Intereses cesantias 12%',                  11),
        ('nomina',            'pres_prima',             'Prima 8.33%',                              12),
        ('nomina',            'pres_vacaciones',        'Vacaciones 4.17%',                         13),
        ('nomina',            'paraf_caja',             'Caja compensacion 4%',                     14),
        ('nomina',            'paraf_sena',             'SENA 2%',                                  15),
        ('nomina',            'paraf_icbf',             'ICBF 3%',                                  16),
        ('nomina',            'ded_salud',              'Descuento salud trabajador',               17),
        ('nomina',            'ded_pension',            'Descuento pension trabajador',             18),
        ('nomina',            'ded_fsp',                'Fondo solidaridad pensional',              19),
    ]
    for modulo, codigo, descripcion, orden in variables:
        conn.execute("""
            INSERT INTO modulo_variables_contables (modulo, codigo, descripcion, orden, activo)
            VALUES (%s, %s, %s, %s, TRUE)
            ON CONFLICT (modulo, codigo) DO UPDATE
                SET descripcion = EXCLUDED.descripcion, orden = EXCLUDED.orden
        """, (modulo, codigo, descripcion, orden))
    conn.commit()


def _seed_puc(conn):
    cnt = conn.execute("SELECT COUNT(*) FROM cuentas_puc").fetchone()[0]
    if cnt > 0:
        return
    D, C = 'debito', 'credito'
    cuentas = [
        ('1','Activo',1,None,D,False,False,False),
        ('11','Disponible',2,'1',D,False,False,False),
        ('1105','Caja',3,'11',D,True,False,False),
        ('1110','Depósitos en establecimientos bancarios',3,'11',D,True,False,False),
        ('1115','Remesas en tránsito',3,'11',D,True,False,False),
        ('1120','Cuentas de ahorro',3,'11',D,True,False,False),
        ('12','Inversiones',2,'1',D,False,False,False),
        ('1205','Acciones',3,'12',D,True,False,False),
        ('13','Deudores',2,'1',D,False,False,False),
        ('1305','Clientes',3,'13',D,True,True,True),
        ('1320','Deudores varios',3,'13',D,True,True,False),
        ('1350','Retención en la fuente',3,'13',D,True,False,False),
        ('1355','Anticipo de impuestos y contribuciones',3,'13',D,True,False,False),
        ('14','Inventarios',2,'1',D,False,False,False),
        ('1405','Materias primas',3,'14',D,True,False,False),
        ('1410','Productos en proceso',3,'14',D,True,False,False),
        ('1420','Productos terminados',3,'14',D,True,False,False),
        ('1425','Mercancías no fabricadas por la empresa',3,'14',D,True,False,False),
        ('1428','Materiales, repuestos y accesorios',3,'14',D,True,False,False),
        ('1430','Envases y empaques',3,'14',D,True,False,False),
        ('1435','Inventarios en tránsito',3,'14',D,True,False,False),
        ('1499','Provisiones',3,'14',C,True,False,False),
        ('15','Propiedades, planta y equipo',2,'1',D,False,False,False),
        ('1504','Terrenos',3,'15',D,True,False,False),
        ('1508','Construcciones y edificaciones',3,'15',D,True,False,False),
        ('1512','Maquinaria y equipo',3,'15',D,True,False,False),
        ('1516','Equipo de oficina',3,'15',D,True,False,False),
        ('1520','Equipo de computación y comunicación',3,'15',D,True,False,False),
        ('1528','Equipo de hoteles y restaurantes',3,'15',D,True,False,False),
        ('1532','Equipo de transporte',3,'15',D,True,False,False),
        ('1572','Depreciación acumulada',3,'15',C,True,False,False),
        ('16','Intangibles',2,'1',D,False,False,False),
        ('1605','Crédito mercantil',3,'16',D,True,False,False),
        ('1635','Licencias',3,'16',D,True,False,False),
        ('1660','Amortización acumulada',3,'16',C,True,False,False),
        ('17','Diferidos',2,'1',D,False,False,False),
        ('1705','Gastos pagados por anticipado',3,'17',D,True,False,False),
        ('1710','Cargos diferidos',3,'17',D,True,False,False),
        ('1775','Impuesto al valor agregado descontable',3,'17',D,True,False,False),
        ('18','Otros activos',2,'1',D,False,False,False),
        ('1895','Otros',3,'18',D,True,False,False),
        ('19','Valorizaciones',2,'1',D,False,False,False),
        ('1905','Activos fijos',3,'19',D,True,False,False),
        ('2','Pasivo',1,None,C,False,False,False),
        ('21','Obligaciones financieras',2,'2',C,False,False,False),
        ('2105','Bancos nacionales',3,'21',C,True,True,True),
        ('2135','Otras entidades financieras',3,'21',C,True,True,True),
        ('22','Proveedores',2,'2',C,False,False,False),
        ('2205','Nacionales',3,'22',C,True,True,True),
        ('2210','Del exterior',3,'22',C,True,True,True),
        ('23','Cuentas por pagar',2,'2',C,False,False,False),
        ('2305','Costos y gastos por pagar',3,'23',C,True,True,False),
        ('2345','Acreedores varios',3,'23',C,True,True,False),
        ('2370','Retención en la fuente',3,'23',C,True,False,False),
        ('2375','Impuesto a las ventas retenido',3,'23',C,True,False,False),
        ('24','Impuestos, gravámenes y tasas',2,'2',C,False,False,False),
        ('2404','Impuesto sobre las ventas por pagar (IVA)',3,'24',C,True,False,False),
        ('2408','Impuesto de industria y comercio',3,'24',C,True,False,False),
        ('2420','Impuesto sobre la renta y complementarios',3,'24',C,True,False,False),
        ('25','Obligaciones laborales',2,'2',C,False,False,False),
        ('2505','Salarios por pagar',3,'25',C,True,True,False),
        ('2510','Cesantías consolidadas',3,'25',C,True,True,False),
        ('2525','Vacaciones consolidadas',3,'25',C,True,True,False),
        ('26','Pasivos estimados y provisiones',2,'2',C,False,False,False),
        ('2605','Para costos y gastos',3,'26',C,True,False,False),
        ('27','Diferidos',2,'2',C,False,False,False),
        ('2705','Ingresos recibidos por anticipado',3,'27',C,True,False,False),
        ('28','Otros pasivos',2,'2',C,False,False,False),
        ('2805','Anticipos y avances recibidos',3,'28',C,True,True,False),
        ('3','Patrimonio',1,None,C,False,False,False),
        ('31','Capital social',2,'3',C,False,False,False),
        ('3105','Capital suscrito y pagado',3,'31',C,True,False,False),
        ('3110','Aportes sociales',3,'31',C,True,False,False),
        ('3115','Capital de personas naturales',3,'31',C,True,False,False),
        ('33','Reservas',2,'3',C,False,False,False),
        ('3305','Reserva legal',3,'33',C,True,False,False),
        ('36','Resultados del ejercicio',2,'3',C,False,False,False),
        ('3605','Utilidad del ejercicio',3,'36',C,True,False,False),
        ('3610','Pérdida del ejercicio',3,'36',D,True,False,False),
        ('37','Resultados de ejercicios anteriores',2,'3',C,False,False,False),
        ('3705','Utilidades acumuladas',3,'37',C,True,False,False),
        ('3710','Pérdidas acumuladas',3,'37',D,True,False,False),
        ('4','Ingresos',1,None,C,False,False,False),
        ('41','Operacionales',2,'4',C,False,False,False),
        ('4135','Comercio al por mayor y al por menor',3,'41',C,True,False,False),
        ('4140','Hoteles y restaurantes',3,'41',C,True,False,False),
        ('4175','Otras actividades de servicios',3,'41',C,True,False,False),
        ('42','No operacionales',2,'4',C,False,False,False),
        ('4205','Financieros',3,'42',C,True,False,False),
        ('4275','Diversas',3,'42',C,True,False,False),
        ('4295','Otras',3,'42',C,True,False,False),
        ('5','Gastos',1,None,D,False,False,False),
        ('51','Operacionales de administración',2,'5',D,False,False,False),
        ('5105','Gastos de personal',3,'51',D,True,False,False),
        ('5110','Honorarios',3,'51',D,True,True,False),
        ('5120','Arrendamientos',3,'51',D,True,True,False),
        ('5135','Servicios',3,'51',D,True,False,False),
        ('5145','Mantenimiento y reparaciones',3,'51',D,True,False,False),
        ('5160','Depreciaciones',3,'51',D,True,False,False),
        ('5175','Diversos',3,'51',D,True,False,False),
        ('52','Operacionales de ventas',2,'5',D,False,False,False),
        ('5205','Gastos de personal',3,'52',D,True,False,False),
        ('5235','Servicios',3,'52',D,True,False,False),
        ('5275','Publicidad, propaganda y promoción',3,'52',D,True,False,False),
        ('5280','Comisiones',3,'52',D,True,True,False),
        ('5290','Diversos',3,'52',D,True,False,False),
        ('53','No operacionales',2,'5',D,False,False,False),
        ('5305','Financieros',3,'53',D,True,False,False),
        ('5315','Gastos extraordinarios',3,'53',D,True,False,False),
        ('5320','Gastos diversos',3,'53',D,True,False,False),
        ('6','Costos de ventas',1,None,D,False,False,False),
        ('61','Costos de ventas y de prestación de servicios',2,'6',D,False,False,False),
        ('6105','Industria manufacturera',3,'61',D,True,False,False),
        ('6110','Empresas de servicios',3,'61',D,True,False,False),
        ('6115','Empresas de comercio',3,'61',D,True,False,False),
        ('6140','Entidades hoteleras',3,'61',D,True,False,False),
        ('6145','Otras entidades',3,'61',D,True,False,False),
        ('7','Costos de producción y operación',1,None,D,False,False,False),
        ('71','Materia prima',2,'7',D,False,False,False),
        ('7105','Materia prima',3,'71',D,True,False,False),
        ('72','Mano de obra directa',2,'7',D,False,False,False),
        ('7205','Sueldos y salarios',3,'72',D,True,False,False),
        ('73','Costos indirectos',2,'7',D,False,False,False),
        ('7305','Materiales indirectos',3,'73',D,True,False,False),
        ('7395','Otros',3,'73',D,True,False,False),
    ]
    for row in cuentas:
        try:
            conn.execute("""
                INSERT INTO cuentas_puc
                    (codigo, nombre, nivel, codigo_padre, naturaleza,
                     acepta_movimiento, maneja_terceros, maneja_documentos)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (codigo) DO NOTHING
            """, row)
        except Exception:
            conn.rollback()
    conn.commit()


def _seed_puc_subcuentas(conn):
    cnt = conn.execute("SELECT COUNT(*) FROM cuentas_puc WHERE nivel = 4").fetchone()[0]
    if cnt > 0:
        return
    D, C = 'debito', 'credito'
    sub = [
        ('110505','Caja general',4,'1105',D,True,False,False),
        ('110510','Cajas menores',4,'1105',D,True,False,False),
        ('111005','Depósitos en cuenta corriente MN',4,'1110',D,True,False,False),
        ('112005','Cuentas de ahorro MN',4,'1120',D,True,False,False),
        ('130505','Clientes nacionales',4,'1305',D,True,True,True),
        ('140505','Materias primas',4,'1405',D,True,False,False),
        ('141005','Productos en proceso',4,'1410',D,True,False,False),
        ('142005','Productos terminados',4,'1420',D,True,False,False),
        ('142505','Mercancías en existencia',4,'1425',D,True,False,False),
        ('220505','Proveedores nacionales',4,'2205',C,True,True,True),
        ('240405','IVA por pagar',4,'2404',C,True,False,False),
        ('410505','Ingresos comercio al por mayor',4,'4135',C,True,False,False),
        ('411505','Ingresos hoteles y restaurantes',4,'4140',C,True,False,False),
        ('611505','Costo de ventas comercio',4,'6115',D,True,False,False),
        ('614005','Costo de ventas restaurantes',4,'6140',D,True,False,False),
    ]
    for row in sub:
        try:
            conn.execute("""
                INSERT INTO cuentas_puc
                    (codigo, nombre, nivel, codigo_padre, naturaleza,
                     acepta_movimiento, maneja_terceros, maneja_documentos)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (codigo) DO NOTHING
            """, row)
        except Exception:
            conn.rollback()
    conn.commit()


# ── Scheduler: Tipo 4 ────────────────────────────────────────

def _calcular_proximo(frecuencia, dia_semana, dia_mes, hora_val, desde=None):
    base = desde or _dt.now()
    if hasattr(hora_val, 'hour'):
        h, m = hora_val.hour, hora_val.minute
    else:
        partes = str(hora_val)[:5].split(':')
        h, m = int(partes[0]), int(partes[1]) if len(partes) > 1 else 0
    if frecuencia == 'diario':
        p = base.replace(hour=h, minute=m, second=0, microsecond=0)
        if p <= base:
            p += _td(days=1)
    elif frecuencia == 'semanal':
        dias = (int(dia_semana or 0) - base.weekday()) % 7
        p = (base + _td(days=dias)).replace(hour=h, minute=m, second=0, microsecond=0)
        if p <= base:
            p += _td(weeks=1)
    else:  # mensual y multiplos (bimestral, trimestral, semestral, anual)
        import calendar
        dia = min(max(int(dia_mes or 1), 1), 31)
        salto = {'mensual': 1, 'bimestral': 2, 'trimestral': 3, 'semestral': 6, 'anual': 12}.get(frecuencia, 1)
        # Dia corrido al ultimo dia real del mes que lo cause (fin de mes:
        # feb 28, 29 en bisiesto; abr/jun/sep/nov 30). El dia configurado
        # se conserva para los meses siguientes (no adherente).
        _fin = lambda a, m: calendar.monthrange(a, m)[1]
        p = base.replace(day=min(dia, _fin(base.year, base.month)), hour=h, minute=m, second=0, microsecond=0)
        if p <= base:
            mes, ano = base.month + salto, base.year
            while mes > 12:
                mes, ano = mes - 12, ano + 1
            p = p.replace(year=ano, month=mes, day=min(dia, _fin(ano, mes)))
    return p


def _calcular_cronograma_amortizacion(monto_total, fecha_inicio, meses_duracion, es_prorrateado=True, cuota_1_override=None):
    """
    Calcula el cronograma de cuotas para amortización de diferidos o propiedad, planta y equipo.
    Soporta:
    - Cuotas uniformes (es_prorrateado=False).
    - Causación por días proporcionales del mes de entrada (es_prorrateado=True), cuotas intermedias de mes completo y residuo final.
    - Cuota 1 personalizada por el usuario.
    """
    import calendar
    from datetime import datetime, date
    monto_total = float(monto_total or 0.0)
    meses_duracion = max(int(meses_duracion or 1), 1)

    if isinstance(fecha_inicio, str):
        try:
            parsed_fecha = datetime.strptime(str(fecha_inicio)[:10], '%Y-%m-%d').date()
        except:
            parsed_fecha = date.today()
    elif isinstance(fecha_inicio, datetime):
        parsed_fecha = fecha_inicio.date()
    elif isinstance(fecha_inicio, date):
        parsed_fecha = fecha_inicio
    else:
        parsed_fecha = date.today()

    if meses_duracion <= 1:
        return {
            'es_prorrateado': False,
            'cuotas_total_conteo': 1,
            'cuota_1': monto_total,
            'cuota_intermedia': 0.0,
            'cuota_final': 0.0,
            'total_cuotas_intermedias': 0,
            'saldo_activo_inicial': 0.0,
            'cronograma': [{'numero': 1, 'monto': monto_total, 'tipo': 'unico'}]
        }

    cuota_mensual_base = round(monto_total / meses_duracion, 2)
    dia_inicio = parsed_fecha.day
    _, dias_en_mes_1 = calendar.monthrange(parsed_fecha.year, parsed_fecha.month)

    tiene_override = (cuota_1_override is not None and float(cuota_1_override) > 0)
    usar_prorrateo = es_prorrateado and (dia_inicio > 1 or tiene_override)

    if usar_prorrateo or tiene_override:
        if tiene_override:
            cuota_1 = round(float(cuota_1_override), 2)
        else:
            dias_restantes = max(dias_en_mes_1 - dia_inicio + 1, 1)
            cuota_dia = cuota_mensual_base / dias_en_mes_1
            cuota_1 = round(cuota_dia * dias_restantes, 2)

        num_intermedias = meses_duracion - 1
        cuota_intermedia = cuota_mensual_base

        # Residuo final en el mes N + 1
        acumulado = cuota_1 + round(cuota_intermedia * num_intermedias, 2)
        cuota_final = round(monto_total - acumulado, 2)

        cronograma = []
        cronograma.append({'numero': 1, 'monto': cuota_1, 'tipo': 'fraccion_inicial'})

        for i in range(2, meses_duracion + 1):
            cronograma.append({'numero': i, 'monto': cuota_intermedia, 'tipo': 'intermedia'})

        if cuota_final > 0:
            cronograma.append({'numero': meses_duracion + 1, 'monto': cuota_final, 'tipo': 'residuo_final'})
            total_conteo = meses_duracion + 1
        else:
            total_conteo = meses_duracion
            if cuota_final != 0:
                cronograma[-1]['monto'] = round(cronograma[-1]['monto'] + cuota_final, 2)
            cuota_final = 0.0

        saldo_activo_inicial = round(monto_total - cuota_1, 2)

        return {
            'es_prorrateado': True,
            'cuotas_total_conteo': total_conteo,
            'cuota_1': cuota_1,
            'cuota_intermedia': cuota_intermedia,
            'cuota_final': cuota_final,
            'total_cuotas_intermedias': num_intermedias,
            'saldo_activo_inicial': saldo_activo_inicial,
            'cronograma': cronograma
        }
    else:
        cronograma = []
        saldo_acum = 0.0
        for i in range(1, meses_duracion):
            cronograma.append({'numero': i, 'monto': cuota_mensual_base, 'tipo': 'uniforme'})
            saldo_acum += cuota_mensual_base

        cuota_ult = round(monto_total - saldo_acum, 2)
        cronograma.append({'numero': meses_duracion, 'monto': cuota_ult, 'tipo': 'uniforme'})

        return {
            'es_prorrateado': False,
            'cuotas_total_conteo': meses_duracion,
            'cuota_1': cuota_mensual_base,
            'cuota_intermedia': cuota_mensual_base,
            'cuota_final': 0.0,
            'total_cuotas_intermedias': meses_duracion - 1,
            'saldo_activo_inicial': round(monto_total - cuota_mensual_base, 2),
            'cronograma': cronograma
        }


def _ejecutar_asiento_amortizacion(conn, prog_row, vars_dict):
    """
    Ejecuta una cuota de amortización programada para diferidos o propiedad, planta y equipo.
    """
    from datetime import date
    import json
    negocio_id = prog_row['negocio_id']
    cuotas_restantes = vars_dict.get('cuotas_restantes', 0)
    if cuotas_restantes <= 0:
        conn.execute("UPDATE programaciones_contables SET activo = FALSE WHERE id = %s", (prog_row['id'],))
        return None

    cronograma = vars_dict.get('cronograma') or []
    cuota_total = vars_dict.get('cuota_total', 1)

    if cronograma:
        cuota_item = cronograma.pop(0)
        monto_cuota = float(cuota_item['monto'])
        cuota_numero = cuota_item['numero']
    else:
        cuota_numero = cuota_total - cuotas_restantes + 1
        if cuotas_restantes == 1 and vars_dict.get('cuota_final'):
            monto_cuota = float(vars_dict['cuota_final'])
        else:
            monto_cuota = float(vars_dict.get('monto_cuota', 0.0))

    if monto_cuota <= 0:
        conn.execute("UPDATE programaciones_contables SET activo = FALSE WHERE id = %s", (prog_row['id'],))
        return None

    cod_deb = vars_dict.get('cuenta_debito')
    cod_cred = vars_dict.get('cuenta_credito')
    cta_deb = conn.execute("SELECT id FROM cuentas_puc WHERE codigo = %s AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) LIMIT 1", (cod_deb, negocio_id)).fetchone()
    cta_cred = conn.execute("SELECT id FROM cuentas_puc WHERE codigo = %s AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) LIMIT 1", (cod_cred, negocio_id)).fetchone()

    if not cta_deb or not cta_cred:
        return None

    new_comp_id = conn.execute("SELECT nextval('seq_comprobante_id')").fetchone()[0]
    tipo_doc_id = prog_row['tipo_doc_id']
    td_row = conn.execute("SELECT codigo FROM tipos_documento_negocio WHERE id = %s", (tipo_doc_id,)).fetchone()
    tipo_doc = td_row['codigo'] if td_row else 'GAS'
    doc_origen = vars_dict.get('doc_origen', 'GAS-1')

    base_num = doc_origen.split('-')[-1] if '-' in doc_origen else '1'
    sufijo_idx = cuota_numero - 1
    doc_versionado = f"{base_num}-{sufijo_idx}"
    while conn.execute("SELECT 1 FROM movimientos_contables WHERE negocio_id = %s AND tipo_documento = %s AND numero_documento = %s LIMIT 1", (negocio_id, tipo_doc, doc_versionado)).fetchone():
        sufijo_idx += 1
        doc_versionado = f"{base_num}-{sufijo_idx}"

    from datetime import date, datetime
    from dateutil.relativedelta import relativedelta

    fecha_cuota_str = vars_dict.get('proxima_fecha_cuota')
    if fecha_cuota_str:
        try:
            fecha_asiento = datetime.strptime(str(fecha_cuota_str)[:10], '%Y-%m-%d').date()
        except Exception:
            fecha_asiento = prog_row['proximo_ejecutado'].date() if prog_row.get('proximo_ejecutado') else date.today()
    else:
        fecha_asiento = prog_row['proximo_ejecutado'].date() if prog_row.get('proximo_ejecutado') else date.today()

    siguiente_fecha_cuota = fecha_asiento + relativedelta(months=1)
    vars_dict['proxima_fecha_cuota'] = siguiente_fecha_cuota.isoformat()

    concepto = vars_dict.get('concepto', 'Amortización')
    tercero_id = vars_dict.get('tercero_id')
    centro_utilidad_id = vars_dict.get('centro_utilidad_id') or 1
    mov_origen_id = vars_dict.get('movimiento_origen_id')

    # Asiento Débito (Gasto)
    conn.execute("""
        INSERT INTO movimientos_contables
            (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
             tipo_documento_id, numero_documento, fecha, tipo_documento, descripcion_general, origen_tipo, centro_utilidad_id,
             meses_duracion, cuota_numero, cuota_total, movimiento_origen_id)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
    """, (negocio_id, new_comp_id, cta_deb['id'], cod_deb, f"Amortización Cuota {cuota_numero}/{cuota_total} - {concepto}", 'debito',
          monto_cuota, 1, tercero_id, tipo_doc_id, doc_versionado, fecha_asiento, tipo_doc,
          f"Amortización Cuota {cuota_numero}", 'amortizacion', centro_utilidad_id,
          cuota_total, cuota_numero, cuota_total, mov_origen_id))

    # Asiento Crédito (Activo)
    conn.execute("""
        INSERT INTO movimientos_contables
            (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
             tipo_documento_id, numero_documento, fecha, tipo_documento, descripcion_general, origen_tipo, centro_utilidad_id,
             meses_duracion, cuota_numero, cuota_total, movimiento_origen_id)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
    """, (negocio_id, new_comp_id, cta_cred['id'], cod_cred, f"Amortización Cuota {cuota_numero}/{cuota_total} - {concepto}", 'credito',
          monto_cuota, 1, tercero_id, tipo_doc_id, doc_versionado, fecha_asiento, tipo_doc,
          f"Amortización Cuota {cuota_numero}", 'amortizacion', centro_utilidad_id,
          cuota_total, cuota_numero, cuota_total, mov_origen_id))

    nuevas_restantes = cuotas_restantes - 1
    vars_dict['cuotas_restantes'] = nuevas_restantes
    vars_dict['cronograma'] = cronograma

    if nuevas_restantes <= 0:
        conn.execute("UPDATE programaciones_contables SET activo = FALSE, variables_h = %s WHERE id = %s", (json.dumps(vars_dict), prog_row['id']))
    else:
        conn.execute("UPDATE programaciones_contables SET variables_h = %s WHERE id = %s", (json.dumps(vars_dict), prog_row['id']))

    return new_comp_id


def _ejecutar_asiento_gasto_recurrente(conn, prog_row, vars_dict, fecha_override=None, monto_override=None):
    """
    Ejecuta la causación periódica de un gasto fijo / suscripción sin desembolso previo.
    Genera:
    - Asiento contable: Débito Gasto (51/52) vs Crédito Cuenta por Pagar (2335/2205).
    - Registro vivo en saldo_por_documentos para control de cartera/pago posterior.
    monto_override permite causar fechados/eventuales con el valor digitado (sin tocar el fijo).
    """
    from datetime import date
    negocio_id = prog_row['negocio_id']
    if monto_override is not None:
        monto = float(monto_override or 0.0)
    else:
        monto = float(vars_dict.get('monto_recurrente') or vars_dict.get('monto') or 0.0)
    if monto <= 0:
        return None

    cod_deb = vars_dict.get('cuenta_debito') or '513535'
    cod_cred = vars_dict.get('cuenta_credito') or '233525'
    es_banco = str(cod_cred).startswith(('1110', '1120'))
    
    cta_deb = conn.execute("SELECT id, COALESCE(maneja_terceros, false) AS mt FROM cuentas_puc WHERE codigo = %s AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) AND acepta_movimiento IS TRUE AND activo IS TRUE LIMIT 1", (cod_deb, negocio_id)).fetchone()
        
    cta_cred = conn.execute("SELECT id, maneja_documentos, COALESCE(maneja_terceros, false) AS mt FROM cuentas_puc WHERE codigo = %s AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) AND acepta_movimiento IS TRUE AND activo IS TRUE LIMIT 1", (cod_cred, negocio_id)).fetchone()

    if not cta_deb or not cta_cred:
        return None

    tipo_doc_id = prog_row['tipo_doc_id']
    td_row = conn.execute("SELECT id, codigo, consecutivo, numero_inicio FROM tipos_documento_negocio WHERE id = %s", (tipo_doc_id,)).fetchone()
    if not td_row:
        td_row = conn.execute("SELECT id, codigo, consecutivo, numero_inicio FROM tipos_documento_negocio WHERE negocio_id = %s AND codigo = 'CAU'", (negocio_id,)).fetchone()
    if not td_row:
        td_row = conn.execute("SELECT id, codigo, consecutivo, numero_inicio FROM tipos_documento_negocio WHERE negocio_id = %s LIMIT 1", (negocio_id,)).fetchone()
    
    tipo_doc_codigo = td_row['codigo'] if td_row else 'CAU'
    num_doc = max((td_row['consecutivo'] or 0) + 1, (td_row['numero_inicio'] or 1)) if td_row else 1
    if td_row:
        conn.execute("UPDATE tipos_documento_negocio SET consecutivo = %s WHERE id = %s", (num_doc, td_row['id']))

    numero_documento_str = f"{tipo_doc_codigo}-{num_doc}"
    new_comp_id = conn.execute("SELECT nextval('seq_comprobante_id')").fetchone()[0]
    
    hoy = fecha_override or date.today()
    concepto = vars_dict.get('concepto') or prog_row['descripcion'] or 'Gasto Fijo Recurrente'
    from .rockola import _validar_tercero_id
    tercero_id = vars_dict.get('tercero_id')
    if tercero_id and not _validar_tercero_id(conn, tercero_id):
        return None
    # Tercero por lado segun banderas: cada cuenta solo lleva lo que maneja
    tercero_deb = tercero_id if (cta_deb and cta_deb['mt']) else None
    tercero_cred = tercero_id if (cta_cred and cta_cred['mt']) else None
    centro_utilidad_id = vars_dict.get('centro_utilidad_id') or 1
    desc_gen = f"{'Débito automático programado' if es_banco else 'Causación periódica'}: {concepto}"

    # Asientos Débito (Gasto) con soporte de distribución multi-centro
    distribucion_centros = vars_dict.get('distribucion_centros') or []
    if distribucion_centros and isinstance(distribucion_centros, list) and len(distribucion_centros) > 0:
        for dc in distribucion_centros:
            monto_dc = float(dc.get('monto') or 0.0)
            if monto_dc <= 0:
                continue
            cu_id = int(dc.get('centro_utilidad_id') or centro_utilidad_id or 1)
            cu_nom = (dc.get('centro_nombre') or '').strip()
            pct = dc.get('porcentaje')
            desc_cu = f"Gasto - {concepto}"
            if cu_nom:
                desc_cu += f" ({cu_nom}" + (f" {pct}%" if pct else "") + ")"

            conn.execute("""
                INSERT INTO movimientos_contables
                    (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
                     tipo_documento_id, numero_documento, fecha, tipo_documento, descripcion_general, origen_tipo, centro_utilidad_id)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (negocio_id, new_comp_id, cta_deb['id'], cod_deb, desc_cu, 'debito',
                  monto_dc, 1, tercero_deb, td_row['id'] if td_row else None, numero_documento_str, hoy, tipo_doc_codigo,
                  desc_gen, 'causacion_recurrente', cu_id))
    else:
        # Asiento Débito estándar (100% a un solo centro)
        conn.execute("""
            INSERT INTO movimientos_contables
                (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
                 tipo_documento_id, numero_documento, fecha, tipo_documento, descripcion_general, origen_tipo, centro_utilidad_id)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """, (negocio_id, new_comp_id, cta_deb['id'], cod_deb, f"Gasto - {concepto}", 'debito',
              monto, 1, tercero_deb, td_row['id'] if td_row else None, numero_documento_str, hoy, tipo_doc_codigo,
              desc_gen, 'causacion_recurrente', centro_utilidad_id))

    # Asiento Crédito (Cuenta por Pagar)
    conn.execute("""
        INSERT INTO movimientos_contables
            (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
             tipo_documento_id, numero_documento, fecha, tipo_documento, descripcion_general, origen_tipo, centro_utilidad_id)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
    """, (negocio_id, new_comp_id, cta_cred['id'], cod_cred, (f"Débito automático - {concepto}" if es_banco else f"CxP - {concepto}"), 'credito',
          monto, 1, tercero_cred, td_row['id'] if td_row else None, numero_documento_str, hoy, tipo_doc_codigo,
          desc_gen, 'causacion_recurrente', centro_utilidad_id))

    # Cuota en saldos solo si la contrapartida maneja documentos (una cuenta, una seccion)
    # fecha_hora = vencimiento de la cuota (record dias corridos), no el hoy
    if cta_cred and not es_banco and cta_cred.get('maneja_documentos'):
        _fh_gf = _datetime.datetime(hoy.year, hoy.month, hoy.day, 8, 0, 0)
        conn.execute("""
            INSERT INTO saldo_por_documentos
                (negocio_id, tercero_id, cuenta_id, tipo_documento, numero_documento,
                 monto_original, saldo, usuario_id, fecha_hora, tipo_documento_id, notas)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (negocio_id, tercero_id, cuenta_id, tipo_documento, numero_documento)
            DO UPDATE SET saldo = saldo_por_documentos.saldo + EXCLUDED.saldo, updated_at = NOW()
        """, (negocio_id, tercero_cred, cta_cred['id'], tipo_doc_codigo, str(num_doc),
              monto, monto, 1, _fh_gf, td_row['id'] if td_row else None, concepto))

    return new_comp_id


_last_prog_check_time = 0

def _reportar_fallo_programacion(conn, prog, motivo):
    """Reporta a la agenda (una vez al dia) una programacion que no pudo ejecutarse."""
    import json
    try:
        from .agenda import _asegurar_tabla as _asegurar_agenda
        try:
            _asegurar_agenda()
        except Exception:
            pass
        marca = '[prog:%s]' % prog['id']
        hoy = _dt.now().date().isoformat()
        vars_dict = dict(prog['variables_h'] or {})
        if vars_dict.get('ultimo_reporte_fallo') == hoy:
            return
        venc = prog['proximo_ejecutado']
        try:
            base_venc = venc.date() if hasattr(venc, 'date') else venc
            dias = max(1, (_dt.now().date() - base_venc).days + 1)
            venc_str = base_venc.isoformat()
        except Exception:
            dias = 1
            venc_str = '?'
        desc = prog['descripcion'] or ('programacion %s' % prog['id'])
        texto = 'Sin causar: %s (vencia %s, dia %d intentando): %s %s' % (desc, venc_str, dias, motivo, marca)
        row = conn.execute(
            "SELECT id FROM agenda_items WHERE categoria = 'tesoreria' AND texto LIKE %s "
            "AND completado = FALSE LIMIT 1", ('%' + marca + '%',)).fetchone()
        if row:
            conn.execute("UPDATE agenda_items SET texto = %s WHERE id = %s", (texto, row['id']))
        else:
            conn.execute("INSERT INTO agenda_items (texto, categoria) VALUES (%s, 'tesoreria')", (texto,))
        vars_dict['ultimo_reporte_fallo'] = hoy
        conn.execute("UPDATE programaciones_contables SET variables_h = %s WHERE id = %s",
                     (json.dumps(vars_dict), prog['id']))
        conn.commit()
    except Exception as e:
        try:
            conn.rollback()
        except Exception:
            pass
        print('[programaciones_contables] no se pudo reportar fallo prog %s: %s' % (prog['id'], e))


def _cerrar_reporte_programacion(conn, prog):
    """Cierra el pendiente de agenda si la programacion ya ejecuto OK."""
    try:
        marca = '[prog:%s]' % prog['id']
        row = conn.execute(
            "SELECT id FROM agenda_items WHERE categoria = 'tesoreria' AND texto LIKE %s "
            "AND completado = FALSE LIMIT 1", ('%' + marca + '%',)).fetchone()
        if row:
            conn.execute("UPDATE agenda_items SET completado = TRUE, completado_en = NOW() WHERE id = %s", (row['id'],))
            conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass


def verificar_y_ejecutar_programaciones(conn=None, app=None, forzar=False):
    """
    Verifica y ejecuta de forma segura e idempotente las amortizaciones, suscripciones recurrentes y asientos programados.
    Se ejecuta tanto desde llamadas reactivas (al cargar reportes o módulos de contabilidad/inventarios)
    como desde el scheduler / cron en segundo plano.
    """
    global _last_prog_check_time
    import time
    ahora_ts = time.time()
    if not forzar and (ahora_ts - _last_prog_check_time < 30) and conn is None:
        return

    should_close = False
    if conn is None:
        if app is not None:
            with app.app_context():
                from app.db import get_db_connection
                conn = get_db_connection()
                should_close = True
        else:
            try:
                from app.db import get_db_connection
                conn = get_db_connection()
                should_close = True
            except Exception:
                return

    try:
        _asegurar_tablas(conn)
        ahora = _dt.now()
        # Usamos FOR UPDATE OF p SKIP LOCKED para concurrencia limpia entre workers/threads
        progs = conn.execute("""
            SELECT p.*, t.codigo AS tipo_codigo
            FROM programaciones_contables p
            JOIN tipos_documento_negocio t ON t.id = p.tipo_doc_id
            WHERE p.activo = TRUE
              AND (p.proximo_ejecutado IS NULL OR p.proximo_ejecutado <= %s)
            ORDER BY p.id ASC
            FOR UPDATE OF p SKIP LOCKED
        """, (ahora,)).fetchall()

        for p in progs:
            resultado = 'ok'
            vars_dict = dict(p['variables_h'] or {})
            is_amort = bool(vars_dict.get('cuenta_debito') and vars_dict.get('cuenta_credito') and vars_dict.get('movimiento_origen_id'))
            try:
                if is_amort:
                    from dateutil.relativedelta import relativedelta
                    from datetime import time, datetime
                    ejecutados = []
                    while True:
                        sig_cuota_str = vars_dict.get('proxima_fecha_cuota')
                        cuotas_rest = vars_dict.get('cuotas_restantes', 0)
                        if not sig_cuota_str or cuotas_rest <= 0:
                            break

                        dt_sig_cuota = datetime.strptime(str(sig_cuota_str)[:10], '%Y-%m-%d')
                        proximo_dt = datetime.combine(dt_sig_cuota.date(), time(8, 0))

                        # Si la fecha de la cuota es futura (> ahora), no la causamos todavía
                        if proximo_dt > ahora:
                            proximo = proximo_dt
                            break

                        # Ejecutar la cuota vencida
                        comp_id = _ejecutar_asiento_amortizacion(conn, p, vars_dict)
                        conn.commit()
                        if comp_id:
                            ejecutados.append(comp_id)

                        # Recargar estado de la programación
                        p_updated = conn.execute("SELECT variables_h, activo FROM programaciones_contables WHERE id = %s", (p['id'],)).fetchone()
                        if not p_updated or not p_updated['activo']:
                            proximo = None
                            break
                        vars_dict = dict(p_updated['variables_h'] or {})

                    if vars_dict.get('cuotas_restantes', 0) > 0 and vars_dict.get('proxima_fecha_cuota'):
                        dt_sig = datetime.strptime(str(vars_dict['proxima_fecha_cuota'])[:10], '%Y-%m-%d')
                        proximo = datetime.combine(dt_sig.date(), time(8, 0))
                    else:
                        proximo = None
                    resultado = f"ok comp={','.join(map(str, ejecutados))}" if ejecutados else "amortizacion_al_dia"
                    if ejecutados:
                        _cerrar_reporte_programacion(conn, p)

                elif vars_dict.get('tipo_programacion') == 'gasto_eventual' or (vars_dict.get('tipo_programacion') == 'gasto_fechado' and not float(vars_dict.get('monto_recurrente') or vars_dict.get('monto') or 0.0)):
                    # Gastos programables: el eventual nunca causa solo (checklist mensual);
                    # el fechado sin valor avisa en agenda y espera digitación. Sin catch-up.
                    if vars_dict.get('tipo_programacion') == 'gasto_eventual':
                        resultado = 'eventual (checklist mensual)'
                        proximo = p['proximo_ejecutado']
                    else:
                        resultado = 'espera_valor (digitar monto)'
                        proximo = p['proximo_ejecutado']
                        _reportar_fallo_programacion(conn, p, 'Digitar valor para causar')
                elif vars_dict.get('tipo_programacion') in ('gasto_fijo_recurrente', 'gasto_fechado') or vars_dict.get('monto_recurrente'):
                    # Catch-up: ejecutar todos los vencimientos atrasados (tope 36),
                    # cada asiento fechado a su vencimiento, periodo por periodo.
                    ejecutados_gf = []
                    _guard_gf = 0
                    _venc_gf = p['proximo_ejecutado']
                    while _venc_gf is not None and _venc_gf <= ahora and _guard_gf < 36:
                        _guard_gf += 1
                        _f_gf = _venc_gf.date() if hasattr(_venc_gf, 'date') else _venc_gf
                        _comp_gf = _ejecutar_asiento_gasto_recurrente(conn, p, vars_dict, fecha_override=_f_gf)
                        conn.commit()
                        if not _comp_gf:
                            break
                        ejecutados_gf.append(_comp_gf)
                        _venc_gf = _calcular_proximo(p['frecuencia'], p['dia_semana'], p['dia_mes'], p['hora'], desde=_venc_gf)
                    if ejecutados_gf:
                        resultado = f'ok comp={",".join(map(str, ejecutados_gf))}'
                        proximo = _venc_gf
                        _cerrar_reporte_programacion(conn, p)
                    elif _venc_gf is not None and _venc_gf > ahora:
                        resultado = 'al_dia'
                        proximo = _venc_gf
                    else:
                        # Sin comprobante (monto o cuentas invalidos): no avanzar,
                        # conservar el vencimiento para reintentar y dejar error visible.
                        resultado = 'error_sin_comprobante (verificar monto y cuentas)'
                        proximo = p['proximo_ejecutado']
                        _reportar_fallo_programacion(conn, p, resultado)
                else:
                    comp_id = _ejecutar_asiento_automatico(
                        conn, p['negocio_id'], p['tipo_codigo'],
                        vars_dict,
                        descripcion_override=p['descripcion']
                    )
                    conn.commit()
                    if comp_id:
                        resultado = f'ok comp={comp_id}'
                        # Avanzar un periodo desde el vencimiento: catch-up progresivo
                        proximo = _calcular_proximo(p['frecuencia'], p['dia_semana'], p['dia_mes'], p['hora'], desde=p['proximo_ejecutado'])
                        _cerrar_reporte_programacion(conn, p)
                    else:
                        resultado = 'sin_parametrizacion'
                        proximo = p['proximo_ejecutado']
                        _reportar_fallo_programacion(conn, p, resultado)

            except Exception as e:
                try: conn.rollback()
                except Exception: pass
                resultado = f'error: {str(e)[:80]}'
                proximo = p['proximo_ejecutado']
                _reportar_fallo_programacion(conn, p, resultado)

            conn.execute(
                "UPDATE programaciones_contables "
                "SET ultimo_ejecutado=%s, proximo_ejecutado=%s, ultimo_resultado=%s WHERE id=%s",
                (ahora, proximo, resultado, p['id'])
            )
            conn.commit()

        _last_prog_check_time = ahora_ts
    except Exception as e:
        print(f"[programaciones_contables] error en ejecucion: {e}")
    finally:
        if should_close and conn:
            try: conn.close()
            except Exception: pass


def ejecutar_programaciones_job(app=None):
    verificar_y_ejecutar_programaciones(app=app, forzar=True)


def job_verificar_programaciones():
    verificar_y_ejecutar_programaciones(forzar=True)


@bp.before_request
def _check_programaciones_contabilidad():
    if request.method == 'GET' and not request.path.startswith('/static/'):
        verificar_y_ejecutar_programaciones()



def obtener_siguiente_consecutivo(conn, negocio_id, tipo_doc_identificador):
    """
    Función centralizada para resolver el consecutivo de un documento.
    Soporta búsqueda por ID (entero) o por Nombre/Código (cadena fallback).
    """
    if isinstance(tipo_doc_identificador, int) or (isinstance(tipo_doc_identificador, str) and tipo_doc_identificador.isdigit()):
        td = conn.execute("""
            SELECT id, consecutivo, numero_inicio, es_interno
            FROM tipos_documento_negocio
            WHERE negocio_id = %s AND id = %s
        """, (negocio_id, int(tipo_doc_identificador))).fetchone()
    else:
        td = conn.execute("""
            SELECT id, consecutivo, numero_inicio, es_interno
            FROM tipos_documento_negocio
            WHERE negocio_id = %s AND (UPPER(nombre) = %s OR UPPER(codigo) = %s)
        """, (negocio_id, str(tipo_doc_identificador).upper(), str(tipo_doc_identificador).upper())).fetchone()
    
    if not td:
        return None, True
        
    es_interno = td['es_interno'] if td['es_interno'] is not None else True
    
    if es_interno:
        num = max((td['consecutivo'] or 0) + 1, (td['numero_inicio'] or 1))
        conn.execute("""
            UPDATE tipos_documento_negocio
            SET consecutivo = %s
            WHERE id = %s
        """, (num, td['id']))
        return str(num), True
    else:
        return None, False


def _verificar_periodo_cerrado(conn, negocio_id, fecha):
    """
    Verifica si el periodo correspondiente a 'fecha' (formato YYYY-MM-DD, date o datetime)
    está cerrado para el negocio. Lanza un Exception si lo está.
    """
    if not fecha:
        return
    # Convertir fecha a string YYYY-MM
    if hasattr(fecha, 'strftime'):
        periodo = fecha.strftime('%Y-%m')
    else:
        # Asumiendo string YYYY-MM-DD o similar
        parts = str(fecha).split('-')
        if len(parts) >= 2:
            periodo = f"{parts[0]}-{parts[1]}"
        else:
            return
            
    res = conn.execute("""
        SELECT 1 FROM cierres_periodos 
        WHERE negocio_id = %s AND periodo = %s
    """, (negocio_id, periodo)).fetchone()
    if res:
        raise Exception(f"El periodo contable {periodo} esta cerrado y no admite modificaciones.")


# ── Motor contable ────────────────────────────────────────────

def _tercero_linea(variables, var_codigo, tipo_mov, defecto):
    """Tercero por linea: variables["tercero_D_<var>"|"tercero_C_<var>"],
    respaldo variables["tercero_<var>"], defecto el tercero del llamado."""
    if var_codigo and isinstance(variables, dict):
        for k in ('tercero_%s_%s' % (tipo_mov, var_codigo),
                  'tercero_%s' % var_codigo):
            v = variables.get(k)
            if v not in (None, ''):
                try:
                    return int(v)
                except (TypeError, ValueError):
                    return defecto
    return defecto


def _cuenta_linea(conn, negocio_id, variables, var_codigo, tipo_mov,
                  defecto_id, defecto_codigo, defecto_nombre):
    """Cuenta por linea: variables["cuenta_D_<var>"|"cuenta_C_<var>"] validada
    en PUC; si no viene o es invalida, la cuenta de la plantilla."""
    if var_codigo and isinstance(variables, dict):
        for k in ('cuenta_%s_%s' % (tipo_mov, var_codigo),
                  'cuenta_%s' % var_codigo):
            v = variables.get(k)
            if v in (None, ''):
                continue
            try:
                cid = int(v)
            except (TypeError, ValueError):
                return defecto_id, defecto_codigo, defecto_nombre
            r = conn.execute(
                "SELECT codigo, nombre FROM cuentas_puc WHERE id = %s"
                " AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL)",
                (cid, negocio_id)).fetchone()
            if r:
                return cid, r['codigo'], r['nombre']
            return defecto_id, defecto_codigo, defecto_nombre
    return defecto_id, defecto_codigo, defecto_nombre


def _ejecutar_asiento_automatico(conn, negocio_id, tipo_doc_identificador, variables,
                                  registrado_por=None, fecha=None, descripcion_override=None,
                                  origen_tipo=None, origen_id=None,
                                  metodo_pago=None, tercero_id=None,
                                  tipo_documento_fisico=None, documento_numero_fisico=None,
                                  centro_utilidad_id=None):
    """
    Motor parametrizable best-effort.
    Retorna comprobante_id (int) o None si no hay parametrización activa.
    conn: abierta, el llamador hace commit/rollback.
    """
    if isinstance(tipo_doc_identificador, int) or (isinstance(tipo_doc_identificador, str) and tipo_doc_identificador.isdigit()):
        tipo_doc = conn.execute(
            "SELECT id, nombre, consecutivo, numero_inicio, tipo_movimiento, codigo FROM tipos_documento_negocio "
            "WHERE negocio_id=%s AND id=%s",
            (negocio_id, int(tipo_doc_identificador))
        ).fetchone()
    else:
        tipo_doc = conn.execute(
            "SELECT id, nombre, consecutivo, numero_inicio, tipo_movimiento, codigo FROM tipos_documento_negocio "
            "WHERE negocio_id=%s AND (UPPER(nombre)=%s OR UPPER(codigo)=%s)",
            (negocio_id, str(tipo_doc_identificador).upper(), str(tipo_doc_identificador).upper())
        ).fetchone()

    if not tipo_doc:
        return None

    tipo_doc_codigo = tipo_doc['codigo'] or tipo_doc['nombre'].upper().replace(' ', '_')

    param = conn.execute(
        "SELECT id, descripcion_asiento FROM parametros_contables_negocio "
        "WHERE negocio_id=%s AND tipo_doc_id=%s AND activo=TRUE",
        (negocio_id, tipo_doc['id'])
    ).fetchone()
    if not param:
        return None

    lineas_raw = conn.execute("""
        SELECT l.cuenta_puc_id, l.tipo_mov, l.origen,
               l.valor_fijo, l.formula, l.orden,
               c.codigo AS cuenta_codigo, c.nombre AS cuenta_nombre,
               v.codigo AS var_codigo, l.cuenta_dinamica
        FROM parametros_lineas_contables l
        JOIN cuentas_puc c ON c.id = l.cuenta_puc_id
        LEFT JOIN modulo_variables_contables v ON v.id = l.variable_id
        WHERE l.parametro_id = %s AND l.activo = TRUE
        ORDER BY l.orden
    """, (param['id'],)).fetchall()

    # Resolver cuentas dinámicas en líneas de plantilla
    lineas = []
    for l in lineas_raw:
        row = dict(l)
        if row.get('cuenta_dinamica'):
            cuenta_res = None
            if row['cuenta_dinamica'] == 'metodo_pago_pago' and metodo_pago:
                pm = conn.execute(
                    "SELECT COALESCE(cuenta_pago_id, cuenta_id) AS cuenta_pago_id FROM parametros_metodos_pago_negocio WHERE negocio_id = %s AND metodo_codigo = %s",
                    (negocio_id, metodo_pago)
                ).fetchone()
                if pm and pm['cuenta_pago_id']:
                    cuenta_res = pm['cuenta_pago_id']
            elif row['cuenta_dinamica'] == 'metodo_pago_recaudo' and metodo_pago:
                pm = conn.execute(
                    "SELECT COALESCE(cuenta_recaudo_id, cuenta_id) AS cuenta_recaudo_id FROM parametros_metodos_pago_negocio WHERE negocio_id = %s AND metodo_codigo = %s",
                    (negocio_id, metodo_pago)
                ).fetchone()
                if pm and pm['cuenta_recaudo_id']:
                    cuenta_res = pm['cuenta_recaudo_id']
            
            if cuenta_res:
                c_puc = conn.execute("SELECT codigo, nombre FROM cuentas_puc WHERE id = %s", (cuenta_res,)).fetchone()
                if c_puc:
                    row['cuenta_puc_id'] = cuenta_res
                    row['cuenta_codigo'] = c_puc['codigo']
                    row['cuenta_nombre'] = c_puc['nombre']
        lineas.append(row)

    # ── NUEVO: Parametrización de ingresos por categoría ──────────────
    categorized_revenue_dec = Decimal('0.00')
    injected_revenue_movs = []
    
    if tipo_doc.get('tipo_movimiento') == 'venta' and origen_tipo == 'pedido' and origen_id:
        try:
            items_mov = conn.execute("""
                SELECT pi.producto_id, pi.cantidad, pi.precio_unitario, p.categoria, p.nombre AS producto_nombre
                FROM pedido_items pi
                JOIN productos p ON p.id = pi.producto_id
                WHERE pi.pedido_id = %s
            """, (int(origen_id),)).fetchall()
            
            for item in items_mov:
                if item['categoria']:
                    gi = conn.execute("""
                        SELECT gi.cuenta_ingre_id, c.codigo AS cod_ingre, c.nombre AS nom_ingre
                        FROM grupos_inventario gi
                        JOIN cuentas_puc c ON c.id = gi.cuenta_ingre_id
                        WHERE gi.negocio_id = %s AND gi.nombre = %s
                    """, (negocio_id, item['categoria'])).fetchone()
                    
                    if gi and gi['cuenta_ingre_id']:
                        subtotal_item_dec = (Decimal(str(item['cantidad'] or 0)) * Decimal(str(item['precio_unitario'] or 0))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                        if subtotal_item_dec > 0:
                            categorized_revenue_dec += subtotal_item_dec
                            injected_revenue_movs.append({
                                'cuenta_puc_id': gi['cuenta_ingre_id'],
                                'cuenta_codigo': gi['cod_ingre'],
                                'concepto':      f"Venta: {item['producto_nombre']}",
                                'tipo_mov':      'C', # Crédito para ingresos
                                'monto':         float(subtotal_item_dec),
                                'producto_id':   item['producto_id'],
                            })
                            
            if 'subtotal_venta' in variables:
                sub_dec = Decimal(str(variables['subtotal_venta'] or 0))
                variables['subtotal_venta'] = float(max(Decimal('0.00'), sub_dec - categorized_revenue_dec))
        except Exception as e_rev:
            print(f"[cont] Error calculando ingresos por categoria: {e_rev}")

    pos_amounts = {}
    mov_list = []

    for idx, linea in enumerate(lineas, start=1):
        origen = linea['origen']
        monto = 0.0
        if origen == 'F':
            monto = float(linea['valor_fijo'] or 0)
        elif origen == 'H':
            monto = float(variables.get(linea['var_codigo'] or '', 0))
        elif origen == 'C':
            formula = linea['formula'] or '0'
            def _repl(m, _pa=dict(pos_amounts)):
                return str(_pa.get(int(m.group(1)), 0.0))
            formula_eval = re.sub(r'L(\d+)', _repl, formula)
            try:
                monto = float(eval(formula_eval, {"__builtins__": {}}, {}))  # noqa: S307
            except Exception:
                monto = 0.0
        pos_amounts[idx] = monto
        if monto != 0 and origen != 'M':
            _cid, _ccod, _cnom = _cuenta_linea(
                conn, negocio_id, variables, linea.get('var_codigo'),
                linea['tipo_mov'], linea['cuenta_puc_id'],
                linea['cuenta_codigo'], linea['cuenta_nombre'])
            mov_list.append({
                'cuenta_puc_id': _cid,
                'cuenta_codigo': _ccod,
                'concepto':      _cnom,
                'tipo_mov':      linea['tipo_mov'],
                'monto':         abs(monto),
                'var_codigo':    linea.get('var_codigo'),
                'tercero_id':    _tercero_linea(variables, linea.get('var_codigo'),
                                               linea['tipo_mov'], tercero_id),
            })

    # Agregar líneas de ingresos categorizados (si existen)
    mov_list.extend(injected_revenue_movs)

    # Inyección automática de líneas de inventario (14x) por cada producto si contab_entradas_categoria está habilitado
    cfg_contab = conn.execute("SELECT contab_entradas_categoria FROM config_contabilidad_negocio WHERE negocio_id = %s", (negocio_id,)).fetchone()
    if cfg_contab and cfg_contab['contab_entradas_categoria'] and tipo_doc.get('tipo_movimiento') == 'entrada' and tipo_documento_fisico and documento_numero_fisico:
        # Buscar los items reales ingresados para esta entrada en movimientos_inventario
        items_mov = conn.execute("""
            SELECT m.producto_id, m.cantidad, m.valor_unitario, m.valor_total, p.categoria, p.nombre AS producto_nombre
            FROM movimientos_inventario m
            JOIN productos p ON p.id = m.producto_id
            WHERE m.negocio_id = %s AND m.tipo_documento = %s AND m.documento_numero = %s
        """, (negocio_id, tipo_documento_fisico, documento_numero_fisico)).fetchall()
        
        # Inyección individualizada por ítem con producto_id estricto
        # Si la plantilla ya tenía una línea genérica de inventario (14x) sin producto_id, se remueve para dar paso al desglose real
        mov_list = [m for m in mov_list if not (m.get('tipo_mov') == 'D' and str(m.get('cuenta_codigo', '')).startswith('14') and not m.get('producto_id'))]
        
        puc_14_default = None
        for item in items_mov:
            gi = None
            if item['categoria']:
                gi = conn.execute("""
                    SELECT gi.cuenta_inve_id, c.codigo AS cod_inve, c.nombre AS nom_inve
                    FROM grupos_inventario gi
                    JOIN cuentas_puc c ON c.id = gi.cuenta_inve_id
                    WHERE gi.negocio_id = %s AND gi.nombre = %s
                """, (negocio_id, item['categoria'])).fetchone()
            
            cuenta_inve_id = gi['cuenta_inve_id'] if (gi and gi['cuenta_inve_id']) else None
            cod_inve = gi['cod_inve'] if gi else None
            
            if not cuenta_inve_id:
                if not puc_14_default:
                    rp_14 = conn.execute("""
                        SELECT id, codigo FROM cuentas_puc 
                        WHERE (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) AND codigo LIKE '1405%%' AND acepta_movimiento IS TRUE AND LENGTH(codigo) >= 6
                        ORDER BY codigo ASC LIMIT 1
                    """, (negocio_id,)).fetchone()
                    puc_14_default = rp_14 if rp_14 else {'id': 131, 'codigo': '140505'}
                cuenta_inve_id = puc_14_default['id']
                cod_inve = puc_14_default['codigo']
                
            if item.get('valor_total') is not None:
                val_total_dec = Decimal(str(item['valor_total'])).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            else:
                val_total_dec = (Decimal(str(item['cantidad'] or 0)) * Decimal(str(item.get('valor_unitario') or 0))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            if val_total_dec > 0:
                mov_list.append({
                    'cuenta_puc_id': cuenta_inve_id,
                    'cuenta_codigo': cod_inve,
                    'concepto':      f"Inv: {item['producto_nombre']}",
                    'tipo_mov':      'D', # Débito en compras/entradas
                    'monto':         float(val_total_dec),
                    'producto_id':   item['producto_id'],
                })

    # Inyección automática de líneas de costo de venta (61x debit) y baja de inventario (14x credit) por cada producto si contab_costos_categoria está habilitado
    if tipo_doc.get('tipo_movimiento') == 'venta' and origen_tipo == 'pedido' and origen_id:
        cfg_costos = conn.execute("SELECT contab_costos_categoria FROM config_contabilidad_negocio WHERE negocio_id = %s", (negocio_id,)).fetchone()
        if cfg_costos and cfg_costos['contab_costos_categoria']:
            try:
                # Query the actual inventory movements generated for this sale (ingredients / discounted products)
                items_mov = conn.execute("""
                    SELECT m.producto_id, m.cantidad, m.costo_und, p.categoria, p.nombre AS producto_nombre,
                           m.producto_padre_id, m.tipo, m.motivo, m.valor_unitario
                    FROM movimientos_inventario m
                    JOIN productos p ON p.id = m.producto_id
                    WHERE m.negocio_id = %s AND m.referencia_id = %s AND m.referencia_tipo IN ('pedido', 'pedido_tienda', 'pedido_restaurante')
                """, (negocio_id, int(origen_id))).fetchall()
                
                debitos_costos = {} # Key: (cuenta_puc_id, cuenta_codigo, concepto) -> {'monto_dec': Decimal, 'producto_padre_id': pid}
                
                puc_14_default = None
                puc_61_default = None

                for item in items_mov:
                    # Inyección automática de asientos para ajustes en caliente vinculados a la factura
                    if item['motivo'] == 'ajuste':
                        val_u = item.get('valor_unitario') if item.get('valor_unitario') is not None else (item.get('costo_und') or 0)
                        total_adj_dec = (Decimal(str(item['cantidad'] or 0)) * Decimal(str(val_u or 0))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                        if total_adj_dec > 0:
                            gi_adj = None
                            if item['categoria']:
                                gi_adj = conn.execute("""
                                    SELECT gi.cuenta_inve_id, gi.cuenta_ajuste_favor_id, gi.cuenta_ajuste_contra_id,
                                           c_inv.codigo AS cod_inve, c_inv.nombre AS nom_inve,
                                           c_fav.codigo AS cod_fav, c_fav.nombre AS nom_fav,
                                           c_con.codigo AS cod_con, c_con.nombre AS nom_con
                                    FROM grupos_inventario gi
                                    LEFT JOIN cuentas_puc c_inv ON c_inv.id = gi.cuenta_inve_id
                                    LEFT JOIN cuentas_puc c_fav ON c_fav.id = gi.cuenta_ajuste_favor_id
                                    LEFT JOIN cuentas_puc c_con ON c_con.id = gi.cuenta_ajuste_contra_id
                                    WHERE gi.negocio_id = %s AND gi.nombre = %s
                                """, (negocio_id, item['categoria'])).fetchone()

                            cod_inv = gi_adj['cod_inve'] if (gi_adj and gi_adj['cod_inve']) else '140505'
                            id_inv = gi_adj['cuenta_inve_id'] if (gi_adj and gi_adj['cuenta_inve_id']) else None

                            if item['tipo'] == 'entrada':
                                # Ajuste Físico (+): Débito Inventario (14x), Crédito Ingreso Ajuste (41x / 42x)
                                cod_fav = gi_adj['cod_fav'] if (gi_adj and gi_adj['cod_fav']) else '429505'
                                id_fav = gi_adj['cuenta_ajuste_favor_id'] if (gi_adj and gi_adj['cuenta_ajuste_favor_id']) else None
                                mov_list.append({
                                    'cuenta_puc_id': id_inv,
                                    'cuenta_codigo': cod_inv,
                                    'concepto':      f"Inv: {item['producto_nombre']}",
                                    'tipo_mov':      'D',
                                    'monto':         float(total_adj_dec),
                                })
                                mov_list.append({
                                    'cuenta_puc_id': id_fav,
                                    'cuenta_codigo': cod_fav,
                                    'concepto':      f"Ajuste Físico (+): Insumo {item['producto_nombre']}",
                                    'tipo_mov':      'C',
                                    'monto':         float(total_adj_dec),
                                })
                            else:
                                # Ajuste Físico (-): Débito Gasto Ajuste (5x / 6x), Crédito Inventario (14x)
                                cod_con = gi_adj['cod_con'] if (gi_adj and gi_adj['cod_con']) else '539505'
                                id_con = gi_adj['cuenta_ajuste_contra_id'] if (gi_adj and gi_adj['cuenta_ajuste_contra_id']) else None
                                mov_list.append({
                                    'cuenta_puc_id': id_con,
                                    'cuenta_codigo': cod_con,
                                    'concepto':      f"Ajuste Físico (-): Insumo {item['producto_nombre']}",
                                    'tipo_mov':      'D',
                                    'monto':         float(total_adj_dec),
                                })
                                mov_list.append({
                                    'cuenta_puc_id': id_inv,
                                    'cuenta_codigo': cod_inv,
                                    'concepto':      f"Inv: {item['producto_nombre']}",
                                    'tipo_mov':      'C',
                                    'monto':         float(total_adj_dec),
                                })
                        continue

                    costo_dec = (Decimal(str(item['cantidad'] or 0)) * Decimal(str(item['costo_und'] or 0))).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                    if costo_dec > 0:
                        # 1. Crédito en inventario (14x) usando la categoría del ingrediente/componente
                        gi_ing = None
                        if item['categoria']:
                            gi_ing = conn.execute("""
                                SELECT gi.cuenta_inve_id, c_inv.codigo AS cod_inve, c_inv.nombre AS nom_inve
                                FROM grupos_inventario gi
                                LEFT JOIN cuentas_puc c_inv ON c_inv.id = gi.cuenta_inve_id
                                WHERE gi.negocio_id = %s AND gi.nombre = %s
                            """, (negocio_id, item['categoria'])).fetchone()
                        
                        if not gi_ing or not gi_ing['cuenta_inve_id']:
                            if not puc_14_default:
                                rp_14 = conn.execute("""
                                    SELECT id, codigo, nombre FROM cuentas_puc 
                                    WHERE (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) AND codigo LIKE '1405%%' AND acepta_movimiento IS TRUE AND LENGTH(codigo) >= 6
                                    ORDER BY codigo ASC LIMIT 1
                                """, (negocio_id,)).fetchone()
                                puc_14_default = rp_14 if rp_14 else {'id': 131, 'codigo': '140505', 'nombre': 'Materias primas'}
                            gi_ing_id = puc_14_default['id']
                            gi_ing_cod = puc_14_default['codigo']
                        else:
                            gi_ing_id = gi_ing['cuenta_inve_id']
                            gi_ing_cod = gi_ing['cod_inve']
                        
                        # 2. Débito en costo de venta (61x) acumulado bajo la categoría del producto vendido (sándwich)
                        p_padre_id = item['producto_padre_id']
                        if p_padre_id:
                            padre = conn.execute("SELECT nombre, categoria FROM productos WHERE id = %s", (p_padre_id,)).fetchone()
                            if padre:
                                sold_name = padre['nombre']
                                sold_cat = padre['categoria']
                            else:
                                sold_name = item['producto_nombre']
                                sold_cat = item['categoria']
                        else:
                            sold_name = item['producto_nombre']
                            sold_cat = item['categoria']
                            
                        gi_sold = None
                        if sold_cat:
                            gi_sold = conn.execute("""
                                SELECT gi.cuenta_cos_id, c_cos.codigo AS cod_costo, c_cos.nombre AS nom_costo
                                FROM grupos_inventario gi
                                LEFT JOIN cuentas_puc c_cos ON c_cos.id = gi.cuenta_cos_id
                                WHERE gi.negocio_id = %s AND gi.nombre = %s
                            """, (negocio_id, sold_cat)).fetchone()
                            
                        if not gi_sold or not gi_sold['cuenta_cos_id']:
                            if not puc_61_default:
                                rp_61 = conn.execute("""
                                    SELECT id, codigo, nombre FROM cuentas_puc 
                                    WHERE (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) AND codigo LIKE '6140%%' AND acepta_movimiento IS TRUE AND LENGTH(codigo) >= 6
                                    ORDER BY codigo ASC LIMIT 1
                                """, (negocio_id,)).fetchone()
                                puc_61_default = rp_61 if rp_61 else {'id': 136, 'codigo': '614005', 'nombre': 'Costo de ventas restaurantes'}
                            gi_cos_id = puc_61_default['id']
                            gi_cos_cod = puc_61_default['codigo']
                        else:
                            gi_cos_id = gi_sold['cuenta_cos_id']
                            gi_cos_cod = gi_sold['cod_costo']

                        monto_costo_flt = float(costo_dec)
                        mov_list.append({
                            'cuenta_puc_id': gi_ing_id,
                            'cuenta_codigo': gi_ing_cod,
                            'concepto':      f"Baja Inv: {item['producto_nombre']}",
                            'tipo_mov':      'C',
                            'monto':         monto_costo_flt,
                            'producto_id':   item['producto_id'],
                            'producto_padre_id': item['producto_padre_id'],
                        })
                        
                        key = (gi_cos_id, gi_cos_cod, f"Costo Venta: {sold_name}")
                        if key not in debitos_costos:
                            debitos_costos[key] = {'monto_dec': Decimal('0.00'), 'producto_padre_id': p_padre_id}
                        debitos_costos[key]['monto_dec'] += costo_dec
                
                # Agregar los débitos de costo agrupados por producto vendido
                for (cuenta_puc_id, cuenta_codigo, concepto), datos in debitos_costos.items():
                    monto_deb = float(datos['monto_dec'].quantize(Decimal('0.01'), rounding=ROUND_HALF_UP))
                    if monto_deb > 0:
                        mov_list.append({
                            'cuenta_puc_id': cuenta_puc_id,
                            'cuenta_codigo': cuenta_codigo,
                            'concepto':      concepto,
                            'tipo_mov':      'D',
                            'monto':         monto_deb,
                            'producto_id':   datos['producto_padre_id'],
                            'producto_padre_id': datos['producto_padre_id'],
                        })
            except Exception as e_costos:
                print(f"[cont] Error calculando costo de ventas/inventarios por categoria: {e_costos}")

    # Inyección automática de contrapartida de método de pago (soporta pagos mixtos en ventas)
    tipo_mov_negocio = tipo_doc.get('tipo_movimiento')
    pagos_desglosados = []
    if tipo_mov_negocio == 'venta' and origen_tipo == 'pedido' and origen_id:
        try:
            pagos_db = conn.execute("""
                SELECT metodo_codigo, metodo_nombre, monto
                FROM pedido_pagos
                WHERE pedido_id = %s
                ORDER BY id
            """, (int(origen_id),)).fetchall()
            if pagos_db:
                pagos_desglosados = [dict(p) for p in pagos_db if float(p.get('monto') or 0) > 0]
        except Exception as _e_pp:
            print(f"[cont] Error leyendo pedido_pagos para pedido {origen_id}: {_e_pp}")

    if pagos_desglosados and tipo_mov_negocio == 'venta':
        # Remover de mov_list cualquier cuenta de recaudo previa o genérica de caja/bancos (11*) sin producto_id
        # para que los pagos reales desglosados tomen su lugar sin duplicar débitos.
        mov_list = [m for m in mov_list if not (m.get('tipo_mov') == 'D' and str(m.get('cuenta_codigo', '')).startswith('11') and not m.get('producto_id'))]
        for pago_item in pagos_desglosados:
            cod_met = pago_item.get('metodo_codigo')
            monto_p = float(pago_item.get('monto') or 0.0)
            if monto_p <= 0:
                continue
            row_metodo = conn.execute(
                "SELECT cuenta_recaudo_id FROM parametros_metodos_pago_negocio WHERE negocio_id = %s AND metodo_codigo = %s",
                (negocio_id, cod_met)
            ).fetchone()
            if row_metodo and row_metodo['cuenta_recaudo_id']:
                c_puc = conn.execute("SELECT codigo, nombre FROM cuentas_puc WHERE id = %s", (row_metodo['cuenta_recaudo_id'],)).fetchone()
                if c_puc:
                    mov_list.append({
                        'cuenta_puc_id': row_metodo['cuenta_recaudo_id'],
                        'cuenta_codigo': c_puc['codigo'],
                        'concepto':      f"{c_puc['nombre']} ({pago_item.get('metodo_nombre') or cod_met})",
                        'tipo_mov':      'D',
                        'monto':         monto_p,
                    })
    elif metodo_pago:
        cuenta_metodo = None
        tipo_mov_contra = 'C'
        
        if tipo_mov_negocio == 'entrada':
            row_metodo = conn.execute(
                "SELECT cuenta_pago_id FROM parametros_metodos_pago_negocio WHERE negocio_id = %s AND metodo_codigo = %s",
                (negocio_id, metodo_pago)
            ).fetchone()
            if row_metodo and row_metodo['cuenta_pago_id']:
                cuenta_metodo = row_metodo['cuenta_pago_id']
                tipo_mov_contra = 'C'
        elif tipo_mov_negocio == 'venta':
            row_metodo = conn.execute(
                "SELECT cuenta_recaudo_id FROM parametros_metodos_pago_negocio WHERE negocio_id = %s AND metodo_codigo = %s",
                (negocio_id, metodo_pago)
            ).fetchone()
            if row_metodo and row_metodo['cuenta_recaudo_id']:
                cuenta_metodo = row_metodo['cuenta_recaudo_id']
                tipo_mov_contra = 'D'
                
        if cuenta_metodo:
            c_puc = conn.execute("SELECT codigo, nombre FROM cuentas_puc WHERE id = %s", (cuenta_metodo,)).fetchone()
            if c_puc:
                monto_contra = float(variables.get('total_compra') or variables.get('total_venta') or 0.0)
                if monto_contra > 0:
                    # Evitar duplicar si ya se parametrizó explícitamente (mejor remover de la lista anterior)
                    mov_list = [m for m in mov_list if m['cuenta_puc_id'] != cuenta_metodo]
                    mov_list.append({
                        'cuenta_puc_id': cuenta_metodo,
                        'cuenta_codigo': c_puc['codigo'],
                        'concepto':      c_puc['nombre'],
                        'tipo_mov':      tipo_mov_contra,
                        'monto':         monto_contra,
                    })

    if not mov_list:
        return None

    total_deb  = sum(m['monto'] for m in mov_list if m['tipo_mov'] == 'D')
    total_cred = sum(m['monto'] for m in mov_list if m['tipo_mov'] == 'C')

    # Garantía universal de partida doble: evitar comprobantes descuadrados
    # En ventas existen dos patas independientes:
    # 1. Pata Comercial: Débito 11*/13* (Recaudos/CxC) = Crédito 41*/24* (Ingresos/Impuestos)
    # 2. Pata de Costos: Débito 61* (Costo de Ventas) = Crédito 14* (Baja de Inventario)
    tipo_mov_actual = tipo_doc.get('tipo_movimiento')
    if tipo_mov_actual == 'venta':
        # Cuadre interno pata de costos (61 vs 14)
        lineas_61 = [m for m in mov_list if m['tipo_mov'] == 'D' and str(m.get('cuenta_codigo', '')).startswith('61')]
        lineas_14_cred = [m for m in mov_list if m['tipo_mov'] == 'C' and str(m.get('cuenta_codigo', '')).startswith('14')]
        if lineas_61 and lineas_14_cred:
            tot_61 = sum(m['monto'] for m in lineas_61)
            tot_14 = sum(m['monto'] for m in lineas_14_cred)
            dif_costos = round(tot_61 - tot_14, 2)
            if abs(dif_costos) > 0.005:
                linea_max_61 = max(lineas_61, key=lambda x: x['monto'])
                linea_max_61['monto'] = round(linea_max_61['monto'] - dif_costos, 2)

        # Cuadre interno pata comercial (11/13 vs 41/24) - NUNCA tocar 61 ni 14
        lineas_com_deb = [m for m in mov_list if m['tipo_mov'] == 'D' and not str(m.get('cuenta_codigo', '')).startswith(('61', '14'))]
        lineas_com_cred = [m for m in mov_list if m['tipo_mov'] == 'C' and not str(m.get('cuenta_codigo', '')).startswith(('61', '14'))]
        if lineas_com_deb and lineas_com_cred:
            tot_com_deb = sum(m['monto'] for m in lineas_com_deb)
            tot_com_cred = sum(m['monto'] for m in lineas_com_cred)
            dif_com = round(tot_com_deb - tot_com_cred, 2)
            if abs(dif_com) > 0.005:
                # Ajustar en la línea de ingreso (41) de mayor monto, o en el débito comercial
                lineas_41 = [m for m in lineas_com_cred if str(m.get('cuenta_codigo', '')).startswith('41')]
                if lineas_41:
                    linea_max_41 = max(lineas_41, key=lambda x: x['monto'])
                    linea_max_41['monto'] = round(linea_max_41['monto'] + dif_com, 2)
                else:
                    linea_max_com = max(lineas_com_deb if dif_com > 0 else lineas_com_cred, key=lambda x: x['monto'])
                    if linea_max_com['tipo_mov'] == 'D':
                        linea_max_com['monto'] = round(linea_max_com['monto'] - dif_com, 2)
                    else:
                        linea_max_com['monto'] = round(linea_max_com['monto'] + dif_com, 2)
    elif tipo_mov_actual in ('entrada', 'compra'):
        dif_asiento = round(total_deb - total_cred, 2)
        if abs(dif_asiento) > 0.005:
            lineas_14 = [m for m in mov_list if m['tipo_mov'] == 'D' and str(m.get('cuenta_codigo', '')).startswith('14')]
            if lineas_14:
                linea_max = max(lineas_14, key=lambda x: x['monto'])
                linea_max['monto'] = round(linea_max['monto'] - dif_asiento, 2)
            else:
                linea_max = max(mov_list, key=lambda x: x['monto'])
                if linea_max['tipo_mov'] == 'D':
                    linea_max['monto'] = round(linea_max['monto'] - dif_asiento, 2)
                else:
                    linea_max['monto'] = round(linea_max['monto'] + dif_asiento, 2)
    else:
        dif_asiento = round(total_deb - total_cred, 2)
        if abs(dif_asiento) > 0.005:
            linea_max = max(mov_list, key=lambda x: x['monto'])
            if linea_max['tipo_mov'] == 'D':
                linea_max['monto'] = round(linea_max['monto'] - dif_asiento, 2)
            else:
                linea_max['monto'] = round(linea_max['monto'] + dif_asiento, 2)

    total_deb  = sum(m['monto'] for m in mov_list if m['tipo_mov'] == 'D')
    total_cred = sum(m['monto'] for m in mov_list if m['tipo_mov'] == 'C')
    desc       = descripcion_override or param['descripcion_asiento'] or tipo_doc_codigo
    fecha_uso  = fecha or _date.today()
    _verificar_periodo_cerrado(conn, negocio_id, fecha_uso)

    # Consecutivo contable: si ya viene provisto documento_numero_fisico
    # (resuelto por el llamador), lo usamos directamente sin incrementar el consecutivo.
    # De lo contrario (para documentos que se registran directo desde contabilidad/ventas rápidas sin número),
    # generamos e incrementamos el consecutivo secuencial.
    if documento_numero_fisico:
        numero = f"{tipo_doc_codigo}-{documento_numero_fisico}"
        try:
            num_doc = int(documento_numero_fisico)
        except ValueError:
            num_doc = None
    else:
        num_doc = max((tipo_doc['consecutivo'] or 0) + 1, (tipo_doc['numero_inicio'] or 1))
        conn.execute(
            "UPDATE tipos_documento_negocio SET consecutivo=%s WHERE id=%s",
            (num_doc, tipo_doc['id'])
        )
        numero = f"{tipo_doc_codigo}-{num_doc}"

    comp_id = conn.execute("SELECT nextval('seq_comprobante_id')").fetchone()[0]

    for m in mov_list:
        # Validación y control de saldos por documento
        c_doc = conn.execute("SELECT maneja_documentos, naturaleza FROM cuentas_puc WHERE id = %s", (m['cuenta_puc_id'],)).fetchone()
        if c_doc and c_doc['maneja_documentos']:
            t_id = m.get('tercero_id') or tercero_id
            t_doc = tipo_documento_fisico or tipo_doc_codigo
            d_num = documento_numero_fisico or str(num_doc)
            
            if not t_id:
                raise ValueError("Se requiere seleccionar un tercero para registrar movimientos en una cuenta que maneja documentos.")
            
            es_debito = (m['tipo_mov'] == 'D')
            es_naturaleza_debito = (c_doc['naturaleza'] == 'debito')
            es_incremento = (es_debito == es_naturaleza_debito)
            
            if es_incremento:
                # Nacimiento / Aumento
                existente = conn.execute("""
                    SELECT id, saldo FROM saldo_por_documentos
                    WHERE negocio_id = %s AND tercero_id = %s AND cuenta_id = %s
                      AND tipo_documento_id = %s AND numero_documento = %s
                """, (negocio_id, t_id, m['cuenta_puc_id'], tipo_doc['id'], d_num)).fetchone()
                
                if existente:
                    raise ValueError(
                        f"El documento {t_doc} {d_num} ya existe registrado para este tercero en saldos por documento. "
                        f"No se permite duplicar el documento, incrementar su valor original, "
                        f"ni volver a crear uno nuevo con un saldo diferente."
                    )
                
                conn.execute("""
                    INSERT INTO saldo_por_documentos
                    (negocio_id, tercero_id, cuenta_id, tipo_documento, numero_documento,
                     monto_original, saldo, usuario_id, fecha_hora, tipo_documento_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW(), %s)
                """, (negocio_id, t_id, m['cuenta_puc_id'], t_doc, d_num,
                      m['monto'], m['monto'], registrado_por, tipo_doc['id']))
            else:
                # Reducción / Abono
                existente = conn.execute("""
                    SELECT id, saldo FROM saldo_por_documentos
                    WHERE negocio_id = %s AND tercero_id = %s AND cuenta_id = %s
                      AND tipo_documento_id = %s AND numero_documento = %s
                """, (negocio_id, t_id, m['cuenta_puc_id'], tipo_doc['id'], d_num)).fetchone()
                
                if not existente:
                    raise ValueError(
                        f"El documento {t_doc} {d_num} no existe en saldos por documento. "
                        f"No se puede abonar a un documento inexistente."
                    )
                
                saldo_actual = float(existente['saldo'])
                monto_abono = float(m['monto'])
                
                if monto_abono > saldo_actual:
                    raise ValueError(
                        f"El abono pretendido de ${monto_abono:.2f} supera el saldo pendiente actual del documento "
                        f"{t_doc} {d_num} (Saldo actual: ${saldo_actual:.2f}). Por favor, ajuste el valor del abono "
                        f"para que sea menor o igual al saldo pendiente."
                    )
                
                nuevo_saldo = saldo_actual - monto_abono
                conn.execute("""
                    UPDATE saldo_por_documentos 
                    SET saldo = %s, updated_at = NOW()
                    WHERE id = %s
                """, (nuevo_saldo, existente['id']))

        ins_row = conn.execute("""
            INSERT INTO movimientos_contables
                (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
                 tipo_documento_id, numero_documento, fecha, tipo_documento, origen_tipo, origen_id, descripcion_general,
                 producto_id, producto_padre_id, centro_utilidad_id)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING id
        """, (negocio_id, comp_id, m['cuenta_puc_id'], m['cuenta_codigo'],
              m['concepto'], 'debito' if m['tipo_mov'] == 'D' else 'credito',
              m['monto'], registrado_por, m.get('tercero_id') or tercero_id,
              tipo_doc['id'], (documento_numero_fisico or (str(num_doc) if num_doc is not None else '')), fecha_uso, tipo_doc_codigo, origen_tipo, origen_id, desc,
              m.get('producto_id'), m.get('producto_padre_id'), centro_utilidad_id or 1)).fetchone()

        c_id = ins_row['id'] if ins_row else None
        
        # Sincronizar inmediatamente con movimientos_inventario si aplica:
        if c_id and (documento_numero_fisico or num_doc):
            doc_str = str(documento_numero_fisico or num_doc)
            p_id = m.get('producto_id')
            p_padre = m.get('producto_padre_id')
            cta_cod = str(m.get('cuenta_codigo') or '')
            
            if cta_cod.startswith('14') and m['tipo_mov'] == 'C' and p_id:
                # Línea de inventario 14* credito
                inv_res = conn.execute("""
                    UPDATE movimientos_inventario
                    SET asiento_inventario_id = %s
                    WHERE negocio_id = %s AND (documento_numero = %s OR numero_documento = %s)
                      AND producto_id = %s AND (producto_padre_id = %s OR (producto_padre_id IS NULL AND %s IS NULL))
                      AND asiento_inventario_id IS NULL
                    RETURNING id
                """, (c_id, negocio_id, doc_str, doc_str, p_id, p_padre, p_padre)).fetchone()
                if inv_res and inv_res['id']:
                    try:
                        conn.execute("UPDATE movimientos_contables SET movimiento_inventario_id = %s WHERE id = %s", (inv_res['id'], c_id))
                    except Exception:
                        pass
            elif cta_cod.startswith('61') and m['tipo_mov'] == 'D' and (p_padre or p_id):
                # Línea de costo 61* debito
                t_padre = p_padre or p_id
                cp_res = conn.execute("""
                    UPDATE movimientos_inventario
                    SET asiento_contrapartida_id = %s
                    WHERE negocio_id = %s AND (documento_numero = %s OR numero_documento = %s)
                      AND (producto_padre_id = %s OR (producto_padre_id IS NULL AND producto_id = %s))
                      AND asiento_contrapartida_id IS NULL
                    RETURNING id
                """, (c_id, negocio_id, doc_str, doc_str, t_padre, t_padre)).fetchone()
                if cp_res and cp_res['id']:
                    try:
                        conn.execute("UPDATE movimientos_contables SET movimiento_inventario_id = %s WHERE id = %s AND movimiento_inventario_id IS NULL", (cp_res['id'], c_id))
                    except Exception:
                        pass

    return comp_id


def _tipo_doc_para_modulo(conn, negocio_id, modulo):
    """Retorna el tipo_doc predeterminado (o el primero) vinculado a un módulo por sus variables H."""
    return conn.execute("""
        SELECT DISTINCT t.id, t.codigo, t.consecutivo, t.numero_inicio
        FROM tipos_documento_negocio t
        JOIN parametros_contables_negocio p ON p.tipo_doc_id = t.id AND p.negocio_id = t.negocio_id
        JOIN parametros_lineas_contables l  ON l.parametro_id = p.id AND l.origen = 'H'
        JOIN modulo_variables_contables v   ON v.id = l.variable_id
        WHERE t.negocio_id = %s AND p.activo = TRUE AND v.modulo = %s
        ORDER BY t.predeterminado DESC, t.id
        LIMIT 1
    """, (negocio_id, modulo)).fetchone()


def _ejecutar_asiento_costo_mov(conn, negocio_id, producto_id, cantidad, costo_und,
                                 registrado_por=None, descripcion=None, producto_padre_id=None,
                                 tercero_id=None, fecha=None, centro_utilidad_id=None):
    """
    Genera asiento COGS para una salida de inventario por venta:
      Débito  cuenta_cos  (6x) — costo de ventas
      Crédito cuenta_inve (14x) — sale del inventario
    Busca la cuenta via grupos_inventario usando productos.categoria.
    Retorna comprobante_id o None si no hay grupo configurado.
    """
    # Verify switch
    cfg = conn.execute("SELECT contab_costos_categoria FROM config_contabilidad_negocio WHERE negocio_id = %s", (negocio_id,)).fetchone()
    if not cfg or not cfg['contab_costos_categoria']:
        return None

    producto = conn.execute(
        "SELECT nombre, categoria FROM productos WHERE id=%s AND negocio_id=%s",
        (producto_id, negocio_id)
    ).fetchone()
    if not producto or not producto['categoria']:
        return None

    # Resolve category for the Cost of Sales account (6x)
    cat_costo = producto['categoria']
    if producto_padre_id:
        padre = conn.execute("SELECT categoria, nombre FROM productos WHERE id=%s AND negocio_id=%s", (producto_padre_id, negocio_id)).fetchone()
        if padre and padre['categoria']:
            cat_costo = padre['categoria']

    # Load inventory account of component's category
    grupo_inve = conn.execute("""
        SELECT gi.cuenta_inve_id, c.codigo AS cod_inve, c.nombre AS nom_inve
        FROM grupos_inventario gi
        JOIN cuentas_puc c ON c.id = gi.cuenta_inve_id
        WHERE gi.negocio_id=%s AND gi.nombre=%s
    """, (negocio_id, producto['categoria'])).fetchone()

    # Load cost account of sold product's category
    grupo_costo = conn.execute("""
        SELECT gi.cuenta_cos_id, c.codigo AS cod_cos, c.nombre AS nom_cos
        FROM grupos_inventario gi
        JOIN cuentas_puc c ON c.id = gi.cuenta_cos_id
        WHERE gi.negocio_id=%s AND gi.nombre=%s
    """, (negocio_id, cat_costo)).fetchone()

    if not grupo_inve or not grupo_costo:
        return None

    monto = float(Decimal(str(cantidad)) * Decimal(str(costo_und)))
    if monto <= 0:
        return None

    fecha_uso = fecha or _date.today()
    _verificar_periodo_cerrado(conn, negocio_id, fecha_uso)
    desc = descripcion or f'Costo venta: {producto["nombre"]}'
    cnt = conn.execute(
        "SELECT COUNT(*) AS n FROM comprobantes_contables WHERE negocio_id=%s AND tipo='COSTO_VENTA'",
        (negocio_id,)
    ).fetchone()['n']
    numero = f"AUTO-COSTO_VENTA-{(cnt or 0) + 1}"

    comp_id = conn.execute("SELECT nextval('seq_comprobante_id')").fetchone()[0]
    
    tipo_doc_id = None
    td_row = conn.execute("SELECT id FROM tipos_documento_negocio WHERE negocio_id = %s AND codigo = 'COSTO_VENTA'", (negocio_id,)).fetchone()
    if td_row:
        tipo_doc_id = td_row['id']

    # Débito costo de ventas (6x) - from sold product category
    conn.execute("""
        INSERT INTO movimientos_contables
            (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
             tipo_documento_id, numero_documento, fecha, tipo_documento, origen_tipo, origen_id, descripcion_general,
             producto_id, producto_padre_id, centro_utilidad_id)
        VALUES (%s,%s,%s,%s,%s,'debito',%s,%s,%s,%s,%s,%s,'COSTO_VENTA','costo_venta',NULL,%s,%s,%s,%s)
    """, (negocio_id, comp_id, grupo_costo['cuenta_cos_id'], grupo_costo['cod_cos'], grupo_costo['nom_cos'],
          monto, registrado_por, tercero_id, tipo_doc_id, str((cnt or 0) + 1), fecha_uso, desc,
          producto_id, producto_padre_id, centro_utilidad_id))

    # Crédito inventario (14x) - from component/ingredient category
    conn.execute("""
        INSERT INTO movimientos_contables
            (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
             tipo_documento_id, numero_documento, fecha, tipo_documento, origen_tipo, origen_id, descripcion_general,
             producto_id, producto_padre_id, centro_utilidad_id)
        VALUES (%s,%s,%s,%s,%s,'credito',%s,%s,%s,%s,%s,%s,'COSTO_VENTA','costo_venta',NULL,%s,%s,%s,%s)
    """, (negocio_id, comp_id, grupo_inve['cuenta_inve_id'], grupo_inve['cod_inve'], grupo_inve['nom_inve'],
          monto, registrado_por, tercero_id, tipo_doc_id, str((cnt or 0) + 1), fecha_uso, desc,
          producto_id, producto_padre_id, centro_utilidad_id))

    return comp_id


def _ejecutar_asiento_produccion(conn, negocio_id, producto_terminado_id, costo_total,
                                 componentes, registrado_por=None, descripcion=None,
                                 origen_tipo=None, origen_id=None,
                                 tipo_documento=None, documento_numero=None,
                                 tipo_documento_id=None, tercero_id=None, fecha=None,
                                 centro_utilidad_id=None):
    """
    Asiento de producción — reclasificación dentro del 14x:
      Débito  cuenta_inve del producto terminado  × costo_total
      Crédito cuenta_inve de cada componente       × cant × costo_und
    componentes: lista de dicts {producto_id, cantidad, costo_und}
    Retorna comprobante_id o None si falta algún grupo configurado.
    """
    # Verify switch
    cfg = conn.execute("SELECT contab_produccion FROM config_contabilidad_negocio WHERE negocio_id = %s", (negocio_id,)).fetchone()
    if not cfg or not cfg['contab_produccion']:
        return None
    def _cuenta_inve(prod_id, categ):
        if not categ:
            return None
        return conn.execute(
            "SELECT gi.cuenta_inve_id, pi.codigo AS cod, pi.nombre AS nom "
            "FROM grupos_inventario gi "
            "JOIN cuentas_puc pi ON pi.id = gi.cuenta_inve_id "
            "WHERE gi.negocio_id=%s AND gi.nombre=%s",
            (negocio_id, categ)
        ).fetchone()

    terminado = conn.execute(
        "SELECT nombre, categoria FROM productos WHERE id=%s AND negocio_id=%s",
        (producto_terminado_id, negocio_id)
    ).fetchone()
    if not terminado:
        return None
    grp_term = _cuenta_inve(producto_terminado_id, terminado['categoria'])
    if not grp_term:
        return None

    monto_total = float(Decimal(str(costo_total)))
    if monto_total <= 0:
        return None

    lineas_cred = []
    for c in componentes:
        prod = conn.execute(
            "SELECT nombre, categoria FROM productos WHERE id=%s", (c['producto_id'],)
        ).fetchone()
        if not prod:
            return None
        grp = _cuenta_inve(c['producto_id'], prod['categoria'])
        if not grp:
            return None
        monto_c = round(float(Decimal(str(c['cantidad'])) * Decimal(str(c['costo_und']))), 2)
        if monto_c > 0:
            lineas_cred.append({
                'cuenta_id': grp['cuenta_inve_id'],
                'cod':       grp['cod'],
                'nom_prod':  prod['nombre'],
                'monto':     monto_c,
                'producto_id': c['producto_id'],
            })

    if not lineas_cred:
        return None

    # Resolve tipo_documento_id if missing but tipo_documento string is provided
    if not tipo_documento_id and tipo_documento:
        td_row = conn.execute("""
            SELECT id FROM tipos_documento_negocio
            WHERE negocio_id = %s AND (UPPER(nombre) = %s OR UPPER(codigo) = %s)
            LIMIT 1
        """, (negocio_id, str(tipo_documento).upper(), str(tipo_documento).upper())).fetchone()
        if td_row:
            tipo_documento_id = td_row['id']

    # Auto-resolver tercero_id si viene nulo
    if not tercero_id and registrado_por:
        t_reg = conn.execute("SELECT id FROM terceros WHERE id = %s", (registrado_por,)).fetchone()
        if t_reg:
            tercero_id = t_reg['id']
        else:
            u_reg = conn.execute("SELECT nombre FROM usuarios WHERE id = %s", (registrado_por,)).fetchone()
            if u_reg:
                t_u = conn.execute("SELECT id FROM terceros WHERE UPPER(TRIM(nombre)) = %s LIMIT 1", (u_reg['nombre'].strip().upper(),)).fetchone()
                if t_u:
                    tercero_id = t_u['id']
                else:
                    t_new = conn.execute("INSERT INTO terceros (nombre, tipo_tercero) VALUES (%s, 'admin') RETURNING id", (u_reg['nombre'],)).fetchone()
                    if t_new:
                        tercero_id = t_new['id']

    fecha_uso = fecha or _date.today()
    _verificar_periodo_cerrado(conn, negocio_id, fecha_uso)
    desc = descripcion or f'Producción: {terminado["nombre"]}'
    if documento_numero:
        numero = documento_numero
    else:
        cnt = conn.execute(
            "SELECT COUNT(*) AS n FROM comprobantes_contables WHERE negocio_id=%s AND tipo='PRODUCCION'",
            (negocio_id,)
        ).fetchone()['n']
        numero = f"AUTO-PRODUCCION-{(cnt or 0) + 1}"
    total_cred = round(sum(l['monto'] for l in lineas_cred), 2)
    monto_total = total_cred

    comp_id = conn.execute("SELECT nextval('seq_comprobante_id')").fetchone()[0]

    # Débito producto terminado
    conn.execute("""
        INSERT INTO movimientos_contables
            (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por,
             tipo_documento_id, numero_documento, fecha, tipo_documento, origen_tipo, origen_id, descripcion_general, tercero_id,
             producto_id, centro_utilidad_id)
        VALUES (%s,%s,%s,%s,%s,'debito',%s,%s,%s,%s,%s,'PRODUCCION',%s,%s,%s,%s,%s,%s)
    """, (negocio_id, comp_id, grp_term['cuenta_inve_id'], grp_term['cod'],
          terminado['nombre'], monto_total, registrado_por,
          tipo_documento_id, str(numero), fecha_uso, origen_tipo, origen_id, desc, tercero_id,
          producto_terminado_id, centro_utilidad_id))

    for l in lineas_cred:
        # Crédito componentes
        conn.execute("""
            INSERT INTO movimientos_contables
                (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por,
                 tipo_documento_id, numero_documento, fecha, tipo_documento, origen_tipo, origen_id, descripcion_general, tercero_id,
                 producto_id, producto_padre_id, centro_utilidad_id)
            VALUES (%s,%s,%s,%s,%s,'credito',%s,%s,%s,%s,%s,'PRODUCCION',%s,%s,%s,%s,%s,%s,%s)
        """, (negocio_id, comp_id, l['cuenta_id'], l['cod'],
              l['nom_prod'], l['monto'], registrado_por,
              tipo_documento_id, str(numero), fecha_uso, origen_tipo, origen_id, desc, tercero_id,
              l['producto_id'], producto_terminado_id, centro_utilidad_id))

    return comp_id


# ── UI ────────────────────────────────────────────────────────

_TIPO_TABLA = {
    'restaurante': 'restaurantes',
    'tienda':      'tiendas',
}

@bp.route('/contabilidad/<tipo>/<slug>')
def contabilidad_por_slug(tipo, slug):
    if not session.get('usuario_id'):
        return __import__('flask').redirect('/login')
    tabla = _TIPO_TABLA.get(tipo)
    if not tabla:
        return "Tipo de negocio no soportado", 404
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        row = conn.execute(
            f"SELECT tercero_id, nombre FROM {tabla} WHERE slug=%s", (slug,)
        ).fetchone()
        conn.close()
        if not row or not row['tercero_id']:
            return "Negocio no encontrado", 404
        return render_template('contabilidad_admin.html',
                               negocio_id=row['tercero_id'],
                               negocio_nombre=row['nombre'])
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return f"Error: {e}", 500


@bp.route('/admin/contabilidad/<int:negocio_id>')
@bp.route('/admin/contabilidad/<int:negocio_id>/<tab_name>')
@bp.route('/contabilidad/<int:negocio_id>')
@bp.route('/contabilidad/<int:negocio_id>/<tab_name>')
def admin_contabilidad(negocio_id, tab_name=None):
    if not session.get('usuario_id'):
        return __import__('flask').redirect('/login')
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        negocio = conn.execute(
            "SELECT nombre FROM terceros WHERE id=%s AND tipo_tercero='negocio'",
            (negocio_id,)
        ).fetchone()
        conn.close()
        if not negocio:
            return "Negocio no encontrado", 404

        tab_pedido = (tab_name or request.args.get('tab', '')).lower()
        if tab_pedido in ('desembolsos', 'gastos', 'tesoreria', 'tesorería'):
            return __import__('flask').redirect(f'/tesoreria/{negocio_id}')
        if tab_pedido in ('libro', 'movimientos', 'auxiliar', 'consulta'):
            tab_name = 'consulta'
        elif tab_name == 'gastos':
            tab_name = 'desembolsos'
        elif not tab_name:
            tab_name = request.args.get('tab', '')
            if tab_name in ('libro', 'movimientos', 'auxiliar'):
                tab_name = 'consulta'
            elif tab_name == 'gastos':
                tab_name = 'desembolsos'

        return render_template('contabilidad_admin.html',
                               negocio_id=negocio_id,
                               negocio_nombre=negocio['nombre'],
                               tab_inicial=tab_name)
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return f"Error: {e}", 500


@bp.route('/estado-resultados-comparativo')
@bp.route('/estado-resultados-comparativo/<int:negocio_id>')
def er_comparativo_standalone(negocio_id=None):
    """Vista sobria desk: PyG comparativo multi-mes lado a lado."""
    if not session.get('usuario_id'):
        return __import__('flask').redirect('/login')
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        if not negocio_id:
            negocio_activo = session.get('negocio_activo')
            if negocio_activo and isinstance(negocio_activo, dict) and negocio_activo.get('id'):
                negocio_id = negocio_activo['id']
            elif session.get('negocio_id'):
                negocio_id = session.get('negocio_id')
            else:
                n_row = conn.execute("SELECT id FROM negocios WHERE activo = TRUE ORDER BY id ASC LIMIT 1").fetchone()
                if not n_row:
                    n_row = conn.execute("SELECT id FROM terceros WHERE (es_empresa = TRUE OR es_proveedor = TRUE OR tipo_tercero = 'negocio') ORDER BY id ASC LIMIT 1").fetchone()
                if n_row:
                    negocio_id = n_row['id']
                else:
                    conn.close()
                    return "No hay negocios registrados", 404
        negocio = conn.execute(
            "SELECT nombre FROM terceros WHERE id=%s LIMIT 1",
            (negocio_id,)
        ).fetchone()
        negocio_nombre = negocio['nombre'] if (negocio and negocio['nombre']) else f"Negocio #{negocio_id}"
        centros_rows = conn.execute("""
            SELECT id, codigo, nombre, tipo, color_badge, imagen_url, telefono, direccion
            FROM centros_utilidad
            WHERE negocio_id = %s AND activo = TRUE
            ORDER BY id ASC
        """, (negocio_id,)).fetchall()
        centros = [dict(c) for c in centros_rows]
        conn.close()
        return render_template('estado_resultados_comparativo.html',
                               negocio_id=negocio_id,
                               negocio_nombre=negocio_nombre,
                               centros_utilidad=centros,
                               volver_url='/inicio')
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return f"Error: {e}", 500


@bp.route('/tesoreria')
@bp.route('/tesoreria/<int:negocio_id>')
@bp.route('/desembolsos')
@bp.route('/desembolsos/<int:negocio_id>')
def tesoreria_standalone(negocio_id=None):
    """Vista corporativa independiente de Tesorería: Pagos, Desembolsos y Recaudos."""
    if not session.get('usuario_id'):
        return __import__('flask').redirect('/login')
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        if not negocio_id:
            negocio_activo = session.get('negocio_activo')
            if negocio_activo and isinstance(negocio_activo, dict) and negocio_activo.get('id'):
                negocio_id = negocio_activo['id']
            elif session.get('negocio_id'):
                negocio_id = session.get('negocio_id')
            else:
                n_row = conn.execute("SELECT id FROM negocios WHERE activo = TRUE ORDER BY id ASC LIMIT 1").fetchone()
                if not n_row:
                    n_row = conn.execute("SELECT id FROM terceros WHERE (es_empresa = TRUE OR es_proveedor = TRUE OR tipo_tercero = 'negocio') ORDER BY id ASC LIMIT 1").fetchone()
                if n_row:
                    negocio_id = n_row['id']
                else:
                    conn.close()
                    return "No hay negocios registrados", 404

        negocio = conn.execute(
            "SELECT nombre FROM terceros WHERE id=%s LIMIT 1",
            (negocio_id,)
        ).fetchone()
        negocio_nombre = negocio['nombre'] if (negocio and negocio['nombre']) else f"Negocio #{negocio_id}"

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

        conn.close()
        return render_template('tesoreria.html',
                               negocio_id=negocio_id,
                               negocio_nombre=negocio_nombre,
                               centros_utilidad=centros,
                               centro_activo=centro_activo,
                               volver_url='/inicio')
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return f"Error: {e}", 500


@bp.route('/gastos-programables')
@bp.route('/gastos-programables/<int:negocio_id>')
def gastos_programables_standalone(negocio_id=None):
    """Vista corporativa independiente de Gastos Programables: fijos, fechados sin valor y eventuales."""
    if not session.get('usuario_id'):
        return __import__('flask').redirect('/login')
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        if not negocio_id:
            negocio_activo = session.get('negocio_activo')
            if negocio_activo and isinstance(negocio_activo, dict) and negocio_activo.get('id'):
                negocio_id = negocio_activo['id']
            elif session.get('negocio_id'):
                negocio_id = session.get('negocio_id')
            else:
                n_row = conn.execute("SELECT id FROM negocios WHERE activo = TRUE ORDER BY id ASC LIMIT 1").fetchone()
                if not n_row:
                    n_row = conn.execute("SELECT id FROM terceros WHERE (es_empresa = TRUE OR es_proveedor = TRUE OR tipo_tercero = 'negocio') ORDER BY id ASC LIMIT 1").fetchone()
                if n_row:
                    negocio_id = n_row['id']
                else:
                    conn.close()
                    return "No hay negocios registrados", 404

        negocio = conn.execute(
            "SELECT nombre FROM terceros WHERE id=%s LIMIT 1",
            (negocio_id,)
        ).fetchone()
        negocio_nombre = negocio['nombre'] if (negocio and negocio['nombre']) else f"Negocio #{negocio_id}"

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

        conn.close()
        return render_template('gastos_programables.html',
                               negocio_id=negocio_id,
                               negocio_nombre=negocio_nombre,
                               centros_utilidad=centros,
                               centro_activo=centro_activo,
                               volver_url='/inicio')
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return f"Error: {e}", 500


# ── API: PUC ──────────────────────────────────────────────────

@bp.route('/api/contabilidad/puc')
def api_puc():
    q        = request.args.get('q', '').strip()
    modo     = request.args.get('modo', '')
    solo_mov = request.args.get('solo_movimiento', '')
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        where, params = ["activo = TRUE"], []
        if q:
            if modo == 'codigo':
                where.append("codigo LIKE %s")
                params.append(f'{q}%')
            elif modo == 'nombre':
                where.append("nombre ILIKE %s")
                params.append(f'%{q}%')
            else:
                where.append("(codigo ILIKE %s OR nombre ILIKE %s)")
                params += [f'%{q}%', f'%{q}%']
        
        if solo_mov == '1':
            where.append("acepta_movimiento = TRUE")
            
        rows = conn.execute(
            f"SELECT id, codigo, nombre, nivel, codigo_padre, naturaleza, acepta_movimiento, maneja_terceros, maneja_documentos "
            f"FROM cuentas_puc WHERE {' AND '.join(where)} ORDER BY codigo LIMIT 1500",
            params
        ).fetchall()
        conn.close()
        return jsonify({'ok': True, 'cuentas': [dict(r) for r in rows]})
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/puc/<int:cuenta_id>', methods=['PATCH'])
def api_puc_editar(cuenta_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        fields = []
        params = []
        if 'nombre' in data:
            fields.append("nombre = %s")
            params.append(data['nombre'].strip())
        if 'naturaleza' in data:
            fields.append("naturaleza = %s")
            params.append(data['naturaleza'])
        if 'acepta_movimiento' in data:
            es_mov = bool(data['acepta_movimiento'])
            if es_mov:
                curr = conn.execute("SELECT codigo FROM cuentas_puc WHERE id = %s", (cuenta_id,)).fetchone()
                if curr:
                    curr_cod = str(curr['codigo']).strip()
                    if len(curr_cod) <= 4:
                        conn.close()
                        return jsonify({
                            'ok': False,
                            'error': f'La cuenta {curr_cod} es una Cuenta Mayor ({len(curr_cod)} dígitos) y no puede aceptar movimiento ni detalle. El registro contable exige mínimo 6 dígitos (subcuenta).'
                        }), 400
                    if len(curr_cod) < 6:
                        conn.close()
                        return jsonify({
                            'ok': False,
                            'error': f'Una cuenta de movimiento o detalle debe tener al menos 6 dígitos (subcuenta estándar) u 8+ (auxiliar). Código inválido: {curr_cod}.'
                        }), 400
                    raiz_4 = curr_cod[:4]
                    if not conn.execute("SELECT 1 FROM cuentas_puc WHERE codigo = %s LIMIT 1", (raiz_4,)).fetchone():
                        conn.close()
                        return jsonify({
                            'ok': False,
                            'error': f'No se puede activar movimiento en la cuenta {curr_cod} porque no existe su cuenta mayor raíz de 4 caracteres ({raiz_4}).'
                        }), 400
            fields.append("acepta_movimiento = %s")
            params.append(es_mov)
        if 'maneja_terceros' in data:
            fields.append("maneja_terceros = %s")
            params.append(bool(data['maneja_terceros']))
        if 'maneja_documentos' in data:
            fields.append("maneja_documentos = %s")
            params.append(bool(data['maneja_documentos']))
        # Documento cruce exige tercero: resolver estado final y blindarlo
        _auto_terc = False
        _qdocs = 'maneja_documentos' in data
        _qterc = 'maneja_terceros' in data
        if _qdocs or _qterc:
            _est = conn.execute("SELECT COALESCE(maneja_terceros, false) AS t, COALESCE(maneja_documentos, false) AS d FROM cuentas_puc WHERE id = %s", (cuenta_id,)).fetchone()
            _t = bool(data['maneja_terceros']) if _qterc else (bool(_est['t']) if _est else False)
            _dd = bool(data['maneja_documentos']) if _qdocs else (bool(_est['d']) if _est else False)
            if _dd and not _t:
                if _qdocs and bool(data['maneja_documentos']):
                    fields.append("maneja_terceros = %s")
                    params.append(True)
                    _auto_terc = True
                else:
                    conn.close()
                    return jsonify({'ok': False, 'error': 'La cuenta maneja documentos: no puede quitar terceros sin quitar documentos primero.'}), 400
        if 'activo' in data:
            fields.append("activo = %s")
            params.append(bool(data['activo']))
            
        if not fields:
            conn.close()
            return jsonify({'ok': False, 'error': 'No hay campos para actualizar'}), 400
            
        params.append(cuenta_id)
        conn.execute(f"UPDATE cuentas_puc SET {', '.join(fields)} WHERE id = %s", params)
        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'auto_terceros': _auto_terc})
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/puc/<int:cuenta_id>/auditoria', methods=['GET'])
def api_puc_auditoria(cuenta_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        c = conn.execute("SELECT id, codigo, nombre, nivel, creada_por_negocio_id FROM cuentas_puc WHERE id = %s", (cuenta_id,)).fetchone()
        if not c:
            conn.close()
            return jsonify({'ok': False, 'error': 'Cuenta no encontrada'}), 404
            
        cod = str(c['codigo']).strip()
        nombre = str(c['nombre']).strip()

        # 1. Subcuentas hijas subordinadas (jerarquía por caracteres raíz)
        # Una cuenta de 5 dígitos no es la raíz natural de cuentas estándar de 6 dígitos (su raíz es cod[:4])
        if len(cod) == 5:
            hijas = conn.execute(
                "SELECT COUNT(*) FROM cuentas_puc WHERE codigo LIKE %s AND id <> %s AND LENGTH(codigo) <> 6",
                (f"{cod}%", cuenta_id)
            ).fetchone()[0]
        else:
            hijas = conn.execute(
                "SELECT COUNT(*) FROM cuentas_puc WHERE (codigo_padre = %s OR (codigo LIKE %s AND LENGTH(codigo) > %s)) AND id <> %s",
                (cod, f"{cod}%", len(cod), cuenta_id)
            ).fetchone()[0]

        # 2. Libro Diario / Movimientos contables
        movs = conn.execute(
            "SELECT COUNT(*) FROM movimientos_contables WHERE cuenta_id = %s OR cuenta = %s",
            (cuenta_id, cod)
        ).fetchone()[0]

        # 3. Saldo por Documentos (Cartera CxC / CxP)
        saldos = conn.execute(
            "SELECT COUNT(*) FROM saldo_por_documentos WHERE cuenta_id = %s",
            (cuenta_id,)
        ).fetchone()[0]

        # 4. Grupos de Inventario
        grupos = conn.execute("""
            SELECT COUNT(*) FROM grupos_inventario 
            WHERE cuenta_inve_id = %s OR cuenta_cos_id = %s OR cuenta_ingre_id = %s 
               OR cuenta_ajuste_favor_id = %s OR cuenta_ajuste_contra_id = %s
        """, (cuenta_id, cuenta_id, cuenta_id, cuenta_id, cuenta_id)).fetchone()[0]

        # 5. Métodos de Pago / Cajas
        metodos = conn.execute("""
            SELECT COUNT(*) FROM parametros_metodos_pago_negocio 
            WHERE cuenta_id = %s OR cuenta_gastos_id = %s OR cuenta_pago_id = %s 
               OR cuenta_pago_saldos_id = %s OR cuenta_recaudo_id = %s OR cuenta_recaudo_saldos_id = %s
        """, (cuenta_id, cuenta_id, cuenta_id, cuenta_id, cuenta_id, cuenta_id)).fetchone()[0]

        # 6. Plantillas de Parametrización
        lineas_param = conn.execute(
            "SELECT COUNT(*) FROM parametros_lineas_contables WHERE cuenta_puc_id = %s",
            (cuenta_id,)
        ).fetchone()[0]

        # 7. Programaciones Contables Recurrentes (Amortizaciones)
        progs = conn.execute("""
            SELECT COUNT(*) FROM programaciones_contables 
            WHERE variables_h::text LIKE %s OR variables_h::text LIKE %s
        """, (f'%"cuenta_debito": "{cod}"%', f'%"cuenta_credito": "{cod}"%')).fetchone()[0]

        conn.close()

        detalles = [
            {'codigo': 'subcuentas', 'punto': 'Subcuentas Hijas', 'cantidad': hijas, 'ok': hijas == 0, 'desc': 'Subcuentas dependientes por caracteres raíz'},
            {'codigo': 'asientos', 'punto': 'Libro Diario / Asientos', 'cantidad': movs, 'ok': movs == 0, 'desc': 'Movimientos históricos registrados'},
            {'codigo': 'cartera', 'punto': 'Cartera y Saldo por Documentos', 'cantidad': saldos, 'ok': saldos == 0, 'desc': 'Saldos pendientes en cartera (CxC / CxP)'},
            {'codigo': 'inventario', 'punto': 'Grupos de Inventario', 'cantidad': grupos, 'ok': grupos == 0, 'desc': 'Vinculación a inventario, costo o ventas'},
            {'codigo': 'cajas', 'punto': 'Cajas y Métodos de Pago', 'cantidad': metodos, 'ok': metodos == 0, 'desc': 'Medios de pago, cajas o POS configurados'},
            {'codigo': 'plantillas', 'punto': 'Plantillas de Parametrización', 'cantidad': lineas_param, 'ok': lineas_param == 0, 'desc': 'Reglas contables predefinidas en comprobantes'},
            {'codigo': 'amortizaciones', 'punto': 'Amortizaciones y Programaciones', 'cantidad': progs, 'ok': progs == 0, 'desc': 'Gastos recurrentes o cuotas programadas'}
        ]

        impedimentos = [d for d in detalles if not d['ok']]
        es_borrable = (len(impedimentos) == 0)

        return jsonify({
            'ok': True,
            'cuenta': {'id': c['id'], 'codigo': cod, 'nombre': nombre, 'nivel': c['nivel']},
            'es_borrable': es_borrable,
            'total_impedimentos': len(impedimentos),
            'detalles': detalles
        })
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': f'Error al auditar cuenta: {str(e)}'}), 500


@bp.route('/api/contabilidad/puc/<int:cuenta_id>', methods=['DELETE'])
def api_puc_eliminar(cuenta_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        c = conn.execute("SELECT id, codigo, nombre, nivel, creada_por_negocio_id FROM cuentas_puc WHERE id = %s", (cuenta_id,)).fetchone()
        if not c:
            conn.close()
            return jsonify({'ok': False, 'error': 'Cuenta no encontrada'}), 404
            
        cod = str(c['codigo']).strip()
        nombre = str(c['nombre']).strip()

        # 1. Validar subcuentas hijas subordinadas (jerarquía por caracteres raíz)
        if len(cod) == 5:
            hijas = conn.execute(
                "SELECT COUNT(*) FROM cuentas_puc WHERE codigo LIKE %s AND id <> %s AND LENGTH(codigo) <> 6",
                (f"{cod}%", cuenta_id)
            ).fetchone()[0]
        else:
            hijas = conn.execute(
                "SELECT COUNT(*) FROM cuentas_puc WHERE (codigo_padre = %s OR (codigo LIKE %s AND LENGTH(codigo) > %s)) AND id <> %s",
                (cod, f"{cod}%", len(cod), cuenta_id)
            ).fetchone()[0]
        if hijas > 0:
            conn.close()
            return jsonify({
                'ok': False,
                'error': f'No se puede eliminar la cuenta {cod} - {nombre} porque tiene {hijas} subcuenta(s) hija(s) subordinadas. Elimine o reclasifique las subcuentas primero.'
            }), 400

        # 2. Validar movimientos contables (Libro Diario / Asientos)
        movs = conn.execute(
            "SELECT COUNT(*) FROM movimientos_contables WHERE cuenta_id = %s OR cuenta = %s",
            (cuenta_id, cod)
        ).fetchone()[0]
        if movs > 0:
            conn.close()
            return jsonify({
                'ok': False,
                'error': f'No se puede eliminar la cuenta {cod} - {nombre} porque tiene {movs} movimiento(s) o asiento(s) en el Libro Diario.\n\nPara transferir su historial a otra cuenta antes de eliminarla, utilice la pestaña "Reclasificaciones".'
            }), 400

        # 3. Validar saldos por documento (Cartera / CxC / CxP)
        saldos = conn.execute(
            "SELECT COUNT(*) FROM saldo_por_documentos WHERE cuenta_id = %s",
            (cuenta_id,)
        ).fetchone()[0]
        if saldos > 0:
            conn.close()
            return jsonify({
                'ok': False,
                'error': f'No se puede eliminar la cuenta {cod} - {nombre} porque tiene {saldos} registro(s) de saldos o cartera en Saldo por Documentos.\n\nTrasládelos primero en la pestaña "Reclasificaciones".'
            }), 400

        # 4. Validar grupos de inventario
        grupos = conn.execute("""
            SELECT COUNT(*) FROM grupos_inventario 
            WHERE cuenta_inve_id = %s OR cuenta_cos_id = %s OR cuenta_ingre_id = %s 
               OR cuenta_ajuste_favor_id = %s OR cuenta_ajuste_contra_id = %s
        """, (cuenta_id, cuenta_id, cuenta_id, cuenta_id, cuenta_id)).fetchone()[0]
        if grupos > 0:
            conn.close()
            return jsonify({
                'ok': False,
                'error': f'No se puede eliminar la cuenta {cod} - {nombre} porque está configurada en {grupos} Grupo(s) de Inventario (inventario, costo o ventas).'
            }), 400

        # 5. Validar métodos de pago (Cajas, Bancos, POS)
        metodos = conn.execute("""
            SELECT COUNT(*) FROM parametros_metodos_pago_negocio 
            WHERE cuenta_id = %s OR cuenta_gastos_id = %s OR cuenta_pago_id = %s 
               OR cuenta_pago_saldos_id = %s OR cuenta_recaudo_id = %s OR cuenta_recaudo_saldos_id = %s
        """, (cuenta_id, cuenta_id, cuenta_id, cuenta_id, cuenta_id, cuenta_id)).fetchone()[0]
        if metodos > 0:
            conn.close()
            return jsonify({
                'ok': False,
                'error': f'No se puede eliminar la cuenta {cod} - {nombre} porque está vinculada a {metodos} Método(s) de Pago o Cajas del negocio.'
            }), 400

        # 6. Validar líneas de parametrización de comprobantes
        lineas_param = conn.execute(
            "SELECT COUNT(*) FROM parametros_lineas_contables WHERE cuenta_puc_id = %s",
            (cuenta_id,)
        ).fetchone()[0]
        if lineas_param > 0:
            conn.close()
            return jsonify({
                'ok': False,
                'error': f'No se puede eliminar la cuenta {cod} - {nombre} porque forma parte de {lineas_param} plantilla(s) de contabilización en la pestaña "Parametrización".'
            }), 400

        # 7. Validar programaciones contables (Amortizaciones recurrentes y Punto de Equilibrio)
        progs = conn.execute("""
            SELECT COUNT(*) FROM programaciones_contables 
            WHERE variables_h::text LIKE %s OR variables_h::text LIKE %s
        """, (f'%"cuenta_debito": "{cod}"%', f'%"cuenta_credito": "{cod}"%')).fetchone()[0]
        if progs > 0:
            conn.close()
            return jsonify({
                'ok': False,
                'error': f'No se puede eliminar la cuenta {cod} - {nombre} porque está asociada a {progs} programación(es) recurrente(s) de amortizaciones o gastos fijos.'
            }), 400

        # Si supera todas las validaciones: eliminación segura
        conn.execute("DELETE FROM cuentas_puc WHERE id = %s", (cuenta_id,))
        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'mensaje': f'Cuenta {cod} - {nombre} eliminada correctamente'})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': f'Error al eliminar cuenta: {str(e)}'}), 500


@bp.route('/api/contabilidad/puc/nueva', methods=['POST'])
def api_puc_nueva():
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    codigo  = (data.get('codigo') or '').strip()
    nombre  = (data.get('nombre') or '').strip()
    nivel   = data.get('nivel')
    codigo_padre = (data.get('codigo_padre') or '').strip() or None
    naturaleza   = data.get('naturaleza', 'debito')
    negocio_id   = data.get('negocio_id')
    acepta_movimiento = bool(data.get('acepta_movimiento', True))
    maneja_terceros   = bool(data.get('maneja_terceros', False))
    maneja_documentos = bool(data.get('maneja_documentos', False))
    if maneja_documentos:
        maneja_terceros = True  # documento cruce exige tercero

    if not codigo or not nombre or not nivel:
        return jsonify({'ok': False, 'error': 'Código, nombre y nivel son requeridos'}), 400

    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)

        # Validación de jerarquía y raíz natural para cuentas de movimiento o detalle:
        if len(codigo) <= 4:
            if acepta_movimiento:
                conn.close()
                return jsonify({
                    'ok': False,
                    'error': f'La cuenta {codigo} es una Cuenta Mayor o de Agrupación ({len(codigo)} dígitos) y NO puede tener la característica de movimiento ni detalle. El nivel de registro requiere mínimo 6 dígitos (subcuenta).'
                }), 400
            acepta_movimiento = False
        else:
            if acepta_movimiento:
                if len(codigo) < 6:
                    conn.close()
                    return jsonify({
                        'ok': False,
                        'error': f'Una cuenta con característica de movimiento o detalle debe tener mínimo 6 dígitos (subcuenta estándar) u 8+ (auxiliar). Código inválido: {codigo}.'
                    }), 400
                raiz_4 = codigo[:4]
                existe_raiz = conn.execute("SELECT 1 FROM cuentas_puc WHERE codigo = %s LIMIT 1", (raiz_4,)).fetchone()
                if not existe_raiz:
                    conn.close()
                    return jsonify({
                        'ok': False,
                        'error': f'No se puede crear la cuenta de movimiento {codigo} porque no existe su cuenta mayor raíz de 4 caracteres ({raiz_4}). Debe crear primero la cuenta raíz {raiz_4}.'
                    }), 400

        # Inferencia automática de código padre si no fue provisto
        if not codigo_padre:
            if len(codigo) == 4:
                codigo_padre = codigo[:2]
            elif len(codigo) in (5, 6):
                codigo_padre = codigo[:4]
            elif len(codigo) > 6:
                codigo_padre = codigo[:6]

        nueva = conn.execute("""
            INSERT INTO cuentas_puc
                (codigo, nombre, nivel, codigo_padre, naturaleza,
                 acepta_movimiento, maneja_terceros, maneja_documentos,
                 creada_por_negocio_id, revisada)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,FALSE)
            ON CONFLICT (codigo) DO NOTHING
            RETURNING id, codigo, nombre
        """, (codigo, nombre, int(nivel), codigo_padre, naturaleza, acepta_movimiento, maneja_terceros, maneja_documentos, negocio_id)).fetchone()
        conn.commit(); conn.close()
        if not nueva:
            return jsonify({'ok': False, 'error': f'El código {codigo} ya existe'}), 409
        return jsonify({'ok': True, 'cuenta': dict(nueva)})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── API: Tipos de documento ───────────────────────────────────

def _asegurar_tipos_doc_saldos(conn, negocio_id):
    """Garantiza la existencia de tipos de documento por defecto para cobros y pagos."""
    # 1. Verificar si ya existe un predeterminado para COBRO
    pred_cobro = conn.execute(
        "SELECT 1 FROM tipos_documento_negocio WHERE negocio_id = %s AND tipo_movimiento = 'cobro' AND predeterminado = TRUE LIMIT 1",
        (negocio_id,)
    ).fetchone()
    if not pred_cobro:
        exists_cobro = conn.execute(
            "SELECT 1 FROM tipos_documento_negocio WHERE negocio_id = %s AND tipo_movimiento = 'cobro' AND activo = TRUE LIMIT 1",
            (negocio_id,)
        ).fetchone()
        if not exists_cobro:
            try:
                conn.execute("""
                    INSERT INTO tipos_documento_negocio (negocio_id, codigo, nombre, numero_inicio, consecutivo, predeterminado, mueve_inventario, tipo_movimiento, es_interno, activo)
                    VALUES (%s, 'RECIBO_DE_CAJA', 'RECIBO DE CAJA', 1, 0, TRUE, FALSE, 'cobro', TRUE, TRUE)
                    ON CONFLICT (negocio_id, codigo) DO NOTHING
                """, (negocio_id,))
                conn.commit()
            except Exception:
                try: conn.rollback()
                except Exception: pass

    # 2. Verificar si ya existe un predeterminado para PAGO
    pred_pago = conn.execute(
        "SELECT 1 FROM tipos_documento_negocio WHERE negocio_id = %s AND tipo_movimiento = 'pago' AND predeterminado = TRUE LIMIT 1",
        (negocio_id,)
    ).fetchone()
    if not pred_pago:
        exists_pago = conn.execute(
            "SELECT 1 FROM tipos_documento_negocio WHERE negocio_id = %s AND tipo_movimiento = 'pago' AND activo = TRUE LIMIT 1",
            (negocio_id,)
        ).fetchone()
        if not exists_pago:
            try:
                conn.execute("""
                    INSERT INTO tipos_documento_negocio (negocio_id, codigo, nombre, numero_inicio, consecutivo, predeterminado, mueve_inventario, tipo_movimiento, es_interno, activo)
                    VALUES (%s, 'COMP_EGRESO', 'COMPROBANTE DE EGRESO', 1, 0, TRUE, FALSE, 'pago', TRUE, TRUE)
                    ON CONFLICT (negocio_id, codigo) DO NOTHING
                """, (negocio_id,))
                conn.commit()
            except Exception:
                try: conn.rollback()
                except Exception: pass

    # 3. Verificar si ya existe un predeterminado para INVENTARIO FÍSICO DISTRIBUIDO
    pred_inv_dist = conn.execute(
        "SELECT 1 FROM tipos_documento_negocio WHERE negocio_id = %s AND tipo_movimiento = 'inventario_distribuido' AND activo = TRUE LIMIT 1",
        (negocio_id,)
    ).fetchone()
    if not pred_inv_dist:
        try:
            conn.execute("""
                INSERT INTO tipos_documento_negocio (negocio_id, codigo, nombre, numero_inicio, consecutivo, predeterminado, mueve_inventario, tipo_movimiento, es_interno, activo)
                VALUES (%s, 'IFD', 'Inventario Físico Distribuido', 1, 0, TRUE, TRUE, 'inventario_distribuido', TRUE, TRUE)
                ON CONFLICT (negocio_id, codigo) DO NOTHING
            """, (negocio_id,))
            conn.commit()
        except Exception:
            try: conn.rollback()
            except Exception: pass

    # 4. Verificar si ya existe un predeterminado para NOTA CONTABLE
    pred_nota = conn.execute(
        "SELECT 1 FROM tipos_documento_negocio WHERE negocio_id = %s AND tipo_movimiento = 'nota_contable' AND activo = TRUE LIMIT 1",
        (negocio_id,)
    ).fetchone()
    if not pred_nota:
        try:
            conn.execute("""
                INSERT INTO tipos_documento_negocio (negocio_id, codigo, nombre, numero_inicio, consecutivo, predeterminado, mueve_inventario, tipo_movimiento, es_interno, activo)
                VALUES (%s, 'NOTA_CONTABLE', 'NOTA CONTABLE', 1, 0, TRUE, FALSE, 'nota_contable', TRUE, TRUE)
                ON CONFLICT (negocio_id, codigo) DO NOTHING
            """, (negocio_id,))
            conn.commit()
        except Exception:
            try: conn.rollback()
            except Exception: pass

    # 5. Verificar si ya existe un predeterminado para TRASLADO
    pred_traslado = conn.execute(
        "SELECT 1 FROM tipos_documento_negocio WHERE negocio_id = %s AND tipo_movimiento = 'traslado' AND activo = TRUE LIMIT 1",
        (negocio_id,)
    ).fetchone()
    if not pred_traslado:
        try:
            conn.execute("""
                INSERT INTO tipos_documento_negocio (negocio_id, codigo, nombre, numero_inicio, consecutivo, predeterminado, mueve_inventario, tipo_movimiento, es_interno, activo)
                VALUES (%s, 'TRASLADO', 'TRASLADO', 1, 0, TRUE, TRUE, 'traslado', TRUE, TRUE)
                ON CONFLICT (negocio_id, codigo) DO NOTHING
            """, (negocio_id,))
            conn.commit()
        except Exception:
            try: conn.rollback()
            except Exception: pass


def obtener_o_crear_tipo_doc_nota_contable(conn, negocio_id):
    """Retorna el tipo de documento asociado a nota_contable para el negocio, o lo crea formalmente con su ID."""
    td = conn.execute("""
        SELECT id, codigo, nombre, consecutivo, numero_inicio, tipo_movimiento
        FROM tipos_documento_negocio
        WHERE negocio_id = %s AND tipo_movimiento = 'nota_contable' AND activo = TRUE
        ORDER BY predeterminado DESC, id ASC
        LIMIT 1
    """, (negocio_id,)).fetchone()
    if td:
        return td

    try:
        res = conn.execute("""
            INSERT INTO tipos_documento_negocio (negocio_id, codigo, nombre, numero_inicio, consecutivo, predeterminado, mueve_inventario, tipo_movimiento, es_interno, activo)
            VALUES (%s, 'NOTA_CONTABLE', 'NOTA CONTABLE', 1, 0, TRUE, FALSE, 'nota_contable', TRUE, TRUE)
            ON CONFLICT (negocio_id, codigo) DO UPDATE
                SET tipo_movimiento = 'nota_contable'
            RETURNING id, codigo, nombre, consecutivo, numero_inicio, tipo_movimiento
        """, (negocio_id,)).fetchone()
        conn.commit()
        if res:
            return res
    except Exception:
        try: conn.rollback()
        except Exception: pass

    return conn.execute("""
        SELECT id, codigo, nombre, consecutivo, numero_inicio, tipo_movimiento
        FROM tipos_documento_negocio
        WHERE negocio_id = %s AND tipo_movimiento = 'nota_contable'
        ORDER BY id ASC LIMIT 1
    """, (negocio_id,)).fetchone()


def obtener_o_crear_tipo_doc_distribuido(conn, negocio_id):
    """Retorna el tipo de documento asociado a inventario_distribuido para el negocio, o lo crea formalmente con su ID."""
    td = conn.execute("""
        SELECT id, codigo, nombre, consecutivo, numero_inicio, tipo_movimiento
        FROM tipos_documento_negocio
        WHERE negocio_id = %s AND tipo_movimiento = 'inventario_distribuido' AND activo = TRUE
        ORDER BY predeterminado DESC, id ASC
        LIMIT 1
    """, (negocio_id,)).fetchone()
    if td:
        return td

    try:
        res = conn.execute("""
            INSERT INTO tipos_documento_negocio (negocio_id, codigo, nombre, numero_inicio, consecutivo, predeterminado, mueve_inventario, tipo_movimiento, es_interno, activo)
            VALUES (%s, 'IFD', 'Inventario Físico Distribuido', 1, 0, TRUE, TRUE, 'inventario_distribuido', TRUE, TRUE)
            ON CONFLICT (negocio_id, codigo) DO UPDATE
                SET tipo_movimiento = 'inventario_distribuido', mueve_inventario = TRUE
            RETURNING id, codigo, nombre, consecutivo, numero_inicio, tipo_movimiento
        """, (negocio_id,)).fetchone()
        conn.commit()
        if res:
            return res
    except Exception:
        try: conn.rollback()
        except Exception: pass

    return conn.execute("""
        SELECT id, codigo, nombre, consecutivo, numero_inicio, tipo_movimiento
        FROM tipos_documento_negocio
        WHERE negocio_id = %s AND tipo_movimiento = 'inventario_distribuido'
        ORDER BY id ASC LIMIT 1
    """, (negocio_id,)).fetchone()


def obtener_o_crear_tipo_doc_traslado(conn, negocio_id):
    """Retorna el tipo de documento asociado a traslado para el negocio, o lo crea formalmente con su ID."""
    td = conn.execute("""
        SELECT id, codigo, nombre, consecutivo, numero_inicio, tipo_movimiento
        FROM tipos_documento_negocio
        WHERE negocio_id = %s AND tipo_movimiento = 'traslado' AND activo = TRUE
        ORDER BY predeterminado DESC, id ASC
        LIMIT 1
    """, (negocio_id,)).fetchone()
    if td:
        return td

    try:
        res = conn.execute("""
            INSERT INTO tipos_documento_negocio (negocio_id, codigo, nombre, numero_inicio, consecutivo, predeterminado, mueve_inventario, tipo_movimiento, es_interno, activo)
            VALUES (%s, 'TRASLADO', 'TRASLADO', 1, 0, TRUE, TRUE, 'traslado', TRUE, TRUE)
            ON CONFLICT (negocio_id, codigo) DO UPDATE
                SET tipo_movimiento = 'traslado', mueve_inventario = TRUE
            RETURNING id, codigo, nombre, consecutivo, numero_inicio, tipo_movimiento
        """, (negocio_id,)).fetchone()
        conn.commit()
        if res:
            return res
    except Exception:
        try: conn.rollback()
        except Exception: pass

    return conn.execute("""
        SELECT id, codigo, nombre, consecutivo, numero_inicio, tipo_movimiento
        FROM tipos_documento_negocio
        WHERE negocio_id = %s AND tipo_movimiento = 'traslado'
        ORDER BY id ASC LIMIT 1
    """, (negocio_id,)).fetchone()

@bp.route('/api/contabilidad/<int:negocio_id>/tipos-doc', methods=['GET'])
def api_tipos_doc_get(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tipos_doc_saldos(conn, negocio_id)
        rows = conn.execute(
            "SELECT id, codigo, nombre, activo, consecutivo, numero_inicio, predeterminado, mueve_inventario, tipo_movimiento, es_interno "
            "FROM tipos_documento_negocio WHERE negocio_id=%s ORDER BY nombre", (negocio_id,)
        ).fetchall()
        conn.close()
        return jsonify({'ok': True, 'tipos': [dict(r) for r in rows]})
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/tipos-doc', methods=['POST'])
def api_tipos_doc_post(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data          = request.get_json() or {}
    nombre        = (data.get('nombre') or '').strip()
    numero_inicio = int(data.get('numero_inicio') or 1)
    predeterminado = bool(data.get('predeterminado', False))
    mueve_inventario = bool(data.get('mueve_inventario', False))
    es_interno     = bool(data.get('es_interno', True))
    tipo_movimiento = data.get('tipo_movimiento')
    if tipo_movimiento:
        tipo_movimiento = tipo_movimiento.strip().lower()
        if tipo_movimiento not in ('entrada', 'salida', 'produccion', 'venta', 'ajuste', 'cierre', 'cobro', 'pago', 'gasto', 'inventario_distribuido', 'nota_contable', 'nomina'):
            tipo_movimiento = None
    else:
        tipo_movimiento = None


    if not nombre:
        return jsonify({'ok': False, 'error': 'El nombre es requerido'}), 400
    
    import re
    # Clean the name to form a slug/code under the hood
    codigo = re.sub(r'[^A-Z0-9_]', '', nombre.upper().replace(' ', '_'))
    if not codigo:
        codigo = 'DOC_NEW'

    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        
        # Check conflict on code and append sequence if necessary
        base_codigo = codigo
        counter = 1
        while True:
            exists = conn.execute("SELECT 1 FROM tipos_documento_negocio WHERE negocio_id=%s AND codigo=%s", (negocio_id, codigo)).fetchone()
            if not exists:
                break
            codigo = f"{base_codigo}_{counter}"
            counter += 1

        nuevo = conn.execute("""
            INSERT INTO tipos_documento_negocio (negocio_id, codigo, nombre, numero_inicio, predeterminado, mueve_inventario, tipo_movimiento, es_interno)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (negocio_id, codigo) DO NOTHING
            RETURNING id, codigo, nombre, activo, consecutivo, numero_inicio, predeterminado, mueve_inventario, tipo_movimiento, es_interno
        """, (negocio_id, codigo, nombre, numero_inicio, predeterminado, mueve_inventario, tipo_movimiento, es_interno)).fetchone()
        conn.commit(); conn.close()
        if not nuevo:
            return jsonify({'ok': False, 'error': f'El tipo de documento ya existe'}), 409
        return jsonify({'ok': True, 'tipo': dict(nuevo)})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/tipos-doc/<int:tid>', methods=['PATCH'])
def api_tipos_doc_patch(negocio_id, tid):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        if 'activo' in data:
            conn.execute(
                "UPDATE tipos_documento_negocio SET activo=%s WHERE id=%s AND negocio_id=%s",
                (bool(data['activo']), tid, negocio_id))
        if 'codigo' in data:
            nuevo_codigo = (data['codigo'] or '').strip().upper()
            if not nuevo_codigo:
                return jsonify({'ok': False, 'error': 'El código del documento no puede estar vacío'}), 400
            exists = conn.execute(
                "SELECT 1 FROM tipos_documento_negocio WHERE negocio_id=%s AND codigo=%s AND id!=%s",
                (negocio_id, nuevo_codigo, tid)
            ).fetchone()
            if exists:
                return jsonify({'ok': False, 'error': f'El código {nuevo_codigo} ya está en uso'}), 409
            conn.execute(
                "UPDATE tipos_documento_negocio SET codigo=%s WHERE id=%s AND negocio_id=%s",
                (nuevo_codigo, tid, negocio_id))
        if 'nombre' in data:
            conn.execute(
                "UPDATE tipos_documento_negocio SET nombre=%s WHERE id=%s AND negocio_id=%s",
                (data['nombre'].strip(), tid, negocio_id))
        if 'numero_inicio' in data:
            conn.execute(
                "UPDATE tipos_documento_negocio SET numero_inicio=%s WHERE id=%s AND negocio_id=%s",
                (int(data['numero_inicio'] or 1), tid, negocio_id))
        if 'consecutivo' in data:
            conn.execute(
                "UPDATE tipos_documento_negocio SET consecutivo=%s WHERE id=%s AND negocio_id=%s",
                (int(data['consecutivo'] or 0), tid, negocio_id))
        if 'predeterminado' in data and bool(data['predeterminado']):
            # Obtener el tipo_movimiento actual de este documento
            doc_actual = conn.execute(
                "SELECT tipo_movimiento, nombre FROM tipos_documento_negocio WHERE id=%s AND negocio_id=%s",
                (tid, negocio_id)
            ).fetchone()
            tipo_mov = doc_actual['tipo_movimiento'] if doc_actual else None
            if tipo_mov:
                conflicto = conn.execute(
                    "SELECT id, nombre FROM tipos_documento_negocio WHERE negocio_id=%s AND tipo_movimiento=%s AND predeterminado=TRUE AND id!=%s",
                    (negocio_id, tipo_mov, tid)
                ).fetchone()
                if conflicto:
                    conn.close()
                    return jsonify({
                        'ok': False,
                        'conflicto': True,
                        'error': f'Ya existe un tipo de documento predeterminado para {tipo_mov}: "{conflicto["nombre"]}". Primero debes quitar esa característica del otro tipo de documento.',
                        'conflicto_nombre': conflicto['nombre'],
                        'conflicto_id': conflicto['id'],
                        'tipo_movimiento': tipo_mov
                    }), 409
            conn.execute(
                "UPDATE tipos_documento_negocio SET predeterminado=TRUE WHERE id=%s AND negocio_id=%s",
                (tid, negocio_id))
        elif 'predeterminado' in data and not bool(data['predeterminado']):
            conn.execute(
                "UPDATE tipos_documento_negocio SET predeterminado=FALSE WHERE id=%s AND negocio_id=%s",
                (tid, negocio_id))
        if 'mueve_inventario' in data:
            conn.execute(
                "UPDATE tipos_documento_negocio SET mueve_inventario=%s WHERE id=%s AND negocio_id=%s",
                (bool(data['mueve_inventario']), tid, negocio_id))
        if 'es_interno' in data:
            conn.execute(
                "UPDATE tipos_documento_negocio SET es_interno=%s WHERE id=%s AND negocio_id=%s",
                (bool(data['es_interno']), tid, negocio_id))
        if 'tipo_movimiento' in data:
            tipo_mov = data['tipo_movimiento']
            if tipo_mov:
                tipo_mov = tipo_mov.strip().lower()
                if tipo_mov not in ('entrada', 'salida', 'produccion', 'venta', 'ajuste', 'cierre', 'cobro', 'pago', 'gasto', 'inventario_distribuido', 'nota_contable', 'nomina'):
                    tipo_mov = None
            else:
                tipo_mov = None
            conn.execute(
                "UPDATE tipos_documento_negocio SET tipo_movimiento=%s WHERE id=%s AND negocio_id=%s",
                (tipo_mov, tid, negocio_id))
        conn.commit(); conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── API: Previsualizar asiento desde tipo_doc ─────────────────

@bp.route('/api/contabilidad/<int:negocio_id>/tipos-doc/<int:tid>/previsualizar', methods=['GET'])
def api_tipos_doc_previsualizar_get(negocio_id, tid):
    """Retorna las variables H que el usuario debe ingresar para este tipo de documento."""
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        param = conn.execute(
            "SELECT id, descripcion_asiento FROM parametros_contables_negocio "
            "WHERE negocio_id=%s AND tipo_doc_id=%s AND activo=TRUE",
            (negocio_id, tid)
        ).fetchone()
        if not param:
            conn.close()
            return jsonify({'ok': True, 'tiene_parametrizacion': False, 'variables': []})
        hvars = conn.execute("""
            SELECT DISTINCT v.codigo, v.descripcion, v.modulo
            FROM parametros_lineas_contables l
            JOIN modulo_variables_contables v ON v.id = l.variable_id
            WHERE l.parametro_id=%s AND l.origen='H' AND l.activo=TRUE
            ORDER BY v.modulo, v.codigo
        """, (param['id'],)).fetchall()
        conn.close()
        return jsonify({
            'ok': True,
            'tiene_parametrizacion': True,
            'descripcion': param['descripcion_asiento'],
            'variables': [dict(v) for v in hvars],
        })
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/tipos-doc/<int:tid>/previsualizar', methods=['POST'])
def api_tipos_doc_previsualizar_post(negocio_id, tid):
    """Ejecuta el motor contable sin guardar y retorna las líneas calculadas."""
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data      = request.get_json() or {}
    variables = data.get('variables', {})
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        tipo_doc = conn.execute(
            "SELECT id, codigo, nombre FROM tipos_documento_negocio WHERE id=%s AND negocio_id=%s",
            (tid, negocio_id)
        ).fetchone()
        if not tipo_doc:
            conn.close()
            return jsonify({'ok': False, 'error': 'Tipo de documento no encontrado'}), 404
        param = conn.execute(
            "SELECT id, descripcion_asiento FROM parametros_contables_negocio "
            "WHERE negocio_id=%s AND tipo_doc_id=%s AND activo=TRUE",
            (negocio_id, tid)
        ).fetchone()
        if not param:
            conn.close()
            return jsonify({'ok': False, 'error': 'Sin parametrización activa para este tipo de documento'}), 400
        lineas_db = conn.execute("""
            SELECT l.cuenta_puc_id, l.tipo_mov, l.origen,
                   l.valor_fijo, l.formula, l.orden,
                   c.codigo AS cuenta_codigo, c.nombre AS cuenta_nombre,
                   v.codigo AS var_codigo
            FROM parametros_lineas_contables l
            JOIN cuentas_puc c ON c.id = l.cuenta_puc_id
            LEFT JOIN modulo_variables_contables v ON v.id = l.variable_id
            WHERE l.parametro_id = %s AND l.activo = TRUE
            ORDER BY l.orden
        """, (param['id'],)).fetchall()
        conn.close()

        pos_amounts = {}
        mov_list = []
        for idx, linea in enumerate(lineas_db, start=1):
            origen = linea['origen']
            monto = 0.0
            if origen == 'F':
                monto = float(linea['valor_fijo'] or 0)
            elif origen == 'H':
                monto = float(variables.get(linea['var_codigo'] or '', 0))
            elif origen == 'C':
                formula = linea['formula'] or '0'
                def _repl(m, _pa=dict(pos_amounts)):
                    return str(_pa.get(int(m.group(1)), 0.0))
                formula_eval = re.sub(r'L(\d+)', _repl, formula)
                try:
                    monto = float(eval(formula_eval, {"__builtins__": {}}, {}))  # noqa: S307
                except Exception:
                    monto = 0.0
            pos_amounts[idx] = monto
            mov_list.append({
                'cuenta_puc_id': linea['cuenta_puc_id'],
                'cuenta_codigo': linea['cuenta_codigo'],
                'cuenta_nombre': linea['cuenta_nombre'],
                'tipo_mov':      linea['tipo_mov'],
                'monto':         abs(monto),
                'origen':        origen,
            })

        return jsonify({
            'ok':         True,
            'lineas':     mov_list,
            'descripcion': param['descripcion_asiento'] or tipo_doc['codigo'],
            'tipo_codigo': tipo_doc['codigo'],
        })
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── API: Parametrización ──────────────────────────────────────

@bp.route('/api/contabilidad/<int:negocio_id>/parametros', methods=['GET'])
def api_parametros_get(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        rows = conn.execute("""
            SELECT p.id, p.tipo_doc_id, t.codigo AS tipo_codigo, t.nombre AS tipo_nombre,
                   p.descripcion_asiento, p.activo
            FROM parametros_contables_negocio p
            JOIN tipos_documento_negocio t ON t.id = p.tipo_doc_id
            WHERE p.negocio_id = %s ORDER BY t.codigo
        """, (negocio_id,)).fetchall()
        conn.close()
        return jsonify({'ok': True, 'parametros': [dict(r) for r in rows]})
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/parametros', methods=['POST'])
def api_parametros_post(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data        = request.get_json() or {}
    tipo_doc_id = data.get('tipo_doc_id')
    descripcion = (data.get('descripcion_asiento') or '').strip() or None
    if not tipo_doc_id:
        return jsonify({'ok': False, 'error': 'tipo_doc_id es requerido'}), 400
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        conn.execute("""
            INSERT INTO parametros_contables_negocio (negocio_id, tipo_doc_id, descripcion_asiento)
            VALUES (%s,%s,%s)
            ON CONFLICT (negocio_id, tipo_doc_id)
            DO UPDATE SET descripcion_asiento=EXCLUDED.descripcion_asiento, activo=TRUE
        """, (negocio_id, tipo_doc_id, descripcion))
        conn.commit(); conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/parametros/<int:pid>', methods=['PATCH'])
def api_parametro_patch(negocio_id, pid):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        if 'activo' in data:
            conn.execute(
                "UPDATE parametros_contables_negocio SET activo=%s WHERE id=%s AND negocio_id=%s",
                (bool(data['activo']), pid, negocio_id))
        if 'descripcion_asiento' in data:
            conn.execute(
                "UPDATE parametros_contables_negocio SET descripcion_asiento=%s WHERE id=%s AND negocio_id=%s",
                (data['descripcion_asiento'].strip() or None, pid, negocio_id))
        conn.commit(); conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── API: Líneas de parametrización ───────────────────────────

@bp.route('/api/contabilidad/<int:negocio_id>/parametros/<int:pid>/lineas', methods=['GET'])
def api_param_lineas_get(negocio_id, pid):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        lineas = conn.execute("""
            SELECT l.id, l.cuenta_puc_id, c.codigo AS cuenta_codigo, c.nombre AS cuenta_nombre,
                   l.tipo_mov, l.origen, l.valor_fijo, l.formula,
                   l.variable_id, v.codigo AS var_codigo, v.descripcion AS variable_desc, v.modulo AS variable_modulo,
                   l.orden, l.activo
            FROM parametros_lineas_contables l
            JOIN cuentas_puc c ON c.id = l.cuenta_puc_id
            LEFT JOIN modulo_variables_contables v ON v.id = l.variable_id
            WHERE l.parametro_id = %s ORDER BY l.orden, l.id
        """, (pid,)).fetchall()
        conn.close()
        return jsonify({'ok': True, 'lineas': [dict(l) for l in lineas]})
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/parametros/<int:pid>/lineas', methods=['POST'])
def api_param_lineas_post(negocio_id, pid):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data          = request.get_json() or {}
    cuenta_puc_id = data.get('cuenta_puc_id')
    tipo_mov      = (data.get('tipo_mov') or '').upper()
    origen        = (data.get('origen') or 'M').upper()
    valor_fijo    = data.get('valor_fijo')
    formula       = (data.get('formula') or '').strip() or None
    variable_id   = data.get('variable_id')
    orden         = int(data.get('orden') or 0)
    if not cuenta_puc_id or tipo_mov not in ('D', 'C'):
        return jsonify({'ok': False, 'error': 'cuenta_puc_id y tipo_mov (D/C) son requeridos'}), 400
    if origen not in ('M', 'F', 'C', 'H'):
        return jsonify({'ok': False, 'error': 'origen debe ser M, F, C o H'}), 400
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        # Validar fuente única para líneas H
        if origen == 'H' and variable_id:
            nueva_var = conn.execute(
                "SELECT modulo FROM modulo_variables_contables WHERE id=%s", (variable_id,)
            ).fetchone()
            if nueva_var:
                conflicto = conn.execute("""
                    SELECT v.modulo FROM parametros_lineas_contables l
                    JOIN modulo_variables_contables v ON v.id = l.variable_id
                    WHERE l.parametro_id=%s AND l.origen='H' AND l.activo=TRUE AND v.modulo!=%s
                    LIMIT 1
                """, (pid, nueva_var['modulo'])).fetchone()
                if conflicto:
                    conn.close()
                    return jsonify({'ok': False,
                                    'error': f"El parámetro ya usa variables de '{conflicto['modulo']}'. "
                                             f"No se puede mezclar con '{nueva_var['modulo']}'."}), 400
        nueva = conn.execute("""
            INSERT INTO parametros_lineas_contables
                (parametro_id, cuenta_puc_id, tipo_mov, origen, valor_fijo, formula, variable_id, orden)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id
        """, (pid, cuenta_puc_id, tipo_mov, origen, valor_fijo, formula, variable_id, orden)).fetchone()
        conn.commit(); conn.close()
        return jsonify({'ok': True, 'id': nueva[0]})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/parametros/<int:pid>/lineas/<int:lid>', methods=['DELETE'])
def api_param_linea_delete(negocio_id, pid, lid):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        conn.execute("DELETE FROM parametros_lineas_contables WHERE id=%s AND parametro_id=%s", (lid, pid))
        conn.commit(); conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── API: Comprobantes ─────────────────────────────────────────

def _diagnosticar_causa_descuadre(conn, negocio_id, tipo_doc, num_doc):
    """Rastrea si el documento descuadrado tiene método de pago sin cuenta contable.
    Compra (inventario_entrada) -> cuenta_pago_id; Venta (pedido) -> cuenta_recaudo_id."""
    try:
        # Sum total debits and credits of this document
        cred_row = conn.execute("""
            SELECT 
                COALESCE(SUM(CASE WHEN tipo IN ('debito', 'D') THEN monto ELSE 0 END), 0) AS total_deb,
                COALESCE(SUM(CASE WHEN tipo IN ('credito', 'C') THEN monto ELSE 0 END), 0) AS total_cred
            FROM movimientos_contables
            WHERE negocio_id = %s AND tipo_documento = %s AND numero_documento = %s
        """, (negocio_id, tipo_doc, num_doc)).fetchone()
        
        total_deb = float(cred_row['total_deb']) if cred_row else 0.0
        total_cred = float(cred_row['total_cred']) if cred_row else 0.0
        
        orig = conn.execute("""
            SELECT origen_tipo, origen_id FROM movimientos_contables
            WHERE negocio_id = %s AND tipo_documento = %s AND numero_documento = %s
            LIMIT 1
        """, (negocio_id, tipo_doc, num_doc)).fetchone()
        if not orig:
            return None

        if orig['origen_tipo'] == 'inventario_entrada':
            # Resolve document number in movimientos_inventario, handling potential leading zeros or string formats
            inv_nums = [num_doc]
            if orig['origen_id'] and ':' in str(orig['origen_id']):
                part = str(orig['origen_id']).split(':', 1)[1]
                if part not in inv_nums:
                    inv_nums.append(part)
                    
            # Compras: método de pago en movimientos_inventario (using documento_numero)
            movs = conn.execute("""
                SELECT DISTINCT metodo_pago FROM movimientos_inventario
                WHERE negocio_id = %s AND tipo_documento_id = (
                    SELECT id FROM tipos_documento_negocio
                    WHERE negocio_id = %s AND codigo = %s LIMIT 1
                ) AND documento_numero IN %s AND tipo = 'entrada'
                  AND metodo_pago IS NOT NULL
                LIMIT 5
            """, (negocio_id, negocio_id, tipo_doc, tuple(inv_nums))).fetchall()
            metodos = [m['metodo_pago'] for m in movs if m['metodo_pago']]
            
            if metodos:
                if total_cred == 0.0:
                    return {
                        'tipo': 'metodo_sin_cuenta_historico',
                        'mensaje': f"Se registró con el método de pago '{', '.join(metodos)}' pero quedó sin su contrapartida de crédito (posiblemente porque el método no tenía cuenta configurada al momento del registro)."
                    }
                sin_cuenta = []
                for cod in metodos:
                    pm = conn.execute("""
                        SELECT cuenta_pago_id, cuenta_pago_saldos_id 
                        FROM parametros_metodos_pago_negocio 
                        WHERE negocio_id = %s AND metodo_codigo = %s
                    """, (negocio_id, cod)).fetchone()
                    if not pm or (not pm['cuenta_pago_id'] and not pm['cuenta_pago_saldos_id']):
                        sin_cuenta.append(cod)
                if sin_cuenta:
                    return {
                        'tipo': 'metodo_sin_cuenta',
                        'mensaje': f"El método de pago '{', '.join(sin_cuenta)}' de la compra no tiene cuenta contable asignada, por lo que el asiento quedó sin su contrapartida.",
                        'metodos': sin_cuenta
                    }

        elif orig['origen_tipo'] == 'pedido' and orig['origen_id']:
            # Ventas: método de pago en pedidos/pedido_pagos
            try:
                ped_id = int(orig['origen_id'])
            except (TypeError, ValueError):
                return None
            row = conn.execute("""
                SELECT DISTINCT metodo_pago FROM pedidos WHERE id = %s AND negocio_id = %s
                UNION
                SELECT DISTINCT metodo_codigo FROM pedido_pagos WHERE pedido_id = %s
                LIMIT 5
            """, (ped_id, negocio_id, ped_id)).fetchall()
            metodos = [m['metodo_pago'] for m in row if m['metodo_pago']]
            
            if metodos:
                if total_deb == 0.0:
                    return {
                        'tipo': 'metodo_sin_cuenta_historico',
                        'mensaje': f"Se registró con el método de pago '{', '.join(metodos)}' pero quedó sin su contrapartida de débito (posiblemente porque el método no tenía cuenta configurada al momento del registro)."
                    }
                sin_cuenta = []
                for cod in metodos:
                    pm = conn.execute("""
                        SELECT cuenta_recaudo_id, cuenta_recaudo_saldos_id 
                        FROM parametros_metodos_pago_negocio 
                        WHERE negocio_id = %s AND metodo_codigo = %s
                    """, (negocio_id, cod)).fetchone()
                    if not pm or (not pm['cuenta_recaudo_id'] and not pm['cuenta_recaudo_saldos_id']):
                        sin_cuenta.append(cod)
                if sin_cuenta:
                    return {
                        'tipo': 'metodo_sin_cuenta',
                        'mensaje': f"El método de pago '{', '.join(sin_cuenta)}' de la venta no tiene cuenta contable asignada, por lo que el asiento quedó sin su contrapartida.",
                        'metodos': sin_cuenta
                    }
    except Exception:
        return None
    return None


@bp.route('/api/contabilidad/<int:negocio_id>/comprobantes', methods=['GET'])
def api_comprobantes_get(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    from .inventarios import _num_documento_limpio, _nombre_tipo_doc
    try:
        conn = get_db_connection()
        fecha_desde = request.args.get('desde')
        fecha_hasta = request.args.get('hasta')
        tipo_f      = request.args.get('tipo') or request.args.get('tipo_documento') or ''
        solo_descuadrados = request.args.get('solo_descuadrados', 'false') == 'true'
        comprobante_id = request.args.get('comprobante_id')
        documento_numero = request.args.get('documento_numero') or request.args.get('numero_documento')
        
        try:
            page = max(1, int(request.args.get('page', 1)))
            limit = max(1, int(request.args.get('limit', 50)))
        except ValueError:
            page = 1
            limit = 50
        offset = (page - 1) * limit

        where = ["mc.negocio_id = %s"]
        params = [negocio_id]
        if comprobante_id and str(comprobante_id).strip():
            try:
                where.append("mc.comprobante_id = %s")
                params.append(int(comprobante_id))
            except (ValueError, TypeError):
                pass
        if documento_numero and str(documento_numero).strip():
            where.append("(mc.numero_documento LIKE %s OR SPLIT_PART(mc.numero_documento, '-', 2) LIKE %s)")
            params.append(f"%{str(documento_numero).strip()}%")
            params.append(f"%{str(documento_numero).strip()}%")
        if fecha_desde:
            where.append("mc.fecha >= %s")
            params.append(fecha_desde)
        if fecha_hasta:
            where.append("mc.fecha <= %s")
            params.append(fecha_hasta)
        if tipo_f:
            where.append("(LOWER(mc.tipo_documento) LIKE %s OR LOWER(td.nombre) LIKE %s)")
            params.append(f"%{tipo_f.lower()}%")
            params.append(f"%{tipo_f.lower()}%")
        centro_utilidad_id = request.args.get('centro_utilidad_id')
        if centro_utilidad_id and centro_utilidad_id.strip() not in ('', 'todas', 'todos', 'consolidado'):
            try:
                c_id = int(centro_utilidad_id)
                if c_id > 0:
                    where.append("mc.centro_utilidad_id = %s")
                    params.append(c_id)
            except (ValueError, TypeError):
                pass
            
        where_clause = " AND ".join(where)
        having_clause = ""
        if solo_descuadrados:
            having_clause = "HAVING ABS(SUM(CASE WHEN mc.tipo IN ('debito', 'D') THEN mc.monto ELSE 0.0 END) - SUM(CASE WHEN mc.tipo IN ('credito', 'C') THEN mc.monto ELSE 0.0 END)) > 0.01"
            
        # Summary totals query (query-wide, ignoring page limit)
        summary = conn.execute(f"""
            WITH doc_groups AS (
                SELECT 
                    SUM(CASE WHEN mc.tipo IN ('debito', 'D') THEN mc.monto ELSE 0.0 END) AS deb,
                    SUM(CASE WHEN mc.tipo IN ('credito', 'C') THEN mc.monto ELSE 0.0 END) AS cred
                FROM movimientos_contables mc
                LEFT JOIN tipos_documento_negocio td ON td.id = mc.tipo_documento_id
                WHERE {where_clause}
                GROUP BY mc.comprobante_id
            )
            SELECT 
                COALESCE(SUM(deb), 0.0) AS total_deb,
                COALESCE(SUM(cred), 0.0) AS total_cred,
                COUNT(CASE WHEN ABS(deb - cred) > 0.01 THEN 1 END) AS count_descuadrados
            FROM doc_groups
        """, tuple(params)).fetchone()
        
        total_deb_gral = float(summary['total_deb']) if summary else 0.0
        total_cred_gral = float(summary['total_cred']) if summary else 0.0
        count_descuadrados_gral = int(summary['count_descuadrados']) if summary else 0
        
        # Total count of distinct document groups under active filters
        count_row = conn.execute(f"""
            SELECT COUNT(*) 
            FROM (
                SELECT 1 
                FROM movimientos_contables mc
                LEFT JOIN tipos_documento_negocio td ON td.id = mc.tipo_documento_id
                WHERE {where_clause}
                GROUP BY mc.comprobante_id
                {having_clause}
            ) AS temp
        """, tuple(params)).fetchone()
        total_count = count_row[0] if count_row else 0
        
        # Sorting parameters
        sort_col = request.args.get('sort_col', 'fecha')
        sort_dir = request.args.get('sort_dir', 'desc').lower()
        if sort_dir not in ('asc', 'desc'):
            sort_dir = 'desc'

        sort_map = {
            'tipo': 'COALESCE(MAX(td.nombre), MAX(mc.tipo_documento))',
            'numero': "COALESCE(NULLIF(regexp_replace(MAX(mc.numero_documento), '\\D', '', 'g'), '')::bigint, 0)",
            'fecha': 'MAX(mc.fecha)',
            'fecha_grabacion': 'MAX(mc.created_at)',
            'tercero': 'COALESCE(MAX(t.nombre), MAX(t_reg.nombre), MAX(u.nombre), \'\')',
            'total_debitos': 'SUM(CASE WHEN mc.tipo IN (\'debito\', \'D\') THEN mc.monto ELSE 0.0 END)',
            'total_creditos': 'SUM(CASE WHEN mc.tipo IN (\'credito\', \'C\') THEN mc.monto ELSE 0.0 END)',
            'num_lineas': 'COUNT(*)',
            'documento': 'COALESCE(MAX(td.nombre), MAX(mc.tipo_documento))'
        }
        
        sql_sort_expr = sort_map.get(sort_col, 'MAX(mc.fecha)')
        if sort_col == 'fecha':
            order_clause = f"ORDER BY MAX(mc.fecha) {sort_dir.upper()}, MAX(mc.created_at) {sort_dir.upper()}, COALESCE(NULLIF(regexp_replace(MAX(mc.numero_documento), '\\D', '', 'g'), '')::bigint, 0) {sort_dir.upper()}, mc.comprobante_id {sort_dir.upper()}"
        elif sort_col == 'numero':
            order_clause = f"ORDER BY {sql_sort_expr} {sort_dir.upper()}, MAX(mc.fecha) DESC, MAX(mc.created_at) DESC"
        elif sort_col == 'fecha_grabacion':
            order_clause = f"ORDER BY MAX(mc.created_at) {sort_dir.upper()}, MAX(mc.fecha) {sort_dir.upper()}, mc.comprobante_id {sort_dir.upper()}"
        elif sort_col == 'documento':
            order_clause = f"ORDER BY {sql_sort_expr} {sort_dir.upper()}, COALESCE(NULLIF(regexp_replace(MAX(mc.numero_documento), '\\D', '', 'g'), '')::bigint, 0) {sort_dir.upper()}, MAX(mc.fecha) DESC"
        else:
            order_clause = f"ORDER BY {sql_sort_expr} {sort_dir.upper()}, MAX(mc.fecha) DESC, MAX(mc.created_at) DESC"
        
        if solo_descuadrados and sort_col == 'fecha':
            order_clause = "ORDER BY diferencia DESC, MAX(mc.fecha) DESC, MAX(mc.created_at) DESC"

        _td_rows = conn.execute("SELECT id, codigo, nombre FROM tipos_documento_negocio WHERE negocio_id = %s", (negocio_id,)).fetchall()
        _td_nom = {r['id']: r['nombre'] for r in _td_rows}
        _td_por_cod = {str(r['codigo']).lower(): r['nombre'] for r in _td_rows if r['codigo']}
        _td_por_nom = {str(r['nombre']).lower(): r['nombre'] for r in _td_rows if r['nombre']}

        query_params = params + [limit, offset]
        rows = conn.execute(f"""
            SELECT 
                mc.comprobante_id,
                COALESCE(MAX(mc.tipo_documento_id), MAX(td.id), 0) AS tipo_documento_id,
                MAX(td.codigo) AS td_codigo,
                COALESCE(MAX(td.nombre), MAX(mc.tipo_documento), 'COMPROBANTE') AS tipo_documento,
                COALESCE(MAX(td.nombre), MAX(mc.tipo_documento), 'COMPROBANTE') AS tipo,
                MAX(mc.numero_documento) AS numero_documento,
                MAX(mc.fecha) AS fecha,
                MAX(mc.created_at) AS fecha_grabacion,
                COALESCE(MAX(t.nombre), MAX(t_reg.nombre), MAX(u.nombre), '') AS tercero,
                SUM(CASE WHEN mc.tipo IN ('debito', 'D') THEN mc.monto ELSE 0 END) AS total_debitos,
                SUM(CASE WHEN mc.tipo IN ('credito', 'C') THEN mc.monto ELSE 0 END) AS total_creditos,
                ABS(SUM(CASE WHEN mc.tipo IN ('debito', 'D') THEN mc.monto ELSE 0 END) - SUM(CASE WHEN mc.tipo IN ('credito', 'C') THEN mc.monto ELSE 0 END)) AS diferencia,
                COUNT(*) AS num_lineas,
                COALESCE(MAX(cu.codigo), 'MOV-01') AS centro_codigo,
                COALESCE(MAX(cu.nombre), 'Puntos Móviles') AS centro_nombre,
                CASE 
                    WHEN MAX(td.codigo) IS NOT NULL AND MAX(mc.numero_documento) IS NOT NULL 
                    THEN MAX(td.codigo) || '-' || MAX(mc.numero_documento) 
                    ELSE COALESCE(MAX(mc.tipo_documento), '') || '-' || COALESCE(MAX(mc.numero_documento), '')
                END AS numero_comprobante
            FROM movimientos_contables mc
            LEFT JOIN tipos_documento_negocio td ON td.id = mc.tipo_documento_id
            LEFT JOIN terceros t ON t.id = mc.tercero_id
            LEFT JOIN terceros t_reg ON t_reg.id = mc.registrado_por
            LEFT JOIN usuarios u ON u.id = mc.registrado_por
            LEFT JOIN centros_utilidad cu ON cu.id = mc.centro_utilidad_id
            WHERE {where_clause}
            GROUP BY mc.comprobante_id
            {having_clause}
            {order_clause}
            LIMIT %s OFFSET %s
        """, tuple(query_params)).fetchall()
        
        comprobantes = []
        for r in rows:
            d = dict(r)
            if d.get('fecha'):
                d['fecha'] = d['fecha'].strftime('%Y-%m-%d') if hasattr(d['fecha'], 'strftime') else str(d['fecha'])
            if d.get('fecha_grabacion'):
                d['fecha_grabacion'] = d['fecha_grabacion'].strftime('%Y-%m-%d %H:%M') if hasattr(d['fecha_grabacion'], 'strftime') else str(d['fecha_grabacion'])
            if float(d.get('diferencia') or 0) > 0.01:
                d['causa'] = _diagnosticar_causa_descuadre(
                    conn, negocio_id, d['tipo_documento'], str(d['numero_documento']))
            _codmap = {d.get('tipo_documento_id'): d.get('td_codigo')} if d.get('tipo_documento_id') else {}
            d['tipo_puro'] = _nombre_tipo_doc(d.get('tipo_documento_id'), d.get('tipo_documento'), _td_nom, _td_por_cod, _td_por_nom, por_defecto=d.get('tipo_documento'))
            d['numero_puro'] = _num_documento_limpio(d.get('numero_documento'), d.get('tipo_documento_id'), _codmap)
            d['numero_comprobante'] = _num_documento_limpio(d.get('numero_comprobante'), None, {})
            comprobantes.append(d)
            
        conn.close()
        return jsonify({
            'ok': True, 
            'comprobantes': comprobantes,
            'total': total_count,
            'page': page,
            'limit': limit,
            'pages': (total_count + limit - 1) // limit,
            'total_debitos_gral': total_deb_gral,
            'total_creditos_gral': total_cred_gral,
            'count_descuadrados_gral': count_descuadrados_gral
        })
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/comprobante', methods=['POST'])
def api_comprobante_post(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data        = request.get_json() or {}
    tipo_comp   = (data.get('tipo') or '').strip()
    fecha       = data.get('fecha') or None
    descripcion = (data.get('descripcion') or '').strip() or None
    notas       = (data.get('notas') or '').strip() or None
    lineas      = data.get('lineas', [])
    tipo_doc_id = data.get('tipo_doc_id')          # Type-3: parametrized manual
    if not lineas:
        return jsonify({'ok': False, 'error': 'Debe agregar al menos una línea'}), 400
    total_deb  = sum(float(l.get('debito') or 0) for l in lineas)
    total_cred = sum(float(l.get('credito') or 0) for l in lineas)
    from ..db import get_db_connection
    uid = session['usuario_id']
    try:
        conn = get_db_connection()
        _verificar_periodo_cerrado(conn, negocio_id, fecha)
        _asegurar_tablas(conn)
        edit_comp_id = data.get('comprobante_id')
        num_doc_param = data.get('numero_documento')
        num_doc = None
        numero_comp = None

        # Si no viene comprobante_id pero viene tipo/numero para editar un documento existente
        if not edit_comp_id and num_doc_param and (tipo_comp or tipo_doc_id):
            find_row = conn.execute("""
                SELECT comprobante_id, tipo_documento_id, tipo_documento 
                FROM movimientos_contables 
                WHERE negocio_id = %s AND numero_documento = %s AND (tipo_documento_id = %s OR LOWER(tipo_documento) = LOWER(%s))
                LIMIT 1
            """, (negocio_id, str(num_doc_param), tipo_doc_id, tipo_comp)).fetchone()
            if find_row and find_row['comprobante_id']:
                edit_comp_id = find_row['comprobante_id']

        if edit_comp_id:
            comp_id = int(edit_comp_id)
            old_row = conn.execute(
                "SELECT numero_documento, tipo_documento, tipo_documento_id, centro_utilidad_id "
                "FROM movimientos_contables WHERE negocio_id = %s AND comprobante_id = %s LIMIT 1",
                (negocio_id, comp_id)
            ).fetchone()
            if old_row:
                if not tipo_doc_id:
                    tipo_doc_id = old_row['tipo_documento_id']
                if not tipo_comp:
                    tipo_comp = old_row['tipo_documento']
                num_doc = num_doc_param or old_row['numero_documento']
            conn.execute("DELETE FROM movimientos_contables WHERE negocio_id = %s AND comprobante_id = %s", (negocio_id, comp_id))
        else:
            comp_id = conn.execute("SELECT nextval('comprobantes_contables_id_seq')").fetchone()[0]
            if tipo_doc_id:
                td = conn.execute(
                    "SELECT id, codigo, consecutivo, numero_inicio FROM tipos_documento_negocio "
                    "WHERE id=%s AND negocio_id=%s",
                    (tipo_doc_id, negocio_id)
                ).fetchone()
                if td:
                    tipo_comp = td['codigo']
                    num_doc = max((td['consecutivo'] or 0) + 1, (td['numero_inicio'] or 1))
                    conn.execute(
                        "UPDATE tipos_documento_negocio SET consecutivo=%s WHERE id=%s",
                        (num_doc, td['id'])
                    )
                    numero_comp = str(num_doc)

        if not tipo_comp:
            conn.close()
            return jsonify({'ok': False, 'error': 'Tipo de comprobante requerido'}), 400
        
        # If no type ID is provided, try to resolve it from the type string code
        if not tipo_doc_id and tipo_comp:
            td_row = conn.execute(
                "SELECT id FROM tipos_documento_negocio WHERE negocio_id = %s AND (LOWER(codigo) = LOWER(%s) OR LOWER(nombre) = LOWER(%s))",
                (negocio_id, tipo_comp, tipo_comp)
            ).fetchone()
            if td_row:
                tipo_doc_id = td_row['id']
                
        # If doc_num_str is not set, fallback to clean string
        doc_num_str = str(num_doc) if num_doc else (numero_comp or str(comp_id))

        centro_utilidad_id = data.get('centro_utilidad_id') or 1
        try:
            centro_utilidad_id = int(centro_utilidad_id)
        except (ValueError, TypeError):
            centro_utilidad_id = 1

        for l in lineas:
            debito  = float(l.get('debito')  or 0)
            credito = float(l.get('credito') or 0)
            monto   = debito if debito > 0 else credito
            tipo_m  = 'debito' if debito > 0 else 'credito'
            tercero_l_id = l.get('tercero_id') or None
            
            cta_id = l.get('cuenta_id') or None
            cta_cod = (l.get('cuenta_codigo') or '').strip()
            if not cta_id and cta_cod:
                prow = conn.execute("SELECT id, codigo FROM cuentas_puc WHERE codigo = %s", (cta_cod,)).fetchone()
                if prow:
                    cta_id = prow['id']
                    cta_cod = prow['codigo']
            elif cta_id and not cta_cod:
                prow = conn.execute("SELECT id, codigo FROM cuentas_puc WHERE id = %s", (cta_id,)).fetchone()
                if prow:
                    cta_cod = prow['codigo']

            conn.execute("""
                INSERT INTO movimientos_contables
                    (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
                     tipo_documento_id, numero_documento, fecha, tipo_documento, descripcion_general, centro_utilidad_id)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (negocio_id, comp_id, cta_id, cta_cod,
                  (l.get('concepto') or '').strip() or None, tipo_m, monto, uid, tercero_l_id,
                  tipo_doc_id, doc_num_str, fecha, tipo_comp, descripcion, centro_utilidad_id))

        # Registrar o actualizar comprobante en comprobantes_contables con centro_utilidad_id
        conn.execute("""
            INSERT INTO comprobantes_contables
            (id, negocio_id, tipo, fecha, descripcion, total_debitos, total_creditos, registrado_por, centro_utilidad_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET
                tipo = EXCLUDED.tipo,
                fecha = EXCLUDED.fecha,
                descripcion = EXCLUDED.descripcion,
                centro_utilidad_id = EXCLUDED.centro_utilidad_id,
                total_debitos = EXCLUDED.total_debitos,
                total_creditos = EXCLUDED.total_creditos
        """, (comp_id, negocio_id, tipo_comp, fecha, descripcion, total_deb, total_cred, uid, centro_utilidad_id))

        conn.commit(); conn.close()
        return jsonify({'ok': True, 'comprobante_id': comp_id})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── ENDPOINTS GRANULARES DE EDICIÓN ──────────────────────────────────────

@bp.route('/api/contabilidad/<int:negocio_id>/comprobante/<int:comp_id>/linea/<int:linea_id>', methods=['PATCH'])
def api_comprobante_linea_patch(negocio_id, comp_id, linea_id):
    """Actualiza campos específicos de una línea SIN destruir el comprobante."""
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        # Verificar que la línea pertenece a este comprobante y negocio
        row = conn.execute(
            "SELECT id FROM movimientos_contables WHERE id=%s AND comprobante_id=%s AND negocio_id=%s",
            (linea_id, comp_id, negocio_id)
        ).fetchone()
        if not row:
            conn.close()
            return jsonify({'ok': False, 'error': 'Línea no encontrada'}), 404
        # Construir UPDATE dinámico
        campos_validos = {
            'cuenta_id': int, 'concepto': str, 'tipo': str, 'monto': float,
            'tercero_id': int, 'descripcion_general': str, 'fecha': str,
        }
        sets = []
        vals = []
        for campo, tipo_fn in campos_validos.items():
            if campo in data:
                val = data[campo]
                if val is None or val == '':
                    sets.append(f"{campo} = NULL")
                else:
                    sets.append(f"{campo} = %s")
                    vals.append(tipo_fn(val))
        if not sets:
            conn.close()
            return jsonify({'ok': False, 'error': 'No hay campos para actualizar'}), 400
        vals.extend([linea_id, comp_id, negocio_id])
        conn.execute(f"""
            UPDATE movimientos_contables
            SET {', '.join(sets)}
            WHERE id=%s AND comprobante_id=%s AND negocio_id=%s
        """, tuple(vals))
        conn.commit(); conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/comprobante/<int:comp_id>/linea/<int:linea_id>', methods=['DELETE'])
def api_comprobante_linea_delete(negocio_id, comp_id, linea_id):
    """Elimina una línea específica de un comprobante."""
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        res = conn.execute(
            "DELETE FROM movimientos_contables WHERE id=%s AND comprobante_id=%s AND negocio_id=%s RETURNING id",
            (linea_id, comp_id, negocio_id)
        ).fetchone()
        if not res:
            conn.close()
            return jsonify({'ok': False, 'error': 'Línea no encontrada'}), 404
        conn.commit(); conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/comprobante/<int:comp_id>/lineas', methods=['POST'])
def api_comprobante_agregar_linea(negocio_id, comp_id):
    """Agrega una o más líneas a un comprobante EXISTENTE sin recrearlo."""
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    lineas = data.get('lineas', [])
    if not lineas:
        return jsonify({'ok': False, 'error': 'Debe enviar al menos una línea'}), 400
    from ..db import get_db_connection
    uid = session['usuario_id']
    try:
        conn = get_db_connection()
        # Verificar que el comprobante existe y pertenece a este negocio
        existing = conn.execute(
            "SELECT tipo_documento, tipo_documento_id, numero_documento, fecha, descripcion_general, centro_utilidad_id "
            "FROM movimientos_contables WHERE comprobante_id=%s AND negocio_id=%s LIMIT 1",
            (comp_id, negocio_id)
        ).fetchone()
        if not existing:
            conn.close()
            return jsonify({'ok': False, 'error': 'Comprobante no encontrado'}), 404
        tipo_comp = existing['tipo_documento']
        tipo_doc_id = existing['tipo_documento_id']
        num_doc = existing['numero_documento']
        fecha_doc = existing['fecha']
        desc_doc = existing['descripcion_general']
        cu_id = existing['centro_utilidad_id'] or 1
        for l in lineas:
            debito  = float(l.get('debito')  or 0)
            credito = float(l.get('credito') or 0)
            monto   = debito if debito > 0 else credito
            tipo_m  = 'debito' if debito > 0 else 'credito'
            conn.execute("""
                INSERT INTO movimientos_contables
                    (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto,
                     registrado_por, tercero_id, tipo_documento_id, numero_documento,
                     fecha, tipo_documento, descripcion_general, centro_utilidad_id)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (negocio_id, comp_id, l.get('cuenta_id'), l.get('cuenta_codigo',''),
                  (l.get('concepto') or '').strip() or None, tipo_m, monto, uid,
                  l.get('tercero_id'), tipo_doc_id, num_doc, fecha_doc, tipo_comp, desc_doc, cu_id))
        
        # Actualizar totales en comprobantes_contables
        conn.execute("""
            UPDATE comprobantes_contables 
            SET total_debitos = (SELECT COALESCE(SUM(monto),0) FROM movimientos_contables WHERE comprobante_id=%s AND tipo IN ('debito','D')),
                total_creditos = (SELECT COALESCE(SUM(monto),0) FROM movimientos_contables WHERE comprobante_id=%s AND tipo IN ('credito','C'))
            WHERE id=%s
        """, (comp_id, comp_id, comp_id))
        conn.commit(); conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/documento/<tipo_doc>/<numero_documento>/lineas', methods=['GET'])
def api_documento_lineas(negocio_id, tipo_doc, numero_documento):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No authorized'}), 403
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        comp_id_param = request.args.get('comprobante_id', type=int)
        
        # Doctrina Rafa (2026-12-05): documento = (tipo, numero) exactos.
        # comprobante_id solo desambigua (AND). Lectura pura: prohibido UPDATE/commit.
        td_id = None
        try:
            td_id = int(tipo_doc)
        except (ValueError, TypeError):
            td_id = None
        td_claves = []
        if td_id is not None:
            _r = conn.execute(
                "SELECT id, codigo, nombre FROM tipos_documento_negocio WHERE id = %s AND negocio_id = %s",
                (td_id, negocio_id)).fetchone()
            if _r:
                td_id, td_claves = _r['id'], [(_r['codigo'] or '').lower(), (_r['nombre'] or '').lower()]
            else:
                td_id = None
        else:
            _r = conn.execute(
                "SELECT id, codigo, nombre FROM tipos_documento_negocio WHERE negocio_id = %s AND (LOWER(codigo) = LOWER(%s) OR LOWER(nombre) = LOWER(%s)) LIMIT 1",
                (negocio_id, tipo_doc, tipo_doc)).fetchone()
            if _r:
                td_id, td_claves = _r['id'], [(_r['codigo'] or '').lower(), (_r['nombre'] or '').lower()]
        if td_id is None and not comp_id_param:
            lineas = []
        else:
            _conds = ["m.negocio_id = %s", "m.numero_documento = %s"]
            _params = [negocio_id, str(numero_documento)]
            if td_id is not None:
                _conds.append("(m.tipo_documento_id = %s OR LOWER(m.tipo_documento) IN %s)")
                _params += [td_id, tuple(td_claves)]
            else:
                _conds.append("LOWER(m.tipo_documento) = LOWER(%s)")
                _params.append(str(tipo_doc))
            if comp_id_param:
                _conds.append("m.comprobante_id = %s")
                _params.append(comp_id_param)
            lineas = conn.execute("""
                SELECT m.id, m.tipo, m.cuenta, m.concepto, m.monto, m.cuenta_id,
                       p.codigo AS cuenta_codigo, p.nombre AS cuenta_nombre, p.nivel AS cuenta_nivel,
                       m.fecha, m.descripcion_general, m.tercero_id,
                       m.tipo_documento, m.tipo_documento_id, m.comprobante_id,
                       m.numero_documento, m.centro_utilidad_id
                FROM movimientos_contables m
                LEFT JOIN cuentas_puc p ON p.id = m.cuenta_id
                WHERE """ + " AND ".join(_conds) + """
                ORDER BY m.id
            """, _params).fetchall()
        # Obtener el tipo_documento_id del documento a partir de lineas o DB
        tipo_doc_id = None
        if lineas:
            for ln in lineas:
                if ln['tipo_documento_id']:
                    tipo_doc_id = ln['tipo_documento_id']
                    break
        if not tipo_doc_id:
            doc_info = conn.execute("""
                SELECT DISTINCT tipo_documento_id
                FROM movimientos_contables
                WHERE tipo_documento = %s AND numero_documento = %s AND negocio_id = %s AND tipo_documento_id IS NOT NULL
                LIMIT 1
            """, (tipo_doc, str(numero_documento), negocio_id)).fetchone()
            tipo_doc_id = doc_info['tipo_documento_id'] if doc_info else (td_id or None)

        # Resolver nombre del tipo de documento
        tipo_doc_nombre = tipo_doc
        if tipo_doc_id:
            td_row = conn.execute(
                "SELECT nombre FROM tipos_documento_negocio WHERE id = %s", (tipo_doc_id,)
            ).fetchone()
            if td_row:
                tipo_doc_nombre = td_row['nombre']
        
        # Consultar movimientos de inventario asociados
        if tipo_doc_id:
            movs = conn.execute("""
                SELECT id, producto_id, nombre_producto, tipo, motivo, cantidad,
                       COALESCE(valor_unitario, costo_und, 0) AS valor_unitario,
                       COALESCE(valor_total, ROUND(COALESCE(costo_und, valor_unitario, 0) * cantidad, 2), 0) AS valor_total,
                       costo_und, notas
                FROM movimientos_inventario
                WHERE negocio_id = %s 
                  AND tipo_documento_id = %s
                  AND (documento_numero = %s OR numero_documento = %s)
                ORDER BY id
            """, (negocio_id, tipo_doc_id, numero_documento, numero_documento)).fetchall()
        else:
            # Fallback por nombre/código de documento
            movs = conn.execute("""
                SELECT id, producto_id, nombre_producto, tipo, motivo, cantidad,
                       COALESCE(valor_unitario, costo_und, 0) AS valor_unitario,
                       COALESCE(valor_total, ROUND(COALESCE(costo_und, valor_unitario, 0) * cantidad, 2), 0) AS valor_total,
                       costo_und, notas
                FROM movimientos_inventario
                WHERE negocio_id = %s 
                  AND (
                    LOWER(tipo_documento) = LOWER(%s)
                    OR (LOWER(%s) = 'factura proveedor' AND LOWER(tipo_documento) = 'factura de proveedor')
                    OR (LOWER(%s) = 'factura_de_venta' AND LOWER(tipo_documento) = 'factura de venta')
                    OR (LOWER(%s) = 'produccion' AND LOWER(tipo_documento) = 'reporte de produccion')
                  )
                  AND (documento_numero = %s OR numero_documento = %s)
                ORDER BY id
            """, (negocio_id, tipo_doc, tipo_doc, tipo_doc, tipo_doc, numero_documento, numero_documento)).fetchall()
            
        # Consultar facturación/pedido asociado
        pedido_res = None
        items_res = []
        if tipo_doc_id:
            pedido = conn.execute("""
                SELECT id, created_at, total, metodo_pago, nombre_cliente, telefono_cliente, direccion_cliente, tipo_entrega, estado, nombre_cajero
                FROM pedidos
                WHERE negocio_id = %s 
                  AND tipo_documento_id = %s
                  AND SUBSTRING(numero_documento FROM '-([^-]+)$') = %s
                LIMIT 1
            """, (negocio_id, tipo_doc_id, numero_documento)).fetchone()
            
            if pedido:
                pedido_res = dict(pedido)
                if pedido_res.get('created_at'):
                    pedido_res['created_at'] = pedido_res['created_at'].strftime('%Y-%m-%d %H:%M') if hasattr(pedido_res['created_at'], 'strftime') else str(pedido_res['created_at'])
                pedido_res['total'] = float(pedido_res['total']) if pedido_res.get('total') is not None else 0.0
                
                items = conn.execute("""
                    SELECT id, nombre_producto, cantidad, precio_unitario, costo_unitario
                    FROM pedido_items
                    WHERE pedido_id = %s
                    ORDER BY id
                """, (pedido_res['id'],)).fetchall()
                
                for it in items:
                    d_it = dict(it)
                    d_it['precio_unitario'] = float(d_it['precio_unitario']) if d_it.get('precio_unitario') is not None else 0.0
                    d_it['costo_unitario'] = float(d_it['costo_unitario']) if d_it.get('costo_unitario') is not None else 0.0
                    items_res.append(d_it)
                    
        conn.close()
        
        res = []
        for l in lineas:
            d = dict(l)
            if d.get('fecha'):
                d['fecha'] = d['fecha'].isoformat() if hasattr(d['fecha'], 'isoformat') else str(d['fecha'])
            res.append(d)
            
        movs_res = []
        for m in movs:
            d_mov = dict(m)
            d_mov['cantidad'] = float(d_mov['cantidad']) if d_mov.get('cantidad') is not None else 0.0
            d_mov['valor_unitario'] = float(d_mov['valor_unitario']) if d_mov.get('valor_unitario') is not None else 0.0
            d_mov['valor_total'] = float(d_mov['valor_total']) if d_mov.get('valor_total') is not None else 0.0
            movs_res.append(d_mov)
            
        return jsonify({
            'ok': True, 
            'lineas': res, 
            'movimientos_inventario': movs_res,
            'pedido': pedido_res,
            'pedido_items': items_res,
            'tipo_doc_nombre': tipo_doc_nombre
        })
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── API: Variables de módulos ─────────────────────────────────

@bp.route('/api/contabilidad/variables-modulos', methods=['GET'])
def api_variables_get():
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        rows = conn.execute(
            "SELECT * FROM modulo_variables_contables ORDER BY modulo, orden, id"
        ).fetchall()
        conn.close()
        return jsonify({'ok': True, 'variables': [dict(r) for r in rows]})
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── API: Grupos de inventario ─────────────────────────────────

@bp.route('/api/contabilidad/<int:negocio_id>/grupos-inventario', methods=['GET'])
def api_grupos_get(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        # Categorías reales de productos + su grupo si ya está configurado
        rows = conn.execute("""
            SELECT p.categoria AS nombre,
                   g.id,
                   g.cuenta_inve_id, pi.codigo AS cod_inve, pi.nombre AS nom_inve,
                   g.cuenta_cos_id,  pc.codigo AS cod_cos,  pc.nombre AS nom_cos,
                   g.cuenta_ingre_id, pg.codigo AS cod_ingre, pg.nombre AS nom_ingre,
                   g.cuenta_ajuste_favor_id, pf.codigo AS cod_ajuste_favor, pf.nombre AS nom_ajuste_favor,
                   g.cuenta_ajuste_contra_id, pa.codigo AS cod_ajuste_contra, pa.nombre AS nom_ajuste_contra
            FROM (
                SELECT DISTINCT categoria FROM productos
                WHERE negocio_id = %s AND categoria IS NOT NULL AND categoria <> ''
            ) p
            LEFT JOIN grupos_inventario g
                ON g.negocio_id = %s AND g.nombre = p.categoria
            LEFT JOIN cuentas_puc pi ON pi.id = g.cuenta_inve_id
            LEFT JOIN cuentas_puc pc ON pc.id = g.cuenta_cos_id
            LEFT JOIN cuentas_puc pg ON pg.id = g.cuenta_ingre_id
            LEFT JOIN cuentas_puc pf ON pf.id = g.cuenta_ajuste_favor_id
            LEFT JOIN cuentas_puc pa ON pa.id = g.cuenta_ajuste_contra_id
            ORDER BY p.categoria
        """, (negocio_id, negocio_id)).fetchall()
        conn.close()
        return jsonify({'ok': True, 'grupos': [dict(r) for r in rows]})
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/grupos-inventario', methods=['POST'])
def api_grupos_post(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data            = request.get_json() or {}
    nombre          = (data.get('nombre') or '').strip()
    cuenta_inve_id  = data.get('cuenta_inve_id')
    cuenta_cos_id   = data.get('cuenta_cos_id')
    cuenta_ingre_id = data.get('cuenta_ingre_id')
    cuenta_ajuste_favor_id = data.get('cuenta_ajuste_favor_id')
    cuenta_ajuste_contra_id = data.get('cuenta_ajuste_contra_id')
    if not nombre:
        return jsonify({'ok': False, 'error': 'Nombre del grupo es requerido'}), 400
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        err = _validar_cuentas_grupo(conn, {
            'Inventario (14x)': cuenta_inve_id, 'Costo (6x)': cuenta_cos_id,
            'Ingresos (41x)': cuenta_ingre_id, 'Ajuste favor (+)': cuenta_ajuste_favor_id,
            'Ajuste contra (-)': cuenta_ajuste_contra_id})
        if err:
            conn.rollback(); conn.close()
            return jsonify({'ok': False, 'error': err}), 400
        row = conn.execute("""
            INSERT INTO grupos_inventario (negocio_id, nombre, cuenta_inve_id, cuenta_cos_id, cuenta_ingre_id, cuenta_ajuste_favor_id, cuenta_ajuste_contra_id)
            VALUES (%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (negocio_id, nombre) DO UPDATE
                SET cuenta_inve_id=EXCLUDED.cuenta_inve_id, 
                    cuenta_cos_id=EXCLUDED.cuenta_cos_id, 
                    cuenta_ingre_id=EXCLUDED.cuenta_ingre_id,
                    cuenta_ajuste_favor_id=EXCLUDED.cuenta_ajuste_favor_id,
                    cuenta_ajuste_contra_id=EXCLUDED.cuenta_ajuste_contra_id
            RETURNING id
        """, (negocio_id, nombre, cuenta_inve_id, cuenta_cos_id, cuenta_ingre_id, cuenta_ajuste_favor_id, cuenta_ajuste_contra_id)).fetchone()
        conn.commit(); conn.close()
        return jsonify({'ok': True, 'id': row['id']})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/grupos-inventario/<int:gid>', methods=['PATCH', 'DELETE'])
def api_grupo_item(negocio_id, gid):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        if request.method == 'DELETE':
            conn.execute("DELETE FROM grupos_inventario WHERE id=%s AND negocio_id=%s", (gid, negocio_id))
        else:
            data = request.get_json() or {}
            err = _validar_cuentas_grupo(conn, {
                'Inventario (14x)': data.get('cuenta_inve_id'),
                'Costo (6x)': data.get('cuenta_cos_id'),
                'Ingresos (41x)': data.get('cuenta_ingre_id'),
                'Ajuste favor (+)': data.get('cuenta_ajuste_favor_id'),
                'Ajuste contra (-)': data.get('cuenta_ajuste_contra_id')})
            if err:
                conn.rollback(); conn.close()
                return jsonify({'ok': False, 'error': err}), 400
            if 'cuenta_inve_id' in data:
                conn.execute("UPDATE grupos_inventario SET cuenta_inve_id=%s WHERE id=%s AND negocio_id=%s",
                             (data['cuenta_inve_id'], gid, negocio_id))
            if 'cuenta_cos_id' in data:
                conn.execute("UPDATE grupos_inventario SET cuenta_cos_id=%s WHERE id=%s AND negocio_id=%s",
                             (data['cuenta_cos_id'], gid, negocio_id))
            if 'cuenta_ingre_id' in data:
                conn.execute("UPDATE grupos_inventario SET cuenta_ingre_id=%s WHERE id=%s AND negocio_id=%s",
                             (data['cuenta_ingre_id'], gid, negocio_id))
            if 'cuenta_ajuste_favor_id' in data:
                conn.execute("UPDATE grupos_inventario SET cuenta_ajuste_favor_id=%s WHERE id=%s AND negocio_id=%s",
                             (data['cuenta_ajuste_favor_id'], gid, negocio_id))
            if 'cuenta_ajuste_contra_id' in data:
                conn.execute("UPDATE grupos_inventario SET cuenta_ajuste_contra_id=%s WHERE id=%s AND negocio_id=%s",
                             (data['cuenta_ajuste_contra_id'], gid, negocio_id))
            if 'nombre' in data:
                conn.execute("UPDATE grupos_inventario SET nombre=%s WHERE id=%s AND negocio_id=%s",
                             (data['nombre'].strip(), gid, negocio_id))
        conn.commit(); conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# -- Politica de cuentas para categorias nuevas -------------------------
# Columnas: inve (14x) | cos (6x) | ingre (41x) | ajfav | ajcon
# modo 'fija': valor = codigo auxiliar exacto escrito por el contable
# modo 'auto': valor = raiz numerica; el sistema crea la siguiente libre
_POL_GRUPO_COLS = {
    'inve':  ('cuenta_inve_id', 'debito'),
    'cos':   ('cuenta_cos_id', 'debito'),
    'ingre': ('cuenta_ingre_id', 'credito'),
    'ajfav': ('cuenta_ajuste_favor_id', 'credito'),
    'ajcon': ('cuenta_ajuste_contra_id', 'debito'),
}
_POL_GRUPO_LABEL = {'inve': 'Inventario (14x)', 'cos': 'Costo (6x)',
                    'ingre': 'Ingresos (41x)',
                    'ajfav': 'Ajuste favor (+)', 'ajcon': 'Ajuste contra (-)'}


def _siguiente_codigo_libre(conn, prefijo):
    """Metodologia desembolsos: max(sufijo)+1 a 2 digitos, salto de colisiones."""
    cuentas = conn.execute(
        "SELECT codigo FROM cuentas_puc WHERE codigo LIKE %s", (f"{prefijo}%",)).fetchall()
    max_num = 0
    for c in cuentas:
        cod = str(c['codigo']).strip()
        if cod.startswith(prefijo) and len(cod) > len(prefijo):
            try:
                n = int(cod[len(prefijo):])
                if n > max_num:
                    max_num = n
            except ValueError:
                pass
    siguiente_int = max_num + 1
    codigo = f"{prefijo}{siguiente_int:02d}"
    while conn.execute("SELECT id FROM cuentas_puc WHERE codigo = %s", (codigo,)).fetchone():
        siguiente_int += 1
        codigo = f"{prefijo}{siguiente_int:02d}"
    return codigo


def _leer_politica_grupos(conn, negocio_id):
    _asegurar_tablas(conn)
    rows = conn.execute(
        "SELECT columna, modo, valor FROM politica_grupos_cuentas WHERE negocio_id = %s",
        (negocio_id,)).fetchall()
    return {r['columna']: {'modo': r['modo'], 'valor': r['valor']} for r in rows}


def _validar_cuentas_grupo(conn, mapa):
    """mapa: {etiqueta: cuenta_id}. Rechaza mayor/subcuenta con mensaje claro."""
    for etiqueta, cid in (mapa or {}).items():
        if cid in (None, '', 0):
            continue
        try:
            cid_int = int(cid)
        except (TypeError, ValueError):
            return f"{etiqueta}: id de cuenta invalido"
        cta = conn.execute("SELECT codigo FROM cuentas_puc WHERE id = %s", (cid_int,)).fetchone()
        if not cta:
            return f"{etiqueta}: cuenta no existe"
        if len(str(cta['codigo']).strip()) < 6:
            return f"{etiqueta}: {cta['codigo']} es mayor/subcuenta, use auxiliar de 6+ digitos"
    return None


def _resolver_columna_politica(conn, negocio_id, col, categoria, politica, crear=False):
    """Devuelve (cuenta_id, codigo, creada, advertencia). crear=False = dry-run."""
    _campo, naturaleza = _POL_GRUPO_COLS[col]
    label = _POL_GRUPO_LABEL[col]
    pol = (politica or {}).get(col) or {}
    modo = (pol.get('modo') or '').strip().lower()
    valor = (pol.get('valor') or '').strip()
    if modo == 'fija' and valor:
        cta = conn.execute(
            "SELECT id, codigo FROM cuentas_puc WHERE codigo = %s LIMIT 1", (valor,)).fetchone()
        if not cta:
            return None, None, False, f"{label}: la cuenta {valor} no existe"
        if len(str(cta['codigo']).strip()) < 6:
            return None, None, False, f"{label}: {valor} es mayor/subcuenta, use auxiliar de 6+ digitos"
        return cta['id'], str(cta['codigo']).strip(), False, None
    if modo == 'auto' and valor:
        if not valor.isdigit() or len(valor) < 2:
            return None, None, False, f"{label}: raiz '{valor}' invalida (minimo 2 digitos)"
        codigo = _siguiente_codigo_libre(conn, valor)
        if len(codigo) > 10:
            return None, None, False, f"{label}: raiz {valor} sin cupo"
        if not crear:
            return None, codigo, False, None
        row = conn.execute("""
            INSERT INTO cuentas_puc
                (codigo, nombre, nivel, codigo_padre, naturaleza, acepta_movimiento,
                 maneja_terceros, maneja_documentos, creada_por_negocio_id, revisada, activo)
            VALUES (%s, %s, 4, %s, %s, true, false, false, %s, false, true)
            ON CONFLICT (codigo) DO NOTHING
            RETURNING id
        """, (codigo, categoria.strip(), valor, naturaleza, negocio_id)).fetchone()
        if not row:
            row = conn.execute("SELECT id FROM cuentas_puc WHERE codigo = %s", (codigo,)).fetchone()
        return (row['id'] if row else None), codigo, True, None
    return None, None, False, f"{label}: sin politica (configurela en Grupos)"


def _aplicar_politica_categoria(conn, negocio_id, categoria):
    """Crea grupo + auxiliares segun politica. Nunca lanza: devuelve advertencias."""
    nombre = (categoria or '').strip()
    res = {'ok': True, 'nombre': nombre, 'nuevo': False, 'grupo_id': None,
           'cuentas': {}, 'creadas': [], 'advertencias': []}
    if not nombre:
        return res
    try:
        _asegurar_tablas(conn)
        g = conn.execute(
            "SELECT id FROM grupos_inventario WHERE negocio_id = %s AND nombre = %s",
            (negocio_id, nombre)).fetchone()
        if g:
            res['grupo_id'] = g['id']
            return res
        politica = _leer_politica_grupos(conn, negocio_id)
        ids = {}
        for col in _POL_GRUPO_COLS:
            cid, cod, creada, adv = _resolver_columna_politica(
                conn, negocio_id, col, nombre, politica, crear=True)
            ids[col] = cid
            if cod:
                res['cuentas'][col] = cod
            if creada:
                res['creadas'].append(cod)
            if adv:
                res['advertencias'].append(adv)
        row = conn.execute("""
            INSERT INTO grupos_inventario
                (negocio_id, nombre, cuenta_inve_id, cuenta_cos_id, cuenta_ingre_id,
                 cuenta_ajuste_favor_id, cuenta_ajuste_contra_id)
            VALUES (%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (negocio_id, nombre) DO NOTHING
            RETURNING id
        """, (negocio_id, nombre, ids['inve'], ids['cos'], ids['ingre'],
              ids['ajfav'], ids['ajcon'])).fetchone()
        if row:
            res['grupo_id'] = row['id']
            res['nuevo'] = True
        else:
            g2 = conn.execute(
                "SELECT id FROM grupos_inventario WHERE negocio_id = %s AND nombre = %s",
                (negocio_id, nombre)).fetchone()
            res['grupo_id'] = g2['id'] if g2 else None
        return res
    except Exception as e:
        res['advertencias'].append(f"No se pudo autocrear el grupo: {e}")
        try:
            conn.rollback()
        except Exception:
            pass
        return res


@bp.route('/api/contabilidad/<int:negocio_id>/grupos-politica', methods=['GET'])
def api_grupos_politica_get(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        politica = _leer_politica_grupos(conn, negocio_id)
        sugeridos = {}
        for col in _POL_GRUPO_COLS:
            pol = politica.get(col) or {}
            raiz = (pol.get('valor') or '').strip()
            if (pol.get('modo') or '') == 'auto' and raiz.isdigit():
                try:
                    sugeridos[col] = _siguiente_codigo_libre(conn, raiz)
                except Exception:
                    sugeridos[col] = None
            else:
                sugeridos[col] = None
        conn.close()
        return jsonify({'ok': True, 'politica': politica, 'sugeridos': sugeridos})
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/grupos-politica', methods=['POST'])
def api_grupos_politica_post(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    politica = data.get('politica') or {}
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        for col in _POL_GRUPO_COLS:
            cfg = politica.get(col) or {}
            modo = (cfg.get('modo') or '').strip().lower()
            valor = (cfg.get('valor') or '').strip()
            label = _POL_GRUPO_LABEL[col]
            if modo not in ('fija', 'auto'):
                conn.rollback(); conn.close()
                return jsonify({'ok': False, 'error': f"{label}: modo debe ser fija o auto"}), 400
            if not valor:
                conn.rollback(); conn.close()
                return jsonify({'ok': False, 'error': f"{label}: escriba la cuenta o la raiz"}), 400
            if modo == 'fija':
                cta = conn.execute("SELECT codigo FROM cuentas_puc WHERE codigo = %s LIMIT 1",
                                   (valor,)).fetchone()
                if not cta:
                    conn.rollback(); conn.close()
                    return jsonify({'ok': False, 'error': f"{label}: la cuenta {valor} no existe"}), 400
                if len(str(cta['codigo']).strip()) < 6:
                    conn.rollback(); conn.close()
                    return jsonify(
                        {'ok': False,
                         'error': f"{label}: {valor} es mayor/subcuenta, use auxiliar de 6+ digitos"}), 400
            else:
                if not valor.isdigit() or len(valor) < 2 or len(valor) > 8:
                    conn.rollback(); conn.close()
                    return jsonify({'ok': False, 'error': f"{label}: raiz '{valor}' invalida"}), 400
                base = conn.execute(
                    "SELECT 1 FROM cuentas_puc WHERE codigo = %s OR codigo LIKE %s LIMIT 1",
                    (valor, f"{valor}%")).fetchone()
                if not base:
                    conn.rollback(); conn.close()
                    return jsonify(
                        {'ok': False,
                         'error': f"{label}: raiz {valor} sin cuentas en el PUC"}), 400
            conn.execute("""
                INSERT INTO politica_grupos_cuentas (negocio_id, columna, modo, valor)
                VALUES (%s,%s,%s,%s)
                ON CONFLICT (negocio_id, columna) DO UPDATE SET modo=EXCLUDED.modo, valor=EXCLUDED.valor
            """, (negocio_id, col, modo, valor))
        conn.commit(); conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/grupos-vista-previa', methods=['GET'])
def api_grupos_vista_previa(negocio_id):
    """Dry-run: que cuentas le tocan a una categoria (existente o nueva). Sin INSERT."""
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    categoria = (request.args.get('categoria') or '').strip()
    if not categoria:
        return jsonify({'ok': False, 'error': 'categoria requerida'}), 400
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        g = conn.execute("""
            SELECT g.id, pi.codigo AS inve, pc.codigo AS cos, pg.codigo AS ingre,
                   pf.codigo AS ajfav, pa.codigo AS ajcon
            FROM grupos_inventario g
            LEFT JOIN cuentas_puc pi ON pi.id = g.cuenta_inve_id
            LEFT JOIN cuentas_puc pc ON pc.id = g.cuenta_cos_id
            LEFT JOIN cuentas_puc pg ON pg.id = g.cuenta_ingre_id
            LEFT JOIN cuentas_puc pf ON pf.id = g.cuenta_ajuste_favor_id
            LEFT JOIN cuentas_puc pa ON pa.id = g.cuenta_ajuste_contra_id
            WHERE g.negocio_id = %s AND g.nombre = %s
        """, (negocio_id, categoria)).fetchone()
        if g:
            conn.close()
            return jsonify({'ok': True, 'existe': True,
                            'cuentas': {k: g[k] for k in ('inve', 'cos', 'ingre', 'ajfav', 'ajcon')},
                            'advertencias': []})
        politica = _leer_politica_grupos(conn, negocio_id)
        cuentas, nuevas, advs = {}, [], []
        for col in _POL_GRUPO_COLS:
            _cid, cod, _cre, adv = _resolver_columna_politica(
                conn, negocio_id, col, categoria, politica, crear=False)
            if cod:
                cuentas[col] = cod
                if ((politica.get(col) or {}).get('modo') or '') == 'auto':
                    nuevas.append(cod)
            if adv:
                advs.append(adv)
        conn.close()
        return jsonify({'ok': True, 'existe': False, 'cuentas': cuentas,
                        'nuevas': nuevas, 'advertencias': advs})
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── Programaciones contables (Tipo 4) ─────────────────────────

@bp.route('/api/contabilidad/<int:negocio_id>/programaciones', methods=['GET'])
def api_programaciones_list(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        rows = conn.execute("""
            SELECT p.id, p.tipo_doc_id, t.codigo AS tipo_doc_codigo, t.nombre AS tipo_doc_nombre,
                   p.descripcion, p.frecuencia, p.dia_semana, p.dia_mes,
                   p.hora::text AS hora, p.variables_h, p.activo,
                   p.ultimo_ejecutado, p.proximo_ejecutado, p.ultimo_resultado
            FROM programaciones_contables p
            JOIN tipos_documento_negocio t ON t.id = p.tipo_doc_id
            WHERE p.negocio_id = %s
            ORDER BY p.id
        """, (negocio_id,)).fetchall()
        conn.close()
        def _row(r):
            d = dict(r)
            for k in ('ultimo_ejecutado', 'proximo_ejecutado'):
                if d[k]:
                    d[k] = d[k].isoformat()
            if d['variables_h'] is None:
                d['variables_h'] = {}
            return d
        return jsonify({'ok': True, 'programaciones': [_row(r) for r in rows]})
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/programaciones', methods=['POST'])
def api_programaciones_create(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import json as _json
    data = request.get_json() or {}
    tipo_doc_id  = data.get('tipo_doc_id')
    descripcion  = (data.get('descripcion') or '').strip() or None
    frecuencia   = data.get('frecuencia', 'mensual')
    dia_semana   = data.get('dia_semana')
    dia_mes      = data.get('dia_mes', 1)
    hora_str     = data.get('hora', '08:00')
    variables_h  = data.get('variables_h', {})
    if not tipo_doc_id:
        return jsonify({'ok': False, 'error': 'tipo_doc_id requerido'}), 400
    from ..db import get_db_connection
    import datetime as _datetime
    try:
        hora_val = _datetime.time.fromisoformat(hora_str)
    except Exception:
        hora_val = _datetime.time(8, 0)
    proximo = _calcular_proximo(frecuencia, dia_semana, dia_mes, hora_val)
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        row = conn.execute("""
            INSERT INTO programaciones_contables
                (negocio_id, tipo_doc_id, descripcion, frecuencia, dia_semana, dia_mes,
                 hora, variables_h, activo, proximo_ejecutado)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,TRUE,%s)
            RETURNING id
        """, (negocio_id, tipo_doc_id, descripcion, frecuencia, dia_semana, dia_mes,
              hora_str, _json.dumps(variables_h), proximo)).fetchone()
        conn.commit(); conn.close()
        return jsonify({'ok': True, 'id': row['id'], 'proximo_ejecutado': proximo.isoformat()})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/programaciones/<int:pid>', methods=['PATCH', 'DELETE'])
def api_programaciones_item(negocio_id, pid):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    import json as _json
    try:
        conn = get_db_connection()
        if request.method == 'DELETE':
            conn.execute("DELETE FROM programaciones_contables WHERE id=%s AND negocio_id=%s",
                         (pid, negocio_id))
        else:
            data = request.get_json() or {}
            sets, vals = [], []
            for campo in ('descripcion', 'frecuencia', 'dia_semana', 'dia_mes', 'hora', 'activo'):
                if campo in data:
                    sets.append(f"{campo}=%s"); vals.append(data[campo])
            if 'variables_h' in data:
                sets.append("variables_h=%s"); vals.append(_json.dumps(data['variables_h']))
            if sets:
                vals += [pid, negocio_id]
                conn.execute(f"UPDATE programaciones_contables SET {','.join(sets)} "
                             f"WHERE id=%s AND negocio_id=%s", vals)
        conn.commit(); conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/programaciones/<int:pid>/ejecutar', methods=['POST'])
def api_programaciones_ejecutar(negocio_id, pid):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        prog = conn.execute("""
            SELECT p.*, t.codigo AS tipo_doc_codigo
            FROM programaciones_contables p
            JOIN tipos_documento_negocio t ON t.id = p.tipo_doc_id
            WHERE p.id=%s AND p.negocio_id=%s
        """, (pid, negocio_id)).fetchone()
        if not prog:
            conn.close()
            return jsonify({'ok': False, 'error': 'Programación no encontrada'}), 404
        variables_h = prog['variables_h'] or {}
        resultado = _ejecutar_asiento_automatico(
            conn, negocio_id, prog['tipo_doc_codigo'], variables_h,
            registrado_por=session.get('usuario_id'),
            descripcion_override=prog['descripcion']
        )
        ahora = _dt.now()
        proximo = _calcular_proximo(prog['frecuencia'], prog['dia_semana'], prog['dia_mes'],
                                    prog['hora'], desde=ahora)
        conn.execute("""
            UPDATE programaciones_contables
            SET ultimo_ejecutado=%s, proximo_ejecutado=%s, ultimo_resultado=%s
            WHERE id=%s
        """, (ahora, proximo, str(resultado.get('mensaje', ''))[:150], pid))
        conn.commit(); conn.close()
        return jsonify({'ok': True, 'resultado': resultado,
                        'proximo_ejecutado': proximo.isoformat()})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
# ── API: Suscripciones y Gastos Fijos Recurrentes ───────────────

@bp.route('/api/contabilidad/<int:negocio_id>/cxp/cuentas/buscar', methods=['GET'])
def api_cxp_cuentas_buscar(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    q = (request.args.get('q') or '').strip().lower()
    try:
        conn = get_db_connection()
        query = """
            SELECT DISTINCT p.id AS cuenta_puc_id, p.codigo AS cuenta_codigo, p.nombre AS cuenta_nombre,
                   COALESCE(p.maneja_terceros, false) AS maneja_terceros
            FROM cuentas_puc p
            WHERE (p.creada_por_negocio_id = %s OR p.creada_por_negocio_id IS NULL)
              AND p.acepta_movimiento = true
              AND p.activo = true
              AND (p.codigo LIKE '2%%' OR p.codigo LIKE '1110%%' OR p.codigo LIKE '1120%%')
        """
        params = [negocio_id]
        if q:
            query += " AND (LOWER(p.nombre) LIKE %s OR p.codigo LIKE %s)"
            params.extend([f"%{q}%", f"%{q}%"])
        query += " ORDER BY p.codigo ASC LIMIT 35"
        rows = conn.execute(query, tuple(params)).fetchall()
        conn.close()
        return jsonify([{
            'cuenta_puc_id': r['cuenta_puc_id'],
            'cuenta_codigo': r['cuenta_codigo'],
            'cuenta_nombre': r['cuenta_nombre'],
            'maneja_terceros': bool(r['maneja_terceros'])
        } for r in rows])
    except Exception:
        try:
            conn.close()
        except Exception:
            pass
        return jsonify([])


@bp.route('/api/contabilidad/<int:negocio_id>/cxp/cuentas', methods=['POST'])
def api_cxp_cuentas_crear(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    nombre = (data.get('nombre') or '').strip().upper()
    codigo = (data.get('codigo') or '233525').strip()
    if not nombre:
        return jsonify({'ok': False, 'error': 'El nombre de la cuenta es requerido'}), 400
    if not codigo.startswith('2335') or len(codigo) != 6 or not codigo.isdigit():
        return jsonify({'ok': False, 'error': 'El codigo debe ser 2335XX (6 digitos)'}), 400
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        dup = conn.execute(
            "SELECT id FROM cuentas_puc WHERE codigo = %s AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) LIMIT 1",
            (codigo, negocio_id)).fetchone()
        if dup:
            conn.close()
            return jsonify({'ok': False, 'error': 'La cuenta %s ya existe: seleccionela en la lista.' % codigo}), 400
        padre = conn.execute(
            "SELECT id FROM cuentas_puc WHERE codigo = '2335' AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) LIMIT 1",
            (negocio_id,)).fetchone()
        if not padre:
            conn.execute("""
                INSERT INTO cuentas_puc
                    (codigo, nombre, nivel, codigo_padre, naturaleza, acepta_movimiento,
                     maneja_terceros, maneja_documentos, creada_por_negocio_id, revisada, activo)
                VALUES ('2335', 'Costos y Gastos por Pagar', 3, '23', 'credito', false, false, false, NULL, false, true)
            """)
        row = conn.execute("""
            INSERT INTO cuentas_puc
                (codigo, nombre, nivel, codigo_padre, naturaleza, acepta_movimiento,
                 maneja_terceros, maneja_documentos, creada_por_negocio_id, revisada, activo)
            VALUES (%s, %s, 4, '2335', 'credito', true, true, true, %s, false, true)
            RETURNING id
        """, (codigo, nombre, negocio_id)).fetchone()
        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'cuenta_puc_id': row['id'], 'cuenta_codigo': codigo, 'cuenta_nombre': nombre})
    except Exception as e:
        try:
            conn.rollback()
            conn.close()
        except Exception:
            pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/suscripciones', methods=['GET', 'POST'])
def api_suscripciones_gastos(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    import json as _json
    import datetime as _datetime
    conn = get_db_connection()
    try:
        _asegurar_tablas(conn)
        if request.method == 'GET':
            rows = conn.execute("""
                SELECT p.id, p.tipo_doc_id, t.codigo AS tipo_doc_codigo, t.nombre AS tipo_doc_nombre,
                       p.descripcion, p.frecuencia, p.dia_semana, p.dia_mes,
                       p.hora::text AS hora, p.variables_h, p.activo,
                       p.ultimo_ejecutado, p.proximo_ejecutado, p.ultimo_resultado
                FROM programaciones_contables p
                JOIN tipos_documento_negocio t ON t.id = p.tipo_doc_id
                WHERE p.negocio_id = %s
                  AND (
                    (p.variables_h->>'tipo_programacion') = 'gasto_fijo_recurrente'
                    OR (p.variables_h->>'monto_recurrente') IS NOT NULL
                  )
                ORDER BY p.id DESC
            """, (negocio_id,)).fetchall()

            # Enriquecer con nombres de terceros y centros de utilidad
            terceros_rows = conn.execute("SELECT id, nombre FROM terceros").fetchall()
            terceros_map = {r['id']: r['nombre'] for r in terceros_rows}
            centros_map = {r['id']: r['nombre'] for r in conn.execute("SELECT id, nombre FROM centros_utilidad WHERE negocio_id = %s", (negocio_id,)).fetchall()}

            suscripciones = []
            _cods_cred = sorted({str((r['variables_h'] or {}).get('cuenta_credito') or '') for r in rows if (r['variables_h'] or {}).get('cuenta_credito')})
            _cods_deb = sorted({str((r['variables_h'] or {}).get('cuenta_debito') or '') for r in rows if (r['variables_h'] or {}).get('cuenta_debito')})
            _nom_cred = {}
            _cods_todas = sorted(set(_cods_cred) | set(_cods_deb))
            if _cods_todas:
                for _cr in conn.execute("SELECT codigo, nombre FROM cuentas_puc WHERE codigo = ANY(%s) AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL)", (_cods_todas, negocio_id)).fetchall():
                    _nom_cred.setdefault(_cr['codigo'], _cr['nombre'])
            for r in rows:
                d = dict(r)
                vars_h = d.get('variables_h') or {}
                t_id = vars_h.get('tercero_id')
                cu_id = vars_h.get('centro_utilidad_id') or 1
                dist_c = vars_h.get('distribucion_centros') or []
                d['distribucion_centros'] = dist_c
                d['tercero_nombre'] = terceros_map.get(t_id, vars_h.get('tercero_nombre') or 'Sin tercero')
                if dist_c and len(dist_c) > 0:
                    d['centro_nombre'] = f"Distribuido ({len(dist_c)} sedes)"
                else:
                    d['centro_nombre'] = centros_map.get(cu_id, f'Sede #{cu_id}')
                d['monto_recurrente'] = float(vars_h.get('monto_recurrente') or vars_h.get('monto') or 0.0)
                d['cuenta_credito_nombre'] = _nom_cred.get(str(vars_h.get('cuenta_credito') or ''), '')
                d['cuenta_debito_nombre'] = _nom_cred.get(str(vars_h.get('cuenta_debito') or ''), '')
                d['modo_contrapartida'] = vars_h.get('modo_contrapartida') or ('banco' if str(vars_h.get('cuenta_credito') or '').startswith(('1110', '1120')) else 'cxp')
                d['concepto'] = vars_h.get('concepto') or d['descripcion'] or 'Gasto Fijo'
                d['nota'] = vars_h.get('nota') or ''
                for k in ('ultimo_ejecutado', 'proximo_ejecutado'):
                    if d[k]:
                        d[k] = d[k].isoformat()
                suscripciones.append(d)

            conn.close()
            return jsonify({'ok': True, 'suscripciones': suscripciones})

        else: # POST: Crear nueva suscripción / gasto fijo
            data = request.get_json() or {}
            concepto = (data.get('concepto') or '').strip().upper()
            monto = float(data.get('monto') or 0.0)
            frecuencia = data.get('frecuencia') or 'mensual'
            try:
                dia_mes = int(data.get('dia_mes') or 5)
            except (TypeError, ValueError):
                dia_mes = 0
            tercero_id = data.get('tercero_id')
            centro_utilidad_id = data.get('centro_utilidad_id') or 1
            nota = (data.get('nota') or '').strip()
            distribucion_centros_raw = data.get('distribucion_centros') or []

            if not concepto:
                conn.close()
                return jsonify({'ok': False, 'error': 'El concepto o nombre del gasto es obligatorio'}), 400
            if monto <= 0:
                conn.close()
                return jsonify({'ok': False, 'error': 'El monto por período debe ser mayor a cero'}), 400
            # tercero_id opcional: abajo se exige solo si alguna cuenta lo pide (PUC manda)
            if dia_mes < 1 or dia_mes > 31:
                conn.close()
                return jsonify({'ok': False, 'error': 'Día del mes inválido (1-31)'}), 400

            # Sanitizar y validar distribución de centros si se especificó
            clean_dist = []
            if isinstance(distribucion_centros_raw, list) and len(distribucion_centros_raw) > 0:
                tot_dist_monto = 0.0
                for item in distribucion_centros_raw:
                    cid = int(item.get('centro_utilidad_id') or item.get('id') or 1)
                    c_monto = float(item.get('monto') or 0.0)
                    c_pct = float(item.get('porcentaje') or item.get('pct') or 0.0)
                    c_nom = str(item.get('centro_nombre') or item.get('nombre') or '').strip()
                    if c_monto > 0:
                        tot_dist_monto += c_monto
                        clean_dist.append({
                            'centro_utilidad_id': cid,
                            'centro_nombre': c_nom,
                            'monto': round(c_monto, 2),
                            'porcentaje': round(c_pct, 2)
                        })
                if clean_dist and abs(tot_dist_monto - monto) > 1.0:
                    conn.close()
                    return jsonify({'ok': False, 'error': f'La suma de las sedes (${tot_dist_monto:,.2f}) no coincide con el monto total (${monto:,.2f})'}), 400

            
            # Resolver cuentas PUC sugeridas o seleccionadas exactamente
            cuenta_puc_id = data.get('cuenta_puc_id')
            cuenta_debito = (data.get('cuenta_debito') or '').strip()
            
            cta_deb_cod = '513535' # Fallback por defecto
            if cuenta_puc_id:
                cta_row = conn.execute("SELECT codigo FROM cuentas_puc WHERE id = %s AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) LIMIT 1", (cuenta_puc_id, negocio_id)).fetchone()
                if cta_row and cta_row['codigo']:
                    cta_deb_cod = cta_row['codigo']
            elif cuenta_debito:
                cta_deb_cod = cuenta_debito
            else:
                if 'ARRIEND' in concepto or 'LOCAL' in concepto:
                    cta_deb_cod = '512010'
                elif 'SEGURO' in concepto or 'POLIZA' in concepto:
                    cta_deb_cod = '513005'
                elif 'INTERNET' in concepto or 'TELEFON' in concepto or 'CELULAR' in concepto:
                    cta_deb_cod = '513535'
                elif 'HONORAR' in concepto or 'ASESOR' in concepto:
                    cta_deb_cod = '511010'

            # Contrapartida (CxP): la escoge el usuario; 233525 solo como respaldo
            _cred_id = data.get('cuenta_credito_id')
            _cred_cod = (data.get('cuenta_credito') or '').strip()
            if _cred_id:
                _cred_row = conn.execute("SELECT id, codigo FROM cuentas_puc WHERE id = %s AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) AND acepta_movimiento = true AND activo = true LIMIT 1", (_cred_id, negocio_id)).fetchone()
                if not _cred_row:
                    conn.close()
                    return jsonify({'ok': False, 'error': 'La cuenta contrapartida elegida no existe o no acepta movimientos'}), 400
                cta_cred_cod = _cred_row['codigo']
            elif _cred_cod:
                _cred_row = conn.execute("SELECT id, codigo FROM cuentas_puc WHERE codigo = %s AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) AND acepta_movimiento = true AND activo = true LIMIT 1", (_cred_cod, negocio_id)).fetchone()
                if not _cred_row:
                    conn.close()
                    return jsonify({'ok': False, 'error': 'La cuenta por pagar %s no existe en el plan contable: creela en Cuentas PUC antes de programar.' % _cred_cod}), 400
                cta_cred_cod = _cred_row['codigo']
            else:
                cta_cred_cod = '233525' # Costos y Gastos por Pagar (respaldo)
                _cred_ok = conn.execute("SELECT id FROM cuentas_puc WHERE codigo = %s AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) LIMIT 1", (cta_cred_cod, negocio_id)).fetchone()
                if not _cred_ok:
                    conn.close()
                    return jsonify({'ok': False, 'error': 'La cuenta por pagar %s no existe en el plan contable: creela en Cuentas PUC antes de programar.' % cta_cred_cod}), 400
            if str(cta_cred_cod).startswith('1105'):
                conn.close()
                return jsonify({'ok': False, 'error': 'Las cajas no se acreditan solas: use una cuenta bancaria (1110/1120) o una cuenta por pagar (clase 2)'}), 400
            if not (str(cta_cred_cod).startswith('2') or str(cta_cred_cod).startswith('1110') or str(cta_cred_cod).startswith('1120')):
                conn.close()
                return jsonify({'ok': False, 'error': 'La contrapartida debe ser una cuenta del pasivo (clase 2) o una cuenta bancaria (1110/1120)'}), 400
            # Tercero: lo exige la cuenta que lo pida (rubro y/o contrapartida)
            _deb_mt = conn.execute("SELECT codigo, nombre, COALESCE(maneja_terceros, false) AS mt FROM cuentas_puc WHERE codigo = %s AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) LIMIT 1", (cta_deb_cod, negocio_id)).fetchone()
            _cre_mt = conn.execute("SELECT codigo, nombre, COALESCE(maneja_terceros, false) AS mt FROM cuentas_puc WHERE codigo = %s AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) LIMIT 1", (cta_cred_cod, negocio_id)).fetchone()
            _piden_terc = []
            if _deb_mt and _deb_mt['mt']:
                _piden_terc.append('el rubro %s %s' % (_deb_mt['codigo'], (_deb_mt['nombre'] or '').strip()))
            if _cre_mt and _cre_mt['mt']:
                _piden_terc.append('la contrapartida %s %s' % (_cre_mt['codigo'], (_cre_mt['nombre'] or '').strip()))
            if _piden_terc and not tercero_id:
                conn.close()
                return jsonify({'ok': False, 'error': 'Proveedor obligatorio: %s %s.' % (' y '.join(_piden_terc), 'exigen tercero' if len(_piden_terc) > 1 else 'exige tercero')}), 400
            _tercero_omitido = False
            if not _piden_terc and tercero_id:
                tercero_id = None
                _tercero_omitido = True
            # Resolver tipo_doc_id (egreso si debito bancario, causacion si CxP)
            _es_banco_td = str(cta_cred_cod).startswith(('1110', '1120'))
            _orden_td = ['COMP_EGRESO', 'CAU', 'CXP', 'GAS'] if _es_banco_td else ['CAU', 'CXP', 'GAS']
            td = None
            for _c in _orden_td:
                td = conn.execute("SELECT id FROM tipos_documento_negocio WHERE negocio_id = %s AND codigo = %s LIMIT 1", (negocio_id, _c)).fetchone()
                if td:
                    break
            if not td:
                td = conn.execute("SELECT id FROM tipos_documento_negocio WHERE negocio_id = %s LIMIT 1", (negocio_id,)).fetchone()
            tipo_doc_id = td['id'] if td else 1

            vars_h = {
                'tipo_programacion': 'gasto_fijo_recurrente',
                'concepto': concepto,
                'monto_recurrente': monto,
                'tercero_id': int(tercero_id) if tercero_id else None,
                'centro_utilidad_id': int(centro_utilidad_id),
                'distribucion_centros': clean_dist if len(clean_dist) > 0 else None,
                'cuenta_debito': cta_deb_cod,
                'cuenta_puc_id': int(cuenta_puc_id) if cuenta_puc_id else None,
                'cuenta_credito': cta_cred_cod,
                'modo_contrapartida': 'banco' if str(cta_cred_cod).startswith(('1110', '1120')) else 'cxp',
                'cuenta_puc_credito_id': int(_cred_id) if _cred_id else None,
                'nota': nota
            }

            hora_val = _datetime.time(8, 0)
            _primera = (data.get('primera_fecha') or '').strip()
            if _primera:
                try:
                    _desde = _datetime.datetime.strptime(_primera[:10], '%Y-%m-%d')
                except Exception:
                    conn.close()
                    return jsonify({'ok': False, 'error': 'Primera fecha invalida (use YYYY-MM-DD)'}), 400
                proximo = _calcular_proximo(frecuencia, None, dia_mes, hora_val, desde=_desde)
            else:
                proximo = _calcular_proximo(frecuencia, None, dia_mes, hora_val)

            row = conn.execute("""
                INSERT INTO programaciones_contables
                    (negocio_id, tipo_doc_id, descripcion, frecuencia, dia_semana, dia_mes,
                     hora, variables_h, activo, proximo_ejecutado)
                VALUES (%s, %s, %s, %s, NULL, %s, '08:00', %s, TRUE, %s)
                RETURNING id
            """, (negocio_id, tipo_doc_id, f"Gasto Fijo: {concepto}", frecuencia, dia_mes,
                  _json.dumps(vars_h), proximo)).fetchone()

            conn.commit()
            conn.close()
            return jsonify({'ok': True, 'id': row['id'], 'mensaje': 'Suscripción o gasto fijo programado con éxito.', 'proximo_ejecutado': proximo.isoformat(), 'tercero_omitido': _tercero_omitido})

    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/suscripciones/<int:pid>/toggle', methods=['POST', 'PATCH'])
def api_suscripciones_toggle(negocio_id, pid):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT activo FROM programaciones_contables WHERE id = %s AND negocio_id = %s", (pid, negocio_id)).fetchone()
        if not row:
            conn.close()
            return jsonify({'ok': False, 'error': 'Programación no encontrada'}), 404
        nuevo_estado = not bool(row['activo'])
        conn.execute("UPDATE programaciones_contables SET activo = %s WHERE id = %s AND negocio_id = %s", (nuevo_estado, pid, negocio_id))
        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'activo': nuevo_estado})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/suscripciones/<int:pid>', methods=['DELETE'])
def api_suscripciones_delete(negocio_id, pid):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        conn.execute("DELETE FROM programaciones_contables WHERE id = %s AND negocio_id = %s", (pid, negocio_id))
        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'mensaje': 'Programación eliminada'})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/suscripciones/<int:pid>/ejecutar', methods=['POST'])
def api_suscripciones_ejecutar_ahora(negocio_id, pid):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        prog = conn.execute("""
            SELECT p.*, t.codigo AS tipo_codigo
            FROM programaciones_contables p
            JOIN tipos_documento_negocio t ON t.id = p.tipo_doc_id
            WHERE p.id = %s AND p.negocio_id = %s
        """, (pid, negocio_id)).fetchone()
        if not prog:
            conn.close()
            return jsonify({'ok': False, 'error': 'Programación no encontrada'}), 404
        
        vars_dict = dict(prog['variables_h'] or {})
        comp_id = _ejecutar_asiento_gasto_recurrente(conn, prog, vars_dict)
        if comp_id:
            ahora = _dt.now()
            proximo = _calcular_proximo(prog['frecuencia'], prog['dia_semana'], prog['dia_mes'], prog['hora'], desde=ahora)
            conn.execute("""
                UPDATE programaciones_contables
                SET ultimo_ejecutado = %s, proximo_ejecutado = %s, ultimo_resultado = 'ok ejecutado manual'
                WHERE id = %s
            """, (ahora, proximo, pid))
            conn.commit()
            conn.close()
            return jsonify({'ok': True, 'comprobante_id': comp_id, 'mensaje': ('Débito automático ejecutado exitosamente.' if str((vars_dict.get('cuenta_credito') or '')).startswith(('1110', '1120')) else 'Gasto recurrente causado a Cuentas por Pagar exitosamente.')})
        else:
            conn.close()
            return jsonify({'ok': False, 'error': 'No fue posible generar el comprobante. Verifique el monto y cuentas.'}), 400
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500




# ── API: Gastos Programables (fijos + fechados sin valor + eventuales) ───────

_TIPOS_PROGRAMABLES = {
    'fijo': 'gasto_fijo_recurrente',
    'fechado': 'gasto_fechado',
    'eventual': 'gasto_eventual',
}


@bp.route('/api/contabilidad/<int:negocio_id>/programables', methods=['GET', 'POST'])
def api_programables(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    import json as _json
    import datetime as _datetime
    conn = get_db_connection()
    try:
        _asegurar_tablas(conn)
        if request.method == 'GET':
            rows = conn.execute("""
                SELECT p.id, p.tipo_doc_id, t.codigo AS tipo_doc_codigo, t.nombre AS tipo_doc_nombre,
                       p.descripcion, p.frecuencia, p.dia_semana, p.dia_mes,
                       p.hora::text AS hora, p.variables_h, p.activo,
                       p.ultimo_ejecutado, p.proximo_ejecutado, p.ultimo_resultado
                FROM programaciones_contables p
                JOIN tipos_documento_negocio t ON t.id = p.tipo_doc_id
                WHERE p.negocio_id = %s
                  AND (
                    (p.variables_h->>'tipo_programacion') IN ('gasto_fijo_recurrente', 'gasto_fechado', 'gasto_eventual')
                    OR (p.variables_h->>'monto_recurrente') IS NOT NULL
                  )
                ORDER BY p.id DESC
            """, (negocio_id,)).fetchall()

            terceros_rows = conn.execute("SELECT id, nombre FROM terceros").fetchall()
            terceros_map = {r['id']: r['nombre'] for r in terceros_rows}
            centros_map = {r['id']: r['nombre'] for r in conn.execute("SELECT id, nombre FROM centros_utilidad WHERE negocio_id = %s", (negocio_id,)).fetchall()}

            items = []
            _cods = sorted({str((r['variables_h'] or {}).get(k) or '') for r in rows for k in ('cuenta_credito', 'cuenta_debito')} - {''})
            _nom = {}
            if _cods:
                for _cr in conn.execute("SELECT codigo, nombre FROM cuentas_puc WHERE codigo = ANY(%s) AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL)", (_cods, negocio_id)).fetchall():
                    _nom.setdefault(_cr['codigo'], _cr['nombre'])
            for r in rows:
                d = dict(r)
                vars_h = d.get('variables_h') or {}
                t_id = vars_h.get('tercero_id')
                cu_id = vars_h.get('centro_utilidad_id') or 1
                dist_c = vars_h.get('distribucion_centros') or []
                d['distribucion_centros'] = dist_c
                d['tercero_nombre'] = terceros_map.get(t_id, vars_h.get('tercero_nombre') or 'Sin tercero')
                if dist_c and len(dist_c) > 0:
                    d['centro_nombre'] = f"Distribuido ({len(dist_c)} sedes)"
                else:
                    d['centro_nombre'] = centros_map.get(cu_id, f'Sede #{cu_id}')
                d['monto_recurrente'] = float(vars_h.get('monto_recurrente') or vars_h.get('monto') or 0.0)
                d['cuenta_credito_nombre'] = _nom.get(str(vars_h.get('cuenta_credito') or ''), '')
                d['cuenta_debito_nombre'] = _nom.get(str(vars_h.get('cuenta_debito') or ''), '')
                d['modo_contrapartida'] = vars_h.get('modo_contrapartida') or ('banco' if str(vars_h.get('cuenta_credito') or '').startswith(('1110', '1120')) else 'cxp')
                d['concepto'] = vars_h.get('concepto') or d['descripcion'] or 'Gasto programable'
                d['nota'] = vars_h.get('nota') or ''
                _resp_ids = [int(x) for x in (vars_h.get('responsables') or []) if x]
                d['responsables'] = _resp_ids
                d['responsables_nombres'] = [terceros_map.get(i, f'Tercero #{i}') for i in _resp_ids]
                d['tipo_programacion'] = vars_h.get('tipo_programacion') or ('gasto_fijo_recurrente' if d['monto_recurrente'] > 0 else '')
                d['eventos'] = vars_h.get('eventos') or {}
                for k in ('ultimo_ejecutado', 'proximo_ejecutado'):
                    if d[k]:
                        d[k] = d[k].isoformat()
                items.append(d)

            conn.close()
            return jsonify({'ok': True, 'programables': items})

        else:  # POST: programar fijo / fechado / eventual
            data = request.get_json() or {}
            tipo_corto = (data.get('tipo') or 'fijo').strip().lower()
            if tipo_corto not in _TIPOS_PROGRAMABLES:
                conn.close()
                return jsonify({'ok': False, 'error': 'Tipo inválido (fijo, fechado o eventual)'}), 400
            tipo_prog = _TIPOS_PROGRAMABLES[tipo_corto]
            concepto = (data.get('concepto') or '').strip().upper()
            monto = float(data.get('monto') or 0.0)
            frecuencia = data.get('frecuencia') or 'mensual'
            try:
                dia_mes = int(data.get('dia_mes')) if data.get('dia_mes') not in (None, '') else None
            except (TypeError, ValueError):
                dia_mes = -1
            tercero_id = data.get('tercero_id')
            centro_utilidad_id = data.get('centro_utilidad_id') or 1
            nota = (data.get('nota') or '').strip()
            distribucion_centros_raw = data.get('distribucion_centros') or []

            if not concepto:
                conn.close()
                return jsonify({'ok': False, 'error': 'El concepto o nombre del gasto es obligatorio'}), 400
            if tipo_corto == 'fijo' and monto <= 0:
                conn.close()
                return jsonify({'ok': False, 'error': 'El monto por período debe ser mayor a cero'}), 400
            if tipo_corto in ('fijo', 'fechado') and (dia_mes is None or dia_mes < 1 or dia_mes > 31):
                conn.close()
                return jsonify({'ok': False, 'error': 'Día del mes inválido (1-31)'}), 400
            if tipo_corto == 'eventual' and dia_mes is not None and (dia_mes < 1 or dia_mes > 31):
                conn.close()
                return jsonify({'ok': False, 'error': 'Día del mes inválido (1-31)'}), 400

            clean_dist = []
            if isinstance(distribucion_centros_raw, list) and len(distribucion_centros_raw) > 0:
                tot_dist_monto = 0.0
                for item in distribucion_centros_raw:
                    cid = int(item.get('centro_utilidad_id') or item.get('id') or 1)
                    c_monto = float(item.get('monto') or 0.0)
                    c_pct = float(item.get('porcentaje') or item.get('pct') or 0.0)
                    c_nom = str(item.get('centro_nombre') or item.get('nombre') or '').strip()
                    if c_monto > 0 or c_pct > 0:
                        tot_dist_monto += c_monto
                        clean_dist.append({
                            'centro_utilidad_id': cid,
                            'centro_nombre': c_nom,
                            'monto': round(c_monto, 2),
                            'porcentaje': round(c_pct, 2)
                        })
                if clean_dist and monto > 0 and abs(tot_dist_monto - monto) > 1.0:
                    conn.close()
                    return jsonify({'ok': False, 'error': f'La suma de las sedes (${tot_dist_monto:,.2f}) no coincide con el monto total (${monto:,.2f})'}), 400

            cuenta_puc_id = data.get('cuenta_puc_id')
            cuenta_debito = (data.get('cuenta_debito') or '').strip()
            cta_deb_cod = None
            if cuenta_puc_id:
                cta_row = conn.execute("SELECT codigo FROM cuentas_puc WHERE id = %s AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) LIMIT 1", (cuenta_puc_id, negocio_id)).fetchone()
                if cta_row and cta_row['codigo']:
                    cta_deb_cod = cta_row['codigo']
            elif cuenta_debito:
                cta_deb_cod = cuenta_debito
            if not cta_deb_cod:
                conn.close()
                return jsonify({'ok': False, 'error': 'Seleccione la cuenta del gasto'}), 400

            _cred_id = data.get('cuenta_credito_id')
            _cred_cod = (data.get('cuenta_credito') or '').strip()
            cta_cred_cod = None
            if _cred_id:
                _cred_row = conn.execute("SELECT id, codigo FROM cuentas_puc WHERE id = %s AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) AND acepta_movimiento = true AND activo = true LIMIT 1", (_cred_id, negocio_id)).fetchone()
                if not _cred_row:
                    conn.close()
                    return jsonify({'ok': False, 'error': 'La cuenta contrapartida elegida no existe o no acepta movimientos'}), 400
                cta_cred_cod = _cred_row['codigo']
            elif _cred_cod:
                _cred_row = conn.execute("SELECT id, codigo FROM cuentas_puc WHERE codigo = %s AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) AND acepta_movimiento = true AND activo = true LIMIT 1", (_cred_cod, negocio_id)).fetchone()
                if not _cred_row:
                    conn.close()
                    return jsonify({'ok': False, 'error': 'La cuenta %s no existe en el plan contable: créela en Cuentas PUC antes de programar.' % _cred_cod}), 400
                cta_cred_cod = _cred_row['codigo']
            else:
                conn.close()
                return jsonify({'ok': False, 'error': 'Seleccione la cuenta contrapartida (CxP o banco)'}), 400
            if str(cta_cred_cod).startswith('1105'):
                conn.close()
                return jsonify({'ok': False, 'error': 'Las cajas no se acreditan solas: use una cuenta bancaria (1110/1120) o una cuenta por pagar (clase 2)'}), 400
            if not (str(cta_cred_cod).startswith('2') or str(cta_cred_cod).startswith('1110') or str(cta_cred_cod).startswith('1120')):
                conn.close()
                return jsonify({'ok': False, 'error': 'La contrapartida debe ser una cuenta del pasivo (clase 2) o una cuenta bancaria (1110/1120)'}), 400
            _deb_mt = conn.execute("SELECT codigo, nombre, COALESCE(maneja_terceros, false) AS mt FROM cuentas_puc WHERE codigo = %s AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) LIMIT 1", (cta_deb_cod, negocio_id)).fetchone()
            _cre_mt = conn.execute("SELECT codigo, nombre, COALESCE(maneja_terceros, false) AS mt FROM cuentas_puc WHERE codigo = %s AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) LIMIT 1", (cta_cred_cod, negocio_id)).fetchone()
            _piden_terc = []
            if _deb_mt and _deb_mt['mt']:
                _piden_terc.append('el rubro %s %s' % (_deb_mt['codigo'], (_deb_mt['nombre'] or '').strip()))
            if _cre_mt and _cre_mt['mt']:
                _piden_terc.append('la contrapartida %s %s' % (_cre_mt['codigo'], (_cre_mt['nombre'] or '').strip()))
            if _piden_terc and not tercero_id:
                conn.close()
                return jsonify({'ok': False, 'error': 'Proveedor obligatorio: %s %s.' % (' y '.join(_piden_terc), 'exigen tercero' if len(_piden_terc) > 1 else 'exige tercero')}), 400
            _tercero_omitido = False
            if not _piden_terc and tercero_id:
                tercero_id = None
                _tercero_omitido = True
            _es_banco_td = str(cta_cred_cod).startswith(('1110', '1120'))
            _orden_td = ['COMP_EGRESO', 'CAU', 'CXP', 'GAS'] if _es_banco_td else ['CAU', 'CXP', 'GAS']
            td = None
            for _c in _orden_td:
                td = conn.execute("SELECT id FROM tipos_documento_negocio WHERE negocio_id = %s AND codigo = %s LIMIT 1", (negocio_id, _c)).fetchone()
                if td:
                    break
            if not td:
                td = conn.execute("SELECT id FROM tipos_documento_negocio WHERE negocio_id = %s LIMIT 1", (negocio_id,)).fetchone()
            tipo_doc_id = td['id'] if td else 1

            responsables_raw = data.get('responsables') or []
            if not isinstance(responsables_raw, list):
                conn.close()
                return jsonify({'ok': False, 'error': 'Responsables debe ser una lista de terceros'}), 400
            try:
                responsables_ids = sorted({int(x) for x in responsables_raw if x})
            except (TypeError, ValueError):
                conn.close()
                return jsonify({'ok': False, 'error': 'Responsables inválidos'}), 400
            if responsables_ids:
                _ex = conn.execute("SELECT id FROM terceros WHERE id = ANY(%s)", (responsables_ids,)).fetchall()
                _ex_ids = {r['id'] for r in _ex}
                _falta = [i for i in responsables_ids if i not in _ex_ids]
                if _falta:
                    conn.close()
                    return jsonify({'ok': False, 'error': 'Terceros inexistentes: %s' % ','.join(map(str, _falta))}), 400

            vars_h = {
                'tipo_programacion': tipo_prog,
                'concepto': concepto,
                'responsables': responsables_ids,
                'tercero_id': int(tercero_id) if tercero_id else None,
                'centro_utilidad_id': int(centro_utilidad_id),
                'distribucion_centros': clean_dist if len(clean_dist) > 0 else None,
                'cuenta_debito': cta_deb_cod,
                'cuenta_puc_id': int(cuenta_puc_id) if cuenta_puc_id else None,
                'cuenta_credito': cta_cred_cod,
                'modo_contrapartida': 'banco' if str(cta_cred_cod).startswith(('1110', '1120')) else 'cxp',
                'cuenta_puc_credito_id': int(_cred_id) if _cred_id else None,
                'nota': nota,
                'eventos': {}
            }
            if tipo_corto == 'fijo':
                vars_h['monto_recurrente'] = monto

            _pref = {'fijo': 'Gasto Fijo', 'fechado': 'Gasto Fechado', 'eventual': 'Gasto Eventual'}[tipo_corto]
            hora_val = _datetime.time(8, 0)
            if tipo_corto == 'eventual':
                proximo = None
            else:
                _primera = (data.get('primera_fecha') or '').strip()
                if _primera:
                    try:
                        _desde = _datetime.datetime.strptime(_primera[:10], '%Y-%m-%d')
                    except Exception:
                        conn.close()
                        return jsonify({'ok': False, 'error': 'Primera fecha inválida (use YYYY-MM-DD)'}), 400
                    proximo = _calcular_proximo(frecuencia, None, dia_mes, hora_val, desde=_desde)
                else:
                    proximo = _calcular_proximo(frecuencia, None, dia_mes, hora_val)

            row = conn.execute("""
                INSERT INTO programaciones_contables
                    (negocio_id, tipo_doc_id, descripcion, frecuencia, dia_semana, dia_mes,
                     hora, variables_h, activo, proximo_ejecutado)
                VALUES (%s, %s, %s, %s, NULL, %s, '08:00', %s, TRUE, %s)
                RETURNING id
            """, (negocio_id, tipo_doc_id, f"{_pref}: {concepto}", frecuencia, dia_mes,
                  _json.dumps(vars_h), proximo)).fetchone()

            conn.commit()
            conn.close()
            return jsonify({'ok': True, 'id': row['id'], 'mensaje': 'Gasto programado con éxito.',
                            'proximo_ejecutado': proximo.isoformat() if proximo else None,
                            'tercero_omitido': _tercero_omitido})

    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/programables/<int:pid>/causar', methods=['POST'])
def api_programables_causar(negocio_id, pid):
    """Causa un fechado/eventual con el valor digitado (fecha de su vencimiento o la indicada)."""
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    import json as _json
    import datetime as _datetime
    conn = get_db_connection()
    try:
        data = request.get_json() or {}
        try:
            monto = float(data.get('monto') or 0.0)
        except (TypeError, ValueError):
            monto = 0.0
        if monto <= 0:
            conn.close()
            return jsonify({'ok': False, 'error': 'Digite un monto mayor a cero'}), 400
        prog = conn.execute("""
            SELECT p.*, t.codigo AS tipo_codigo
            FROM programaciones_contables p
            JOIN tipos_documento_negocio t ON t.id = p.tipo_doc_id
            WHERE p.id = %s AND p.negocio_id = %s
        """, (pid, negocio_id)).fetchone()
        if not prog:
            conn.close()
            return jsonify({'ok': False, 'error': 'Programación no encontrada'}), 404
        vars_dict = dict(prog['variables_h'] or {})
        _tipo = vars_dict.get('tipo_programacion') or ''
        if _tipo not in ('gasto_fechado', 'gasto_eventual'):
            conn.close()
            return jsonify({'ok': False, 'error': 'Solo fechados y eventuales se causan con valor digitado'}), 400
        _fv = (data.get('fecha') or '').strip()
        if _fv:
            try:
                fecha_asis = _datetime.datetime.strptime(_fv[:10], '%Y-%m-%d').date()
            except Exception:
                conn.close()
                return jsonify({'ok': False, 'error': 'Fecha inválida (use YYYY-MM-DD)'}), 400
        elif _tipo == 'gasto_fechado' and prog['proximo_ejecutado']:
            _pv = prog['proximo_ejecutado']
            fecha_asis = _pv.date() if hasattr(_pv, 'date') else _pv
        else:
            fecha_asis = _datetime.date.today()
        comp_id = _ejecutar_asiento_gasto_recurrente(conn, prog, vars_dict, fecha_override=fecha_asis, monto_override=monto)
        if not comp_id:
            conn.rollback()
            conn.close()
            return jsonify({'ok': False, 'error': 'No fue posible generar el comprobante. Verifique las cuentas.'}), 400
        ahora = _dt.now()
        if _tipo == 'gasto_fechado':
            _base_venc = prog['proximo_ejecutado'] or _datetime.datetime.combine(fecha_asis, _datetime.time(8, 0))
            proximo = _calcular_proximo(prog['frecuencia'], prog['dia_semana'], prog['dia_mes'], prog['hora'], desde=_base_venc)
        else:
            proximo = prog['proximo_ejecutado']
        eventos = dict(vars_dict.get('eventos') or {})
        _mes = fecha_asis.strftime('%Y-%m')
        eventos[_mes] = {'estado': 'causado', 'monto': round(monto, 2), 'comp': comp_id,
                         'fecha': fecha_asis.isoformat(),
                         'por': session.get('nombre') or f"usuario {session.get('usuario_id')}"}
        vars_dict['eventos'] = eventos
        conn.execute("""
            UPDATE programaciones_contables
            SET ultimo_ejecutado = %s, proximo_ejecutado = %s,
                ultimo_resultado = 'ok causado manual', variables_h = %s
            WHERE id = %s
        """, (ahora, proximo, _json.dumps(vars_dict), pid))
        conn.commit()
        _cerrar_reporte_programacion(conn, prog)
        conn.close()
        return jsonify({'ok': True, 'comprobante_id': comp_id,
                        'proximo_ejecutado': proximo.isoformat() if proximo else None,
                        'mensaje': 'Gasto causado con éxito.'})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/programables/<int:pid>/responsables', methods=['POST'])
def api_programables_responsables(negocio_id, pid):
    """Reemplaza la lista de responsables (terceros) de un fechado/eventual. Cualquiera responde."""
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    import json as _json
    conn = get_db_connection()
    try:
        data = request.get_json() or {}
        responsables_raw = data.get('responsables') or []
        if not isinstance(responsables_raw, list):
            conn.close()
            return jsonify({'ok': False, 'error': 'Responsables debe ser una lista de terceros'}), 400
        try:
            responsables_ids = sorted({int(x) for x in responsables_raw if x})
        except (TypeError, ValueError):
            conn.close()
            return jsonify({'ok': False, 'error': 'Responsables inválidos'}), 400
        prog = conn.execute("""
            SELECT p.id, p.variables_h
            FROM programaciones_contables p
            WHERE p.id = %s AND p.negocio_id = %s
        """, (pid, negocio_id)).fetchone()
        if not prog:
            conn.close()
            return jsonify({'ok': False, 'error': 'Programación no encontrada'}), 404
        vars_dict = dict(prog['variables_h'] or {})
        if (vars_dict.get('tipo_programacion') or '') not in ('gasto_fechado', 'gasto_eventual'):
            conn.close()
            return jsonify({'ok': False, 'error': 'Solo fechados y eventuales llevan responsables'}), 400
        if responsables_ids:
            _ex = conn.execute("SELECT id FROM terceros WHERE id = ANY(%s)", (responsables_ids,)).fetchall()
            _ex_ids = {r['id'] for r in _ex}
            _falta = [i for i in responsables_ids if i not in _ex_ids]
            if _falta:
                conn.close()
                return jsonify({'ok': False, 'error': 'Terceros inexistentes: %s' % ','.join(map(str, _falta))}), 400
        vars_dict['responsables'] = responsables_ids
        conn.execute("UPDATE programaciones_contables SET variables_h = %s WHERE id = %s AND negocio_id = %s",
                     (_json.dumps(vars_dict), pid, negocio_id))
        conn.commit()
        nombres = []
        if responsables_ids:
            for r in conn.execute("SELECT id, nombre FROM terceros WHERE id = ANY(%s)", (responsables_ids,)).fetchall():
                nombres.append(r['nombre'])
        conn.close()
        return jsonify({'ok': True, 'responsables': responsables_ids, 'responsables_nombres': nombres})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/programables/<int:pid>/omitir', methods=['POST'])
def api_programables_omitir(negocio_id, pid):
    """Registra explícitamente que un eventual/fechado NO ocurrió en el mes (ausencia decidida, no olvido)."""
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    import json as _json
    import datetime as _datetime
    conn = get_db_connection()
    try:
        data = request.get_json() or {}
        _mes = (data.get('mes') or '').strip() or _datetime.date.today().strftime('%Y-%m')
        try:
            _datetime.datetime.strptime(_mes + '-01', '%Y-%m-%d')
        except Exception:
            conn.close()
            return jsonify({'ok': False, 'error': 'Mes inválido (use YYYY-MM)'}), 400
        prog = conn.execute("""
            SELECT p.*, t.codigo AS tipo_codigo
            FROM programaciones_contables p
            JOIN tipos_documento_negocio t ON t.id = p.tipo_doc_id
            WHERE p.id = %s AND p.negocio_id = %s
        """, (pid, negocio_id)).fetchone()
        if not prog:
            conn.close()
            return jsonify({'ok': False, 'error': 'Programación no encontrada'}), 404
        vars_dict = dict(prog['variables_h'] or {})
        _tipo = vars_dict.get('tipo_programacion') or ''
        if _tipo not in ('gasto_fechado', 'gasto_eventual'):
            conn.close()
            return jsonify({'ok': False, 'error': 'Solo fechados y eventuales se omiten por mes'}), 400
        eventos = dict(vars_dict.get('eventos') or {})
        eventos[_mes] = {'estado': 'no_paso',
                         'por': session.get('nombre') or f"usuario {session.get('usuario_id')}"}
        vars_dict['eventos'] = eventos
        ahora = _dt.now()
        if _tipo == 'gasto_fechado':
            _base_venc = prog['proximo_ejecutado'] or ahora
            proximo = _calcular_proximo(prog['frecuencia'], prog['dia_semana'], prog['dia_mes'], prog['hora'], desde=_base_venc)
        else:
            proximo = prog['proximo_ejecutado']
        conn.execute("""
            UPDATE programaciones_contables
            SET ultimo_ejecutado = %s, proximo_ejecutado = %s,
                ultimo_resultado = 'omitido por usuario', variables_h = %s
            WHERE id = %s
        """, (ahora, proximo, _json.dumps(vars_dict), pid))
        conn.commit()
        _cerrar_reporte_programacion(conn, prog)
        conn.close()
        return jsonify({'ok': True, 'mensaje': 'Ausencia registrada.',
                        'proximo_ejecutado': proximo.isoformat() if proximo else None})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── API: Amortizaciones Programadas (Diferidos / Activos) ───────

@bp.route('/api/contabilidad/<int:negocio_id>/amortizaciones', methods=['GET'])
def api_amortizaciones_list(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    import datetime as _datetime
    conn = get_db_connection()
    try:
        _asegurar_tablas(conn)
        rows = conn.execute("""
            SELECT p.id, p.tipo_doc_id, t.codigo AS tipo_doc_codigo, t.nombre AS tipo_doc_nombre,
                   p.descripcion, p.frecuencia, p.dia_mes,
                   p.hora::text AS hora, p.variables_h, p.activo,
                   p.ultimo_ejecutado, p.proximo_ejecutado, p.ultimo_resultado, p.created_at
            FROM programaciones_contables p
            LEFT JOIN tipos_documento_negocio t ON t.id = p.tipo_doc_id
            WHERE p.negocio_id = %s
            ORDER BY p.id DESC
        """, (negocio_id,)).fetchall()

        # Filtrar solo las programaciones que corresponden a amortizaciones
        amort_rows = []
        for r in rows:
            vh = r['variables_h'] or {}
            is_amort = bool(
                vh.get('movimiento_origen_id') or
                vh.get('doc_origen') or
                (vh.get('cuenta_debito') and vh.get('cuenta_credito') and vh.get('cuota_total'))
            )
            if is_amort:
                amort_rows.append(r)

        # Mapas auxiliares para enriquecer datos
        terceros_rows = conn.execute("SELECT id, nombre, telefono FROM terceros").fetchall()
        terceros_map = {r['id']: r for r in terceros_rows}

        cuentas_rows = conn.execute("SELECT codigo, nombre FROM cuentas_puc WHERE (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL)", (negocio_id,)).fetchall()
        cuentas_map = {r['codigo']: r['nombre'] for r in cuentas_rows}

        centros_rows = conn.execute("SELECT id, nombre, codigo FROM centros_utilidad WHERE negocio_id = %s", (negocio_id,)).fetchall()
        centros_map = {r['id']: r for r in centros_rows}

        # Consultar comprobantes / movimientos de origen
        mov_ids = [r['variables_h']['movimiento_origen_id'] for r in amort_rows if r['variables_h'] and r['variables_h'].get('movimiento_origen_id')]
        mov_map = {}
        if mov_ids:
            placeholders = ','.join(['%s'] * len(mov_ids))
            m_rows = conn.execute(f"""
                SELECT id, comprobante_id, tipo_documento, numero_documento, fecha, monto, cuota_numero, cuota_total
                FROM movimientos_contables
                WHERE id IN ({placeholders})
            """, tuple(mov_ids)).fetchall()
            mov_map = {r['id']: dict(r) for r in m_rows}

        amortizaciones = []
        totales = {
            'total_programado': 0.0,
            'total_amortizado': 0.0,
            'total_pendiente': 0.0,
            'cuotas_activas': 0
        }

        from dateutil.relativedelta import relativedelta
        from datetime import datetime

        for r in amort_rows:
            d = dict(r)
            vh = d.get('variables_h') or {}
            tid = vh.get('tercero_id')
            t_obj = terceros_map.get(tid)
            d['tercero_id'] = tid
            d['tercero_nombre'] = t_obj['nombre'] if t_obj else 'Sin tercero'
            d['tercero_tel'] = t_obj['telefono'] if t_obj else ''

            c_deb_cod = str(vh.get('cuenta_debito') or '').strip()
            c_cred_cod = str(vh.get('cuenta_credito') or '').strip()
            d['cuenta_debito'] = c_deb_cod
            d['cuenta_debito_nombre'] = cuentas_map.get(c_deb_cod, 'Amortización Gasto')
            d['cuenta_credito'] = c_cred_cod
            d['cuenta_credito_nombre'] = cuentas_map.get(c_cred_cod, 'Activo Diferido')

            cuid = vh.get('centro_utilidad_id') or 1
            cu_obj = centros_map.get(cuid)
            d['centro_utilidad_id'] = cuid
            d['centro_utilidad_nombre'] = cu_obj['nombre'] if cu_obj else f'Sede #{cuid}'
            d['centro_utilidad_codigo'] = cu_obj['codigo'] if cu_obj else ''

            cuota_total = int(vh.get('cuota_total') or 1)
            cuotas_restantes = int(vh.get('cuotas_restantes') or 0)
            cuotas_asentadas = max(0, cuota_total - cuotas_restantes)
            porcentaje = round((cuotas_asentadas / cuota_total) * 100, 1) if cuota_total > 0 else 0

            d['cuota_total'] = cuota_total
            d['cuotas_restantes'] = cuotas_restantes
            d['cuotas_asentadas'] = cuotas_asentadas
            d['porcentaje_progreso'] = porcentaje

            d['concepto'] = vh.get('concepto') or d['descripcion'] or 'Amortización'
            d['doc_origen'] = vh.get('doc_origen') or ''
            d['fecha_inicio'] = str(vh.get('fecha_inicio') or '')[:10]
            d['proxima_fecha_cuota'] = str(vh.get('proxima_fecha_cuota') or '')[:10]
            d['movimiento_origen_id'] = vh.get('movimiento_origen_id')
            
            mov_orig = mov_map.get(d['movimiento_origen_id'])
            d['comprobante_id'] = mov_orig.get('comprobante_id') if mov_orig else None

            # Cálculo de montos y cronograma completo
            cronograma = vh.get('cronograma') or []
            monto_cuota = float(vh.get('monto_cuota') or 0.0)
            d['monto_cuota'] = monto_cuota
            d['cuota_final'] = float(vh.get('cuota_final') or 0.0)

            cronograma_completo = []
            monto_c1 = float(mov_orig['monto']) if mov_orig else monto_cuota
            cronograma_completo.append({
                'numero': 1,
                'monto': monto_c1,
                'fecha': d['fecha_inicio'],
                'tipo': 'inicial',
                'estado': 'asentada',
                'comprobante_id': d['comprobante_id']
            })

            dt_base = None
            try:
                dt_base = datetime.strptime(str(d['fecha_inicio'])[:10], '%Y-%m-%d').date()
            except Exception:
                dt_base = None

            total_amort = monto_c1
            total_pend = 0.0

            if cronograma:
                for i, c_item in enumerate(cronograma):
                    c_num = c_item.get('numero', i + 2)
                    c_monto = float(c_item.get('monto', monto_cuota))
                    c_fecha = ''
                    if dt_base:
                        c_fecha = (dt_base + relativedelta(months=c_num - 1)).isoformat()
                    es_asentada = (c_num <= cuotas_asentadas)
                    cronograma_completo.append({
                        'numero': c_num,
                        'monto': c_monto,
                        'fecha': c_fecha,
                        'tipo': c_item.get('tipo', 'intermedia'),
                        'estado': 'asentada' if es_asentada else 'pendiente'
                    })
                    if es_asentada:
                        total_amort += c_monto
                    else:
                        total_pend += c_monto
            else:
                for num_c in range(2, cuota_total + 1):
                    es_asentada = (num_c <= cuotas_asentadas)
                    c_monto = d['cuota_final'] if (num_c == cuota_total and d['cuota_final'] > 0) else monto_cuota
                    c_fecha = ''
                    if dt_base:
                        c_fecha = (dt_base + relativedelta(months=num_c - 1)).isoformat()
                    cronograma_completo.append({
                        'numero': num_c,
                        'monto': c_monto,
                        'fecha': c_fecha,
                        'tipo': 'uniforme',
                        'estado': 'asentada' if es_asentada else 'pendiente'
                    })
                    if es_asentada:
                        total_amort += c_monto
                    else:
                        total_pend += c_monto

            monto_total_bien = total_amort + total_pend
            d['monto_total'] = round(monto_total_bien, 2)
            d['monto_amortizado'] = round(total_amort, 2)
            d['saldo_pendiente'] = round(total_pend, 2)
            d['cronograma_completo'] = cronograma_completo

            for k in ('ultimo_ejecutado', 'proximo_ejecutado', 'created_at'):
                if d.get(k):
                    d[k] = d[k].isoformat()

            if d['activo'] and d['cuotas_restantes'] > 0:
                totales['cuotas_activas'] += 1
            totales['total_programado'] += d['monto_total']
            totales['total_amortizado'] += d['monto_amortizado']
            totales['total_pendiente'] += d['saldo_pendiente']

            amortizaciones.append(d)

        conn.close()
        return jsonify({
            'ok': True,
            'amortizaciones': amortizaciones,
            'totales': {
                'total_programado': round(totales['total_programado'], 2),
                'total_amortizado': round(totales['total_amortizado'], 2),
                'total_pendiente': round(totales['total_pendiente'], 2),
                'cuotas_activas': totales['cuotas_activas']
            }
        })
    except Exception as e:
        try: conn.close()
        except: pass
        import traceback
        traceback.print_exc()
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/amortizaciones/<int:pid>/ejecutar', methods=['POST'])
def api_amortizaciones_ejecutar_ahora(negocio_id, pid):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        prog = conn.execute("""
            SELECT p.*, t.codigo AS tipo_codigo
            FROM programaciones_contables p
            JOIN tipos_documento_negocio t ON t.id = p.tipo_doc_id
            WHERE p.id = %s AND p.negocio_id = %s
        """, (pid, negocio_id)).fetchone()
        if not prog:
            conn.close()
            return jsonify({'ok': False, 'error': 'Amortización no encontrada'}), 404
        
        vars_dict = dict(prog['variables_h'] or {})
        if vars_dict.get('cuotas_restantes', 0) <= 0:
            conn.close()
            return jsonify({'ok': False, 'error': 'Esta amortización ya tiene todas sus cuotas completadas.'}), 400

        comp_id = _ejecutar_asiento_amortizacion(conn, prog, vars_dict)
        if comp_id:
            from datetime import datetime, time
            ahora = _dt.now()
            p_up = conn.execute("SELECT variables_h, activo FROM programaciones_contables WHERE id = %s", (pid,)).fetchone()
            vars_up = dict(p_up['variables_h'] or {}) if p_up else {}
            proximo_ejec = None
            if vars_up.get('cuotas_restantes', 0) > 0 and vars_up.get('proxima_fecha_cuota'):
                try:
                    dt_sig = datetime.strptime(str(vars_up['proxima_fecha_cuota'])[:10], '%Y-%m-%d')
                    proximo_ejec = datetime.combine(dt_sig.date(), time(8, 0))
                except Exception:
                    pass

            conn.execute("""
                UPDATE programaciones_contables
                SET ultimo_ejecutado = %s, proximo_ejecutado = %s, ultimo_resultado = 'ok ejecutado manual'
                WHERE id = %s
            """, (ahora, proximo_ejec, pid))
            conn.commit()
            conn.close()
            return jsonify({'ok': True, 'comprobante_id': comp_id, 'mensaje': f'Cuota amortizada exitosamente en Comprobante #{comp_id}.'})
        else:
            conn.close()
            return jsonify({'ok': False, 'error': 'No fue posible generar el asiento de amortización. Verifique que las cuentas sigan activas.'}), 400
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/amortizaciones/<int:pid>/toggle', methods=['POST'])
def api_amortizaciones_toggle(negocio_id, pid):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT activo FROM programaciones_contables WHERE id = %s AND negocio_id = %s", (pid, negocio_id)).fetchone()
        if not row:
            conn.close()
            return jsonify({'ok': False, 'error': 'Programación no encontrada'}), 404
        nuevo_estado = not row['activo']
        conn.execute("UPDATE programaciones_contables SET activo = %s WHERE id = %s AND negocio_id = %s", (nuevo_estado, pid, negocio_id))
        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'activo': nuevo_estado})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500



@bp.route('/api/contabilidad/<int:negocio_id>/config', methods=['GET', 'POST'])
def api_contabilidad_config(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        _asegurar_tablas(conn)
        
        # Ensure row exists
        row = conn.execute("SELECT contab_entradas_categoria, contab_costos_categoria, contab_produccion FROM config_contabilidad_negocio WHERE negocio_id = %s", (negocio_id,)).fetchone()
        if not row:
            conn.execute("INSERT INTO config_contabilidad_negocio (negocio_id, contab_entradas_categoria, contab_costos_categoria, contab_produccion) VALUES (%s, FALSE, FALSE, FALSE) ON CONFLICT (negocio_id) DO NOTHING", (negocio_id,))
            conn.commit()
            row = {'contab_entradas_categoria': False, 'contab_costos_categoria': False, 'contab_produccion': False}
        
        if request.method == 'POST':
            data = request.get_json() or {}
            contab_entradas_categoria = bool(data.get('contab_entradas_categoria'))
            contab_costos_categoria = bool(data.get('contab_costos_categoria'))
            contab_produccion = bool(data.get('contab_produccion'))
            
            conn.execute("""
                UPDATE config_contabilidad_negocio
                SET contab_entradas_categoria = %s,
                    contab_costos_categoria = %s,
                    contab_produccion = %s
                WHERE negocio_id = %s
            """, (contab_entradas_categoria, contab_costos_categoria, contab_produccion, negocio_id))
            conn.commit()
            return jsonify({'ok': True})
            
        return jsonify({'ok': True, 'config': dict(row)})
    except Exception as e:
        try: conn.rollback()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


def _sincronizar_config_negocio_metodos(conn, negocio_id):
    try:
        rows = conn.execute("""
            SELECT metodo_codigo FROM parametros_metodos_pago_negocio 
            WHERE negocio_id = %s AND (activo IS NULL OR activo = TRUE)
            ORDER BY orden ASC, id ASC
        """, (negocio_id,)).fetchall()
        cods = [r['metodo_codigo'] for r in rows]
        if 'credito' not in cods:
            cods.append('credito')
        import json
        conn.execute("""
            UPDATE config_negocio 
            SET metodos_pago = %s::jsonb 
            WHERE tercero_id = %s
        """, (json.dumps(cods), negocio_id))
    except Exception:
        pass


@bp.route('/api/contabilidad/<int:negocio_id>/config-metodos', methods=['GET', 'POST', 'DELETE'])
def api_contabilidad_config_metodos(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        _asegurar_tablas(conn)
        import json
        
        # 1. Asegurar que todos los métodos activos del negocio existan en parametros_metodos_pago_negocio
        cfg = conn.execute("SELECT metodos_pago FROM config_negocio WHERE tercero_id = %s", (negocio_id,)).fetchone()
        activos = []
        if cfg and cfg['metodos_pago']:
            activos = cfg['metodos_pago']
            if isinstance(activos, str):
                try: activos = json.loads(activos)
                except Exception: activos = []
        if not isinstance(activos, list) or not activos:
            activos = ['efectivo', 'credito', 'bancolombia', 'bancolombia_qr', 'nequi_qr', 'nequi_movil', 'daviplata', 'transferencia']
        if 'credito' not in activos:
            activos.append('credito')
        
        for idx, m_cod in enumerate(activos):
            row_cat = conn.execute("SELECT nombre, icono FROM metodos_pago_catalogo WHERE codigo = %s", (m_cod,)).fetchone()
            nom = row_cat['nombre'] if row_cat and row_cat['nombre'] else m_cod.replace('_', ' ').capitalize()
            ico = row_cat['icono'] if row_cat and row_cat['icono'] else '💳'
            conn.execute("""
                INSERT INTO parametros_metodos_pago_negocio 
                (negocio_id, metodo_codigo, nombre, icono, orden, activo, activo_ventas, activo_compras, activo_desembolsos, activo_saldos)
                VALUES (%s, %s, %s, %s, %s, TRUE, FALSE, FALSE, FALSE, FALSE)
                ON CONFLICT (negocio_id, metodo_codigo) DO UPDATE SET
                    nombre = COALESCE(parametros_metodos_pago_negocio.nombre, EXCLUDED.nombre),
                    icono = COALESCE(parametros_metodos_pago_negocio.icono, EXCLUDED.icono),
                    cuenta_id = COALESCE(parametros_metodos_pago_negocio.cuenta_id, parametros_metodos_pago_negocio.cuenta_gastos_id, parametros_metodos_pago_negocio.cuenta_recaudo_id, parametros_metodos_pago_negocio.cuenta_pago_id)
            """, (negocio_id, m_cod, nom, ico, idx))
        
        conn.execute("""
            UPDATE parametros_metodos_pago_negocio
            SET nombre = COALESCE(nombre, INITCAP(REPLACE(metodo_codigo, '_', ' '))),
                icono = COALESCE(icono, '💳'),
                cuenta_id = COALESCE(cuenta_id, cuenta_gastos_id, cuenta_recaudo_id, cuenta_pago_id, cuenta_recaudo_saldos_id, cuenta_pago_saldos_id)
            WHERE negocio_id = %s AND (nombre IS NULL OR cuenta_id IS NULL)
        """, (negocio_id,))
        conn.commit()

        if request.method == 'DELETE':
            data = request.get_json() or {}
            metodo_codigo = (data.get('metodo_codigo') or '').strip()
            if not metodo_codigo:
                return jsonify({'ok': False, 'error': 'Código de método requerido'}), 400
            conn.execute("DELETE FROM parametros_metodos_pago_negocio WHERE negocio_id = %s AND metodo_codigo = %s", (negocio_id, metodo_codigo))
            _sincronizar_config_negocio_metodos(conn, negocio_id)
            conn.commit()
            return jsonify({'ok': True})

        if request.method == 'POST':
            data = request.get_json() or {}
            action = data.get('action') or 'guardar_fila'

            if action == 'crear':
                nombre = (data.get('nombre') or '').strip()
                icono = (data.get('icono') or '💳').strip()
                cuenta_id = data.get('cuenta_id')
                activo_ventas = bool(data.get('activo_ventas', False))
                activo_compras = bool(data.get('activo_compras', False))
                activo_desembolsos = bool(data.get('activo_desembolsos', False))
                activo_saldos = bool(data.get('activo_saldos', False))

                if not nombre:
                    return jsonify({'ok': False, 'error': 'El nombre del método de pago es obligatorio'}), 400

                import re, unicodedata
                base_slug = unicodedata.normalize('NFKD', nombre).encode('ascii', 'ignore').decode('ascii').lower()
                base_slug = re.sub(r'[^a-z0-9_]+', '_', base_slug).strip('_')
                if not base_slug:
                    base_slug = 'metodo'

                metodo_codigo = base_slug
                idx_slug = 1
                while True:
                    exists = conn.execute("SELECT 1 FROM parametros_metodos_pago_negocio WHERE negocio_id = %s AND metodo_codigo = %s", (negocio_id, metodo_codigo)).fetchone()
                    if not exists:
                        break
                    idx_slug += 1
                    metodo_codigo = f"{base_slug}_{idx_slug}"

                c_id = int(cuenta_id) if cuenta_id else None

                conn.execute("""
                    INSERT INTO parametros_metodos_pago_negocio 
                    (negocio_id, metodo_codigo, nombre, icono, cuenta_id, cuenta_gastos_id, cuenta_recaudo_id, cuenta_pago_id, cuenta_recaudo_saldos_id, cuenta_pago_saldos_id, activo_ventas, activo_compras, activo_desembolsos, activo_saldos, activo)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE)
                """, (negocio_id, metodo_codigo, nombre, icono, c_id, c_id, c_id, c_id, c_id, c_id, activo_ventas, activo_compras, activo_desembolsos, activo_saldos))
                _sincronizar_config_negocio_metodos(conn, negocio_id)
                conn.commit()
                return jsonify({'ok': True, 'metodo_codigo': metodo_codigo})

            elif action == 'toggle':
                metodo_codigo = (data.get('metodo_codigo') or '').strip()
                campo = (data.get('campo') or '').strip()
                valor = bool(data.get('valor'))
                if campo not in ('activo_ventas', 'activo_compras', 'activo_desembolsos', 'activo_saldos', 'activo'):
                    return jsonify({'ok': False, 'error': 'Campo de activación no válido'}), 400

                conn.execute(f"""
                    UPDATE parametros_metodos_pago_negocio 
                    SET {campo} = %s 
                    WHERE negocio_id = %s AND metodo_codigo = %s
                """, (valor, negocio_id, metodo_codigo))
                _sincronizar_config_negocio_metodos(conn, negocio_id)
                conn.commit()
                return jsonify({'ok': True})

            elif action == 'toggle_exigir_cuenta':
                modulo = (data.get('modulo') or '').strip().lower()
                valor = bool(data.get('valor'))
                if modulo not in ('compras', 'ventas', 'desembolsos', 'saldos'):
                    return jsonify({'ok': False, 'error': 'Módulo no válido'}), 400
                col = f"exigir_cuenta_{modulo}"
                conn.execute("INSERT INTO config_contabilidad_negocio (negocio_id) VALUES (%s) ON CONFLICT (negocio_id) DO NOTHING", (negocio_id,))
                conn.execute(f"UPDATE config_contabilidad_negocio SET {col} = %s WHERE negocio_id = %s", (valor, negocio_id))
                conn.commit()
                return jsonify({'ok': True, 'modulo': modulo, 'valor': valor})

            elif action == 'guardar_fila':
                metodo_codigo = (data.get('metodo_codigo') or '').strip()
                cuenta_id = data.get('cuenta_id')
                nombre = data.get('nombre')
                icono = data.get('icono')

                if not metodo_codigo:
                    return jsonify({'ok': False, 'error': 'Código de método requerido'}), 400

                c_id = int(cuenta_id) if cuenta_id else None
                cuenta_recaudo_id = int(data.get('cuenta_recaudo_id')) if data.get('cuenta_recaudo_id') else c_id
                cuenta_pago_id = int(data.get('cuenta_pago_id')) if data.get('cuenta_pago_id') else c_id
                cuenta_recaudo_saldos_id = int(data.get('cuenta_recaudo_saldos_id')) if data.get('cuenta_recaudo_saldos_id') else c_id
                cuenta_pago_saldos_id = int(data.get('cuenta_pago_saldos_id')) if data.get('cuenta_pago_saldos_id') else c_id
                cuenta_gastos_id = int(data.get('cuenta_gastos_id')) if data.get('cuenta_gastos_id') else c_id

                conn.execute("""
                    INSERT INTO parametros_metodos_pago_negocio 
                    (negocio_id, metodo_codigo, nombre, icono, cuenta_id, cuenta_recaudo_id, cuenta_pago_id, cuenta_recaudo_saldos_id, cuenta_pago_saldos_id, cuenta_gastos_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (negocio_id, metodo_codigo) 
                    DO UPDATE SET 
                        nombre = COALESCE(EXCLUDED.nombre, parametros_metodos_pago_negocio.nombre),
                        icono = COALESCE(EXCLUDED.icono, parametros_metodos_pago_negocio.icono),
                        cuenta_id = EXCLUDED.cuenta_id,
                        cuenta_recaudo_id = EXCLUDED.cuenta_recaudo_id,
                        cuenta_pago_id = EXCLUDED.cuenta_pago_id,
                        cuenta_recaudo_saldos_id = EXCLUDED.cuenta_recaudo_saldos_id,
                        cuenta_pago_saldos_id = EXCLUDED.cuenta_pago_saldos_id,
                        cuenta_gastos_id = EXCLUDED.cuenta_gastos_id
                """, (negocio_id, metodo_codigo, nombre, icono, c_id, cuenta_recaudo_id, cuenta_pago_id, cuenta_recaudo_saldos_id, cuenta_pago_saldos_id, cuenta_gastos_id))
                _sincronizar_config_negocio_metodos(conn, negocio_id)
                conn.commit()
                return jsonify({'ok': True})

        # GET: list all payment methods
        rows = conn.execute("""
            SELECT pm.id, pm.metodo_codigo, 
                   COALESCE(pm.nombre, c.nombre, INITCAP(REPLACE(pm.metodo_codigo, '_', ' '))) AS nombre,
                   COALESCE(pm.icono, c.icono, '💳') AS icono,
                   COALESCE(pm.cuenta_id, pm.cuenta_gastos_id, pm.cuenta_recaudo_id, pm.cuenta_pago_id) AS cuenta_id,
                   cpuc.codigo AS cuenta_codigo, cpuc.nombre AS cuenta_nombre,
                   cpuc.maneja_terceros AS cuenta_maneja_terceros,
                   cpuc.maneja_documentos AS cuenta_maneja_documentos,
                   COALESCE(pm.activo_ventas, FALSE) AS activo_ventas,
                   COALESCE(pm.activo_compras, FALSE) AS activo_compras,
                   COALESCE(pm.activo_desembolsos, FALSE) AS activo_desembolsos,
                   COALESCE(pm.activo_saldos, FALSE) AS activo_saldos,
                   COALESCE(pm.activo, TRUE) AS activo,
                   pm.cuenta_gastos_id, pm.cuenta_recaudo_id, pm.cuenta_pago_id,
                   pm.cuenta_recaudo_saldos_id, pm.cuenta_pago_saldos_id,
                   cg.codigo AS gastos_codigo, cg.nombre AS gastos_nombre,
                   cg.maneja_terceros AS gastos_maneja_terceros, cg.maneja_documentos AS gastos_maneja_documentos,
                   cr.codigo AS recaudo_codigo, cr.nombre AS recaudo_nombre,
                   cr.maneja_terceros AS recaudo_maneja_terceros, cr.maneja_documentos AS recaudo_maneja_documentos,
                   cp.codigo AS pago_codigo, cp.nombre AS pago_nombre,
                   cp.maneja_terceros AS pago_maneja_terceros, cp.maneja_documentos AS pago_maneja_documentos
            FROM parametros_metodos_pago_negocio pm
            LEFT JOIN metodos_pago_catalogo c ON c.codigo = pm.metodo_codigo
            LEFT JOIN cuentas_puc cpuc ON cpuc.id = COALESCE(pm.cuenta_id, pm.cuenta_gastos_id, pm.cuenta_recaudo_id, pm.cuenta_pago_id)
            LEFT JOIN cuentas_puc cg ON cg.id = pm.cuenta_gastos_id
            LEFT JOIN cuentas_puc cr ON cr.id = pm.cuenta_recaudo_id
            LEFT JOIN cuentas_puc cp ON cp.id = pm.cuenta_pago_id
            WHERE pm.negocio_id = %s
            ORDER BY pm.orden ASC, pm.id ASC
        """, (negocio_id,)).fetchall()

        result = []
        for r in rows:
            g_terc = r['gastos_maneja_terceros'] if r['cuenta_gastos_id'] else r['cuenta_maneja_terceros']
            g_doc = r['gastos_maneja_documentos'] if r['cuenta_gastos_id'] else r['cuenta_maneja_documentos']
            result.append({
                'id': r['id'],
                'codigo': r['metodo_codigo'],
                'nombre': r['nombre'],
                'icono': r['icono'],
                'cuenta_id': r['cuenta_id'],
                'cuenta_codigo': r['cuenta_codigo'],
                'cuenta_nombre': r['cuenta_nombre'],
                'maneja_terceros': bool(g_terc),
                'maneja_documentos': bool(g_doc),
                'activo_ventas': r['activo_ventas'],
                'activo_compras': r['activo_compras'],
                'activo_desembolsos': r['activo_desembolsos'],
                'activo_saldos': r['activo_saldos'],
                'activo': r['activo'],
                'cuenta_gastos_id': r['cuenta_gastos_id'] or r['cuenta_id'],
                'gastos_codigo': r['gastos_codigo'] or r['cuenta_codigo'],
                'gastos_nombre': r['gastos_nombre'] or r['cuenta_nombre'],
                'gastos_maneja_terceros': bool(g_terc),
                'gastos_maneja_documentos': bool(g_doc),
                'cuenta_recaudo_id': r['cuenta_recaudo_id'] or r['cuenta_id'],
                'recaudo_codigo': r['recaudo_codigo'] or r['cuenta_codigo'],
                'recaudo_nombre': r['recaudo_nombre'] or r['cuenta_nombre'],
                'cuenta_pago_id': r['cuenta_pago_id'] or r['cuenta_id'],
                'pago_codigo': r['pago_codigo'] or r['cuenta_codigo'],
                'pago_nombre': r['pago_nombre'] or r['cuenta_nombre'],
            })

        cfg_contab = conn.execute("SELECT exigir_cuenta_compras, exigir_cuenta_ventas, exigir_cuenta_desembolsos, exigir_cuenta_saldos FROM config_contabilidad_negocio WHERE negocio_id = %s", (negocio_id,)).fetchone()
        if not cfg_contab:
            conn.execute("INSERT INTO config_contabilidad_negocio (negocio_id) VALUES (%s) ON CONFLICT (negocio_id) DO NOTHING", (negocio_id,))
            conn.commit()
            cfg_contab = conn.execute("SELECT exigir_cuenta_compras, exigir_cuenta_ventas, exigir_cuenta_desembolsos, exigir_cuenta_saldos FROM config_contabilidad_negocio WHERE negocio_id = %s", (negocio_id,)).fetchone() or {}

        exigir_dict = {
            'compras': bool(cfg_contab['exigir_cuenta_compras'] if cfg_contab.get('exigir_cuenta_compras') is not None else True),
            'ventas': bool(cfg_contab['exigir_cuenta_ventas'] if cfg_contab.get('exigir_cuenta_ventas') is not None else False),
            'desembolsos': bool(cfg_contab['exigir_cuenta_desembolsos'] if cfg_contab.get('exigir_cuenta_desembolsos') is not None else False),
            'saldos': bool(cfg_contab['exigir_cuenta_saldos'] if cfg_contab.get('exigir_cuenta_saldos') is not None else False)
        }

        return jsonify({'ok': True, 'metodos': result, 'exigir_cuenta': exigir_dict})
    except Exception as e:
        try: conn.rollback()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/contabilidad/<int:negocio_id>/reporte-movimientos')
def api_reporte_movimientos(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403

    desde = request.args.get('desde')
    hasta = request.args.get('hasta')
    cuenta_id = request.args.get('cuenta_id')
    tercero_id = request.args.get('tercero_id')
    agrupar = request.args.get('agrupar', 'sin_agrupar') # 'sin_agrupar', 'cuenta', 'tercero'
    centro_utilidad_id = request.args.get('centro_utilidad_id')
    nota = (request.args.get('nota') or '').strip()

    if not desde or not hasta:
        return jsonify({'ok': False, 'error': 'Fechas desde y hasta son requeridas'}), 400

    try:
        cuenta_id = int(cuenta_id) if cuenta_id else None
        tercero_id = int(tercero_id) if tercero_id else None
        centro_id = None
        if centro_utilidad_id and centro_utilidad_id.strip() not in ('', 'todas', 'todos', 'consolidado'):
            centro_id = int(centro_utilidad_id)
    except ValueError:
        return jsonify({'ok': False, 'error': 'IDs invalidos'}), 400

    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        where_anterior = ["m.negocio_id = %s", "m.fecha < %s"]
        params_anterior = [negocio_id, desde]

        where_periodo = ["m.negocio_id = %s", "m.fecha >= %s", "m.fecha <= %s"]
        params_periodo = [negocio_id, desde, hasta]

        cuenta_filtro = (request.args.get('cuenta') or request.args.get('cuenta_codigo') or '').strip()
        if cuenta_id:
            where_anterior.append("m.cuenta_id = %s")
            params_anterior.append(cuenta_id)
            where_periodo.append("m.cuenta_id = %s")
            params_periodo.append(cuenta_id)
        elif cuenta_filtro:
            where_anterior.append("(m.cuenta LIKE %s OR p.codigo LIKE %s)")
            params_anterior.extend([f"{cuenta_filtro}%", f"{cuenta_filtro}%"])
            where_periodo.append("(m.cuenta LIKE %s OR p.codigo LIKE %s)")
            params_periodo.extend([f"{cuenta_filtro}%", f"{cuenta_filtro}%"])

        if tercero_id:
            where_anterior.append("m.tercero_id = %s")
            params_anterior.append(tercero_id)
            where_periodo.append("m.tercero_id = %s")
            params_periodo.append(tercero_id)

        if centro_id:
            where_anterior.append("m.centro_utilidad_id = %s")
            params_anterior.append(centro_id)
            where_periodo.append("m.centro_utilidad_id = %s")
            params_periodo.append(centro_id)

        if nota:
            cond_nota = "(m.concepto ILIKE %s OR m.descripcion_general ILIKE %s OR cc.notas ILIKE %s OR cc.descripcion ILIKE %s)"
            param_nota = f"%{nota}%"
            where_anterior.append(cond_nota)
            params_anterior.extend([param_nota, param_nota, param_nota, param_nota])
            where_periodo.append(cond_nota)
            params_periodo.extend([param_nota, param_nota, param_nota, param_nota])

        if cuenta_id and tercero_id:
            agrupar = 'sin_agrupar'

        # Nombres puros para mostrar (el slug solo localiza).
        from .inventarios import _num_documento_limpio, _nombre_tipo_doc
        _td_rows = conn.execute("SELECT id, codigo, nombre FROM tipos_documento_negocio WHERE negocio_id = %s", (negocio_id,)).fetchall()
        _td_por_cod = {str(r['codigo']).lower(): r['nombre'] for r in _td_rows if r['codigo']}
        _td_por_nom = {str(r['nombre']).lower(): r['nombre'] for r in _td_rows if r['nombre']}

        blocks = []

        if agrupar == 'sin_agrupar':
            sa_row = conn.execute(f"""
                SELECT 
                    COALESCE(SUM(CASE WHEN m.tipo IN ('debito', 'D') THEN m.monto ELSE 0 END), 0) AS total_debitos,
                    COALESCE(SUM(CASE WHEN m.tipo IN ('credito', 'C') THEN m.monto ELSE 0 END), 0) AS total_credits
                FROM movimientos_contables m
                LEFT JOIN comprobantes_contables cc ON cc.id = m.comprobante_id
                LEFT JOIN cuentas_puc p ON p.id = m.cuenta_id
                WHERE {" AND ".join(where_anterior)}
            """, params_anterior).fetchone()

            saldo_anterior = float(sa_row['total_debitos'] - sa_row['total_credits'])

            movs = conn.execute(f"""
                SELECT 
                    m.id,
                    m.fecha,
                    CASE WHEN m.tipo_documento IS NOT NULL AND m.tipo_documento <> '' AND POSITION('-' IN m.numero_documento) = 0 THEN m.tipo_documento || '-' || m.numero_documento ELSE m.numero_documento END AS numero_comprobante,
                    COALESCE(tdn.nombre, m.tipo_documento) AS tipo_comprobante,
                    m.cuenta_id,
                    p.codigo AS cuenta_codigo,
                    p.nombre AS cuenta_nombre,
                    m.tercero_id,
                    t.nombre AS tercero_nombre,
                    m.concepto,
                    m.descripcion_general,
                    cc.notas AS comprobante_notas,
                    cc.descripcion AS comprobante_descripcion,
                    m.tipo AS tipo_mov,
                    m.monto,
                    COALESCE(cu.codigo, 'MOV-01') AS centro_codigo,
                    COALESCE(cu.nombre, 'Puntos Móviles') AS centro_nombre
                FROM movimientos_contables m
                LEFT JOIN comprobantes_contables cc ON cc.id = m.comprobante_id
                LEFT JOIN tipos_documento_negocio tdn ON tdn.id = m.tipo_documento_id
                LEFT JOIN cuentas_puc p ON p.id = m.cuenta_id
                LEFT JOIN terceros t ON t.id = m.tercero_id
                LEFT JOIN centros_utilidad cu ON cu.id = m.centro_utilidad_id
                WHERE {" AND ".join(where_periodo)}
                ORDER BY m.fecha, m.numero_documento, m.id
            """, params_periodo).fetchall()

            lineas = []
            saldo_acc = saldo_anterior
            total_deb = 0.0
            total_cred = 0.0

            for r in movs:
                monto = float(r['monto'])
                es_deb = r['tipo_mov'] in ('debito', 'D')
                if es_deb:
                    deb_val = monto
                    cred_val = 0.0
                    saldo_acc += deb_val
                    total_deb += deb_val
                else:
                    deb_val = 0.0
                    cred_val = monto
                    saldo_acc -= cred_val
                    total_cred += cred_val

                lineas.append({
                    'id': r['id'],
                    'fecha': r['fecha'].strftime('%Y-%m-%d') if r['fecha'] else '',
                    'numero_comprobante': _num_documento_limpio(r['numero_comprobante'], None, {}),
                    'tipo_comprobante': (_nombre_tipo_doc(None, r['tipo_comprobante'], {}, _td_por_cod, _td_por_nom) if r['tipo_comprobante'] else r['tipo_comprobante']),
                    'cuenta_id': r['cuenta_id'],
                    'cuenta_codigo': r['cuenta_codigo'],
                    'cuenta_nombre': r['cuenta_nombre'],
                    'tercero_id': r['tercero_id'],
                    'tercero_nombre': r['tercero_nombre'] or 'Tercero Ocasional',
                    'concepto': r['concepto'],
                    'descripcion_general': r['descripcion_general'],
                    'notas': r['comprobante_notas'],
                    'debito': deb_val,
                    'credito': cred_val,
                    'saldo': saldo_acc,
                    'centro_codigo': r['centro_codigo'],
                    'centro_nombre': r['centro_nombre']
                })

            blocks.append({
                'title': 'Movimientos Contables - Consulta Cronológica',
                'saldo_anterior': saldo_anterior,
                'lineas': lineas,
                'total_debitos': total_deb,
                'total_creditos': total_cred,
                'saldo_final': saldo_anterior + total_deb - total_cred
            })

        elif agrupar == 'cuenta':
            sa_rows = conn.execute(f"""
                SELECT 
                    m.cuenta_id,
                    p.codigo AS cuenta_codigo,
                    p.nombre AS cuenta_nombre,
                    COALESCE(SUM(CASE WHEN m.tipo IN ('debito', 'D') THEN m.monto ELSE 0 END), 0) AS total_debitos,
                    COALESCE(SUM(CASE WHEN m.tipo IN ('credito', 'C') THEN m.monto ELSE 0 END), 0) AS total_credits
                FROM movimientos_contables m
                LEFT JOIN comprobantes_contables cc ON cc.id = m.comprobante_id
                JOIN cuentas_puc p ON p.id = m.cuenta_id
                WHERE {" AND ".join(where_anterior)}
                GROUP BY m.cuenta_id, p.codigo, p.nombre
            """, params_anterior).fetchall()

            saldos_ant_map = {}
            cuenta_meta = {}
            for r in sa_rows:
                cid = r['cuenta_id']
                saldos_ant_map[cid] = float(r['total_debitos'] - r['total_credits'])
                cuenta_meta[cid] = {'codigo': r['cuenta_codigo'], 'nombre': r['cuenta_nombre']}

            movs = conn.execute(f"""
                SELECT 
                    m.id,
                    m.fecha,
                    CASE WHEN m.tipo_documento IS NOT NULL AND m.tipo_documento <> '' AND POSITION('-' IN m.numero_documento) = 0 THEN m.tipo_documento || '-' || m.numero_documento ELSE m.numero_documento END AS numero_comprobante,
                    COALESCE(tdn.nombre, m.tipo_documento) AS tipo_comprobante,
                    m.cuenta_id,
                    p.codigo AS cuenta_codigo,
                    p.nombre AS cuenta_nombre,
                    m.tercero_id,
                    t.nombre AS tercero_nombre,
                    m.concepto,
                    m.descripcion_general,
                    cc.notas AS comprobante_notas,
                    cc.descripcion AS comprobante_descripcion,
                    m.tipo AS tipo_mov,
                    m.monto,
                    COALESCE(cu.codigo, 'MOV-01') AS centro_codigo,
                    COALESCE(cu.nombre, 'Puntos Móviles') AS centro_nombre
                FROM movimientos_contables m
                LEFT JOIN comprobantes_contables cc ON cc.id = m.comprobante_id
                LEFT JOIN tipos_documento_negocio tdn ON tdn.id = m.tipo_documento_id
                JOIN cuentas_puc p ON p.id = m.cuenta_id
                LEFT JOIN terceros t ON t.id = m.tercero_id
                LEFT JOIN centros_utilidad cu ON cu.id = m.centro_utilidad_id
                WHERE {" AND ".join(where_periodo)}
                ORDER BY p.codigo, m.fecha, m.numero_documento, m.id
            """, params_periodo).fetchall()

            movs_por_cuenta = {}
            for r in movs:
                cid = r['cuenta_id']
                if cid not in movs_por_cuenta:
                    movs_por_cuenta[cid] = []
                movs_por_cuenta[cid].append(r)
                if cid not in cuenta_meta:
                    cuenta_meta[cid] = {'codigo': r['cuenta_codigo'], 'nombre': r['cuenta_nombre']}

            todos_cuenta_ids = set(saldos_ant_map.keys()) | set(movs_por_cuenta.keys())
            for cid in sorted(todos_cuenta_ids, key=lambda x: cuenta_meta[x]['codigo']):
                meta = cuenta_meta[cid]
                saldo_ant = saldos_ant_map.get(cid, 0.0)
                m_list = movs_por_cuenta.get(cid, [])

                if saldo_ant == 0.0 and not m_list:
                    continue

                lineas = []
                saldo_acc = saldo_ant
                total_deb = 0.0
                total_cred = 0.0

                for r in m_list:
                    monto = float(r['monto'])
                    es_deb = r['tipo_mov'] in ('debito', 'D')
                    if es_deb:
                        deb_val = monto
                        cred_val = 0.0
                        saldo_acc += deb_val
                        total_deb += deb_val
                    else:
                        deb_val = 0.0
                        cred_val = monto
                        saldo_acc -= cred_val
                        total_cred += cred_val

                    lineas.append({
                        'id': r['id'],
                        'fecha': r['fecha'].strftime('%Y-%m-%d') if r['fecha'] else '',
                        'numero_comprobante': _num_documento_limpio(r['numero_comprobante'], None, {}),
                        'tipo_comprobante': (_nombre_tipo_doc(None, r['tipo_comprobante'], {}, _td_por_cod, _td_por_nom) if r['tipo_comprobante'] else r['tipo_comprobante']),
                        'tercero_id': r['tercero_id'],
                        'tercero_nombre': r['tercero_nombre'] or 'Tercero Ocasional',
                        'concepto': r['concepto'],
                        'descripcion_general': r['descripcion_general'],
                        'notas': r['comprobante_notas'],
                        'debito': deb_val,
                        'credito': cred_val,
                        'saldo': saldo_acc,
                        'centro_codigo': r['centro_codigo'],
                        'centro_nombre': r['centro_nombre']
                    })

                blocks.append({
                    'title': f"{meta['codigo']} - {meta['nombre']}",
                    'cuenta_id': cid,
                    'cuenta_codigo': meta['codigo'],
                    'cuenta_nombre': meta['nombre'],
                    'saldo_anterior': saldo_ant,
                    'lineas': lineas,
                    'total_debitos': total_deb,
                    'total_creditos': total_cred,
                    'saldo_final': saldo_ant + total_deb - total_cred
                })

        elif agrupar == 'tercero':
            sa_rows = conn.execute(f"""
                SELECT 
                    m.tercero_id,
                    t.nombre AS tercero_nombre,
                    COALESCE(SUM(CASE WHEN m.tipo IN ('debito', 'D') THEN m.monto ELSE 0 END), 0) AS total_debitos,
                    COALESCE(SUM(CASE WHEN m.tipo IN ('credito', 'C') THEN m.monto ELSE 0 END), 0) AS total_credits
                FROM movimientos_contables m
                LEFT JOIN comprobantes_contables cc ON cc.id = m.comprobante_id
                LEFT JOIN terceros t ON t.id = m.tercero_id
                WHERE {" AND ".join(where_anterior)}
                GROUP BY m.tercero_id, t.nombre
            """, params_anterior).fetchall()

            saldos_ant_map = {}
            tercero_meta = {}
            for r in sa_rows:
                tid = r['tercero_id']
                saldos_ant_map[tid] = float(r['total_debitos'] - r['total_credits'])
                tercero_meta[tid] = r['tercero_nombre'] or 'Tercero Ocasional'

            movs = conn.execute(f"""
                SELECT 
                    m.id,
                    m.fecha,
                    CASE WHEN m.tipo_documento IS NOT NULL AND m.tipo_documento <> '' AND POSITION('-' IN m.numero_documento) = 0 THEN m.tipo_documento || '-' || m.numero_documento ELSE m.numero_documento END AS numero_comprobante,
                    COALESCE(tdn.nombre, m.tipo_documento) AS tipo_comprobante,
                    m.cuenta_id,
                    p.codigo AS cuenta_codigo,
                    p.nombre AS cuenta_nombre,
                    m.tercero_id,
                    t.nombre AS tercero_nombre,
                    m.concepto,
                    m.descripcion_general,
                    cc.notas AS comprobante_notas,
                    cc.descripcion AS comprobante_descripcion,
                    m.tipo AS tipo_mov,
                    m.monto,
                    COALESCE(cu.codigo, 'MOV-01') AS centro_codigo,
                    COALESCE(cu.nombre, 'Puntos Móviles') AS centro_nombre
                FROM movimientos_contables m
                LEFT JOIN comprobantes_contables cc ON cc.id = m.comprobante_id
                LEFT JOIN tipos_documento_negocio tdn ON tdn.id = m.tipo_documento_id
                LEFT JOIN cuentas_puc p ON p.id = m.cuenta_id
                LEFT JOIN terceros t ON t.id = m.tercero_id
                LEFT JOIN centros_utilidad cu ON cu.id = m.centro_utilidad_id
                WHERE {" AND ".join(where_periodo)}
                ORDER BY COALESCE(t.nombre, 'Tercero Ocasional'), m.fecha, m.numero_documento, m.id
            """, params_periodo).fetchall()

            movs_por_tercero = {}
            for r in movs:
                tid = r['tercero_id']
                if tid not in movs_por_tercero:
                    movs_por_tercero[tid] = []
                movs_por_tercero[tid].append(r)
                if tid not in tercero_meta:
                    tercero_meta[tid] = r['tercero_nombre'] or 'Tercero Ocasional'

            todos_tercero_ids = set(saldos_ant_map.keys()) | set(movs_por_tercero.keys())
            sorted_tids = sorted(todos_tercero_ids, key=lambda x: tercero_meta.get(x, 'Tercero Ocasional'))

            for tid in sorted_tids:
                name = tercero_meta.get(tid, 'Tercero Ocasional')
                saldo_ant = saldos_ant_map.get(tid, 0.0)
                m_list = movs_por_tercero.get(tid, [])

                if saldo_ant == 0.0 and not m_list:
                    continue

                lineas = []
                saldo_acc = saldo_ant
                total_deb = 0.0
                total_cred = 0.0

                for r in m_list:
                    monto = float(r['monto'])
                    es_deb = r['tipo_mov'] in ('debito', 'D')
                    if es_deb:
                        deb_val = monto
                        cred_val = 0.0
                        saldo_acc += deb_val
                        total_deb += deb_val
                    else:
                        deb_val = 0.0
                        cred_val = monto
                        saldo_acc -= cred_val
                        total_cred += cred_val

                    lineas.append({
                        'id': r['id'],
                        'fecha': r['fecha'].strftime('%Y-%m-%d') if r['fecha'] else '',
                        'numero_comprobante': _num_documento_limpio(r['numero_comprobante'], None, {}),
                        'tipo_comprobante': (_nombre_tipo_doc(None, r['tipo_comprobante'], {}, _td_por_cod, _td_por_nom) if r['tipo_comprobante'] else r['tipo_comprobante']),
                        'cuenta_id': r['cuenta_id'],
                        'cuenta_codigo': r['cuenta_codigo'],
                        'cuenta_nombre': r['cuenta_nombre'],
                        'concepto': r['concepto'],
                        'descripcion_general': r['descripcion_general'],
                        'notas': r['comprobante_notas'],
                        'debito': deb_val,
                        'credito': cred_val,
                        'saldo': saldo_acc,
                        'centro_codigo': r['centro_codigo'],
                        'centro_nombre': r['centro_nombre']
                    })

                blocks.append({
                    'title': f"Tercero: {name}",
                    'tercero_id': tid,
                    'tercero_nombre': name,
                    'saldo_anterior': saldo_ant,
                    'lineas': lineas,
                    'total_debitos': total_deb,
                    'total_creditos': total_cred,
                    'saldo_final': saldo_ant + total_deb - total_cred
                })

        return jsonify({'ok': True, 'blocks': blocks})

    except Exception as e:
        try: conn.rollback()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()

# ── API: Balance de Comprobación ──────────────────────────────

@bp.route('/api/contabilidad/<int:negocio_id>/balance-comprobacion', methods=['GET'])
def api_balance_comprobacion(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    desde = request.args.get('desde')
    hasta = request.args.get('hasta')
    centro_utilidad_id = request.args.get('centro_utilidad_id')
    centro_id = None
    if centro_utilidad_id and centro_utilidad_id.strip() not in ('', 'todas', 'todos', 'consolidado'):
        try:
            centro_id = int(centro_utilidad_id)
        except (ValueError, TypeError):
            centro_id = None
    
    # Si no se proveen fechas, usar el mes actual
    if not desde or not hasta:
        today = _date.today()
        desde = today.strftime('%Y-%m-01')
        import calendar
        last_day = calendar.monthrange(today.year, today.month)[1]
        hasta = today.strftime(f'%Y-%m-{last_day:02d}')
        
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        
        # 1. Obtener todas las cuentas del PUC para mapear nombres y jerarquías
        puc_rows = conn.execute("""
            SELECT id, codigo, nombre, nivel, naturaleza, codigo_padre, COALESCE(acepta_movimiento, false) AS acepta_movimiento
            FROM cuentas_puc
            WHERE creada_por_negocio_id IS NULL OR creada_por_negocio_id = %s
        """, (negocio_id,)).fetchall()
        puc_map = {r['codigo']: dict(r) for r in puc_rows}
        
        # Cuentas que tienen al menos un movimiento contable directo registrado en su historia
        cuentas_con_mov_directo = set(
            r[0] for r in conn.execute(
                "SELECT DISTINCT cuenta_id FROM movimientos_contables WHERE negocio_id = %s AND cuenta_id IS NOT NULL",
                (negocio_id,)
            ).fetchall()
        )
        
        # 2. Consultar saldos y movimientos acumulados para cuentas con movimiento
        cond_cu = ""
        params_movs = [desde, desde, desde, hasta, desde, hasta, negocio_id]
        if centro_id:
            cond_cu = " AND m.centro_utilidad_id = %s"
            params_movs.append(centro_id)
        params_movs.append(negocio_id)

        mov_rows = conn.execute(f"""
            SELECT 
                c.id as cuenta_id, 
                c.codigo, 
                c.nombre, 
                c.naturaleza,
                COALESCE(SUM(CASE WHEN m.fecha < %s AND m.tipo IN ('debito', 'D') THEN m.monto ELSE 0 END), 0) AS deb_ant,
                COALESCE(SUM(CASE WHEN m.fecha < %s AND m.tipo IN ('credito', 'C') THEN m.monto ELSE 0 END), 0) AS cred_ant,
                COALESCE(SUM(CASE WHEN m.fecha >= %s AND m.fecha <= %s AND m.tipo IN ('debito', 'D') THEN m.monto ELSE 0 END), 0) AS deb_per,
                COALESCE(SUM(CASE WHEN m.fecha >= %s AND m.fecha <= %s AND m.tipo IN ('credito', 'C') THEN m.monto ELSE 0 END), 0) AS cred_per
            FROM cuentas_puc c
            LEFT JOIN movimientos_contables m ON m.cuenta_id = c.id AND m.negocio_id = %s{cond_cu}
            WHERE c.acepta_movimiento = TRUE 
               OR c.id IN (SELECT DISTINCT cuenta_id FROM movimientos_contables WHERE negocio_id = %s AND cuenta_id IS NOT NULL)
            GROUP BY c.id, c.codigo, c.nombre, c.naturaleza
        """, tuple(params_movs)).fetchall()
        
        # 3. Inicializar el árbol de resultados con las cuentas de nivel 1 y 2
        result_map = {}
        for code, r in puc_map.items():
            if r['nivel'] in (1, 2):
                result_map[code] = {
                    'id': r['id'],
                    'codigo': r['codigo'],
                    'nombre': r['nombre'],
                    'nivel': r['nivel'],
                    'naturaleza': r['naturaleza'],
                    'deb_ant': 0.0,
                    'cred_ant': 0.0,
                    'deb_per': 0.0,
                    'cred_per': 0.0,
                }
                
        # 4. Procesar cuentas con movimientos y acumular hacia arriba
        for r in mov_rows:
            deb_ant = float(r['deb_ant'])
            cred_ant = float(r['cred_ant'])
            deb_per = float(r['deb_per'])
            cred_per = float(r['cred_per'])
            
            # Si no hay movimientos ni saldo, no la agregamos
            if deb_ant == 0.0 and cred_ant == 0.0 and deb_per == 0.0 and cred_per == 0.0:
                continue
                
            code = r['codigo']
            if code in result_map:
                result_map[code]['deb_ant'] += deb_ant
                result_map[code]['cred_ant'] += cred_ant
                result_map[code]['deb_per'] += deb_per
                result_map[code]['cred_per'] += cred_per
            else:
                result_map[code] = {
                    'id': r['cuenta_id'],
                    'codigo': r['codigo'],
                    'nombre': r['nombre'],
                    'nivel': puc_map.get(code, {}).get('nivel', 4),
                    'naturaleza': r['naturaleza'],
                    'deb_ant': deb_ant,
                    'cred_ant': cred_ant,
                    'deb_per': deb_per,
                    'cred_per': cred_per,
                }
            
            # Acumular hacia arriba en los padres
            curr_code = code
            while curr_code:
                parent_info = puc_map.get(curr_code)
                if not parent_info:
                    break
                parent_code = parent_info['codigo_padre']
                if not parent_code:
                    break
                
                # Si el padre no está en result_map, agregarlo
                if parent_code not in result_map:
                    p_info = puc_map.get(parent_code)
                    if p_info:
                        result_map[parent_code] = {
                            'id': p_info['id'],
                            'codigo': p_info['codigo'],
                            'nombre': p_info['nombre'],
                            'nivel': p_info['nivel'],
                            'naturaleza': p_info['naturaleza'],
                            'deb_ant': 0.0,
                            'cred_ant': 0.0,
                            'deb_per': 0.0,
                            'cred_per': 0.0,
                        }
                
                if parent_code in result_map:
                    result_map[parent_code]['deb_ant'] += deb_ant
                    result_map[parent_code]['cred_ant'] += cred_ant
                    result_map[parent_code]['deb_per'] += deb_per
                    result_map[parent_code]['cred_per'] += cred_per
                
                curr_code = parent_code
                
        # 5. Formatear y calcular saldos finales para la respuesta
        cuentas_list = []
        for code, r in result_map.items():
            nat = r['naturaleza']
            deb_ant = r['deb_ant']
            cred_ant = r['cred_ant']
            deb_per = r['deb_per']
            cred_per = r['cred_per']
            
            if nat == 'debito':
                saldo_anterior = deb_ant - cred_ant
                saldo_final = saldo_anterior + deb_per - cred_per
            else:
                saldo_anterior = cred_ant - deb_ant
                saldo_final = saldo_anterior + cred_per - deb_per
                
            cuentas_list.append({
                'id': r['id'],
                'codigo': r['codigo'],
                'nombre': r['nombre'],
                'nivel': r['nivel'],
                'naturaleza': nat,
                'acepta_movimiento': bool(puc_map.get(code, {}).get('acepta_movimiento', False)),
                'codigo_padre': puc_map.get(code, {}).get('codigo_padre'),
                'tiene_mov_directo': (r['id'] in cuentas_con_mov_directo),
                'saldo_anterior': saldo_anterior,
                'debito': deb_per,
                'credito': cred_per,
                'saldo_final': saldo_final
            })
            
        # Ordenar por código contable
        cuentas_list.sort(key=lambda x: x['codigo'])
        
        # Verificar si el periodo correspondiente a "hasta" está cerrado
        target_period = hasta[:7]
        closed_row = conn.execute("""
            SELECT 1 FROM cierres_periodos WHERE negocio_id = %s AND periodo = %s
        """, (negocio_id, target_period)).fetchone()
        
        # Listar todos los periodos cerrados para mostrar en UI
        cierres_rows = conn.execute("""
            SELECT periodo FROM cierres_periodos WHERE negocio_id = %s ORDER BY periodo DESC
        """, (negocio_id,)).fetchall()
        periodos_cerrados = [c['periodo'] for c in cierres_rows]
        
        conn.close()
        return jsonify({
            'ok': True,
            'cuentas': cuentas_list,
            'periodo_cerrado': bool(closed_row),
            'periodos_cerrados': periodos_cerrados
        })
        
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── API: Ejecutar Cierre de Periodo ───────────────────────────

@bp.route('/api/contabilidad/<int:negocio_id>/cierre-periodo', methods=['POST'])
def api_cierre_periodo(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    periodo = data.get('periodo')
    if not periodo or not re.match(r'^\d{4}-\d{2}$', periodo):
        return jsonify({'ok': False, 'error': 'Periodo inválido o no especificado'}), 400
        
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        
        # 1. Validar que el periodo no esté ya cerrado
        already_closed = conn.execute("""
            SELECT 1 FROM cierres_periodos WHERE negocio_id = %s AND periodo = %s
        """, (negocio_id, periodo)).fetchone()
        if already_closed:
            conn.close()
            return jsonify({'ok': False, 'error': f"El periodo {periodo} ya se encuentra cerrado."}), 400
            
        # 2. Validar orden cronológico de los cierres
        earliest_row = conn.execute("""
            SELECT MIN(fecha) as first_date FROM movimientos_contables WHERE negocio_id = %s
        """, (negocio_id,)).fetchone()
        
        if earliest_row and earliest_row['first_date']:
            first_date = earliest_row['first_date']
            target_yr, target_mo = map(int, periodo.split('-'))
            curr_yr = first_date.year
            curr_mo = first_date.month
            
            months_to_check = []
            while (curr_yr < target_yr) or (curr_yr == target_yr and curr_mo < target_mo):
                months_to_check.append(f"{curr_yr:04d}-{curr_mo:02d}")
                if curr_mo == 12:
                    curr_mo = 1
                    curr_yr += 1
                else:
                    curr_mo += 1
                    
            if months_to_check:
                placeholders = ', '.join(['%s'] * len(months_to_check))
                closed_rows = conn.execute(f"""
                    SELECT periodo FROM cierres_periodos
                    WHERE negocio_id = %s AND periodo IN ({placeholders})
                """, [negocio_id] + months_to_check).fetchall()
                closed_set = {r['periodo'] for r in closed_rows}
                missing = [m for m in months_to_check if m not in closed_set]
                if missing:
                    conn.close()
                    return jsonify({
                        'ok': False,
                        'error': f"No se puede cerrar {periodo} sin haber cerrado los periodos anteriores: {', '.join(missing)}"
                    }), 400
                    
        # 3. Buscar o crear el tipo de documento para cierres
        td = conn.execute("""
            SELECT id, codigo, consecutivo, numero_inicio FROM tipos_documento_negocio
            WHERE negocio_id = %s AND tipo_movimiento = 'cierre' LIMIT 1
        """, (negocio_id,)).fetchone()
        
        if not td:
            td = conn.execute("""
                INSERT INTO tipos_documento_negocio 
                    (negocio_id, codigo, nombre, consecutivo, numero_inicio, tipo_movimiento, es_interno)
                VALUES (%s, 'CI', 'Cierre Contable', 0, 1, 'cierre', TRUE)
                RETURNING id, codigo, consecutivo, numero_inicio
            """, (negocio_id,)).fetchone()
            
        # 4. Obtener la cuenta de resultados parametrizada
        param = conn.execute("""
            SELECT id FROM parametros_contables_negocio
            WHERE negocio_id = %s AND tipo_doc_id = %s LIMIT 1
        """, (negocio_id, td['id'])).fetchone()
        
        if not param:
            param = conn.execute("""
                INSERT INTO parametros_contables_negocio (negocio_id, tipo_doc_id, descripcion_asiento)
                VALUES (%s, %s, 'Asiento de cierre contable') RETURNING id
            """, (negocio_id, td['id'])).fetchone()
            
        linea_dest = conn.execute("""
            SELECT l.cuenta_puc_id, c.codigo as cuenta_codigo 
            FROM parametros_lineas_contables l
            JOIN modulo_variables_contables v ON v.id = l.variable_id
            JOIN cuentas_puc c ON c.id = l.cuenta_puc_id
            WHERE l.parametro_id = %s AND v.modulo = 'CIERRE' AND v.codigo = 'RESULTADO_PERIODO'
            LIMIT 1
        """, (param['id'],)).fetchone()
        
        if not linea_dest:
            conn.close()
            return jsonify({
                'ok': False,
                'error': "Debes configurar la cuenta de patrimonio para la variable 'RESULTADO_PERIODO' en la pestaña de Parametrización para el documento de cierre (CI)."
            }), 400
            
        # 5. Calcular saldos finales de las cuentas 4, 5, 6 y 7
        import calendar
        yr, mo = map(int, periodo.split('-'))
        last_day = calendar.monthrange(yr, mo)[1]
        fecha_fin = f"{periodo}-{last_day:02d}"
        
        saldos_rows = conn.execute("""
            SELECT 
                c.id as cuenta_id, 
                c.codigo, 
                c.naturaleza,
                COALESCE(SUM(CASE WHEN m.tipo IN ('debito', 'D') THEN m.monto ELSE 0 END), 0) AS deb_total,
                COALESCE(SUM(CASE WHEN m.tipo IN ('credito', 'C') THEN m.monto ELSE 0 END), 0) AS cred_total
            FROM cuentas_puc c
            JOIN movimientos_contables m ON m.cuenta_id = c.id AND m.negocio_id = %s
            WHERE (c.codigo LIKE '4%' OR c.codigo LIKE '5%' OR c.codigo LIKE '6%' OR c.codigo LIKE '7%')
              AND m.fecha <= %s
            GROUP BY c.id, c.codigo, c.naturaleza
        """, (negocio_id, fecha_fin)).fetchall()
        
        # 6. Generar líneas de cierre para cuentas con saldo
        lineas_cierre = []
        total_debitos_cierre = 0.0
        total_creditos_cierre = 0.0
        
        for r in saldos_rows:
            deb = float(r['deb_total'])
            cred = float(r['cred_total'])
            
            if r['naturaleza'] == 'debito':
                balance = deb - cred
            else:
                balance = cred - deb
                
            if balance == 0.0:
                continue
                
            # Si tiene saldo débito, se acredita. Si tiene saldo crédito, se debita
            if r['naturaleza'] == 'debito':
                tipo_mov_cierre = 'credito'
                total_creditos_cierre += balance
            else:
                tipo_mov_cierre = 'debito'
                total_debitos_cierre += balance
                
            lineas_cierre.append({
                'cuenta_id': r['cuenta_id'],
                'cuenta_codigo': r['codigo'],
                'tipo': tipo_mov_cierre,
                'monto': balance
            })
            
        if not lineas_cierre:
            conn.close()
            return jsonify({'ok': False, 'error': f"No existen saldos para cerrar en el periodo {periodo}."}), 400
            
        # 7. Agregar línea balanceadora a la cuenta de resultados
        diff = total_creditos_cierre - total_debitos_cierre
        if diff > 0:
            # Requiere un débito para balancear
            lineas_cierre.append({
                'cuenta_id': linea_dest['cuenta_puc_id'],
                'cuenta_codigo': linea_dest['cuenta_codigo'],
                'tipo': 'debito',
                'monto': diff
            })
            total_debitos_cierre += diff
        elif diff < 0:
            # Requiere un crédito para balancear
            lineas_cierre.append({
                'cuenta_id': linea_dest['cuenta_puc_id'],
                'cuenta_codigo': linea_dest['cuenta_codigo'],
                'tipo': 'credito',
                'monto': -diff
            })
            total_creditos_cierre += -diff
            
        # 8. Guardar comprobante y movimientos contables
        num_doc = max((td['consecutivo'] or 0) + 1, (td['numero_inicio'] or 1))
        numero = f"{td['codigo']}-{num_doc}"
        
        conn.execute("""
            UPDATE tipos_documento_negocio SET consecutivo=%s WHERE id=%s
        """, (num_doc, td['id']))
        
        comp_id = conn.execute("SELECT nextval('seq_comprobante_id')").fetchone()[0]
              
        for l in lineas_cierre:
            conn.execute("""
                INSERT INTO movimientos_contables
                    (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por,
                     tipo_documento_id, numero_documento, fecha, tipo_documento, origen_tipo, origen_id, descripcion_general)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (negocio_id, comp_id, l['cuenta_id'], l['cuenta_codigo'],
                  f"Cierre de periodo {periodo}", l['tipo'], l['monto'], session['usuario_id'],
                  td['id'], str(num_doc), fecha_fin, td['codigo'], 'cierre', periodo, f"Cierre contable resultados periodo {periodo}"))
                  
        # Registrar en la tabla cierres_periodos
        conn.execute("""
            INSERT INTO cierres_periodos (negocio_id, periodo, comprobante_id)
            VALUES (%s, %s, %s)
        """, (negocio_id, periodo, comp_id))
        
        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'comprobante_id': comp_id, 'periodo': periodo})
        
    except Exception as e:
        try: conn.rollback(); conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── API: Reporte de Saldos por Documento ───────────────────────

@bp.route('/api/saldos/<int:negocio_id>/reporte', methods=['GET'])
def api_saldos_reporte(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    
    tercero_id = request.args.get('tercero_id')
    cuenta_id = request.args.get('cuenta_id')
    
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tipos_doc_saldos(conn, negocio_id)
        
        query = """
            SELECT 
                s.id,
                s.tercero_id,
                t.nombre AS tercero_nombre,
                s.cuenta_id,
                c.codigo AS cuenta_codigo,
                c.nombre AS cuenta_nombre,
                c.naturaleza AS cuenta_naturaleza,
                s.tipo_documento_id,
                COALESCE(td.nombre, s.tipo_documento) AS tipo_documento_nombre,
                td.codigo AS td_codigo,
                s.tipo_documento AS td_crudo,
                s.numero_documento,
                s.monto_original,
                s.saldo,
                s.fecha_hora
            FROM saldo_por_documentos s
            JOIN terceros t ON t.id = s.tercero_id
            JOIN cuentas_puc c ON c.id = s.cuenta_id
            LEFT JOIN tipos_documento_negocio td ON td.id = s.tipo_documento_id
            WHERE s.negocio_id = %s AND s.saldo > 0
        """
        params = [negocio_id]
        
        if tercero_id:
            query += " AND s.tercero_id = %s"
            params.append(int(tercero_id))
        if cuenta_id:
            query += " AND s.cuenta_id = %s"
            params.append(int(cuenta_id))
            
        query += " ORDER BY s.fecha_hora DESC"

        rows = conn.execute(query, tuple(params)).fetchall()
        from .inventarios import _num_documento_limpio, _nombre_tipo_doc
        _td_rows = conn.execute("SELECT id, codigo, nombre FROM tipos_documento_negocio WHERE negocio_id = %s", (negocio_id,)).fetchall()
        _td_nom = {r['id']: r['nombre'] for r in _td_rows}
        _td_por_cod = {str(r['codigo']).lower(): r['nombre'] for r in _td_rows if r['codigo']}
        _td_por_nom = {str(r['nombre']).lower(): r['nombre'] for r in _td_rows if r['nombre']}
        _saldos = []
        for r in rows:
            d = dict(r)
            _cm = {d.get('tipo_documento_id'): d.get('td_codigo')} if d.get('tipo_documento_id') else {}
            d['tipo_documento_nombre'] = _nombre_tipo_doc(d.get('tipo_documento_id'), d.get('td_crudo') or d.get('tipo_documento_nombre'), _td_nom, _td_por_cod, _td_por_nom, por_defecto=d.get('tipo_documento_nombre'))
            d['numero_documento'] = _num_documento_limpio(d.get('numero_documento'), d.get('tipo_documento_id'), _cm)
            _saldos.append(d)
        conn.close()
        
        return jsonify({
            'ok': True,
            'saldos': _saldos
        })
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── API: Saldar Documentos a Cero (Ajuste / Castigo) ──────────

@bp.route('/api/saldos/<int:negocio_id>/saldar-cero', methods=['POST'])
def api_saldos_saldar_cero(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    ids = data.get('ids')
    motivo = data.get('motivo', '').strip()
    if not ids or not isinstance(ids, list):
        return jsonify({'ok': False, 'error': 'Lista de IDs requerida'}), 400
    if not motivo:
        return jsonify({'ok': False, 'error': 'El motivo del saldado es requerido'}), 400
    
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        for sid in ids:
            conn.execute("""
                UPDATE saldo_por_documentos
                SET saldo = 0.0, notas = %s, updated_at = NOW()
                WHERE id = %s AND negocio_id = %s
            """, (motivo, int(sid), negocio_id))
        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'mensaje': 'Documentos saldados a cero con éxito'})
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── API: Detalle de Ítems de un Documento de Saldo ────────────

@bp.route('/api/saldos/<int:negocio_id>/documento-detalle', methods=['GET'])
def api_saldos_documento_detalle(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    
    tipo_documento_id = request.args.get('tipo_documento_id')
    numero_documento = request.args.get('numero_documento', '').strip()
    cuenta_naturaleza = request.args.get('cuenta_naturaleza', '').strip()
    
    if not tipo_documento_id or not numero_documento:
        return jsonify({'ok': False, 'error': 'tipo_documento_id y numero_documento requeridos'}), 400
        
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        tipo_documento_id = int(tipo_documento_id)
        
        td = conn.execute("SELECT codigo, nombre FROM tipos_documento_negocio WHERE id = %s", (tipo_documento_id,)).fetchone()
        
        items = []
        
        if cuenta_naturaleza == 'debito':
            # Cobrar / Receivables: Buscar primero en pedidos
            doc_codes = [numero_documento.lower()]
            if td:
                doc_codes.extend([
                    f"{td['codigo'].lower()}-{numero_documento.lower()}",
                    f"{td['nombre'].lower()}-{numero_documento.lower()}"
                ])
            
            pedido_row = conn.execute("""
                SELECT id FROM pedidos
                WHERE negocio_id = %s AND (
                    LOWER(numero_documento) IN %s
                    OR (numero_documento IS NOT NULL AND LOWER(numero_documento) IN %s)
                )
                LIMIT 1
            """, (negocio_id, tuple(doc_codes), tuple(doc_codes))).fetchone()
            
            if pedido_row:
                p_items = conn.execute("""
                    SELECT nombre_producto, cantidad, precio_unitario, (cantidad * precio_unitario) AS valor_total
                    FROM pedido_items
                    WHERE pedido_id = %s
                """, (pedido_row['id'],)).fetchall()
                items = [dict(pi) for pi in p_items]
                
        if not items:
            # Pagar / Payables (o fallback de cobrar): Buscar en movimientos_inventario
            num_variants = [numero_documento.lower()]
            if '-' in numero_documento:
                parts = numero_documento.split('-')
                num_variants.extend([p.strip().lower() for p in parts])
            
            rows_inv = conn.execute("""
                SELECT nombre_producto, cantidad, valor_unitario, valor_total, tipo AS motivo
                FROM movimientos_inventario
                WHERE negocio_id = %s AND tipo_documento_id = %s AND LOWER(documento_numero) IN %s
            """, (negocio_id, tipo_documento_id, tuple(num_variants))).fetchall()
            items = [dict(r) for r in rows_inv]
            
        conn.close()
        return jsonify({
            'ok': True,
            'items': items
        })
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


        return jsonify({'ok': False, 'error': str(e)}), 500


# ── API: Preparar Transacción de Cobro/Pago ───────────────────

def _metodos_saldos(conn, negocio_id, tipo_mov):
    """Metodos de pago para liquidar saldos/tesoreria SEGUN LA MATRIZ (2026-12-05).
    Fuente: parametros_metodos_pago_negocio (pantalla madre: Matriz de
    Disponibilidad y Activacion por Modulo). Solo lista metodos con
    activo_saldos=TRUE y cuenta de saldos mapeada para el movimiento.
    Incluye personalizados (no necesitan estar en el catalogo general);
    el catalogo solo aporta nombre de respaldo. La cuenta es obligatoria
    porque ambos procesar (saldos y tesoreria) devuelven 400 sin ella.
    """
    col = 'cuenta_recaudo_saldos_id' if tipo_mov == 'cobro' else 'cuenta_pago_saldos_id'
    rows = conn.execute("""
        SELECT pm.metodo_codigo AS codigo,
               COALESCE(NULLIF(TRIM(pm.nombre), ''), c.nombre,
                        INITCAP(REPLACE(pm.metodo_codigo, '_', ' '))) AS nombre,
               pm.{col} AS cuenta_id,
               cp.codigo AS cuenta_codigo, cp.nombre AS cuenta_nombre
        FROM parametros_metodos_pago_negocio pm
        LEFT JOIN metodos_pago_catalogo c ON c.codigo = pm.metodo_codigo
        LEFT JOIN cuentas_puc cp ON cp.id = pm.{col}
        WHERE pm.negocio_id = %s
          AND COALESCE(pm.activo, TRUE) = TRUE
          AND COALESCE(pm.activo_saldos, FALSE) = TRUE
          AND pm.{col} IS NOT NULL
        ORDER BY pm.orden ASC, pm.id ASC
    """.replace('{col}', col), (negocio_id,)).fetchall()
    return [{'codigo': r['codigo'], 'nombre': r['nombre'], 'cuenta_id': r['cuenta_id'],
             'cuenta_codigo': r['cuenta_codigo'], 'cuenta_nombre': r['cuenta_nombre']}
            for r in rows]


@bp.route('/api/saldos/<int:negocio_id>/preparar', methods=['GET'])
def api_saldos_preparar(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    
    tipo_movimiento = request.args.get('tipo', '').strip()
    if tipo_movimiento not in ('cobro', 'pago'):
        return jsonify({'ok': False, 'error': "Parámetro 'tipo' debe ser 'cobro' o 'pago'"}), 400
        
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tipos_doc_saldos(conn, negocio_id)
        
        # 1. Metodos de pago segun la matriz (ver _metodos_saldos)
        metodos = _metodos_saldos(conn, negocio_id, tipo_movimiento)
        
        # 2. Buscar Tipo Documento Activo
        doc_row = conn.execute("""
            SELECT id, nombre, codigo, COALESCE(consecutivo, 0) AS consecutivo, numero_inicio
            FROM tipos_documento_negocio
            WHERE negocio_id = %s AND tipo_movimiento = %s AND activo = TRUE
            ORDER BY predeterminado DESC, id ASC
            LIMIT 1
        """, (negocio_id, tipo_movimiento)).fetchone()
        
        doc_info = None
        if doc_row:
            next_num = max((doc_row['consecutivo'] or 0) + 1, (doc_row['numero_inicio'] or 1))
            doc_info = {
                'id': doc_row['id'],
                'nombre': doc_row['nombre'],
                'codigo': doc_row['codigo'],
                'siguiente_numero': next_num
            }
            
        conn.close()
        return jsonify({
            'ok': True,
            'metodos': metodos,
            'documento': doc_info
        })
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── API: Procesar Asentamiento de Recaudo/Egreso ─────────────

@bp.route('/api/saldos/<int:negocio_id>/procesar', methods=['POST'])
def api_saldos_procesar(negocio_id):
    usuario_id = session.get('usuario_id')
    if not usuario_id:
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
        
    data = request.get_json() or {}
    tercero_id = data.get('tercero_id')
    metodo_pago = data.get('metodo_pago') # string code e.g. 'efectivo'
    tipo_movimiento = data.get('tipo_movimiento') # 'cobro' or 'pago'
    tipo_documento_id = data.get('tipo_documento_id')
    abonos = data.get('abonos', []) # list of dicts: [{'id': X, 'monto': Y}]
    
    if not tercero_id or not metodo_pago or not tipo_movimiento or not tipo_documento_id or not abonos:
        return jsonify({'ok': False, 'error': 'Todos los campos (tercero_id, metodo_pago, tipo_movimiento, tipo_documento_id, abonos) son obligatorios'}), 400
        
    if tipo_movimiento not in ('cobro', 'pago'):
        return jsonify({'ok': False, 'error': "tipo_movimiento inválido. Debe ser 'cobro' o 'pago'"}), 400
        
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        # Buscar cuenta de contrapartida según el método de pago seleccionado
        mapping = conn.execute("""
            SELECT pm.cuenta_recaudo_saldos_id, pm.cuenta_pago_saldos_id,
                   cr.codigo AS recaudo_codigo, cr.nombre AS recaudo_nombre,
                   cp.codigo AS pago_codigo, cp.nombre AS pago_nombre
            FROM parametros_metodos_pago_negocio pm
            LEFT JOIN cuentas_puc cr ON cr.id = pm.cuenta_recaudo_saldos_id
            LEFT JOIN cuentas_puc cp ON cp.id = pm.cuenta_pago_saldos_id
            WHERE pm.negocio_id = %s AND pm.metodo_codigo = %s
        """, (negocio_id, metodo_pago)).fetchone()
        
        if not mapping:
            return jsonify({'ok': False, 'error': f"El método de pago '{metodo_pago}' no está configurado para este negocio en Métodos de Pago"}), 400
            
        if tipo_movimiento == 'cobro':
            cuenta_financiera_id = mapping['cuenta_recaudo_saldos_id']
            fin_puc_codigo = mapping['recaudo_codigo']
            fin_puc_nombre = mapping['recaudo_nombre']
        else:
            cuenta_financiera_id = mapping['cuenta_pago_saldos_id']
            fin_puc_codigo = mapping['pago_codigo']
            fin_puc_nombre = mapping['pago_nombre']
            
        if not cuenta_financiera_id:
            return jsonify({'ok': False, 'error': f"El método de pago '{metodo_pago}' no tiene una cuenta de {'recaudo' if tipo_movimiento == 'cobro' else 'pago'} de saldos configurada en contabilidad"}), 400
            
        # Verificar tercero
        tercero = conn.execute("SELECT nombre FROM terceros WHERE id = %s", (tercero_id,)).fetchone()
        if not tercero:
            return jsonify({'ok': False, 'error': 'El tercero seleccionado no existe'}), 400
            
        # Bloquear y actualizar consecutivo atómico del tipo de documento
        td_row = conn.execute("""
            SELECT codigo, nombre, consecutivo, numero_inicio
            FROM tipos_documento_negocio
            WHERE id = %s AND negocio_id = %s AND activo = TRUE
            FOR UPDATE
        """, (tipo_documento_id, negocio_id)).fetchone()
        if not td_row:
            return jsonify({'ok': False, 'error': 'El tipo de documento seleccionado no existe o no está activo'}), 400
            
        next_consecutivo = max((td_row['consecutivo'] or 0) + 1, (td_row['numero_inicio'] or 1))
        documento_numero = str(next_consecutivo)
        
        conn.execute("""
            UPDATE tipos_documento_negocio
            SET consecutivo = %s
            WHERE id = %s
        """, (next_consecutivo, tipo_documento_id))
        
        total_monto = 0.0
        movs_to_create = []
        
        for ab in abonos:
            ab_id = ab.get('id')
            ab_monto = float(ab.get('monto', 0.0))
            if ab_monto <= 0:
                continue
                
            s_row = conn.execute("""
                SELECT s.id, s.saldo, s.cuenta_id, c.codigo AS cuenta_codigo, c.nombre AS cuenta_nombre, 
                       td.nombre AS tipo_documento_nombre, s.numero_documento
                FROM saldo_por_documentos s
                JOIN cuentas_puc c ON c.id = s.cuenta_id
                JOIN tipos_documento_negocio td ON td.id = s.tipo_documento_id
                WHERE s.id = %s AND s.negocio_id = %s AND s.tercero_id = %s
                FOR UPDATE
            """, (ab_id, negocio_id, tercero_id)).fetchone()
            
            if not s_row:
                conn.rollback()
                return jsonify({'ok': False, 'error': f'El saldo con ID {ab_id} no pertenece a este negocio/tercero'}), 400
                
            saldo_pendiente = float(s_row['saldo'])
            if ab_monto > saldo_pendiente:
                conn.rollback()
                return jsonify({'ok': False, 'error': f"El abono de {ab_monto} supera el saldo de {saldo_pendiente} para {s_row['tipo_documento_nombre']} No. {s_row['numero_documento']}"}), 400
                
            nuevo_saldo = saldo_pendiente - ab_monto
            conn.execute("""
                UPDATE saldo_por_documentos
                SET saldo = %s, updated_at = NOW()
                WHERE id = %s
            """, (nuevo_saldo, ab_id))
            
            total_monto += ab_monto
            
            movs_to_create.append({
                'cuenta_id': s_row['cuenta_id'],
                'cuenta_codigo': s_row['cuenta_codigo'],
                'concepto': f"Abono a {s_row['tipo_documento_nombre']} No. {s_row['numero_documento']}",
                'tipo': 'credito' if tipo_movimiento == 'cobro' else 'debito',
                'monto': ab_monto,
                'origen_tipo': 'saldo_documento',
                'origen_id': str(s_row['id'])
            })
            
        if total_monto <= 0:
            conn.rollback()
            return jsonify({'ok': False, 'error': 'El monto total a procesar debe ser mayor a cero'}), 400
            
        movs_to_create.append({
            'cuenta_id': cuenta_financiera_id,
            'cuenta_codigo': fin_puc_codigo,
            'concepto': fin_puc_nombre,
            'tipo': 'debito' if tipo_movimiento == 'cobro' else 'credito',
            'monto': total_monto,
            'origen_tipo': 'saldo_documento_pago',
            'origen_id': str(cuenta_financiera_id)
        })
        
        comp_id = conn.execute("SELECT nextval('comprobantes_contables_id_seq')").fetchone()[0]
        desc_voucher = f"{'Recaudo' if tipo_movimiento == 'cobro' else 'Egreso'} - {tercero['nombre']}"
        
        conn.execute("""
            INSERT INTO comprobantes_contables
            (id, negocio_id, tipo, fecha, descripcion, total_debitos, total_creditos, registrado_por)
            VALUES (%s, %s, %s, CURRENT_DATE, %s, %s, %s, %s)
        """, (comp_id, negocio_id, td_row['codigo'], desc_voucher, total_monto, total_monto, usuario_id))
        
        for m in movs_to_create:
            conn.execute("""
                INSERT INTO movimientos_contables
                (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
                 tipo_documento_id, numero_documento, fecha, tipo_documento, origen_tipo, origen_id, descripcion_general)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, CURRENT_DATE, %s, %s, %s, %s)
            """, (negocio_id, comp_id, m['cuenta_id'], m['cuenta_codigo'], m['concepto'], m['tipo'], m['monto'],
                  usuario_id, tercero_id, tipo_documento_id, documento_numero, td_row['codigo'], m['origen_tipo'], m['origen_id'], desc_voucher))
                  
        conn.commit()
        conn.close()
        return jsonify({
            'ok': True,
            'mensaje': f"{'Recaudo' if tipo_movimiento == 'cobro' else 'Egreso'} procesado con éxito como {td_row['nombre']} No. {documento_numero}",
            'tipo_documento': str(td_row['codigo']),
            'tipo_documento_nombre': str(td_row['nombre']),
            'numero_documento': str(documento_numero)
        })
    except Exception as e:
        conn.rollback()
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── API: Tesorería - Búsqueda Unificada de Pasivos y Acreedores ─────────

@bp.route('/api/tesoreria/<int:negocio_id>/buscar', methods=['GET'])
def api_tesoreria_buscar(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    
    q = (request.args.get('q') or '').strip()
    if len(q) < 2:
        return jsonify({'ok': True, 'resultados': []})
        
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        like_q = f"%{q}%"
        
        # 1. Terceros con saldos en documentos O en cuentas de pasivo
        rows_terceros = conn.execute("""
            WITH saldos_docs AS (
                SELECT tercero_id, SUM(saldo) as saldo_docs, COUNT(*) as cant_docs
                FROM saldo_por_documentos
                WHERE negocio_id = %s AND saldo > 0
                GROUP BY tercero_id
            ),
            saldos_cuentas AS (
                SELECT m.tercero_id, 
                       SUM(CASE WHEN m.tipo IN ('credito','C') THEN m.monto ELSE -m.monto END) as saldo_cuentas
                FROM movimientos_contables m
                JOIN cuentas_puc c ON c.id = m.cuenta_id
                WHERE m.negocio_id = %s 
                  AND c.codigo LIKE '2%%' 
                  AND (c.maneja_documentos IS NOT TRUE)
                  AND m.tercero_id IS NOT NULL
                GROUP BY m.tercero_id
                HAVING SUM(CASE WHEN m.tipo IN ('credito','C') THEN m.monto ELSE -m.monto END) > 0.01
            ),
            docs_nodocs AS (
                SELECT s.tercero_id, SUM(s.saldo) as saldo_docs_nodocs
                FROM saldo_por_documentos s
                JOIN cuentas_puc c ON c.id = s.cuenta_id
                WHERE s.negocio_id = %s AND s.saldo > 0
                  AND (c.maneja_documentos IS NOT TRUE)
                GROUP BY s.tercero_id
            )
            SELECT 
                t.id, t.nombre, 'tercero' as tipo,
                COALESCE(sd.saldo_docs, 0) as saldo_docs,
                COALESCE(sd.cant_docs, 0) as cant_docs,
                GREATEST(COALESCE(sc.saldo_cuentas, 0) - COALESCE(sdn.saldo_docs_nodocs, 0), 0) as saldo_cuentas,
                GREATEST(COALESCE(sc.saldo_cuentas, 0) - COALESCE(sdn.saldo_docs_nodocs, 0), 0) as saldo_remanente,
                (COALESCE(sd.saldo_docs, 0) + GREATEST(COALESCE(sc.saldo_cuentas, 0) - COALESCE(sdn.saldo_docs_nodocs, 0), 0)) as saldo_total
            FROM terceros t
            LEFT JOIN saldos_docs sd ON sd.tercero_id = t.id
            LEFT JOIN saldos_cuentas sc ON sc.tercero_id = t.id
            LEFT JOIN docs_nodocs sdn ON sdn.tercero_id = t.id
            WHERE (sd.saldo_docs > 0 OR sc.saldo_cuentas > 0)
              AND t.nombre ILIKE %s
            ORDER BY saldo_total DESC
            LIMIT 10
        """, (negocio_id, negocio_id, negocio_id, like_q)).fetchall()
        
        # 2. Cuentas PUC de Pasivo (Clase 2) que tengan saldo en libros O en documentos
        rows_cuentas = conn.execute("""
            WITH saldos_docs_cta AS (
                SELECT cuenta_id, SUM(saldo) as saldo_docs, COUNT(*) as cant_docs
                FROM saldo_por_documentos
                WHERE negocio_id = %s AND saldo > 0
                GROUP BY cuenta_id
            ),
            saldos_libros_cta AS (
                SELECT m.cuenta_id,
                       SUM(CASE WHEN m.tipo IN ('credito','C') THEN m.monto ELSE -m.monto END) as saldo_libros
                FROM movimientos_contables m
                JOIN cuentas_puc c ON c.id = m.cuenta_id
                WHERE m.negocio_id = %s AND c.codigo LIKE '2%%'
                GROUP BY m.cuenta_id
            )
            SELECT 
                c.id, c.codigo, c.nombre, c.maneja_documentos, c.maneja_terceros, 'cuenta' as tipo,
                COALESCE(sdc.saldo_docs, 0) as saldo_docs,
                COALESCE(sdc.cant_docs, 0) as cant_docs,
                COALESCE(slc.saldo_libros, 0) as saldo_libros,
                GREATEST(COALESCE(sdc.saldo_docs, 0), COALESCE(slc.saldo_libros, 0)) as saldo_total
            FROM cuentas_puc c
            LEFT JOIN saldos_docs_cta sdc ON sdc.cuenta_id = c.id
            LEFT JOIN saldos_libros_cta slc ON slc.cuenta_id = c.id
            WHERE c.codigo LIKE '2%%'
              AND (COALESCE(sdc.saldo_docs, 0) > 0.01 OR COALESCE(slc.saldo_libros, 0) > 0.01)
              AND (c.nombre ILIKE %s OR c.codigo ILIKE %s)
            ORDER BY saldo_total DESC
            LIMIT 10
        """, (negocio_id, negocio_id, like_q, like_q)).fetchall()
        
        conn.close()
        
        resultados = []
        for r in rows_terceros:
            s_docs = float(r['saldo_docs'])
            c_docs = int(r['cant_docs'])
            s_cuen = float(r['saldo_cuentas'])
            sub = f"{c_docs} facturas (${s_docs:,.2f}) + directo (${s_cuen:,.2f})" if c_docs > 0 and s_cuen > 0 else (f"{c_docs} facturas por pagar" if c_docs > 0 else "Cuentas por pagar directas")
            resultados.append({
                'tipo': 'tercero',
                'id': r['id'],
                'nombre': r['nombre'],
                'saldo_total': float(r['saldo_total']),
                'saldo_docs': s_docs,
                'cant_docs': c_docs,
                'saldo_cuentas': s_cuen,
                'subtitulo': sub
            })
            
        for r in rows_cuentas:
            s_tot = float(r['saldo_total'])
            s_docs = float(r['saldo_docs'])
            s_lib = float(r['saldo_libros'])
            c_docs = int(r['cant_docs'])
            m_docs = bool(r['maneja_documentos'])
            
            if m_docs and s_docs > 0 and abs(s_lib - s_docs) < 0.01:
                sub = f"Cuenta PUC {r['codigo']} ({c_docs} facturas por pagar)"
            elif m_docs and s_docs == 0 and s_lib > 0:
                sub = f"Cuenta PUC {r['codigo']} ⚠️ Saldo en libros sin facturas asociadas"
            elif m_docs and s_docs > 0 and s_lib > s_docs:
                sub = f"Cuenta PUC {r['codigo']} ({c_docs} facturas + ${s_lib - s_docs:,.2f} histórico)"
            else:
                sub = f"Cuenta PUC {r['codigo']}" + (" (Con desglose por terceros)" if r['maneja_terceros'] else " (Saldo directo)")
                
            resultados.append({
                'tipo': 'cuenta',
                'id': r['id'],
                'codigo': r['codigo'],
                'nombre': r['nombre'],
                'saldo_total': s_tot,
                'saldo_docs': s_docs,
                'saldo_libros': s_lib,
                'cant_docs': c_docs,
                'maneja_documentos': m_docs,
                'maneja_terceros': bool(r['maneja_terceros']),
                'subtitulo': sub
            })
            
        return jsonify({'ok': True, 'resultados': resultados})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── API: Tesorería - Detalle del Árbol de Pasivos ─────────────────────────

@bp.route('/api/tesoreria/<int:negocio_id>/detalle', methods=['GET'])
def api_tesoreria_detalle(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
        
    tipo = request.args.get('tipo', '').strip()
    origen_id = request.args.get('id', type=int)
    
    if not tipo or not origen_id:
        return jsonify({'ok': False, 'error': 'Parámetros tipo e id son obligatorios'}), 400
        
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        
        documentos = []
        cuentas_sin_doc = []
        terceros_sub = []
        total_pasivo = 0.0
        ente_info = {}
        
        if tipo == 'tercero':
            t_row = conn.execute("SELECT id, nombre, telefono, direccion FROM terceros WHERE id = %s", (origen_id,)).fetchone()
            if not t_row:
                conn.close()
                return jsonify({'ok': False, 'error': 'Tercero no encontrado'}), 404
            ente_info = dict(t_row)
            ente_info['tipo'] = 'tercero'
            
            # 1. Facturas y documentos en saldo_por_documentos
            docs_rows = conn.execute("""
                SELECT s.id, td.nombre as tipo_doc_nombre, s.numero_documento, 
                       s.monto_original, s.saldo, s.fecha_hora,
                       c.id as cuenta_id, c.codigo as cuenta_codigo, c.nombre as cuenta_nombre,
                       s.tercero_id as doc_tercero_id, t.nombre as tercero_nombre,
                       s.tipo_documento_id as td_id
                FROM saldo_por_documentos s
                JOIN cuentas_puc c ON c.id = s.cuenta_id
                JOIN tipos_documento_negocio td ON td.id = s.tipo_documento_id
                LEFT JOIN terceros t ON t.id = s.tercero_id
                WHERE s.negocio_id = %s AND s.tercero_id = %s AND s.saldo > 0
                ORDER BY s.fecha_hora ASC
            """, (negocio_id, origen_id)).fetchall()
            
            docs_por_cuenta = {}
            for d in docs_rows:
                s_val = float(d['saldo'])
                total_pasivo += s_val
                docs_por_cuenta[d['cuenta_id']] = docs_por_cuenta.get(d['cuenta_id'], 0.0) + s_val
                documentos.append({
                    'id': d['id'],
                    'tipo_doc_nombre': d['tipo_doc_nombre'],
                    'numero_documento': d['numero_documento'],
                    'monto_original': float(d['monto_original']),
                    'saldo': s_val,
                    'fecha': str(d['fecha_hora'])[:10] if d['fecha_hora'] else '',
                    'cuenta_id': d['cuenta_id'],
                    'cuenta_codigo': d['cuenta_codigo'],
                    'cuenta_nombre': d['cuenta_nombre'],
                    'tercero_id': d['doc_tercero_id'],
                    'tercero_nombre': d['tercero_nombre'] or 'Sin Tercero Asignado',
                    'tipo_documento_id': d['td_id']
                })
                
            # 2. Cuentas directas de pasivo en movimientos_contables para este tercero
            csd_rows = conn.execute("""
                SELECT c.id as cuenta_id, c.codigo as cuenta_codigo, c.nombre as cuenta_nombre, c.maneja_documentos,
                       SUM(CASE WHEN m.tipo IN ('credito','C') THEN m.monto ELSE -m.monto END) as saldo_libros
                FROM movimientos_contables m
                JOIN cuentas_puc c ON c.id = m.cuenta_id
                WHERE m.negocio_id = %s AND m.tercero_id = %s
                  AND c.codigo LIKE '2%%'
                GROUP BY c.id, c.codigo, c.nombre, c.maneja_documentos
                HAVING SUM(CASE WHEN m.tipo IN ('credito','C') THEN m.monto ELSE -m.monto END) > 0.01
                ORDER BY c.codigo ASC
            """, (negocio_id, origen_id)).fetchall()
            
            for c in csd_rows:
                s_lib = float(c['saldo_libros'])
                s_docs_cta = docs_por_cuenta.get(c['cuenta_id'], 0.0)
                remanente = max(0.0, s_lib - s_docs_cta)
                if remanente > 0.01:
                    total_pasivo += remanente
                    nom = c['cuenta_nombre']
                    if c['maneja_documentos'] and s_docs_cta == 0:
                        nom += " (Saldo en libros sin factura)"
                    elif c['maneja_documentos'] and s_docs_cta > 0:
                        nom += " (Excedente en libros sin factura)"
                    cuentas_sin_doc.append({
                        'cuenta_id': c['cuenta_id'],
                        'cuenta_codigo': c['cuenta_codigo'],
                        'cuenta_nombre': nom,
                        'saldo': remanente
                    })
                
        elif tipo == 'cuenta':
            c_row = conn.execute("SELECT id, codigo, nombre, maneja_terceros, maneja_documentos FROM cuentas_puc WHERE id = %s", (origen_id,)).fetchone()
            if not c_row:
                conn.close()
                return jsonify({'ok': False, 'error': 'Cuenta no encontrada'}), 404
            ente_info = dict(c_row)
            ente_info['tipo'] = 'cuenta'
            
            # 1. Facturas y documentos en saldo_por_documentos para esta cuenta
            docs_rows = conn.execute("""
                SELECT s.id, td.nombre as tipo_doc_nombre, s.numero_documento, 
                       s.monto_original, s.saldo, s.fecha_hora,
                       c.id as cuenta_id, c.codigo as cuenta_codigo, c.nombre as cuenta_nombre,
                       s.tercero_id as doc_tercero_id, t.nombre as tercero_nombre,
                       s.tipo_documento_id as td_id
                FROM saldo_por_documentos s
                JOIN cuentas_puc c ON c.id = s.cuenta_id
                JOIN tipos_documento_negocio td ON td.id = s.tipo_documento_id
                LEFT JOIN terceros t ON t.id = s.tercero_id
                WHERE s.negocio_id = %s AND s.cuenta_id = %s AND s.saldo > 0
                ORDER BY s.fecha_hora ASC
            """, (negocio_id, origen_id)).fetchall()
            
            s_docs_total = 0.0
            for d in docs_rows:
                s_val = float(d['saldo'])
                s_docs_total += s_val
                documentos.append({
                    'id': d['id'],
                    'tipo_doc_nombre': d['tipo_doc_nombre'],
                    'numero_documento': d['numero_documento'],
                    'monto_original': float(d['monto_original']),
                    'saldo': s_val,
                    'fecha': str(d['fecha_hora'])[:10] if d['fecha_hora'] else '',
                    'cuenta_id': d['cuenta_id'],
                    'cuenta_codigo': d['cuenta_codigo'],
                    'cuenta_nombre': d['cuenta_nombre'],
                    'tercero_id': d['doc_tercero_id'],
                    'tercero_nombre': d['tercero_nombre'] or 'Sin Tercero Asignado',
                    'tipo_documento_id': d['td_id']
                })
                
            # 2. Saldo total en libros en movimientos_contables
            sd_row = conn.execute("""
                SELECT SUM(CASE WHEN m.tipo IN ('credito','C') THEN m.monto ELSE -m.monto END) as saldo_libros
                FROM movimientos_contables m
                WHERE m.negocio_id = %s AND m.cuenta_id = %s
            """, (negocio_id, origen_id)).fetchone()
            
            s_libros_total = float(sd_row['saldo_libros']) if sd_row and sd_row['saldo_libros'] else 0.0
            remanente_sin_docs = max(0.0, s_libros_total - s_docs_total)
            
            # Si hay documentos registrados, se suman
            total_pasivo = s_docs_total
            
            if remanente_sin_docs > 0.01:
                total_pasivo += remanente_sin_docs
                
                if c_row['maneja_terceros']:
                    # Desglose por tercero de ese remanente
                    t_sub_rows = conn.execute("""
                        SELECT m.tercero_id, COALESCE(t.nombre, 'Sin Tercero Asignado') as tercero_nombre,
                               SUM(CASE WHEN m.tipo IN ('credito','C') THEN m.monto ELSE -m.monto END) as saldo
                        FROM movimientos_contables m
                        LEFT JOIN terceros t ON t.id = m.tercero_id
                        WHERE m.negocio_id = %s AND m.cuenta_id = %s
                        GROUP BY m.tercero_id, t.nombre
                        HAVING SUM(CASE WHEN m.tipo IN ('credito','C') THEN m.monto ELSE -m.monto END) > 0.01
                        ORDER BY saldo DESC
                    """, (negocio_id, origen_id)).fetchall()
                    
                    for ts in t_sub_rows:
                        s_val = float(ts['saldo'])
                        terceros_sub.append({
                            'tercero_id': ts['tercero_id'],
                            'tercero_nombre': ts['tercero_nombre'],
                            'cuenta_id': c_row['id'],
                            'cuenta_codigo': c_row['codigo'],
                            'cuenta_nombre': c_row['nombre'] + (" (Saldo sin factura)" if c_row['maneja_documentos'] else ""),
                            'saldo': s_val
                        })
                else:
                    # Saldo directo de la cuenta
                    cuentas_sin_doc.append({
                        'cuenta_id': c_row['id'],
                        'cuenta_codigo': c_row['codigo'],
                        'cuenta_nombre': c_row['nombre'] + (" (Saldo en Libros sin factura)" if c_row['maneja_documentos'] else ""),
                        'saldo': remanente_sin_docs
                    })
            elif s_docs_total == 0 and s_libros_total > 0:
                total_pasivo = s_libros_total
                cuentas_sin_doc.append({
                    'cuenta_id': c_row['id'],
                    'cuenta_codigo': c_row['codigo'],
                    'cuenta_nombre': c_row['nombre'],
                    'saldo': s_libros_total
                })
                
        # Una cuenta, una seccion: remanente de cuentas con docs va a directos (A)
        _ctas_docs_dt = {d['cuenta_id'] for d in documentos}
        directos = [r for r in cuentas_sin_doc if r['cuenta_id'] in _ctas_docs_dt]
        directos += [r for r in terceros_sub if r.get('cuenta_id') in _ctas_docs_dt]
        cuentas_sin_doc = [r for r in cuentas_sin_doc if r['cuenta_id'] not in _ctas_docs_dt]
        terceros_sub = [r for r in terceros_sub if r.get('cuenta_id') not in _ctas_docs_dt]
        conn.close()
        return jsonify({
            'ok': True,
            'ente': ente_info,
            'documentos': documentos,
            'cuentas_sin_doc': cuentas_sin_doc,
            'terceros_sub': terceros_sub,
            'directos': directos,
            'total_pasivo': round(total_pasivo, 2)
        })


    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/tesoreria/<int:negocio_id>/cxp-global', methods=['GET'])
def api_tesoreria_cxp_global(negocio_id):
    """Vista global CxP: todos los documentos con saldo + remanentes por (cuenta, tercero)."""
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        docs_rows = conn.execute("""
            SELECT s.id, td.nombre as tipo_doc_nombre, s.numero_documento,
                   s.monto_original, s.saldo, s.fecha_hora,
                   c.id as cuenta_id, c.codigo as cuenta_codigo, c.nombre as cuenta_nombre,
                   s.tercero_id as doc_tercero_id, t.nombre as tercero_nombre,
                   s.tipo_documento_id as td_id
            FROM saldo_por_documentos s
            JOIN cuentas_puc c ON c.id = s.cuenta_id
            JOIN tipos_documento_negocio td ON td.id = s.tipo_documento_id
            LEFT JOIN terceros t ON t.id = s.tercero_id
            WHERE s.negocio_id = %s AND s.saldo > 0 AND c.codigo LIKE '2%%'
            ORDER BY s.fecha_hora ASC
        """, (negocio_id,)).fetchall()
        documentos = []
        docs_por_clave = {}
        total = 0.0
        for d in docs_rows:
            s_val = float(d['saldo'])
            total += s_val
            clave = (d['cuenta_id'], d['doc_tercero_id'])
            docs_por_clave[clave] = docs_por_clave.get(clave, 0.0) + s_val
            documentos.append({
                'id': d['id'],
                'tipo_doc_nombre': d['tipo_doc_nombre'],
                'numero_documento': d['numero_documento'],
                'monto_original': float(d['monto_original']),
                'saldo': s_val,
                'fecha': str(d['fecha_hora'])[:10] if d['fecha_hora'] else '',
                'cuenta_id': d['cuenta_id'],
                'cuenta_codigo': d['cuenta_codigo'],
                'cuenta_nombre': d['cuenta_nombre'],
                'tercero_id': d['doc_tercero_id'],
                'tercero_nombre': d['tercero_nombre'] or 'Sin Tercero Asignado',
                'tipo_documento_id': d['td_id']
            })
        lib_rows = conn.execute("""
            SELECT c.id as cuenta_id, c.codigo as cuenta_codigo, c.nombre as cuenta_nombre,
                   m.tercero_id, COALESCE(t.nombre, 'Sin Tercero Asignado') as tercero_nombre,
                   SUM(CASE WHEN m.tipo IN ('credito','C') THEN m.monto ELSE -m.monto END) as saldo_libros
            FROM movimientos_contables m
            JOIN cuentas_puc c ON c.id = m.cuenta_id
            LEFT JOIN terceros t ON t.id = m.tercero_id
            WHERE m.negocio_id = %s AND c.codigo LIKE '2%%'
            GROUP BY c.id, c.codigo, c.nombre, m.tercero_id, t.nombre
            HAVING SUM(CASE WHEN m.tipo IN ('credito','C') THEN m.monto ELSE -m.monto END) > 0.01
            ORDER BY c.codigo ASC, tercero_nombre ASC
        """, (negocio_id,)).fetchall()
        # Banderas PUC: sin terceros -> total por cuenta; con terceros -> por tercero
        flag_rows = conn.execute("SELECT id, COALESCE(maneja_terceros, false) AS mt FROM cuentas_puc WHERE codigo LIKE '2%%'").fetchall()
        flag_terc = {r['id']: bool(r['mt']) for r in flag_rows}
        cuentas = []
        acum_cuenta = {}
        for c in lib_rows:
            rem = max(0.0, float(c['saldo_libros']) - docs_por_clave.get((c['cuenta_id'], c['tercero_id']), 0.0))
            if rem <= 0.01:
                continue
            if flag_terc.get(c['cuenta_id']):
                total += rem
                cuentas.append({
                    'cuenta_id': c['cuenta_id'],
                    'cuenta_codigo': c['cuenta_codigo'],
                    'cuenta_nombre': c['cuenta_nombre'],
                    'tercero_id': c['tercero_id'],
                    'tercero_nombre': c['tercero_nombre'],
                    'saldo': round(rem, 2)
                })
            else:
                a = acum_cuenta.setdefault(c['cuenta_id'], {'codigo': c['cuenta_codigo'], 'nombre': c['cuenta_nombre'], 'rem': 0.0})
                a['rem'] += rem
        for cid, a in acum_cuenta.items():
            if a['rem'] > 0.01:
                total += a['rem']
                cuentas.append({
                    'cuenta_id': cid,
                    'cuenta_codigo': a['codigo'],
                    'cuenta_nombre': a['nombre'],
                    'tercero_id': None,
                    'tercero_nombre': 'Saldo General',
                    'saldo': round(a['rem'], 2)
                })
        cuentas.sort(key=lambda r: (r['cuenta_codigo'], r['tercero_nombre'] or ''))
        # Una cuenta, una seccion: remanente de cuentas con docs va a directos (A)
        _ctas_docs_gx = {d['cuenta_id'] for d in documentos}
        _dir_gx = [r for r in cuentas if r['cuenta_id'] in _ctas_docs_gx]
        cuentas = [r for r in cuentas if r['cuenta_id'] not in _ctas_docs_gx]
        conn.close()
        return jsonify({'ok': True, 'documentos': documentos, 'cuentas': cuentas,
                        'directos': _dir_gx,
                        'total_pasivo': round(total, 2),
                        'cant_docs': len(documentos), 'cant_cuentas': len(cuentas),
                        'cant_directos': len(_dir_gx)})
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── API: Tesorería - Preparar Catálogos (Tipos Doc y Métodos) ────────────

@bp.route('/api/tesoreria/<int:negocio_id>/preparar', methods=['GET'])
def api_tesoreria_preparar(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    
    tipo_mov = request.args.get('tipo', 'pago').strip()
    if tipo_mov not in ('pago', 'cobro'):
        tipo_mov = 'pago'
        
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        
        # 1. Tipos de Documento para este tipo de movimiento
        docs_rows = conn.execute("""
            SELECT id, nombre, codigo, COALESCE(consecutivo, 0) AS consecutivo, numero_inicio, predeterminado
            FROM tipos_documento_negocio
            WHERE negocio_id = %s AND tipo_movimiento = %s AND activo = TRUE
            ORDER BY predeterminado DESC, id ASC
        """, (negocio_id, tipo_mov)).fetchall()
        
        documentos = []
        for d in docs_rows:
            nxt = max((d['consecutivo'] or 0) + 1, (d['numero_inicio'] or 1))
            documentos.append({
                'id': d['id'],
                'codigo': d['codigo'],
                'nombre': d['nombre'],
                'siguiente_numero': nxt,
                'predeterminado': bool(d['predeterminado'])
            })
            
        # 2. Metodos de pago segun la matriz (ver _metodos_saldos)
        metodos = _metodos_saldos(conn, negocio_id, tipo_mov)
        
        conn.close()
        return jsonify({
            'ok': True,
            'documentos': documentos,
            'metodos': metodos
        })
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── API: Tesorería - Procesar Transacción (Pago o Cobro) ────────────────

@bp.route('/api/tesoreria/<int:negocio_id>/procesar-pago', methods=['POST'])
def api_tesoreria_procesar_pago(negocio_id):
    usuario_id = session.get('usuario_id')
    if not usuario_id:
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
        
    data = request.get_json() or {}
    tipo_movimiento = data.get('tipo_movimiento', 'pago').strip() # 'pago' or 'cobro'
    metodo_pago = data.get('metodo_pago') # string code e.g. 'efectivo', 'banco'
    tipo_documento_id = data.get('tipo_documento_id') # e.g. 12 (COMP_EGRESO) o 11 (RECIBO_DE_CAJA)
    fecha_pago = data.get('fecha') or None # string YYYY-MM-DD
    tercero_id = data.get('tercero_id') # optional int
    beneficiario = (data.get('beneficiario') or 'Varios').strip()
    abonos_docs = data.get('abonos_documentos', []) # [{'id': saldo_doc_id, 'monto': float}]
    abonos_cuentas = data.get('abonos_cuentas', []) # [{'cuenta_id': id, 'tercero_id': opt_id, 'concepto': opt_txt, 'monto': float}]
    
    if not metodo_pago or not tipo_documento_id:
        return jsonify({'ok': False, 'error': 'Método de pago y tipo de documento son obligatorios'}), 400
        
    if not abonos_docs and not abonos_cuentas:
        return jsonify({'ok': False, 'error': 'Debe seleccionar al menos un documento o cuenta a abonar'}), 400

    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        es_cobro = (tipo_movimiento == 'cobro')
        from .rockola import _validar_tercero_id
        tercero_id = _validar_tercero_id(conn, tercero_id)
        
        # 1. Validar cuenta financiera según método de pago
        mapping = conn.execute("""
            SELECT pm.cuenta_pago_saldos_id, pm.cuenta_recaudo_saldos_id,
                   cp.codigo AS pago_codigo, cp.nombre AS pago_nombre,
                   cr.codigo AS recaudo_codigo, cr.nombre AS recaudo_nombre
            FROM parametros_metodos_pago_negocio pm
            LEFT JOIN cuentas_puc cp ON cp.id = pm.cuenta_pago_saldos_id
            LEFT JOIN cuentas_puc cr ON cr.id = pm.cuenta_recaudo_saldos_id
            WHERE pm.negocio_id = %s AND pm.metodo_codigo = %s
        """, (negocio_id, metodo_pago)).fetchone()
        
        if es_cobro:
            cuenta_fin_id = mapping['cuenta_recaudo_saldos_id'] if mapping else None
            cuenta_fin_codigo = mapping['recaudo_codigo'] if mapping else None
        else:
            cuenta_fin_id = mapping['cuenta_pago_saldos_id'] if mapping else None
            cuenta_fin_codigo = mapping['pago_codigo'] if mapping else None
            
        if not cuenta_fin_id:
            conn.close()
            return jsonify({'ok': False, 'error': f"El método de pago '{metodo_pago}' no tiene una cuenta de {'recaudo' if es_cobro else 'pago'} configurada en Contabilidad"}), 400
            
        # 2. Bloquear y avanzar consecutivo del documento
        td_row = conn.execute("""
            SELECT codigo, nombre, consecutivo, numero_inicio
            FROM tipos_documento_negocio
            WHERE id = %s AND negocio_id = %s AND activo = TRUE
            FOR UPDATE
        """, (tipo_documento_id, negocio_id)).fetchone()
        
        if not td_row:
            conn.close()
            return jsonify({'ok': False, 'error': 'El tipo de documento seleccionado no existe o no está activo'}), 400
            
        next_consecutivo = max((td_row['consecutivo'] or 0) + 1, (td_row['numero_inicio'] or 1))
        documento_numero = str(next_consecutivo)
        
        conn.execute("""
            UPDATE tipos_documento_negocio
            SET consecutivo = %s
            WHERE id = %s
        """, (next_consecutivo, tipo_documento_id))
        
        total_desembolso = 0.0
        movs_items = []
        tipo_item_mov = 'credito' if es_cobro else 'debito'
        tipo_fin_mov = 'debito' if es_cobro else 'credito'
        verbo = 'Recaudo' if es_cobro else 'Pago'
        origen_tag = 'recaudo_tesoreria' if es_cobro else 'egreso_tesoreria'
        
        # 3. Procesar abonos a saldo_por_documentos
        for ab in abonos_docs:
            s_id = ab.get('id')
            monto = float(ab.get('monto', 0.0))
            if monto <= 0:
                continue
                
            s_row = conn.execute("""
                SELECT s.id, s.saldo, s.cuenta_id, c.codigo AS cuenta_codigo, c.nombre AS cuenta_nombre, 
                       td.nombre AS tipo_documento_nombre, s.numero_documento, s.tercero_id
                FROM saldo_por_documentos s
                JOIN cuentas_puc c ON c.id = s.cuenta_id
                JOIN tipos_documento_negocio td ON td.id = s.tipo_documento_id
                WHERE s.id = %s AND s.negocio_id = %s
                FOR UPDATE
            """, (s_id, negocio_id)).fetchone()
            
            if not s_row:
                conn.rollback()
                conn.close()
                return jsonify({'ok': False, 'error': f"El saldo con ID {s_id} no existe o no pertenece a este negocio"}), 400
                
            saldo_pendiente = float(s_row['saldo'])
            if monto > (saldo_pendiente + 0.01):
                conn.rollback()
                conn.close()
                return jsonify({'ok': False, 'error': f"El abono de ${monto:,.2f} supera el saldo pendiente de ${saldo_pendiente:,.2f} en {s_row['tipo_documento_nombre']} No. {s_row['numero_documento']}"}), 400
                
            nuevo_saldo = max(0.0, saldo_pendiente - monto)
            conn.execute("""
                UPDATE saldo_por_documentos
                SET saldo = %s, updated_at = NOW()
                WHERE id = %s
            """, (nuevo_saldo, s_id))
            
            total_desembolso += monto
            movs_items.append({
                'cuenta_id': s_row['cuenta_id'],
                'cuenta_codigo': s_row['cuenta_codigo'],
                'concepto': f"Abono a {s_row['tipo_documento_nombre']} No. {s_row['numero_documento']}",
                'tipo': tipo_item_mov,
                'monto': monto,
                'tercero_id': s_row['tercero_id'] or tercero_id,
                'origen_tipo': 'saldo_documento',
                'origen_id': str(s_row['id'])
            })
            
        # 4. Procesar abonos a cuentas sin documento
        for ab in abonos_cuentas:
            c_id = ab.get('cuenta_id')
            monto = float(ab.get('monto', 0.0))
            if monto <= 0:
                continue
                
            c_row = conn.execute("SELECT id, codigo, nombre FROM cuentas_puc WHERE id = %s", (c_id,)).fetchone()
            if not c_row:
                conn.rollback()
                conn.close()
                return jsonify({'ok': False, 'error': f"La cuenta contable con ID {c_id} no existe"}), 400
                
            c_tercero = _validar_tercero_id(conn, ab.get('tercero_id') or tercero_id)
            concepto_abono = (ab.get('concepto') or f"{verbo} {c_row['codigo']} - {c_row['nombre']}").strip()
            
            total_desembolso += monto
            movs_items.append({
                'cuenta_id': c_row['id'],
                'cuenta_codigo': c_row['codigo'],
                'concepto': concepto_abono,
                'tipo': tipo_item_mov,
                'monto': monto,
                'tercero_id': c_tercero,
                'origen_tipo': 'pasivo_directo' if not es_cobro else 'activo_directo',
                'origen_id': str(c_row['id'])
            })
            
        if total_desembolso <= 0:
            conn.rollback()
            conn.close()
            return jsonify({'ok': False, 'error': f'El monto total de {verbo.lower()} debe ser mayor a cero'}), 400
            
        # 5. Crear Comprobante Contable de Cabecera
        comp_concepto = f"{verbo} {td_row['nombre']} No. {documento_numero} - {'Cliente' if es_cobro else 'Beneficiario'}: {beneficiario}"
        
        comp_row = conn.execute("""
            INSERT INTO comprobantes_contables
            (negocio_id, tipo, numero_documento, fecha, descripcion, total_debitos, total_creditos, registrado_por, tipo_documento_id, origen_tipo)
            VALUES (%s, %s, %s, COALESCE(%s::date, CURRENT_DATE), %s, %s, %s, %s, %s, 'tesoreria')
            RETURNING id
        """, (negocio_id, td_row['codigo'], documento_numero, fecha_pago, comp_concepto, 
              total_desembolso, total_desembolso, usuario_id, tipo_documento_id)).fetchone()
              
        comp_id = comp_row['id']
        
        # 6. Asentar Líneas de Detalle (Documentos y Cuentas)
        for d in movs_items:
            conn.execute("""
                INSERT INTO movimientos_contables
                (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
                 tipo_documento_id, numero_documento, fecha, tipo_documento, origen_tipo, origen_id, descripcion_general)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s::date, CURRENT_DATE), %s, %s, %s, %s)
            """, (negocio_id, comp_id, d['cuenta_id'], d['cuenta_codigo'], d['concepto'], d['tipo'], d['monto'],
                  usuario_id, d['tercero_id'], tipo_documento_id, documento_numero, fecha_pago, td_row['codigo'],
                  d['origen_tipo'], d['origen_id'], comp_concepto))
                  
        # 7. Asentar Línea Financiera (Bancos / Caja)
        conn.execute("""
            INSERT INTO movimientos_contables
            (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
             tipo_documento_id, numero_documento, fecha, tipo_documento, origen_tipo, origen_id, descripcion_general)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s::date, CURRENT_DATE), %s, %s, %s, %s)
        """, (negocio_id, comp_id, cuenta_fin_id, cuenta_fin_codigo, f"{verbo} mediante {metodo_pago.upper()}", tipo_fin_mov, total_desembolso,
              usuario_id, tercero_id, tipo_documento_id, documento_numero, fecha_pago, td_row['codigo'],
              origen_tag, str(comp_id), comp_concepto))
              
        conn.commit()
        conn.close()
        
        return jsonify({
            'ok': True,
            'mensaje': f"{verbo} procesado con éxito como {td_row['nombre']} No. {documento_numero}",
            'comprobante_id': comp_id,
            'tipo_documento': str(td_row['codigo']),
            'tipo_documento_nombre': str(td_row['nombre']),
            'numero_documento': str(documento_numero),
            'total_procesado': total_desembolso
        })
    except Exception as e:
        conn.rollback()
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ── UI: Dashboard de Saldos por Documento ─────────────────────

@bp.route('/admin/saldos-documentos/<int:negocio_id>')
def admin_saldos_documentos(negocio_id):
    if not session.get('usuario_id'):
        return __import__('flask').redirect('/login')
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        _asegurar_tipos_doc_saldos(conn, negocio_id)
        negocio = conn.execute(
            "SELECT nombre FROM terceros WHERE id=%s AND tipo_tercero='negocio'",
            (negocio_id,)
        ).fetchone()
        conn.close()
        if not negocio:
            return "Negocio no encontrado", 404
        return render_template('saldos_documentos.html',
                               negocio_id=negocio_id,
                               negocio_nombre=negocio['nombre'])
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return f"Error: {e}", 500


# ── API: Generar PDF de Comprobante (Recaudo/Egreso/Desembolso) ──────────

@bp.route('/api/tesoreria/<int:negocio_id>/historial', methods=['GET'])
def api_tesoreria_historial(negocio_id):
    """Historial de egresos/documentos, reciente primero, paginas fijas de 30."""
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    try:
        page = int(request.args.get('page', 1) or 1)
    except (ValueError, TypeError):
        page = 1
    page = max(page, 1)
    por_pagina = 30
    try:
        conn = get_db_connection()
        tot = conn.execute(
            "SELECT COUNT(*) AS n FROM comprobantes_contables WHERE negocio_id = %s AND origen_tipo = 'tesoreria'",
            (negocio_id,)).fetchone()['n']
        pages = max((tot + por_pagina - 1) // por_pagina, 1)
        page = min(page, pages)
        off = (page - 1) * por_pagina
        rows = conn.execute("""
            SELECT c.id, c.tipo, c.numero_documento, c.fecha, c.descripcion,
                   c.total_debitos, t.nombre AS tipo_nombre
            FROM comprobantes_contables c
            LEFT JOIN tipos_documento_negocio t ON t.id = c.tipo_documento_id
            WHERE c.negocio_id = %s AND c.origen_tipo = 'tesoreria'
            ORDER BY c.id DESC
            LIMIT 30 OFFSET %s
        """, (negocio_id, off)).fetchall()
        conn.close()
        docs = [{'id': r['id'], 'tipo': r['tipo'], 'tipo_nombre': r['tipo_nombre'] or r['tipo'],
                 'numero': r['numero_documento'],
                 'fecha': r['fecha'].isoformat() if r['fecha'] else None,
                 'descripcion': r['descripcion'],
                 'total': float(r['total_debitos'] or 0)} for r in rows]
        return jsonify({'ok': True, 'docs': docs, 'page': page,
                        'por_pagina': por_pagina, 'total': tot, 'pages': pages})
    except Exception as e:
        try:
            conn.close()
        except Exception:
            pass
        return jsonify({'ok': False, 'error': str(e)}), 500


def _pdf_sanitize(txt):
    if not txt:
        return ""
    replacements = {
        'á': 'a', 'é': 'e', 'í': 'i', 'ó': 'o', 'ú': 'u',
        'Á': 'A', 'É': 'E', 'Í': 'I', 'Ó': 'O', 'Ú': 'U',
        'ñ': 'n', 'Ñ': 'N', 'ü': 'u', 'Ü': 'U',
        'í': 'i', 'ï': 'i', 'ö': 'o', 'ä': 'a',
        '•': '-', '—': '-', '–': '-', '“': '"', '”': '"', '’': "'", '‘': "'",
        '…': '...', '≥': '>=', '≤': '<=', '≠': '!=', '±': '+/-', '×': 'x',
        '●': '*', '✔': '[OK]', '✓': '[OK]', '⏳': '', '🧾': '', '🏭': '', '💳': '', '⚙': '', '⚡': '', '🔄': '',
        '💸': '', '📦': '', '💰': '', '⚖': '', '🔒': '', '📌': '', '📋': ''
    }
    res = str(txt)
    for k, v in replacements.items():
        res = res.replace(k, v)
    return res.encode('latin1', 'ignore').decode('latin1')

def _pdf_money(valor):
    try:
        val = float(valor or 0)
        return f"${val:,.2f}"
    except Exception:
        return "$0.00"

def _fit_pdf_cell(pdf, text, max_w):
    clean = _pdf_sanitize(str(text or ''))
    if pdf.get_string_width(clean) <= max_w:
        return clean
    while len(clean) > 3 and pdf.get_string_width(clean + '...') > max_w:
        clean = clean[:-1]
    return clean + '...'

@bp.route('/api/contabilidad/<int:negocio_id>/documento/<tipo_doc>/<numero_documento>/pdf')
def api_documento_pdf(negocio_id, tipo_doc, numero_documento):
    if not session.get('usuario_id'):
        return "No autorizado", 403
    num_doc_str = str(numero_documento).strip()
        
    try:
        from fpdf import FPDF
        from flask import Response
        from datetime import datetime
    except ImportError:
        return "PDF no disponible (falta fpdf o flask)", 500
        
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        negocio = conn.execute("SELECT nombre, telefono, direccion FROM terceros WHERE id = %s", (negocio_id,)).fetchone()
        comp_id_param = request.args.get('comprobante_id', type=int)
        
        # Doctrina Rafa (2026-12-05): documento = (tipo, numero) exactos; cid solo AND.
        _td_id = None
        try:
            _td_id = int(tipo_doc)
        except (ValueError, TypeError):
            _td_id = None
        _td_claves = []
        if _td_id is not None:
            _r = conn.execute(
                "SELECT id, codigo, nombre FROM tipos_documento_negocio WHERE id = %s AND negocio_id = %s",
                (_td_id, negocio_id)).fetchone()
            if _r:
                _td_id, _td_claves = _r['id'], [(_r['codigo'] or '').lower(), (_r['nombre'] or '').lower()]
            else:
                _td_id = None
        else:
            _r = conn.execute(
                "SELECT id, codigo, nombre FROM tipos_documento_negocio WHERE negocio_id = %s AND (LOWER(codigo) = LOWER(%s) OR LOWER(nombre) = LOWER(%s)) LIMIT 1",
                (negocio_id, tipo_doc, tipo_doc)).fetchone()
            if _r:
                _td_id, _td_claves = _r['id'], [(_r['codigo'] or '').lower(), (_r['nombre'] or '').lower()]
        if _td_id is None and not comp_id_param:
            movs = []
        else:
            _conds = ["mc.negocio_id = %s", "mc.numero_documento = %s"]
            _params = [negocio_id, num_doc_str]
            if _td_id is not None:
                _conds.append("(mc.tipo_documento_id = %s OR LOWER(mc.tipo_documento) IN %s)")
                _params += [_td_id, tuple(_td_claves)]
            else:
                _conds.append("LOWER(mc.tipo_documento) = LOWER(%s)")
                _params.append(str(tipo_doc))
            if comp_id_param:
                _conds.append("mc.comprobante_id = %s")
                _params.append(comp_id_param)
            movs = conn.execute("""
                SELECT mc.id, mc.cuenta, mc.concepto, mc.tipo, mc.monto, mc.tercero_id, t.nombre AS tercero_nombre,
                       mc.registrado_por, t_reg.nombre AS reg_tercero_nombre, u.nombre AS usuario_nombre,
                       mc.numero_documento, mc.tipo_documento, mc.origen_tipo, mc.origen_id, mc.fecha, mc.descripcion_general, mc.comprobante_id,
                       mc.centro_utilidad_id, cu.codigo AS centro_codigo, cu.nombre AS centro_nombre,
                       mc.meses_duracion, mc.cuota_numero, mc.cuota_total, mc.metodo_desembolso, mc.movimiento_origen_id
                FROM movimientos_contables mc
                LEFT JOIN terceros t ON t.id = mc.tercero_id
                LEFT JOIN terceros t_reg ON t_reg.id = mc.registrado_por
                LEFT JOIN usuarios u ON u.id = mc.registrado_por
                LEFT JOIN centros_utilidad cu ON cu.id = mc.centro_utilidad_id
                WHERE """ + " AND ".join(_conds) + """
                ORDER BY mc.tipo DESC, mc.id ASC
            """, _params).fetchall()
        conn.close()
        
        if not movs:
            return "No hay movimientos registrados para este documento", 400
            
        # Determinar Tercero Principal (Beneficiario / Proveedor del desembolso o gasto)
        tercero_nombre = None
        
        # 1. Buscar en débitos principales de gasto/desembolso
        for m in movs:
            if m['tipo'] in ('debito', 'D') and m['tercero_nombre'] and (m.get('movimiento_origen_id') is None):
                tercero_nombre = m['tercero_nombre']
                break
        
        # 2. Si no hay, buscar en cualquier débito
        if not tercero_nombre:
            for m in movs:
                if m['tipo'] in ('debito', 'D') and m['tercero_nombre']:
                    tercero_nombre = m['tercero_nombre']
                    break
                    
        # 3. Fallback a cualquier tercero presente
        if not tercero_nombre:
            for m in movs:
                if m['tercero_nombre']:
                    tercero_nombre = m['tercero_nombre']
                    break

        if not tercero_nombre:
            tercero_nombre = movs[0]['usuario_nombre'] or movs[0]['reg_tercero_nombre'] or "Varios / Ocasional"
                
        total_d = sum(float(m['monto']) for m in movs if m['tipo'] in ('debito', 'D'))
        total_c = sum(float(m['monto']) for m in movs if m['tipo'] in ('credito', 'C'))
        esta_cerrado = (total_c > 0 and abs(total_d - total_c) < 0.05)

        tipo_code = str(movs[0]['tipo_documento'] or '').upper()
        if "GASTO" in tipo_code or movs[0]['origen_tipo'] == 'gasto':
            if not esta_cerrado:
                doc_name = "RELACION DE DESEMBOLSOS (ABIERTA)"
            else:
                if len(movs) <= 4 and any((m.get('meses_duracion') or 1) > 1 for m in movs):
                    doc_name = "LIQUIDACION DE DESEMBOLSO"
                else:
                    doc_name = "RELACION DE DESEMBOLSOS (LIQUIDADA)"
        elif "RECIBO" in tipo_code or "CAJA" in tipo_code or "COBRO" in tipo_code:
            doc_name = "RECIBO DE CAJA"
        elif "EGRESO" in tipo_code or "PAGO" in tipo_code:
            doc_name = "COMPROBANTE DE EGRESO"
        elif "PRODUCCION" in tipo_code:
            doc_name = "COMPROBANTE DE PRODUCCION"
        elif "AMORT" in tipo_code or movs[0]['origen_tipo'] == 'amortizacion':
            doc_name = "COMPROBANTE DE AMORTIZACION"
        else:
            doc_name = f"COMPROBANTE {tipo_code}"

        doc_num = str(movs[0]['numero_documento'] or movs[0]['comprobante_id'])
        fecha_str = movs[0]['fecha'].strftime('%d/%m/%Y') if hasattr(movs[0]['fecha'], 'strftime') else str(movs[0]['fecha'] or '')[:10]
        usuario_firma = movs[0]['usuario_nombre'] or movs[0]['reg_tercero_nombre'] or session.get('nombre', 'Administrador')

        # Determinar Sede / Centro para la cabecera
        centros_presentes = []
        for m in movs:
            if m['centro_codigo'] and m['centro_nombre']:
                tag = f"{m['centro_codigo']} - {m['centro_nombre']}"
                if tag not in centros_presentes:
                    centros_presentes.append(tag)
        centro_header_str = ", ".join(centros_presentes) if centros_presentes else "Sede Principal"
        
        class DocumentoContablePDF(FPDF):
            def __init__(self, *args, **kwargs):
                super().__init__(format='letter', unit='mm', *args, **kwargs)
                self.set_auto_page_break(auto=True, margin=15)
                self.alias_nb_pages()
                self._doc_title = doc_name
                self._doc_num = doc_num
                self._is_closed = esta_cerrado
                self._negocio_nombre = (negocio['nombre'] or 'EMPRESA') if negocio else 'EMPRESA'
                self._negocio_nit = (negocio['nit'] or '') if (negocio and 'nit' in negocio and negocio['nit']) else ''
                self._negocio_tel = (negocio['telefono'] or '') if negocio else ''
                self._negocio_dir = (negocio['direccion'] or '') if negocio else ''
                self._usuario_firma = usuario_firma

            def header(self):
                # Línea superior de acento corporativo muy sutil (Slate 800)
                self.set_draw_color(30, 41, 59)
                self.set_line_width(0.8)
                self.line(14, 10, 202, 10)
                self.set_line_width(0.2)

                # Bloque Izquierdo: Identidad Empresarial
                self.set_xy(14, 13)
                self.set_font('Helvetica', 'B', 13)
                self.set_text_color(15, 23, 42) # Slate 900
                self.cell(110, 5.5, _pdf_sanitize(self._negocio_nombre).upper(), align='L')

                # Datos de contacto en una sola línea sutil
                contacto_parts = []
                if self._negocio_nit: contacto_parts.append(f"NIT: {self._negocio_nit}")
                if self._negocio_dir: contacto_parts.append(f"{self._negocio_dir}")
                if self._negocio_tel: contacto_parts.append(f"Tel: {self._negocio_tel}")
                contacto_line = "  |  ".join(contacto_parts)
                if contacto_line:
                    self.set_xy(14, 19)
                    self.set_font('Helvetica', '', 7.5)
                    self.set_text_color(100, 116, 139) # Slate 500
                    self.cell(110, 4, _pdf_sanitize(contacto_line), align='L')

                # Bloque Derecho: Título y Número del Documento (Líneas sutiles, sin cajas pesadas)
                box_x = 126
                box_y = 12.5
                box_w = 76
                
                self.set_xy(box_x, box_y)
                self.set_font('Helvetica', 'B', 9.5)
                self.set_text_color(15, 23, 42)
                self.cell(box_w, 4.5, _pdf_sanitize(self._doc_title), align='R')

                self.set_xy(box_x, box_y + 4.8)
                self.set_font('Helvetica', 'B', 9)
                self.set_text_color(51, 65, 85) # Slate 700
                self.cell(box_w, 4, f"No. {self._doc_num}", align='R')

                self.set_xy(box_x, box_y + 9.2)
                if self._is_closed:
                    self.set_font('Helvetica', 'B', 7)
                    self.set_text_color(22, 101, 52) # Green 800
                    self.cell(box_w, 3.5, "[OK] ESTADO: LIQUIDADO / CERRADO", align='R')
                else:
                    self.set_font('Helvetica', 'B', 7)
                    self.set_text_color(194, 65, 12) # Amber 700
                    self.cell(box_w, 3.5, "ESTADO: RELACION EN ELABORACION", align='R')

                self.set_xy(box_x, box_y + 13)
                self.set_font('Helvetica', '', 6.5)
                self.set_text_color(148, 163, 184)
                emision_str = f"Emision: {datetime.now().strftime('%d/%m/%Y %H:%M')}"
                self.cell(box_w, 3.5, _pdf_sanitize(emision_str), align='R')

                # Línea divisoria de cabecera
                self.set_draw_color(226, 232, 240) # Slate 200
                self.line(14, 30, 202, 30)
                self.set_y(32)

            def footer(self):
                self.set_y(-12)
                self.set_font('Helvetica', '', 7)
                self.set_text_color(148, 163, 184)
                self.cell(90, 4, _pdf_sanitize(f"TUC TUC Contabilidad  |  Usuario: {self._usuario_firma}"), align='L')
                self.cell(98, 4, f"Pagina {self.page_no()} de {{nb}}", align='R')

        pdf = DocumentoContablePDF()
        pdf.add_page()
        
        # Bloque Metadatos: Formato limpio con líneas sutiles
        meta_y = pdf.get_y()
        
        # Columna 1: Fecha Contable
        pdf.set_xy(14, meta_y)
        pdf.set_font('Helvetica', 'B', 6.8)
        pdf.set_text_color(100, 116, 139)
        pdf.cell(32, 3.2, "FECHA CONTABLE", align='L')
        pdf.set_xy(14, meta_y + 3.6)
        pdf.set_font('Helvetica', 'B', 8)
        pdf.set_text_color(15, 23, 42)
        pdf.cell(32, 4.2, fecha_str, align='L')

        # Columna 2: Sede / Centro
        pdf.set_xy(48, meta_y)
        pdf.set_font('Helvetica', 'B', 6.8)
        pdf.set_text_color(100, 116, 139)
        pdf.cell(56, 3.2, "SEDE / CENTRO DE COSTO", align='L')
        pdf.set_xy(48, meta_y + 3.6)
        pdf.set_font('Helvetica', 'B', 8)
        pdf.set_text_color(15, 23, 42)
        pdf.cell(56, 4.2, _fit_pdf_cell(pdf, centro_header_str, 54), align='L')

        # Columna 3: Beneficiario / Responsable
        tercero_full_str = tercero_nombre
            
        pdf.set_xy(106, meta_y)
        pdf.set_font('Helvetica', 'B', 6.8)
        pdf.set_text_color(100, 116, 139)
        pdf.cell(64, 3.2, "BENEFICIARIO / PROVEEDOR", align='L')
        pdf.set_xy(106, meta_y + 3.6)
        pdf.set_font('Helvetica', 'B', 8)
        pdf.set_text_color(15, 23, 42)
        pdf.cell(64, 4.2, _fit_pdf_cell(pdf, tercero_full_str, 62), align='L')

        # Columna 4: Comprobante N°
        pdf.set_xy(172, meta_y)
        pdf.set_font('Helvetica', 'B', 6.8)
        pdf.set_text_color(100, 116, 139)
        pdf.cell(30, 3.2, "COMPROBANTE N°", align='R')
        pdf.set_xy(172, meta_y + 3.6)
        pdf.set_font('Helvetica', 'B', 8.5)
        pdf.set_text_color(15, 23, 42)
        pdf.cell(30, 4.2, f"#{movs[0]['comprobante_id']}", align='R')

        pdf.set_draw_color(226, 232, 240) # Slate 200
        pdf.line(14, meta_y + 9.5, 202, meta_y + 9.5)
        pdf.set_y(meta_y + 12)

        # Configuración de Columnas y Tabla (Ancho Total: 188 mm)
        headers = ['SEDE', 'CUENTA', 'CONCEPTO / DETALLE OPERATIVO', 'TERCERO / BENEFICIARIO', 'DEBITO (COP)', 'CREDITO (COP)']
        col_w = [15, 18, 65, 46, 22, 22] # Total = 188 mm
        aligns = ['C', 'C', 'L', 'L', 'R', 'R']
        wrap_cols = [2, 3] # Concepto y Tercero admiten salto de línea automático

        def _draw_table_header(p):
            p.set_fill_color(241, 245, 249) # Slate 100
            p.set_text_color(15, 23, 42) # Slate 900
            p.set_draw_color(203, 213, 225) # Slate 300
            p.set_font('Helvetica', 'B', 7)
            for i, h in enumerate(headers):
                align = aligns[i]
                pad = " " if align == 'L' else ""
                p.cell(col_w[i], 6.0, pad + h, border='B', align=align, fill=True)
            p.ln(6.0)

        _draw_table_header(pdf)

        total_d = 0.0
        total_c = 0.0

        for idx, m in enumerate(movs):
            monto_d = float(m['monto']) if m['tipo'] in ('debito', 'D') else 0.0
            monto_c = float(m['monto']) if m['tipo'] in ('credito', 'C') else 0.0
            total_d += monto_d
            total_c += monto_c

            c_tag = m['centro_codigo'] or ('LOC-01' if m['centro_utilidad_id'] == 2 else 'MOV-01')
            cta_str = str(m['cuenta'] or '').strip()
            
            concepto_raw = str(m['concepto'] or '')
            cuota_num = m.get('cuota_numero')
            cuota_tot = m.get('cuota_total')
            duracion = m.get('meses_duracion')
            if cuota_num and cuota_tot and cuota_tot > 1 and "Cuota" not in concepto_raw:
                concepto_display = f"{concepto_raw} (Cuota {cuota_num}/{cuota_tot})"
            elif duracion and duracion > 1 and "meses" not in concepto_raw and "Cuota" not in concepto_raw:
                concepto_display = f"{concepto_raw} ({duracion}m)"
            else:
                concepto_display = concepto_raw

            tercero_line = str(m['tercero_nombre'] or '')
            if not tercero_line and m.get('tercero_nit'):
                tercero_line = f"NIT: {m['tercero_nit']}"
            elif tercero_line and m.get('tercero_nit'):
                tercero_line = f"{tercero_line} ({m['tercero_nit']})"

            debito_str = _pdf_money(monto_d) if monto_d > 0 else "-"
            credito_str = _pdf_money(monto_c) if monto_c > 0 else "-"

            row_fields = [
                _pdf_sanitize(c_tag),
                _pdf_sanitize(cta_str),
                _pdf_sanitize(concepto_display),
                _pdf_sanitize(tercero_line),
                debito_str,
                credito_str
            ]

            # Wrap dinámico para evitar que las columnas se monten unas sobre otras
            alto_linea = 3.8
            n_max = 1
            for col_i in wrap_cols:
                txt_c = row_fields[col_i]
                if txt_c:
                    pdf.set_font('Helvetica', '', 7)
                    ls = pdf.multi_cell(col_w[col_i] - 2.0, alto_linea, txt_c, split_only=True)
                    n_max = max(n_max, len(ls))
            
            alto_fila = max(n_max * alto_linea + 1.6, 5.2)

            if pdf.get_y() + alto_fila > 248:
                pdf.add_page()
                _draw_table_header(pdf)

            x0 = 14
            y0 = pdf.get_y()

            # Fondo alternado muy suave
            if idx % 2 == 1:
                pdf.set_fill_color(248, 250, 252) # Slate 50
                pdf.rect(x0, y0, 188, alto_fila, style='F')

            # Renderizado de celdas
            x_cur = x0
            for i, val in enumerate(row_fields):
                w_col = col_w[i]
                al = aligns[i]
                
                if i == 1:
                    pdf.set_font('Helvetica', 'B', 7.2)
                    pdf.set_text_color(15, 23, 42)
                elif i in (4, 5):
                    pdf.set_font('Helvetica', 'B' if (monto_d > 0 or monto_c > 0) else '', 7.2)
                    pdf.set_text_color(15, 23, 42)
                else:
                    pdf.set_font('Helvetica', '', 7.2)
                    pdf.set_text_color(51, 65, 85)

                if i in wrap_cols:
                    pdf.set_xy(x_cur + 1.0, y0 + 0.8)
                    pdf.multi_cell(w_col - 2.0, alto_linea, val, border=0, align=al)
                else:
                    pdf.set_xy(x_cur, y0)
                    pdf.cell(w_col - 1.0 if al == 'R' else w_col, alto_fila, val, border=0, align=al)
                
                x_cur += w_col

            # Línea divisoria sutil de fila
            pdf.set_draw_color(241, 245, 249) # Slate 100
            pdf.line(x0, y0 + alto_fila, x0 + 188, y0 + alto_fila)
            pdf.set_xy(x0, y0 + alto_fila)

        # Fila de Totales Contables
        if pdf.get_y() + 15 > 248:
            pdf.add_page()
        
        curr_y = pdf.get_y() + 0.5
        pdf.set_fill_color(241, 245, 249) # Slate 100
        pdf.set_draw_color(203, 213, 225) # Slate 300
        pdf.line(14, curr_y, 202, curr_y)
        
        pdf.set_xy(14, curr_y)
        pdf.set_font('Helvetica', 'B', 7.5)
        pdf.set_text_color(15, 23, 42)
        w_sum_desc = col_w[0] + col_w[1] + col_w[2] + col_w[3] # 144 mm
        pdf.cell(w_sum_desc, 6.0, "TOTALES CONTABLES (COP)   ", border=0, align='R', fill=True)
        pdf.cell(col_w[4] - 1.0, 6.0, _pdf_money(total_d), border=0, align='R', fill=True)
        pdf.cell(col_w[5] - 1.0, 6.0, _pdf_money(total_c), border=0, align='R', fill=True)
        pdf.ln(6.0)
        pdf.set_draw_color(203, 213, 225)
        pdf.line(14, pdf.get_y(), 202, pdf.get_y())

        # Badge de Balance / Cuadre
        diff = abs(total_d - total_c)
        if total_c > 0 and diff < 0.05:
            pdf.ln(2.0)
            pdf.set_font('Helvetica', 'B', 7.2)
            pdf.set_text_color(22, 101, 52) # Green 800
            pdf.cell(188, 4.0, _pdf_sanitize("[OK] Partida doble cuadrada (Debitos = Creditos: $0.00 diferencia) - Registro Contable Consolidado"), align='C')
            pdf.ln(3.0)
        elif total_c == 0:
            pdf.ln(2.0)
            pdf.set_font('Helvetica', 'B', 7.2)
            pdf.set_text_color(180, 83, 9) # Amber 700
            pdf.cell(188, 4.0, _pdf_sanitize(f"Relacion en elaboracion  |  Total desembolsos acumulados: {_pdf_money(total_d)}"), align='C')
            pdf.ln(3.0)

        # Sección de Firmas (Líneas sutiles)
        if pdf.get_y() > 220:
            pdf.add_page()
        
        pdf.ln(6)
        sig_y = pdf.get_y()
        sig_w = 54
        gap = (188 - (sig_w * 3)) / 2 # 13 mm
        
        # Firma 1: Elaborado por
        x1 = 14
        pdf.set_draw_color(148, 163, 184) # Slate 400
        pdf.line(x1, sig_y + 10, x1 + sig_w, sig_y + 10)
        pdf.set_xy(x1, sig_y + 11.5)
        pdf.set_font('Helvetica', 'B', 7.2)
        pdf.set_text_color(30, 41, 59)
        pdf.cell(sig_w, 3.5, _fit_pdf_cell(pdf, f"Elaborado por: {usuario_firma}", sig_w), align='C')
        pdf.set_xy(x1, sig_y + 15)
        pdf.set_font('Helvetica', '', 6.5)
        pdf.set_text_color(100, 116, 139)
        pdf.cell(sig_w, 3.0, "Operaciones / Registro", align='C')

        # Firma 2: Aprobado / Contabilidad
        x2 = x1 + sig_w + gap
        pdf.line(x2, sig_y + 10, x2 + sig_w, sig_y + 10)
        pdf.set_xy(x2, sig_y + 11.5)
        pdf.set_font('Helvetica', 'B', 7.2)
        pdf.set_text_color(30, 41, 59)
        pdf.cell(sig_w, 3.5, "Aprobado / Contabilidad", align='C')
        pdf.set_xy(x2, sig_y + 15)
        pdf.set_font('Helvetica', '', 6.5)
        pdf.set_text_color(100, 116, 139)
        pdf.cell(sig_w, 3.0, "Revision y Control Interno", align='C')

        # Firma 3: Recibido / Beneficiario
        x3 = x2 + sig_w + gap
        pdf.line(x3, sig_y + 10, x3 + sig_w, sig_y + 10)
        pdf.set_xy(x3, sig_y + 11.5)
        pdf.set_font('Helvetica', 'B', 7.2)
        pdf.set_text_color(30, 41, 59)
        tercero_sig_label = _fit_pdf_cell(pdf, f"Recibido: {tercero_nombre}", sig_w) if tercero_nombre != "Varios / Ocasional" else "Recibido / Beneficiario"
        pdf.cell(sig_w, 3.5, tercero_sig_label, align='C')
        pdf.set_xy(x3, sig_y + 15)
        pdf.set_font('Helvetica', '', 6.5)
        pdf.set_text_color(100, 116, 139)
        pdf.cell(sig_w, 3.0, "Firma / C.C. o NIT", align='C')
        
        # Firma discreta al pie
        pdf.set_xy(14, sig_y + 20)
        pdf.set_font('Helvetica', '', 6.5)
        pdf.set_text_color(180, 180, 180)
        pdf.cell(188, 3.0, "Generado con TUC TUC", align='C')
        
        resp = Response(bytes(pdf.output()), mimetype='application/pdf')
        resp.headers['Content-Disposition'] = f"inline; filename=documento_{tipo_doc}_{numero_documento}.pdf"
        return resp
    except Exception as e:
        try: conn.close()
        except: pass
        return f"Error generando PDF: {e}", 500


# ── API: RELACIONES DE GASTOS (OPERATIVO) ───────────────────────────

@bp.route('/api/contabilidad/<int:negocio_id>/gastos/documentos', methods=['GET'])
def api_gastos_documentos(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        # Fetch document types mapped to 'gasto' module
        types = conn.execute("""
            SELECT id, codigo, nombre, COALESCE(consecutivo, 0) AS consecutivo, COALESCE(numero_inicio, 1) AS numero_inicio, predeterminado
            FROM tipos_documento_negocio
            WHERE negocio_id = %s AND tipo_movimiento = 'gasto' AND activo = true
            ORDER BY predeterminado DESC, codigo ASC
        """, (negocio_id,)).fetchall()
        
        result = []
        for t in types:
            # Check if there is an open (out-of-balance / no credits) document of this type
            open_doc = conn.execute("""
                SELECT numero_documento, MAX(fecha) AS fecha, MAX(comprobante_id) AS comprobante_id,
                       SUM(CASE WHEN tipo IN ('debito', 'D') THEN monto ELSE 0 END) AS total_deb
                FROM movimientos_contables
                WHERE negocio_id = %s AND tipo_documento = %s
                GROUP BY numero_documento
                HAVING SUM(CASE WHEN tipo IN ('debito', 'D') THEN monto ELSE 0 END) > 0
                   AND SUM(CASE WHEN tipo IN ('credito', 'C') THEN monto ELSE 0 END) = 0
                ORDER BY numero_documento DESC
                LIMIT 1
            """, (negocio_id, t['codigo'])).fetchone()
            
            d = dict(t)
            if open_doc:
                d['status'] = 'abierto'
                d['numero_documento'] = open_doc['numero_documento']
                d['comprobante_id'] = open_doc['comprobante_id']
                d['fecha'] = open_doc['fecha'].strftime('%Y-%m-%d') if hasattr(open_doc['fecha'], 'strftime') else str(open_doc['fecha'])
                d['total_deb'] = float(open_doc['total_deb'])
            else:
                d['status'] = 'nuevo'
                # Next consecutive is max(consecutivo + 1, numero_inicio)
                d['numero_documento'] = str(max(t['consecutivo'] + 1, t['numero_inicio']))
                d['comprobante_id'] = None
                d['fecha'] = None
                d['total_deb'] = 0.0
            result.append(d)
            
        conn.close()
        return jsonify({'ok': True, 'documentos': result})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/gastos/liquidados', methods=['GET'])
def api_gastos_liquidados(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    tipo_doc = request.args.get('tipo_doc')
    q = (request.args.get('q') or '').strip().lower()
    
    try:
        conn = get_db_connection()
        from .inventarios import _num_documento_limpio, _nombre_tipo_doc
        _td_rows = conn.execute("SELECT id, codigo, nombre FROM tipos_documento_negocio WHERE negocio_id = %s", (negocio_id,)).fetchall()
        _td_por_cod = {str(r['codigo']).lower(): r['nombre'] for r in _td_rows if r['codigo']}
        _td_por_nom = {str(r['nombre']).lower(): r['nombre'] for r in _td_rows if r['nombre']}
        pms = conn.execute("""
            SELECT metodo_codigo, nombre, icono FROM parametros_metodos_pago_negocio WHERE negocio_id = %s
        """, (negocio_id,)).fetchall()
        pms_map = {p['metodo_codigo']: {'nombre': p['nombre'], 'icono': p['icono'] or '??'} for p in pms}

        sql = """
            SELECT 
                mc.tipo_documento,
                mc.numero_documento,
                mc.comprobante_id,
                MIN(mc.fecha) AS fecha,
                SUM(CASE WHEN mc.tipo IN ('debito', 'D') AND mc.movimiento_origen_id IS NULL THEN mc.monto ELSE 0 END) AS total_deb,
                SUM(CASE WHEN mc.tipo IN ('credito', 'C') THEN mc.monto ELSE 0 END) AS total_cred,
                COUNT(CASE WHEN mc.tipo IN ('debito', 'D') AND mc.movimiento_origen_id IS NULL THEN 1 END) AS cant_lineas,
                MAX(mc.metodo_desembolso) AS metodo_desembolso,
                STRING_AGG(DISTINCT CASE WHEN mc.tipo IN ('debito', 'D') AND mc.movimiento_origen_id IS NULL THEN t.nombre END, ', ') AS terceros,
                STRING_AGG(DISTINCT CASE WHEN mc.tipo IN ('debito', 'D') AND mc.movimiento_origen_id IS NULL THEN SUBSTRING(mc.concepto, 1, 60) END, ' ? ') AS conceptos_preview,
                MAX(u.nombre) AS registrado_por_nombre
            FROM movimientos_contables mc
            LEFT JOIN terceros t ON t.id = mc.tercero_id
            LEFT JOIN usuarios u ON u.id = mc.registrado_por
            WHERE mc.negocio_id = %s
              AND (mc.tipo_documento = %s OR %s IS NULL OR %s = '')
              AND mc.tipo_documento IN (
                  SELECT codigo FROM tipos_documento_negocio WHERE negocio_id = %s AND tipo_movimiento = 'gasto'
              )
            GROUP BY mc.tipo_documento, mc.numero_documento, mc.comprobante_id
            HAVING BOOL_OR(mc.tipo IN ('credito', 'C')) = TRUE
            ORDER BY MIN(mc.fecha) DESC, CAST(NULLIF(regexp_replace(mc.numero_documento, '[^0-9]', '', 'g'), '') AS BIGINT) DESC NULLS LAST
            LIMIT 150
        """
        rows = conn.execute(sql, (negocio_id, tipo_doc, tipo_doc, tipo_doc, negocio_id)).fetchall()
        
        results = []
        for r in rows:
            metodo_cod = r['metodo_desembolso']
            metodo_info = pms_map.get(metodo_cod, {})
            metodo_nombre = metodo_info.get('nombre') or (metodo_cod.replace('_', ' ').title() if metodo_cod else 'Sin especificar')
            metodo_icono = metodo_info.get('icono') or '??'

            _tp = _nombre_tipo_doc(None, r['tipo_documento'], {}, _td_por_cod, _td_por_nom)
            _np = _num_documento_limpio(r['numero_documento'], 0, {0: r['tipo_documento']})
            if q:
                match_text = f"{r['numero_documento']} {r['tipo_documento']} {_np} {_tp} {r['terceros'] or ''} {r['conceptos_preview'] or ''} {metodo_nombre}".lower()
                if q not in match_text:
                    continue

            fecha_str = r['fecha'].strftime('%Y-%m-%d') if hasattr(r['fecha'], 'strftime') else str(r['fecha'])
            tot = float(r['total_deb'] or r['total_cred'] or 0)
            results.append({
                'tipo_documento': r['tipo_documento'],
                'numero_documento': r['numero_documento'],
                'tipo_puro': _tp,
                'numero_puro': _np,
                'comprobante_id': r['comprobante_id'],
                'fecha': fecha_str,
                'total': tot,
                'cant_lineas': int(r['cant_lineas'] or 0),
                'metodo_desembolso': metodo_cod,
                'metodo_nombre': metodo_nombre,
                'metodo_icono': metodo_icono,
                'terceros': r['terceros'] or 'Varios / No especificado',
                'conceptos_preview': r['conceptos_preview'] or '',
                'registrado_por': r['registrado_por_nombre'] or ''
            })

        conn.close()
        return jsonify({'ok': True, 'liquidados': results, 'total_count': len(results)})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/gastos/conceptos/buscar', methods=['GET'])
def api_gastos_conceptos_buscar(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    q = (request.args.get('q') or '').strip().lower()
    try:
        conn = get_db_connection()
        query = """
            SELECT DISTINCT p.id AS cuenta_puc_id, p.codigo AS cuenta_codigo, p.nombre AS cuenta_nombre,
                   COALESCE(p.maneja_terceros, false) AS maneja_terceros,
                   COALESCE(p.acepta_movimiento, false) AS acepta_movimiento,
                   p.codigo_padre AS codigo_padre, p.nivel AS nivel
            FROM cuentas_puc p
            WHERE (p.creada_por_negocio_id = %s OR p.creada_por_negocio_id IS NULL)
              AND p.activo = true
              AND (
                  p.codigo LIKE '51%%' OR p.codigo LIKE '52%%' OR p.codigo LIKE '53%%' 
                  OR p.codigo LIKE '6142%%' OR p.codigo LIKE '6143%%' OR p.codigo LIKE '6144%%'
                  OR p.codigo LIKE '1505%%' OR p.codigo LIKE '1705%%'
                  OR p.codigo LIKE '15%%' OR p.codigo LIKE '17%%' OR p.codigo LIKE '61%%'
                  OR p.id IN (
                      SELECT plc.cuenta_puc_id FROM parametros_lineas_contables plc
                      JOIN parametros_contables_negocio pcn ON pcn.id = plc.parametro_id
                      WHERE pcn.negocio_id = %s AND plc.activo = true
                  )
              )
        """
        params = [negocio_id, negocio_id]
        if q:
            query += " AND (LOWER(p.nombre) LIKE %s OR p.codigo LIKE %s)"
            params.extend([f"%{q}%", f"%{q}%"])
        
        query += " ORDER BY p.nombre ASC LIMIT 35"
        
        rows = conn.execute(query, tuple(params)).fetchall()
        # Arbol: completar padres de referencia por codigo_padre (dato PUC)
        ids_vistos = set(r['cuenta_puc_id'] for r in rows)
        cods_vistos = set(str(r['cuenta_codigo'] or '') for r in rows)
        padres = []
        pendientes = [str(r['codigo_padre']).strip() for r in rows if (r['codigo_padre'] or '').strip()]
        for _ in range(6):
            nuevos = [c for c in dict.fromkeys(pendientes) if c and c not in cods_vistos]
            if not nuevos:
                break
            prol = conn.execute("""SELECT p.id AS cuenta_puc_id, p.codigo AS cuenta_codigo,
                   p.nombre AS cuenta_nombre, COALESCE(p.maneja_terceros, false) AS maneja_terceros,
                   COALESCE(p.acepta_movimiento, false) AS acepta_movimiento,
                   p.codigo_padre AS codigo_padre, p.nivel AS nivel
                FROM cuentas_puc p
                WHERE p.codigo = ANY(%s)
                  AND (p.creada_por_negocio_id = %s OR p.creada_por_negocio_id IS NULL)
                  AND p.activo = true""", (nuevos, negocio_id)).fetchall()
            if not prol:
                break
            pendientes = []
            for pr in prol:
                if pr['cuenta_puc_id'] in ids_vistos:
                    continue
                ids_vistos.add(pr['cuenta_puc_id'])
                cods_vistos.add(str(pr['cuenta_codigo'] or ''))
                padres.append(pr)
                if (pr['codigo_padre'] or '').strip():
                    pendientes.append(str(pr['codigo_padre']).strip())
        rows = list(rows) + padres
        conn.close()
        
        results = []
        for r in rows:
            cod = str(r['cuenta_codigo'] or '')
            cat = 'gasto'
            if cod.startswith('6143') or cod.startswith('1505') or cod.startswith('15'):
                cat = 'activo'
            elif cod.startswith('6144') or cod.startswith('1705') or cod.startswith('17'):
                cat = 'diferido'
            results.append({
                'cuenta_puc_id': r['cuenta_puc_id'],
                'cuenta_codigo': r['cuenta_codigo'],
                'cuenta_nombre': r['cuenta_nombre'],
                'categoria_tipo': cat,
                'maneja_terceros': bool(r['maneja_terceros']),
                'acepta_movimiento': bool(r['acepta_movimiento']),
                'codigo_padre': r['codigo_padre'],
                'nivel': r['nivel']
            })
        return jsonify(results)
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return jsonify([])


@bp.route('/api/contabilidad/<int:negocio_id>/gastos/relacion/<tipo_doc>/<num_doc>/lineas', methods=['GET'])
def api_gastos_lineas(negocio_id, tipo_doc, num_doc):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        # Fetch current registered debits
        rows = conn.execute("""
            SELECT m.id, m.cuenta, m.concepto, m.monto, m.fecha, m.tercero_id, t.nombre AS tercero_nombre, m.comprobante_id,
                   m.centro_utilidad_id, cu.codigo AS centro_codigo, cu.nombre AS centro_nombre, cu.color_badge AS centro_color,
                   COALESCE(m.meses_duracion, 1) AS meses_duracion, COALESCE(m.cuota_numero, 1) AS cuota_numero, COALESCE(m.cuota_total, 1) AS cuota_total,
                   COALESCE(m.modalidad_amortizacion, 'prorrateo') AS modalidad_amortizacion, m.cuota_1_monto
            FROM movimientos_contables m
            LEFT JOIN terceros t ON t.id = m.tercero_id
            LEFT JOIN centros_utilidad cu ON cu.id = m.centro_utilidad_id
            WHERE m.negocio_id = %s AND m.tipo_documento = %s AND m.numero_documento = %s AND m.tipo IN ('debito', 'D')
            ORDER BY m.id ASC
        """, (negocio_id, tipo_doc, num_doc)).fetchall()
        
        # Load configured concept mapping for this document type
        concepts = conn.execute("""
            SELECT plc.id, plc.cuenta_puc_id, p.codigo AS cuenta_codigo, p.nombre AS cuenta_nombre, COALESCE(p.maneja_terceros, false) AS maneja_terceros, COALESCE(p.acepta_movimiento, false) AS acepta_movimiento, p.codigo_padre AS codigo_padre, p.nivel AS nivel
            FROM parametros_lineas_contables plc
            LEFT JOIN cuentas_puc p ON p.id = plc.cuenta_puc_id
            WHERE plc.parametro_id = (
                SELECT id FROM parametros_contables_negocio 
                WHERE negocio_id = %s AND tipo_doc_id = (
                    SELECT id FROM tipos_documento_negocio WHERE negocio_id = %s AND codigo = %s LIMIT 1
                ) AND activo = true LIMIT 1
            ) AND plc.tipo_mov = 'D' AND plc.activo = true
            ORDER BY plc.orden ASC, plc.id ASC
        """, (negocio_id, negocio_id, tipo_doc)).fetchall()
        
        concepts_list = []
        for c in concepts:
            cdict = dict(c)
            cod = str(c['cuenta_codigo'] or '').strip()
            if cod.startswith('6143') or cod.startswith('1505'):
                cdict['categoria_tipo'] = 'activo'
                cdict['categoria_label'] = 'Propiedad, Planta y Equipo'
            elif cod.startswith('6144') or cod.startswith('1705'):
                cdict['categoria_tipo'] = 'diferido'
                cdict['categoria_label'] = 'Gastos Anticipados / Diferidos'
            else:
                cdict['categoria_tipo'] = 'gasto'
                cdict['categoria_label'] = 'Gasto del Mes'
            concepts_list.append(cdict)
        
        conn.close()
        return jsonify({
            'ok': True,
            'lineas': [dict(r) for r in rows],
            'conceptos': concepts_list
        })
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/gastos/linea', methods=['POST'])
def api_gastos_linea_post(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    tipo_doc = (data.get('tipo_doc') or '').strip()
    num_doc = (data.get('num_doc') or '').strip()
    fecha = data.get('fecha') or None
    cuenta_puc_id = data.get('cuenta_puc_id') or None
    monto = float(data.get('monto') or 0)
    concepto = (data.get('concepto') or '').strip()
    tercero_id = data.get('tercero_id') or None
    try:
        meses_duracion = int(data.get('meses_duracion') or 1)
    except (ValueError, TypeError):
        meses_duracion = 1
    if meses_duracion < 1:
        meses_duracion = 1
    
    if not tipo_doc or not num_doc or not fecha or not cuenta_puc_id or monto <= 0 or not concepto:
        return jsonify({'ok': False, 'error': 'Faltan campos requeridos'}), 400
        
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _verificar_periodo_cerrado(conn, negocio_id, fecha)
        
        # Verify if account requires third party
        acc = conn.execute("SELECT id, codigo, nombre, COALESCE(maneja_terceros, false) AS maneja_terceros, COALESCE(acepta_movimiento, false) AS acepta_movimiento FROM cuentas_puc WHERE id = %s", (cuenta_puc_id,)).fetchone()
        if not acc:
            conn.close()
            return jsonify({'ok': False, 'error': 'Cuenta PUC no encontrada'}), 400
        if not acc['acepta_movimiento']:
            conn.close()
            return jsonify({'ok': False, 'error': 'La cuenta %s es mayor (solo consulta): escoja una auxiliar o cree el rubro.' % acc['codigo']}), 400
            
        if acc['maneja_terceros'] and not tercero_id:
            conn.close()
            return jsonify({'ok': False, 'error': 'Esta cuenta requiere la selección de un tercero/proveedor.'}), 400
            
        # Month lock validation
        existing_doc = conn.execute("""
            SELECT fecha, comprobante_id FROM movimientos_contables 
            WHERE negocio_id = %s AND tipo_documento = %s AND numero_documento = %s
            LIMIT 1
        """, (negocio_id, tipo_doc, num_doc)).fetchone()
        
        if existing_doc:
            comp_id = existing_doc['comprobante_id']
            # Compare month and year of existing lines
            existing_date = existing_doc['fecha']
            e_year = existing_date.year if hasattr(existing_date, 'year') else int(str(existing_date).split('-')[0])
            e_month = existing_date.month if hasattr(existing_date, 'month') else int(str(existing_date).split('-')[1])
            
            from datetime import datetime
            parsed_date = datetime.strptime(fecha, '%Y-%m-%d')
            if parsed_date.year != e_year or parsed_date.month != e_month:
                conn.close()
                return jsonify({'ok': False, 'error': 'Los registros de una misma relación de gastos deben pertenecer al mismo mes.'}), 400
        else:
            comp_id = conn.execute("SELECT nextval('seq_comprobante_id')").fetchone()[0]
            
        # Get document type id
        td = conn.execute("SELECT id FROM tipos_documento_negocio WHERE negocio_id = %s AND codigo = %s LIMIT 1", (negocio_id, tipo_doc)).fetchone()
        tipo_doc_id = td['id'] if td else None
        
        centro_utilidad_id = data.get('centro_utilidad_id') or session.get('centro_utilidad_id')
        if not centro_utilidad_id:
            row_def_cu = conn.execute("""
                SELECT id FROM centros_utilidad WHERE negocio_id = %s AND activo = TRUE ORDER BY id ASC LIMIT 1
            """, (negocio_id,)).fetchone()
            if row_def_cu:
                centro_utilidad_id = row_def_cu['id']
            else:
                centro_utilidad_id = 1
        try:
            centro_utilidad_id = int(centro_utilidad_id)
        except Exception:
            centro_utilidad_id = 1

        modalidad_amortizacion = (data.get('modalidad_amortizacion') or 'prorrateo').strip().lower()
        cuota_1_monto = data.get('cuota_1_monto')
        categoria_tipo = (data.get('categoria_tipo') or 'gasto').strip().lower()

        # Clean concept name for account mapping (remove brackets, soportes, notes in parentheses)
        import re
        concepto_raw = (concepto or 'Desembolso').strip()
        concepto_puc_nombre = re.sub(r'\[Soporte:\s*[^\]]+\]', '', concepto_raw, flags=re.IGNORECASE)
        concepto_puc_nombre = re.sub(r'\([^)]+\)$', '', concepto_puc_nombre).strip()
        if not concepto_puc_nombre:
            concepto_puc_nombre = (acc['nombre'] if acc else concepto_raw).strip()

        if categoria_tipo == 'activo':
            pref_costo = '6143'
            pref_act = '1505'
        elif categoria_tipo == 'diferido':
            pref_costo = '6144'
            pref_act = '1705'
        else:
            pref_costo = '6142'
            pref_act = None

        cuenta_id_final = acc['id']
        cuenta_cod_final = str(acc['codigo']).strip()

        # Si no coincide con el prefijo correspondiente a la clasificación elegida, resolver o crear con nombre limpio
        if not cuenta_cod_final.startswith(pref_costo):
            if categoria_tipo == 'gasto' and any(cuenta_cod_final.startswith(p) for p in ['51', '52', '53', '6142']):
                pass # Es cuenta de gasto válida
            else:
                cta_existente = conn.execute("""
                    SELECT id, codigo FROM cuentas_puc 
                    WHERE codigo LIKE %s AND UPPER(TRIM(nombre)) = %s AND activo = true
                      AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL)
                    LIMIT 1
                """, (f"{pref_costo}%", concepto_puc_nombre.upper(), negocio_id)).fetchone()

                if cta_existente:
                    cuenta_id_final = cta_existente['id']
                    cuenta_cod_final = cta_existente['codigo']
                else:
                    cuentas = conn.execute("SELECT codigo FROM cuentas_puc WHERE codigo LIKE %s ORDER BY codigo ASC", (f"{pref_costo}%",)).fetchall()
                    max_num = 0
                    for c in cuentas:
                        cod = str(c['codigo']).strip()
                        if cod.startswith(pref_costo) and len(cod) > len(pref_costo):
                            try:
                                n = int(cod[len(pref_costo):])
                                if n > max_num: max_num = n
                            except: pass
                    siguiente_int = max_num + 1
                    nuevo_cod = f"{pref_costo}{siguiente_int:02d}"

                    row_c = conn.execute("""
                        INSERT INTO cuentas_puc (codigo, nombre, nivel, codigo_padre, naturaleza, acepta_movimiento, maneja_terceros, maneja_documentos, creada_por_negocio_id, revisada, activo)
                        VALUES (%s, %s, 3, %s, 'debito', true, true, false, %s, false, true) RETURNING id
                    """, (nuevo_cod, concepto_puc_nombre, pref_costo, negocio_id)).fetchone()
                    cuenta_id_final = row_c['id']
                    cuenta_cod_final = nuevo_cod

                    if pref_act:
                        cod_act = f"{pref_act}{siguiente_int:02d}"
                        if not conn.execute("SELECT id FROM cuentas_puc WHERE codigo = %s AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) LIMIT 1", (cod_act, negocio_id)).fetchone():
                            conn.execute("""
                                INSERT INTO cuentas_puc (codigo, nombre, nivel, codigo_padre, naturaleza, acepta_movimiento, maneja_terceros, maneja_documentos, creada_por_negocio_id, revisada, activo)
                                VALUES (%s, %s, 3, %s, 'debito', true, true, false, %s, false, true)
                            """, (cod_act, f"{concepto_puc_nombre} (Activo)", pref_act, negocio_id))

        uid = session['usuario_id']
        conn.execute("""
            INSERT INTO movimientos_contables
                (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
                 tipo_documento_id, numero_documento, fecha, tipo_documento, descripcion_general, origen_tipo, centro_utilidad_id,
                 meses_duracion, cuota_numero, cuota_total, modalidad_amortizacion, cuota_1_monto)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """, (negocio_id, comp_id, cuenta_id_final, cuenta_cod_final, concepto, 'debito', monto, uid, tercero_id,
              tipo_doc_id, num_doc, fecha, tipo_doc, 'Relación de Desembolsos', 'gasto', centro_utilidad_id,
              meses_duracion, 1, meses_duracion, modalidad_amortizacion, cuota_1_monto))
              
        conn.commit()
        conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/gastos/linea/<int:line_id>', methods=['DELETE'])
def api_gastos_linea_delete(negocio_id, line_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        # Fetch the line first to check period closed
        line = conn.execute("SELECT fecha FROM movimientos_contables WHERE id = %s AND negocio_id = %s", (line_id, negocio_id)).fetchone()
        if not line:
            conn.close()
            return jsonify({'ok': False, 'error': 'Registro no encontrado'}), 404
            
        _verificar_periodo_cerrado(conn, negocio_id, line['fecha'])
        
        conn.execute("DELETE FROM movimientos_contables WHERE id = %s AND negocio_id = %s", (line_id, negocio_id))
        conn.commit()
        conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/gastos/linea/<int:line_id>/soporte', methods=['PUT', 'PATCH'])
def api_gastos_linea_soporte_put(negocio_id, line_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    nuevo_soporte = (data.get('soporte') or '').strip()
    
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        line = conn.execute("""
            SELECT id, fecha, concepto FROM movimientos_contables 
            WHERE id = %s AND negocio_id = %s
        """, (line_id, negocio_id)).fetchone()
        
        if not line:
            conn.close()
            return jsonify({'ok': False, 'error': 'Registro de gasto no encontrado'}), 404
            
        _verificar_periodo_cerrado(conn, negocio_id, line['fecha'])
        
        concepto_actual = line['concepto'] or ''
        
        import re
        # Extraer nota entre parentesis al final si existe
        match_nota = re.search(r'\(([^)]+)\)$', concepto_actual)
        nota = match_nota.group(1).strip() if match_nota else ''
        
        # Extraer concepto base eliminando [Soporte: ...] y (nota)
        concepto_base = re.sub(r'\[Soporte:\s*[^\]]+\]', '', concepto_actual)
        if nota:
            concepto_base = re.sub(r'\([^)]+\)$', '', concepto_base)
        concepto_base = concepto_base.strip()
        
        # Reconstruir concepto con el nuevo soporte
        nuevo_concepto = concepto_base
        if nuevo_soporte:
            nuevo_concepto += f" [Soporte: {nuevo_soporte}]"
        if nota:
            nuevo_concepto += f" ({nota})"
            
        conn.execute("""
            UPDATE movimientos_contables
            SET concepto = %s
            WHERE id = %s AND negocio_id = %s
        """, (nuevo_concepto, line_id, negocio_id))
        
        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'nuevo_concepto': nuevo_concepto})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/gastos/linea/<int:line_id>/nota', methods=['PUT', 'PATCH'])
def api_gastos_linea_nota_put(negocio_id, line_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    nueva_nota = (data.get('nota') or '').strip()
    
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        line = conn.execute("""
            SELECT id, fecha, concepto FROM movimientos_contables 
            WHERE id = %s AND negocio_id = %s
        """, (line_id, negocio_id)).fetchone()
        
        if not line:
            conn.close()
            return jsonify({'ok': False, 'error': 'Registro de gasto no encontrado'}), 404
            
        _verificar_periodo_cerrado(conn, negocio_id, line['fecha'])
        
        concepto_actual = line['concepto'] or ''
        
        import re
        # Extraer soporte si existe
        match_soporte = re.search(r'\[Soporte:\s*([^\]]+)\]', concepto_actual)
        soporte = match_soporte.group(1).strip() if match_soporte else ''
        
        # Extraer concepto base eliminando [Soporte: ...] y (nota)
        concepto_base = re.sub(r'\[Soporte:\s*[^\]]+\]', '', concepto_actual)
        concepto_base = re.sub(r'\([^)]+\)$', '', concepto_base).strip()
        
        # Reconstruir concepto con soporte y nueva nota
        nuevo_concepto = concepto_base
        if soporte:
            nuevo_concepto += f" [Soporte: {soporte}]"
        if nueva_nota:
            nuevo_concepto += f" ({nueva_nota})"
            
        conn.execute("""
            UPDATE movimientos_contables
            SET concepto = %s
            WHERE id = %s AND negocio_id = %s
        """, (nuevo_concepto, line_id, negocio_id))
        
        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'nuevo_concepto': nuevo_concepto, 'nota': nueva_nota})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/gastos/linea/<int:line_id>/centro', methods=['PUT', 'PATCH'])
def api_gastos_linea_centro_put(negocio_id, line_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    centro_id = data.get('centro_utilidad_id')
    if not centro_id:
        return jsonify({'ok': False, 'error': 'Centro de utilidad requerido'}), 400
    
    from ..db import get_db_connection
    import json
    conn = get_db_connection()
    try:
        line = conn.execute("""
            SELECT id, fecha, comprobante_id, tipo_documento, numero_documento 
            FROM movimientos_contables 
            WHERE id = %s AND negocio_id = %s
        """, (line_id, negocio_id)).fetchone()
        
        if not line:
            conn.close()
            return jsonify({'ok': False, 'error': 'Registro de gasto no encontrado'}), 404
            
        _verificar_periodo_cerrado(conn, negocio_id, line['fecha'])
        
        cid = int(centro_id)
        comp_id = line['comprobante_id']
        tipo_doc = line['tipo_documento']
        num_doc = line['numero_documento']

        # 1. Actualizar la línea y todas las líneas contables vinculadas al comprobante
        if comp_id:
            conn.execute("""
                UPDATE movimientos_contables
                SET centro_utilidad_id = %s
                WHERE comprobante_id = %s AND negocio_id = %s
            """, (cid, comp_id, negocio_id))
        elif tipo_doc and num_doc:
            conn.execute("""
                UPDATE movimientos_contables
                SET centro_utilidad_id = %s
                WHERE (id = %s OR movimiento_origen_id = %s) AND negocio_id = %s
            """, (cid, line_id, line_id, negocio_id))
        else:
            conn.execute("""
                UPDATE movimientos_contables
                SET centro_utilidad_id = %s
                WHERE id = %s AND negocio_id = %s
            """, (cid, line_id, negocio_id))

        # 2. Si es un activo o diferido con amortización futura programada, sincronizar programaciones_contables
        doc_tag = f"{tipo_doc}-{num_doc}" if (tipo_doc and num_doc) else ""
        progs = conn.execute("""
            SELECT id, variables_h FROM programaciones_contables
            WHERE negocio_id = %s AND activo = TRUE
              AND (
                variables_h->>'movimiento_origen_id' = %s
                OR (%s != '' AND variables_h->>'doc_origen' = %s)
              )
        """, (negocio_id, str(line_id), doc_tag, doc_tag)).fetchall()

        for prg in progs:
            vars_h = prg['variables_h'] or {}
            if isinstance(vars_h, str):
                try: vars_h = json.loads(vars_h)
                except: vars_h = {}
            vars_h['centro_utilidad_id'] = cid
            conn.execute("""
                UPDATE programaciones_contables
                SET variables_h = %s::jsonb
                WHERE id = %s
            """, (json.dumps(vars_h), prg['id']))

        conn.commit()
        conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/gastos/linea/<int:line_id>/reclasificar', methods=['PUT', 'PATCH'])
def api_gastos_linea_reclasificar_put(negocio_id, line_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    categoria_tipo = (data.get('categoria_tipo') or 'gasto').strip().lower()
    try:
        meses_duracion = int(data.get('meses_duracion') or (1 if categoria_tipo == 'gasto' else 12))
    except:
        meses_duracion = 1 if categoria_tipo == 'gasto' else 12
    if categoria_tipo == 'gasto':
        meses_duracion = 1
    elif meses_duracion < 2:
        meses_duracion = 2

    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        line = conn.execute("""
            SELECT m.*, p.codigo AS cuenta_codigo, p.nombre AS cuenta_nombre
            FROM movimientos_contables m
            JOIN cuentas_puc p ON p.id = m.cuenta_id
            WHERE m.id = %s AND m.negocio_id = %s
        """, (line_id, negocio_id)).fetchone()
        
        if not line:
            conn.close()
            return jsonify({'ok': False, 'error': 'Registro de desembolso no encontrado'}), 404
            
        _verificar_periodo_cerrado(conn, negocio_id, line['fecha'])
        
        # Determinar nueva cuenta PUC si cambió de categoría
        cuenta_id_final = line['cuenta_id']
        cuenta_cod_final = str(line['cuenta_codigo']).strip()
        
        if categoria_tipo == 'activo':
            pref_costo = '6143'
            pref_act = '1505'
        elif categoria_tipo == 'diferido':
            pref_costo = '6144'
            pref_act = '1705'
        else:
            pref_costo = '6142'
            pref_act = None
            
        # Si la cuenta actual no coincide con el prefijo de la nueva categoría, reasignar / crear subcuenta correspondiente
        if not cuenta_cod_final.startswith(pref_costo):
            concepto_raw = line['concepto'] or 'Desembolso'
            import re
            concepto_base = re.sub(r'\[Soporte:\s*[^\]]+\]', '', concepto_raw)
            concepto_base = re.sub(r'\([^)]+\)$', '', concepto_base).strip()
            
            # Buscar si ya existe una cuenta con ese nombre bajo el nuevo prefijo
            cta_existente = conn.execute("""
                SELECT id, codigo FROM cuentas_puc 
                WHERE codigo LIKE %s AND UPPER(nombre) = %s AND activo = true
                LIMIT 1
            """, (f"{pref_costo}%", concepto_base.upper())).fetchone()
            
            if cta_existente:
                cuenta_id_final = cta_existente['id']
                cuenta_cod_final = cta_existente['codigo']
            else:
                # Buscar siguiente código
                cuentas = conn.execute("""
                    SELECT codigo FROM cuentas_puc WHERE codigo LIKE %s ORDER BY codigo ASC
                """, (f"{pref_costo}%",)).fetchall()
                max_num = 0
                for c in cuentas:
                    cod = str(c['codigo']).strip()
                    if cod.startswith(pref_costo) and len(cod) > len(pref_costo):
                        try:
                            n = int(cod[len(pref_costo):])
                            if n > max_num: max_num = n
                        except: pass
                siguiente_int = max_num + 1
                nuevo_cod = f"{pref_costo}{siguiente_int:02d}"
                
                # Crear cuenta de costo
                row_c = conn.execute("""
                    INSERT INTO cuentas_puc (codigo, nombre, nivel, codigo_padre, naturaleza, acepta_movimiento, maneja_terceros, maneja_documentos, creada_por_negocio_id, revisada, activo)
                    VALUES (%s, %s, 3, %s, 'debito', true, true, false, %s, false, true) RETURNING id
                """, (nuevo_cod, concepto_base, pref_costo, negocio_id)).fetchone()
                cuenta_id_final = row_c['id']
                cuenta_cod_final = nuevo_cod
                
                # Si es activo o diferido, crear cuenta espejo
                if pref_act:
                    cod_act = f"{pref_act}{siguiente_int:02d}"
                    if not conn.execute("SELECT id FROM cuentas_puc WHERE codigo = %s", (cod_act,)).fetchone():
                        conn.execute("""
                            INSERT INTO cuentas_puc (codigo, nombre, nivel, codigo_padre, naturaleza, acepta_movimiento, maneja_terceros, maneja_documentos, creada_por_negocio_id, revisada, activo)
                            VALUES (%s, %s, 3, %s, 'debito', true, true, false, %s, false, true)
                        """, (cod_act, f"{concepto_base} (Activo)", pref_act, negocio_id))

        modalidad = (data.get('modalidad_amortizacion') or 'prorrateo').strip().lower()
        cuota_1_monto = data.get('cuota_1_monto')

        conn.execute("""
            UPDATE movimientos_contables
            SET cuenta_id = %s, cuenta = %s, meses_duracion = %s, cuota_total = %s,
                modalidad_amortizacion = %s, cuota_1_monto = %s
            WHERE id = %s AND negocio_id = %s
        """, (cuenta_id_final, cuenta_cod_final, meses_duracion, meses_duracion, modalidad, cuota_1_monto, line_id, negocio_id))
        
        conn.commit()
        conn.close()
        return jsonify({
            'ok': True,
            'cuenta_id': cuenta_id_final,
            'cuenta_codigo': cuenta_cod_final,
            'meses_duracion': meses_duracion,
            'categoria_tipo': categoria_tipo,
            'modalidad_amortizacion': modalidad,
            'cuota_1_monto': cuota_1_monto
        })
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/gastos/siguiente-codigo', methods=['GET'])
def api_gastos_siguiente_codigo(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    tipo_doc = request.args.get('tipo_doc', '').strip()
    categoria_tipo = (request.args.get('categoria_tipo') or 'gasto').strip().lower()
    
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        
        if categoria_tipo == 'activo':
            prefijo = "6143"
            padre_codigo = "6143"
            padre_nombre = "Amortización Equipos y Planta"
            prefijo_activo = "1505"
        elif categoria_tipo == 'diferido':
            prefijo = "6144"
            padre_codigo = "6144"
            padre_nombre = "Amortización Gastos Anticipados y Diferidos"
            prefijo_activo = "1705"
        else:
            prefijo = "6142"
            padre_codigo = "6142"
            padre_nombre = "Costos de Funcionamiento"
            prefijo_activo = None

        # Consultar cuentas existentes que inicien con el prefijo en cuentas_puc
        cuentas = conn.execute("""
            SELECT codigo FROM cuentas_puc
            WHERE codigo LIKE %s OR (codigo LIKE %s AND %s IS NOT NULL)
            ORDER BY codigo ASC
        """, (f"{prefijo}%", f"{prefijo_activo}%" if prefijo_activo else f"{prefijo}%", prefijo_activo)).fetchall()
        
        max_num = 0
        for c in cuentas:
            cod = str(c['codigo']).strip()
            if cod.startswith(prefijo) and len(cod) > len(prefijo):
                try:
                    sufijo_int = int(cod[len(prefijo):])
                    if sufijo_int > max_num:
                        max_num = sufijo_int
                except ValueError:
                    pass
            if prefijo_activo and cod.startswith(prefijo_activo) and len(cod) > len(prefijo_activo):
                try:
                    sufijo_int = int(cod[len(prefijo_activo):])
                    if sufijo_int > max_num:
                        max_num = sufijo_int
                except ValueError:
                    pass
                    
        siguiente_int = max_num + 1
        siguiente_codigo = f"{prefijo}{siguiente_int:02d}"
        
        while conn.execute("SELECT id FROM cuentas_puc WHERE codigo = %s", (siguiente_codigo,)).fetchone():
            siguiente_int += 1
            siguiente_codigo = f"{prefijo}{siguiente_int:02d}"
            
        padre_row = conn.execute("SELECT nombre FROM cuentas_puc WHERE codigo = %s", (padre_codigo,)).fetchone()
        if padre_row:
            padre_nombre = padre_row['nombre']
            
        conn.close()
        return jsonify({
            'ok': True,
            'siguiente_codigo': siguiente_codigo,
            'siguiente_num': siguiente_int,
            'prefijo': prefijo,
            'prefijo_activo': prefijo_activo,
            'padre_codigo': padre_codigo,
            'padre_nombre': padre_nombre,
            'categoria_tipo': categoria_tipo
        })
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/gastos/concepto/nuevo', methods=['POST'])
def api_gastos_concepto_nuevo_post(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    tipo_doc = (data.get('tipo_doc') or '').strip()
    nombre = (data.get('nombre') or '').strip().upper()
    categoria_tipo = (data.get('categoria_tipo') or 'gasto').strip().lower()
    codigo = (data.get('codigo') or '').strip()
    maneja_terceros = bool(data.get('maneja_terceros', True))
    
    if not tipo_doc:
        return jsonify({'ok': False, 'error': 'Tipo de documento requerido'}), 400
    if not nombre:
        return jsonify({'ok': False, 'error': 'El nombre del rubro o desembolso es requerido'}), 400
        
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        
        td = conn.execute("SELECT id FROM tipos_documento_negocio WHERE negocio_id = %s AND codigo = %s LIMIT 1", (negocio_id, tipo_doc)).fetchone()
        if not td:
            conn.close()
            return jsonify({'ok': False, 'error': f'Tipo de documento {tipo_doc} no encontrado'}), 404
            
        param = conn.execute("SELECT id FROM parametros_contables_negocio WHERE negocio_id = %s AND tipo_doc_id = %s AND activo = true LIMIT 1", (negocio_id, td['id'])).fetchone()
        if not param:
            conn.close()
            return jsonify({'ok': False, 'error': 'Parámetro contable del documento no encontrado'}), 404
            
        param_id = param['id']
        
        if categoria_tipo == 'activo':
            pref_costo = "6143"
            pref_activo = "1505"
        elif categoria_tipo == 'diferido':
            pref_costo = "6144"
            pref_activo = "1705"
        else:
            pref_costo = "6142"
            pref_activo = None

        # Determinar número consecutivo disponible
        if not codigo:
            cuentas = conn.execute("""
                SELECT codigo FROM cuentas_puc
                WHERE codigo LIKE %s OR (codigo LIKE %s AND %s IS NOT NULL)
                ORDER BY codigo ASC
            """, (f"{pref_costo}%", f"{pref_activo}%" if pref_activo else f"{pref_costo}%", pref_activo)).fetchall()
            
            max_num = 0
            for c in cuentas:
                cod = str(c['codigo']).strip()
                if cod.startswith(pref_costo) and len(cod) > len(pref_costo):
                    try:
                        n = int(cod[len(pref_costo):])
                        if n > max_num: max_num = n
                    except ValueError: pass
                if pref_activo and cod.startswith(pref_activo) and len(cod) > len(pref_activo):
                    try:
                        n = int(cod[len(pref_activo):])
                        if n > max_num: max_num = n
                    except ValueError: pass
            
            siguiente_int = max_num + 1
            codigo = f"{pref_costo}{siguiente_int:02d}"
            while conn.execute("SELECT id FROM cuentas_puc WHERE codigo = %s", (codigo,)).fetchone():
                siguiente_int += 1
                codigo = f"{pref_costo}{siguiente_int:02d}"
        else:
            try:
                siguiente_int = int(codigo[-2:])
            except:
                siguiente_int = 1

        # 1. Crear Cuenta de Costo en Clase 6 (6142 / 6143 / 6144)
        existente_costo = conn.execute("SELECT id, codigo, nombre, maneja_terceros FROM cuentas_puc WHERE codigo = %s", (codigo,)).fetchone()
        if existente_costo:
            cuenta_id = existente_costo['id']
        else:
            row_ins = conn.execute("""
                INSERT INTO cuentas_puc
                    (codigo, nombre, nivel, codigo_padre, naturaleza, acepta_movimiento,
                     maneja_terceros, maneja_documentos, creada_por_negocio_id, revisada, activo)
                VALUES
                    (%s, %s, 3, %s, 'debito', true, %s, false, %s, false, true)
                RETURNING id
            """, (codigo, nombre, pref_costo, maneja_terceros, negocio_id)).fetchone()
            cuenta_id = row_ins['id']

        # 2. Si es Activo o Diferido, crear Cuenta Espejo de Balance (1505XX / 1705XX)
        cuenta_activo_id = None
        cuenta_activo_cod = None
        if pref_activo:
            cuenta_activo_cod = f"{pref_activo}{siguiente_int:02d}"
            existente_act = conn.execute("SELECT id FROM cuentas_puc WHERE codigo = %s", (cuenta_activo_cod,)).fetchone()
            if existente_act:
                cuenta_activo_id = existente_act['id']
            else:
                row_act = conn.execute("""
                    INSERT INTO cuentas_puc
                        (codigo, nombre, nivel, codigo_padre, naturaleza, acepta_movimiento,
                         maneja_terceros, maneja_documentos, creada_por_negocio_id, revisada, activo)
                    VALUES
                        (%s, %s, 3, %s, 'debito', true, %s, false, %s, false, true)
                    RETURNING id
                """, (cuenta_activo_cod, f"{nombre} (Activo)", pref_activo, maneja_terceros, negocio_id)).fetchone()
                cuenta_activo_id = row_act['id']
            
        # 3. Asociar Cuenta de Costo a parametros_lineas_contables
        linea_existente = conn.execute("""
            SELECT id FROM parametros_lineas_contables
            WHERE parametro_id = %s AND cuenta_puc_id = %s AND activo = true
        """, (param_id, cuenta_id)).fetchone()
        
        if not linea_existente:
            max_orden_row = conn.execute("SELECT COALESCE(MAX(orden), 0) AS max_ord FROM parametros_lineas_contables WHERE parametro_id = %s", (param_id,)).fetchone()
            nuevo_orden = (max_orden_row['max_ord'] or 0) + 1
            conn.execute("""
                INSERT INTO parametros_lineas_contables
                    (parametro_id, cuenta_puc_id, tipo_mov, origen, orden, activo)
                VALUES
                    (%s, %s, 'D', 'M', %s, true)
            """, (param_id, cuenta_id, nuevo_orden))
            
        conn.commit()
        conn.close()
        
        return jsonify({
            'ok': True,
            'cuenta_puc_id': cuenta_id,
            'cuenta_codigo': codigo,
            'cuenta_nombre': nombre,
            'cuenta_activo_id': cuenta_activo_id,
            'cuenta_activo_codigo': cuenta_activo_cod,
            'categoria_tipo': categoria_tipo,
            'maneja_terceros': maneja_terceros
        })
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/gastos/relacion/fecha', methods=['PUT'])
def api_gastos_fecha_put(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    tipo_doc = (data.get('tipo_doc') or '').strip()
    num_doc = (data.get('num_doc') or '').strip()
    fecha = data.get('fecha') or None
    
    if not tipo_doc or not num_doc or not fecha:
        return jsonify({'ok': False, 'error': 'Faltan campos requeridos'}), 400
        
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _verificar_periodo_cerrado(conn, negocio_id, fecha)
        
        # Check if there is an existing line to verify period open for old date as well
        first_row = conn.execute("""
            SELECT fecha FROM movimientos_contables 
            WHERE negocio_id = %s AND tipo_documento = %s AND numero_documento = %s
            LIMIT 1
        """, (negocio_id, tipo_doc, num_doc)).fetchone()
        
        if first_row:
            _verificar_periodo_cerrado(conn, negocio_id, first_row['fecha'])
            # Update date of all entries in the relation
            conn.execute("""
                UPDATE movimientos_contables SET fecha = %s 
                WHERE negocio_id = %s AND tipo_documento = %s AND numero_documento = %s
            """, (fecha, negocio_id, tipo_doc, num_doc))
            conn.commit()
            
        conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/gastos/cierre', methods=['POST'])
def api_gastos_cierre_post(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    tipo_doc = (data.get('tipo_doc') or '').strip()
    num_doc = (data.get('num_doc') or '').strip()
    pagos = data.get('pagos')
    metodo_pago_codigo = (data.get('metodo_pago') or '').strip()
    
    if not tipo_doc or not num_doc:
        return jsonify({'ok': False, 'error': 'Faltan campos requeridos (tipo_doc, num_doc)'}), 400
        
    from ..db import get_db_connection
    from datetime import datetime, date
    import json
    try:
        conn = get_db_connection()
        
        # Sum total debits of this relation
        rows = conn.execute("""
            SELECT comprobante_id, MAX(fecha) AS fecha, SUM(monto) AS total_deb, MAX(tipo_documento_id) AS tipo_doc_id
            FROM movimientos_contables
            WHERE negocio_id = %s AND tipo_documento = %s AND numero_documento = %s AND tipo IN ('debito', 'D')
            GROUP BY comprobante_id
        """, (negocio_id, tipo_doc, num_doc)).fetchone()
        
        if not rows or not rows['total_deb'] or float(rows['total_deb']) <= 0:
            conn.close()
            return jsonify({'ok': False, 'error': 'La relación de desembolsos no contiene líneas contables a cerrar.'}), 400
            
        monto_total_deb = float(rows['total_deb'])
        fecha = rows['fecha']
        comp_id = rows['comprobante_id']
        tipo_doc_id = rows['tipo_doc_id']
        _verificar_periodo_cerrado(conn, negocio_id, fecha)
        
        # Tercero fallback de las líneas del documento
        t_fallback_row = conn.execute("""
            SELECT tercero_id FROM movimientos_contables 
            WHERE negocio_id = %s AND tipo_documento = %s AND numero_documento = %s AND tercero_id IS NOT NULL 
            ORDER BY id ASC LIMIT 1
        """, (negocio_id, tipo_doc, num_doc)).fetchone()
        tercero_default_rel = t_fallback_row['tercero_id'] if t_fallback_row else None

        # Normalizar lista de pagos
        if not pagos or not isinstance(pagos, list):
            if not metodo_pago_codigo:
                conn.close()
                return jsonify({'ok': False, 'error': 'Debe especificar el método de pago para el cierre.'}), 400
            pagos = [{
                'metodo_pago': metodo_pago_codigo,
                'monto': monto_total_deb,
                'tercero_id': data.get('tercero_id') or tercero_default_rel,
                'documento_cruce': data.get('documento_cruce')
            }]

        pagos_procesados = []
        suma_pagos = 0.0
        for p in pagos:
            m_cod = (p.get('metodo_pago') or '').strip()
            m_monto = float(p.get('monto') or 0)
            if m_monto <= 0:
                continue
            suma_pagos += m_monto
            
            pm = conn.execute("""
                SELECT COALESCE(cuenta_gastos_id, cuenta_id) AS cuenta_gastos_id 
                FROM parametros_metodos_pago_negocio 
                WHERE negocio_id = %s AND metodo_codigo = %s
            """, (negocio_id, m_cod)).fetchone()
            
            if not pm or not pm['cuenta_gastos_id']:
                conn.close()
                return jsonify({'ok': False, 'error': f"El método de pago '{m_cod}' no tiene configurada una cuenta contable en los parámetros."}), 400
                
            cuenta_puc_id = pm['cuenta_gastos_id']
            acc = conn.execute("""
                SELECT id, codigo, nombre, COALESCE(maneja_terceros, false) AS maneja_terceros, COALESCE(maneja_documentos, false) AS maneja_documentos 
                FROM cuentas_puc WHERE id = %s
            """, (cuenta_puc_id,)).fetchone()
            if not acc:
                conn.close()
                return jsonify({'ok': False, 'error': f"Cuenta PUC de egreso para '{m_cod}' no encontrada"}), 400
                
            p_tercero_id = p.get('tercero_id') or tercero_default_rel
            if acc['maneja_terceros'] and not p_tercero_id:
                conn.close()
                return jsonify({'ok': False, 'error': f"El método '{m_cod}' ({acc['codigo']} - {acc['nombre']}) exige especificar un Tercero / Proveedor."}), 400
                
            pagos_procesados.append({
                'metodo_pago': m_cod,
                'monto': m_monto,
                'cuenta_id': acc['id'],
                'cuenta_codigo': acc['codigo'],
                'maneja_terceros': acc['maneja_terceros'],
                'maneja_documentos': acc['maneja_documentos'],
                'tercero_id': p_tercero_id,
                'documento_cruce': (p.get('documento_cruce') or '').strip()
            })

        if not pagos_procesados:
            conn.close()
            return jsonify({'ok': False, 'error': 'No hay métodos de pago con montos válidos.'}), 400

        if abs(suma_pagos - monto_total_deb) > 0.05:
            conn.close()
            return jsonify({'ok': False, 'error': f"La suma de los métodos de pago (${suma_pagos:,.2f}) no coincide con el total de la relación (${monto_total_deb:,.2f})."}), 400

        metodo_principal = pagos_procesados[0]['metodo_pago']
            
        # Obtener todas las líneas de débito de esta relación para procesar amortizaciones multi-mes
        lineas_deb = conn.execute("""
            SELECT id, cuenta, cuenta_id, concepto, monto, COALESCE(meses_duracion, 1) AS meses_duracion,
                   tercero_id, centro_utilidad_id, fecha,
                   COALESCE(modalidad_amortizacion, 'prorrateo') AS modalidad_amortizacion, cuota_1_monto
            FROM movimientos_contables
            WHERE negocio_id = %s AND tipo_documento = %s AND numero_documento = %s AND tipo IN ('debito', 'D')
            ORDER BY id ASC
        """, (negocio_id, tipo_doc, num_doc)).fetchall()

        uid = session['usuario_id']
        parsed_fecha = datetime.strptime(str(fecha)[:10], '%Y-%m-%d').date() if isinstance(fecha, str) else fecha

        for l in lineas_deb:
            meses = int(l['meses_duracion'])
            if meses > 1:
                monto_total = float(l['monto'])
                es_prorrateado = (l.get('modalidad_amortizacion') != 'fija')
                cuota_1_override = l.get('cuota_1_monto')
                cronograma_info = _calcular_cronograma_amortizacion(
                    monto_total, parsed_fecha, meses,
                    es_prorrateado=es_prorrateado,
                    cuota_1_override=cuota_1_override
                )
                cuota_1 = cronograma_info['cuota_1']
                saldo_activo = cronograma_info['saldo_activo_inicial']
                total_cuotas_conteo = cronograma_info['cuotas_total_conteo']
                cod_str = str(l['cuenta']).strip()
                
                # Determinar cuenta de activo correspondiente (1505XX / 1705XX)
                if cod_str.startswith('6143') and len(cod_str) >= 6:
                    cod_activo = f"1505{cod_str[4:]}"
                elif cod_str.startswith('6144') and len(cod_str) >= 6:
                    cod_activo = f"1705{cod_str[4:]}"
                elif cod_str.startswith('1505'):
                    cod_activo = cod_str
                elif cod_str.startswith('1705'):
                    cod_activo = cod_str
                else:
                    cod_activo = "150501"

                # Obtener cuenta_activo_id
                cta_act_row = conn.execute("SELECT id FROM cuentas_puc WHERE codigo = %s AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) LIMIT 1", (cod_activo, negocio_id)).fetchone()
                if not cta_act_row:
                    row_act_new = conn.execute("""
                        INSERT INTO cuentas_puc (codigo, nombre, nivel, codigo_padre, naturaleza, acepta_movimiento, maneja_terceros, maneja_documentos, creada_por_negocio_id, revisada, activo)
                        VALUES (%s, %s, 3, %s, 'debito', true, true, false, %s, false, true) RETURNING id
                    """, (cod_activo, f"Activo {cod_activo}", cod_activo[:4], negocio_id)).fetchone()
                    cuenta_activo_id = row_act_new['id']
                else:
                    cuenta_activo_id = cta_act_row['id']

                # 1. Ajustar movimiento original para que solo guarde la Cuota 1 en la 6
                conn.execute("""
                    UPDATE movimientos_contables
                    SET monto = %s, cuota_numero = 1, cuota_total = %s, metodo_desembolso = %s
                    WHERE id = %s
                """, (cuota_1, total_cuotas_conteo, metodo_principal, l['id']))

                # 2. Insertar línea de Saldo de Activo (1505 / 1705)
                conn.execute("""
                    INSERT INTO movimientos_contables
                        (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
                         tipo_documento_id, numero_documento, fecha, tipo_documento, descripcion_general, origen_tipo, centro_utilidad_id,
                         meses_duracion, cuota_numero, cuota_total, movimiento_origen_id, metodo_desembolso)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """, (negocio_id, comp_id, cuenta_activo_id, cod_activo, f"Saldo por amortizar - {l['concepto']}", 'debito',
                      saldo_activo, uid, l['tercero_id'], tipo_doc_id, num_doc, fecha, tipo_doc,
                      'Relación de Desembolsos - Saldo Activo', 'gasto', l['centro_utilidad_id'],
                      meses, 1, total_cuotas_conteo, l['id'], metodo_principal))

                # 3. Crear Programación Recurrente para los meses 2..N
                from dateutil.relativedelta import relativedelta
                from datetime import time, datetime
                parsed_fecha = datetime.strptime(str(fecha)[:10], '%Y-%m-%d').date() if isinstance(fecha, str) else fecha
                proxima_fecha = parsed_fecha + relativedelta(months=1)
                dia_c = proxima_fecha.day
                cuotas_restantes = total_cuotas_conteo - 1
                hora_ejec = '08:00'
                proximo_ejec = datetime.combine(proxima_fecha, time(8, 0))
                
                prog_vars = {
                    'cuenta_debito': cod_str,
                    'cuenta_credito': cod_activo,
                    'monto_cuota': cronograma_info['cuota_intermedia'],
                    'cuota_final': cronograma_info['cuota_final'],
                    'cuotas_restantes': cuotas_restantes,
                    'cuota_total': total_cuotas_conteo,
                    'cronograma': cronograma_info['cronograma'][1:],
                    'concepto': l['concepto'],
                    'tercero_id': l['tercero_id'],
                    'centro_utilidad_id': l['centro_utilidad_id'],
                    'doc_origen': f"{tipo_doc}-{num_doc}",
                    'movimiento_origen_id': l['id'],
                    'fecha_inicio': parsed_fecha.isoformat(),
                    'proxima_fecha_cuota': proxima_fecha.isoformat()
                }

                conn.execute("""
                    INSERT INTO programaciones_contables
                        (negocio_id, tipo_doc_id, descripcion, frecuencia, dia_mes, hora, variables_h, activo, proximo_ejecutado)
                    VALUES (%s, %s, %s, 'mensual', %s, %s, %s, TRUE, %s)
                """, (negocio_id, tipo_doc_id, f"Amortización mensual {l['concepto']} ({meses} meses)", dia_c, hora_ejec, json.dumps(prog_vars), proximo_ejec))
            else:
                conn.execute("UPDATE movimientos_contables SET metodo_desembolso = %s WHERE id = %s", (metodo_principal, l['id']))

        # Obtener centro_utilidad_id predominante de esta relación
        row_cu = conn.execute("""
            SELECT centro_utilidad_id FROM movimientos_contables
            WHERE negocio_id = %s AND tipo_documento = %s AND numero_documento = %s AND centro_utilidad_id IS NOT NULL
            LIMIT 1
        """, (negocio_id, tipo_doc, num_doc)).fetchone()
        centro_id_cierre = row_cu['centro_utilidad_id'] if row_cu and row_cu['centro_utilidad_id'] else 1

        # Asentar Créditos de Contrapartida para cada método en el reparto
        for p in pagos_procesados:
            if p['maneja_documentos'] and p['tercero_id']:
                num_cruce = p['documento_cruce'] or f"{tipo_doc}-{num_doc}"
                conn.execute("""
                    INSERT INTO saldo_por_documentos
                        (negocio_id, tercero_id, cuenta_id, tipo_documento, numero_documento,
                         monto_original, saldo, usuario_id, fecha_hora, tipo_documento_id, notas)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW(), %s, %s)
                    ON CONFLICT (negocio_id, tercero_id, cuenta_id, tipo_documento, numero_documento)
                    DO UPDATE SET saldo = saldo_por_documentos.saldo + EXCLUDED.saldo, updated_at = NOW()
                """, (negocio_id, p['tercero_id'], p['cuenta_id'], tipo_doc, num_cruce,
                      p['monto'], p['monto'], uid, tipo_doc_id, f"Cierre Relación Desembolsos - {p['metodo_pago']}"))

            conn.execute("""
                INSERT INTO movimientos_contables
                    (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
                     tipo_documento_id, numero_documento, fecha, tipo_documento, descripcion_general, origen_tipo, centro_utilidad_id, metodo_desembolso)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (negocio_id, comp_id, p['cuenta_id'], p['cuenta_codigo'], f"Cierre relación desembolsos - Contrapartida {p['metodo_pago']}", 'credito',
                  p['monto'], uid, p['tercero_id'], tipo_doc_id, num_doc, fecha, tipo_doc, 'Relación de Desembolsos cerrada', 'gasto', centro_id_cierre, p['metodo_pago']))
              
        # Increment consecutive number of the document type
        conn.execute("""
            UPDATE tipos_documento_negocio 
            SET consecutivo = COALESCE(consecutivo, 0) + 1 
            WHERE negocio_id = %s AND codigo = %s
        """, (negocio_id, tipo_doc))
        
        conn.commit()
        conn.close()
        return jsonify({
            'ok': True,
            'mensaje': f'Relación {tipo_doc} #{num_doc} cerrada exitosamente.',
            'tipo_doc': tipo_doc,
            'num_doc': num_doc,
            'comprobante_id': comp_id
        })
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/gastos/linea/<int:line_id>/cierre-individual', methods=['POST'])
def api_gastos_linea_cierre_individual_post(negocio_id, line_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    pagos = data.get('pagos')
    metodo_pago_codigo = (data.get('metodo_pago') or '').strip()
        
    from ..db import get_db_connection
    from datetime import datetime
    import json
    try:
        conn = get_db_connection()
        
        # 1. Obtener la línea a liquidar
        line = conn.execute("""
            SELECT m.*, tdn.codigo AS tipo_doc_codigo, tdn.id AS tdn_id, COALESCE(tdn.consecutivo, 0) AS consecutivo_actual
            FROM movimientos_contables m
            JOIN tipos_documento_negocio tdn ON tdn.id = m.tipo_documento_id
            WHERE m.id = %s AND m.negocio_id = %s
        """, (line_id, negocio_id)).fetchone()
        
        if not line:
            conn.close()
            return jsonify({'ok': False, 'error': 'Línea de desembolso no encontrada'}), 404
            
        _verificar_periodo_cerrado(conn, negocio_id, line['fecha'])
        
        tipo_doc = line['tipo_documento']
        num_doc_actual = line['numero_documento']
        comp_id_actual = line['comprobante_id']
        tipo_doc_id = line['tipo_documento_id']
        monto_linea = float(line['monto'])
        fecha = line['fecha']
        parsed_fecha = datetime.strptime(str(fecha)[:10], '%Y-%m-%d').date() if isinstance(fecha, str) else fecha
        meses = int(line['meses_duracion'] or 1)
        uid = session['usuario_id']

        # Normalizar lista de pagos
        if not pagos or not isinstance(pagos, list):
            if not metodo_pago_codigo:
                conn.close()
                return jsonify({'ok': False, 'error': 'Debe especificar el método de pago para la liquidación.'}), 400
            pagos = [{
                'metodo_pago': metodo_pago_codigo,
                'monto': monto_linea,
                'tercero_id': data.get('tercero_id') or line['tercero_id'],
                'documento_cruce': data.get('documento_cruce') or data.get('soporte')
            }]

        pagos_procesados = []
        suma_pagos = 0.0
        for p in pagos:
            m_cod = (p.get('metodo_pago') or '').strip()
            m_monto = float(p.get('monto') or 0)
            if m_monto <= 0:
                continue
            suma_pagos += m_monto

            pm = conn.execute("""
                SELECT COALESCE(cuenta_gastos_id, cuenta_id) AS cuenta_gastos_id 
                FROM parametros_metodos_pago_negocio 
                WHERE negocio_id = %s AND metodo_codigo = %s
            """, (negocio_id, m_cod)).fetchone()
            
            if not pm or not pm['cuenta_gastos_id']:
                conn.close()
                return jsonify({'ok': False, 'error': f"El método de pago '{m_cod}' no tiene cuenta configurada."}), 400
                
            cuenta_puc_id = pm['cuenta_gastos_id']
            acc = conn.execute("""
                SELECT id, codigo, nombre, COALESCE(maneja_terceros, false) AS maneja_terceros, COALESCE(maneja_documentos, false) AS maneja_documentos 
                FROM cuentas_puc WHERE id = %s
            """, (cuenta_puc_id,)).fetchone()
            if not acc:
                conn.close()
                return jsonify({'ok': False, 'error': f"Cuenta PUC de desembolso para '{m_cod}' no encontrada"}), 400

            p_tercero_id = p.get('tercero_id') or line['tercero_id']
            if acc['maneja_terceros'] and not p_tercero_id:
                conn.close()
                return jsonify({'ok': False, 'error': f"El método '{m_cod}' ({acc['codigo']} - {acc['nombre']}) exige especificar un Tercero / Proveedor."}), 400

            pagos_procesados.append({
                'metodo_pago': m_cod,
                'monto': m_monto,
                'cuenta_id': acc['id'],
                'cuenta_codigo': acc['codigo'],
                'maneja_terceros': acc['maneja_terceros'],
                'maneja_documentos': acc['maneja_documentos'],
                'tercero_id': p_tercero_id or line['tercero_id'],
                'documento_cruce': (p.get('documento_cruce') or p.get('soporte') or '').strip()
            })

        if not pagos_procesados:
            conn.close()
            return jsonify({'ok': False, 'error': 'No hay métodos de pago con montos válidos.'}), 400

        if abs(suma_pagos - monto_linea) > 0.05:
            conn.close()
            return jsonify({'ok': False, 'error': f"La suma de los métodos (${suma_pagos:,.2f}) no coincide con el total de la línea (${monto_linea:,.2f})."}), 400

        metodo_principal = pagos_procesados[0]['metodo_pago']
        tercero_principal = pagos_procesados[0]['tercero_id'] or line['tercero_id']

        # Actualizar tercero_id en el débito si se especificó
        if tercero_principal and tercero_principal != line['tercero_id']:
            conn.execute("UPDATE movimientos_contables SET tercero_id = %s WHERE id = %s", (tercero_principal, line_id))

        # 3. Procesar multi-mes si aplica
        if meses > 1:
            es_prorrateado = (line.get('modalidad_amortizacion') != 'fija')
            cuota_1_override = line.get('cuota_1_monto')
            cronograma_info = _calcular_cronograma_amortizacion(
                monto_linea, parsed_fecha, meses,
                es_prorrateado=es_prorrateado,
                cuota_1_override=cuota_1_override
            )
            cuota_1 = cronograma_info['cuota_1']
            saldo_activo = cronograma_info['saldo_activo_inicial']
            total_cuotas_conteo = cronograma_info['cuotas_total_conteo']
            cod_str = str(line['cuenta']).strip()
            
            if cod_str.startswith('6143') and len(cod_str) >= 6:
                cod_activo = f"1505{cod_str[4:]}"
            elif cod_str.startswith('6144') and len(cod_str) >= 6:
                cod_activo = f"1705{cod_str[4:]}"
            else:
                cod_activo = "150501"

            cta_act_row = conn.execute("SELECT id FROM cuentas_puc WHERE codigo = %s AND (creada_por_negocio_id = %s OR creada_por_negocio_id IS NULL) LIMIT 1", (cod_activo, negocio_id)).fetchone()
            if not cta_act_row:
                row_act_new = conn.execute("""
                    INSERT INTO cuentas_puc (codigo, nombre, nivel, codigo_padre, naturaleza, acepta_movimiento, maneja_terceros, maneja_documentos, creada_por_negocio_id, revisada, activo)
                    VALUES (%s, %s, 3, %s, 'debito', true, true, false, %s, false, true) RETURNING id
                """, (cod_activo, f"Activo {cod_activo}", cod_activo[:4], negocio_id)).fetchone()
                cuenta_activo_id = row_act_new['id']
            else:
                cuenta_activo_id = cta_act_row['id']

            conn.execute("""
                UPDATE movimientos_contables
                SET monto = %s, cuota_numero = 1, cuota_total = %s, metodo_desembolso = %s
                WHERE id = %s
            """, (cuota_1, total_cuotas_conteo, metodo_principal, line_id))

            conn.execute("""
                INSERT INTO movimientos_contables
                    (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
                     tipo_documento_id, numero_documento, fecha, tipo_documento, descripcion_general, origen_tipo, centro_utilidad_id,
                     meses_duracion, cuota_numero, cuota_total, movimiento_origen_id, metodo_desembolso)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (negocio_id, comp_id_actual, cuenta_activo_id, cod_activo, f"Saldo por amortizar - {line['concepto']}", 'debito',
                  saldo_activo, uid, tercero_principal, tipo_doc_id, num_doc_actual, fecha, tipo_doc,
                  'Liquidación Individual - Saldo Activo', 'gasto', line['centro_utilidad_id'],
                  meses, 1, total_cuotas_conteo, line_id, metodo_principal))

            # Programación recurrente
            from dateutil.relativedelta import relativedelta
            from datetime import time, datetime
            parsed_fecha = datetime.strptime(str(fecha)[:10], '%Y-%m-%d').date() if isinstance(fecha, str) else fecha
            proxima_fecha = parsed_fecha + relativedelta(months=1)
            dia_c = proxima_fecha.day
            cuotas_restantes = total_cuotas_conteo - 1
            hora_ejec = '08:00'
            proximo_ejec = datetime.combine(proxima_fecha, time(8, 0))
            prog_vars = {
                'cuenta_debito': cod_str,
                'cuenta_credito': cod_activo,
                'monto_cuota': cronograma_info['cuota_intermedia'],
                'cuota_final': cronograma_info['cuota_final'],
                'cuotas_restantes': cuotas_restantes,
                'cuota_total': total_cuotas_conteo,
                'cronograma': cronograma_info['cronograma'][1:],
                'concepto': line['concepto'],
                'tercero_id': tercero_principal,
                'centro_utilidad_id': line['centro_utilidad_id'],
                'doc_origen': f"{tipo_doc}-{num_doc_actual}",
                'movimiento_origen_id': line_id,
                'fecha_inicio': parsed_fecha.isoformat(),
                'proxima_fecha_cuota': proxima_fecha.isoformat()
            }
            conn.execute("""
                INSERT INTO programaciones_contables
                    (negocio_id, tipo_doc_id, descripcion, frecuencia, dia_mes, hora, variables_h, activo, proximo_ejecutado)
                VALUES (%s, %s, %s, 'mensual', %s, %s, %s, TRUE, %s)
            """, (negocio_id, tipo_doc_id, f"Amortización mensual {line['concepto']} ({meses} meses)", dia_c, hora_ejec, json.dumps(prog_vars), proximo_ejec))
        else:
            conn.execute("UPDATE movimientos_contables SET metodo_desembolso = %s WHERE id = %s", (metodo_principal, line_id))

        # 4. Asentar Créditos de Pago para cada método en el reparto
        for p in pagos_procesados:
            if p['maneja_documentos'] and p['tercero_id']:
                num_cruce = p['documento_cruce'] or f"{tipo_doc}-{num_doc_actual}"
                conn.execute("""
                    INSERT INTO saldo_por_documentos
                        (negocio_id, tercero_id, cuenta_id, tipo_documento, numero_documento,
                         monto_original, saldo, usuario_id, fecha_hora, tipo_documento_id, notas)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW(), %s, %s)
                    ON CONFLICT (negocio_id, tercero_id, cuenta_id, tipo_documento, numero_documento)
                    DO UPDATE SET saldo = saldo_por_documentos.saldo + EXCLUDED.saldo, updated_at = NOW()
                """, (negocio_id, p['tercero_id'], p['cuenta_id'], tipo_doc, num_cruce,
                      p['monto'], p['monto'], uid, tipo_doc_id, f"Liquidación Individual - {line['concepto']} - {p['metodo_pago']}"))

            conn.execute("""
                INSERT INTO movimientos_contables
                    (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
                     tipo_documento_id, numero_documento, fecha, tipo_documento, descripcion_general, origen_tipo, centro_utilidad_id, metodo_desembolso)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (negocio_id, comp_id_actual, p['cuenta_id'], p['cuenta_codigo'], f"Liquidación Individual - Contrapartida {p['metodo_pago']}", 'credito',
                  p['monto'], uid, p['tercero_id'], tipo_doc_id, num_doc_actual, fecha, tipo_doc, 'Liquidación Individual Desembolso', 'gasto', line['centro_utilidad_id'] or 1, p['metodo_pago']))

        # 5. Fijar el consecutivo cerrado en num_doc_actual y calcular el nuevo_consecutivo abierto
        try:
            num_actual_int = int(num_doc_actual)
        except (ValueError, TypeError):
            num_actual_int = int(line.get('consecutivo_actual') or 0)
            
        consecutivo_cerrado = num_actual_int
        nuevo_consecutivo = str(consecutivo_cerrado + 1)
        
        conn.execute("""
            UPDATE tipos_documento_negocio SET consecutivo = %s WHERE negocio_id = %s AND codigo = %s
        """, (consecutivo_cerrado, negocio_id, tipo_doc))

        # 6. Reasignar las demás líneas abiertas restantes a un nuevo comprobante_id y nuevo_consecutivo
        resto_abiertas = conn.execute("""
            SELECT id FROM movimientos_contables
            WHERE negocio_id = %s AND tipo_documento = %s AND numero_documento = %s
              AND id != %s 
              AND movimiento_origen_id IS NULL
              AND tipo IN ('debito', 'D') AND (origen_tipo != 'cierre' OR origen_tipo IS NULL)
        """, (negocio_id, tipo_doc, num_doc_actual, line_id)).fetchall()

        if resto_abiertas:
            nuevo_comp_id = conn.execute("SELECT nextval('seq_comprobante_id')").fetchone()[0]
            ids_resto = tuple(r['id'] for r in resto_abiertas)
            conn.execute("""
                UPDATE movimientos_contables
                SET numero_documento = %s, comprobante_id = %s
                WHERE id IN %s
            """, (nuevo_consecutivo, nuevo_comp_id, ids_resto))

        conn.commit()
        conn.close()
        return jsonify({
            'ok': True,
            'mensaje': f'Línea liquidada exitosamente bajo {tipo_doc} #{num_doc_actual}. Relación activa avanzada a #{nuevo_consecutivo}.',
            'tipo_doc': tipo_doc,
            'num_doc': num_doc_actual,
            'num_doc_cerrado': num_doc_actual,
            'nuevo_num_doc': nuevo_consecutivo,
            'comprobante_id': comp_id_actual
        })
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/gastos/reprocesar-historico', methods=['POST'])
def api_gastos_reprocesar_historico_post(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    movimiento_id = data.get('movimiento_id')
    categoria_tipo = (data.get('categoria_tipo') or 'activo').strip().lower()
    try:
        meses = int(data.get('meses_duracion') or 12)
    except:
        meses = 12
    if meses < 2:
        return jsonify({'ok': False, 'error': 'El plazo de redistribución debe ser de mínimo 2 meses'}), 400
        
    metodo_desembolso = data.get('nuevo_metodo_desembolso') or None
    
    from ..db import get_db_connection
    from datetime import datetime, date
    from dateutil.relativedelta import relativedelta
    import json
    try:
        conn = get_db_connection()
        
        # 1. Obtener el movimiento histórico a reprocesar
        mc = conn.execute("""
            SELECT m.*, p.codigo AS cuenta_codigo, p.nombre AS cuenta_nombre
            FROM movimientos_contables m
            JOIN cuentas_puc p ON p.id = m.cuenta_id
            WHERE m.id = %s AND m.negocio_id = %s
        """, (movimiento_id, negocio_id)).fetchone()
        
        if not mc:
            conn.close()
            return jsonify({'ok': False, 'error': 'Movimiento contable no encontrado'}), 404
            
        monto_total = float(mc['monto'])
        fecha_orig = mc['fecha']
        parsed_fecha_orig = datetime.strptime(str(fecha_orig)[:10], '%Y-%m-%d').date() if isinstance(fecha_orig, str) else fecha_orig
        tipo_doc_orig = mc['tipo_documento'] or 'GAS'
        num_doc_orig = str(mc['numero_documento'] or '1')
        comp_id_orig = mc['comprobante_id']
        tipo_doc_id = mc['tipo_documento_id']
        uid = session['usuario_id']
        concepto_orig = mc['concepto'] or 'Desembolso'

        # 2. Determinar cuentas simétricas (6143 / 1505 o 6144 / 1705)
        if categoria_tipo == 'diferido':
            pref_costo, pref_activo = '6144', '1705'
            nombre_cat = 'Diferidos'
        else:
            pref_costo, pref_activo = '6143', '1505'
            nombre_cat = 'Equipos'

        # Buscar el siguiente consecutivo de subcuenta libre
        cuentas_exist = conn.execute("""
            SELECT codigo FROM cuentas_puc WHERE codigo LIKE %s OR codigo LIKE %s ORDER BY codigo ASC
        """, (f"{pref_costo}%", f"{pref_activo}%")).fetchall()
        
        max_num = 0
        for c in cuentas_exist:
            cod = str(c['codigo']).strip()
            if cod.startswith(pref_costo) and len(cod) > len(pref_costo):
                try:
                    n = int(cod[len(pref_costo):])
                    if n > max_num: max_num = n
                except: pass
        siguiente_int = max_num + 1
        cod_costo = f"{pref_costo}{siguiente_int:02d}"
        cod_activo = f"{pref_activo}{siguiente_int:02d}"

        # Crear cuenta costo si no existe
        row_c = conn.execute("SELECT id FROM cuentas_puc WHERE codigo = %s", (cod_costo,)).fetchone()
        if not row_c:
            row_c_new = conn.execute("""
                INSERT INTO cuentas_puc (codigo, nombre, nivel, codigo_padre, naturaleza, acepta_movimiento, maneja_terceros, maneja_documentos, creada_por_negocio_id, revisada, activo)
                VALUES (%s, %s, 3, %s, 'debito', true, true, false, %s, false, true) RETURNING id
            """, (cod_costo, concepto_orig, pref_costo, negocio_id)).fetchone()
            cuenta_costo_id = row_c_new['id']
        else:
            cuenta_costo_id = row_c['id']

        # Crear cuenta activo si no existe
        row_a = conn.execute("SELECT id FROM cuentas_puc WHERE codigo = %s", (cod_activo,)).fetchone()
        if not row_a:
            row_a_new = conn.execute("""
                INSERT INTO cuentas_puc (codigo, nombre, nivel, codigo_padre, naturaleza, acepta_movimiento, maneja_terceros, maneja_documentos, creada_por_negocio_id, revisada, activo)
                VALUES (%s, %s, 3, %s, 'debito', true, true, false, %s, false, true) RETURNING id
            """, (cod_activo, f"{concepto_orig} (Activo)", pref_activo, negocio_id)).fetchone()
            cuenta_activo_id = row_a_new['id']
        else:
            cuenta_activo_id = row_a['id']

        # 3. Cálculos de amortización
        es_prorrateado = bool(data.get('es_prorrateado', True))
        cuota_1_override = data.get('cuota_1')
        cronograma_info = _calcular_cronograma_amortizacion(
            monto_total, parsed_fecha_orig, meses,
            es_prorrateado=es_prorrateado,
            cuota_1_override=cuota_1_override
        )
        cuota_1 = cronograma_info['cuota_1']
        saldo_activo_inicial = cronograma_info['saldo_activo_inicial']
        total_cuotas_conteo = cronograma_info['cuotas_total_conteo']
        cronograma_lista = cronograma_info['cronograma']

        # 4. Ajustar el movimiento original en la fecha de compra (solo Cuota 1)
        conn.execute("""
            UPDATE movimientos_contables
            SET cuenta_id = %s, cuenta = %s, monto = %s, meses_duracion = %s, cuota_numero = 1, cuota_total = %s
            WHERE id = %s
        """, (cuenta_costo_id, cod_costo, cuota_1, meses, total_cuotas_conteo, movimiento_id))

        # 5. Insertar saldo de activo en el comprobante original
        conn.execute("""
            INSERT INTO movimientos_contables
                (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
                 tipo_documento_id, numero_documento, fecha, tipo_documento, descripcion_general, origen_tipo, centro_utilidad_id,
                 meses_duracion, cuota_numero, cuota_total, movimiento_origen_id)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """, (negocio_id, comp_id_orig, cuenta_activo_id, cod_activo, f"Saldo activo por amortizar - {concepto_orig}", 'debito',
              saldo_activo_inicial, uid, mc['tercero_id'], tipo_doc_id, num_doc_orig, fecha_orig, tipo_doc_orig,
              'Reprocesamiento Histórico - Saldo Activo', 'gasto', mc['centro_utilidad_id'],
              meses, 1, total_cuotas_conteo, movimiento_id))

        # 6. Calcular meses transcurridos entre la fecha de compra y hoy
        hoy = date.today()
        cuotas_generadas = 1
        sufijo_idx = 1
        proxima_fecha = parsed_fecha_orig + relativedelta(months=1)

        for item_cuota in cronograma_lista[1:]:
            if proxima_fecha > hoy:
                break
            cuotas_generadas += 1
            monto_cuota_actual = item_cuota['monto']
            num_cuota_actual = item_cuota['numero']
            doc_versionado = f"{num_doc_orig}-{sufijo_idx}"
            while conn.execute("SELECT 1 FROM movimientos_contables WHERE negocio_id = %s AND tipo_documento = %s AND numero_documento = %s LIMIT 1", (negocio_id, tipo_doc_orig, doc_versionado)).fetchone():
                sufijo_idx += 1
                doc_versionado = f"{num_doc_orig}-{sufijo_idx}"
            sufijo_idx += 1

            new_comp_id = conn.execute("SELECT nextval('seq_comprobante_id')").fetchone()[0]

            # Débito: Gasto Clase 6
            conn.execute("""
                INSERT INTO movimientos_contables
                    (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
                     tipo_documento_id, numero_documento, fecha, tipo_documento, descripcion_general, origen_tipo, centro_utilidad_id,
                     meses_duracion, cuota_numero, cuota_total, movimiento_origen_id)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (negocio_id, new_comp_id, cuenta_costo_id, cod_costo, f"Amortización Cuota {num_cuota_actual}/{total_cuotas_conteo} - {concepto_orig}", 'debito',
                  monto_cuota_actual, uid, mc['tercero_id'], tipo_doc_id, doc_versionado, proxima_fecha, tipo_doc_orig,
                  f"Amortización Cuota {num_cuota_actual}", 'amortizacion', mc['centro_utilidad_id'],
                  meses, num_cuota_actual, total_cuotas_conteo, movimiento_id))

            # Crédito: Reducción de Activo
            conn.execute("""
                INSERT INTO movimientos_contables
                    (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, registrado_por, tercero_id,
                     tipo_documento_id, numero_documento, fecha, tipo_documento, descripcion_general, origen_tipo, centro_utilidad_id,
                     meses_duracion, cuota_numero, cuota_total, movimiento_origen_id)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (negocio_id, new_comp_id, cuenta_activo_id, cod_activo, f"Amortización Cuota {num_cuota_actual}/{total_cuotas_conteo} - {concepto_orig}", 'credito',
                  monto_cuota_actual, uid, mc['tercero_id'], tipo_doc_id, doc_versionado, proxima_fecha, tipo_doc_orig,
                  f"Amortización Cuota {num_cuota_actual}", 'amortizacion', mc['centro_utilidad_id'],
                  meses, num_cuota_actual, total_cuotas_conteo, movimiento_id))

            proxima_fecha = proxima_fecha + relativedelta(months=1)

        # 7. Si quedan cuotas futuras pendientes, programar en programaciones_contables
        cuotas_restantes = total_cuotas_conteo - cuotas_generadas
        if cuotas_restantes > 0:
            dia_c = parsed_fecha_orig.day
            hora_ejec = '08:00'
            proximo_ejec_dt = datetime.combine(proxima_fecha, datetime.min.time().replace(hour=8))
            prog_vars = {
                'cuenta_debito': cod_costo,
                'cuenta_credito': cod_activo,
                'monto_cuota': cronograma_info['cuota_intermedia'],
                'cuota_final': cronograma_info['cuota_final'],
                'cuotas_restantes': cuotas_restantes,
                'cuota_total': total_cuotas_conteo,
                'cronograma': cronograma_lista[cuotas_generadas:],
                'concepto': concepto_orig,
                'tercero_id': mc['tercero_id'],
                'centro_utilidad_id': mc['centro_utilidad_id'],
                'doc_origen': f"{tipo_doc_orig}-{num_doc_orig}",
                'movimiento_origen_id': movimiento_id,
                'fecha_inicio': parsed_fecha_orig.isoformat(),
                'proxima_fecha_cuota': proxima_fecha.isoformat()
            }
            conn.execute("""
                INSERT INTO programaciones_contables
                    (negocio_id, tipo_doc_id, descripcion, frecuencia, dia_mes, hora, variables_h, activo, proximo_ejecutado)
                VALUES (%s, %s, %s, 'mensual', %s, %s, %s, TRUE, %s)
            """, (negocio_id, tipo_doc_id, f"Amortización mensual {concepto_orig} ({meses} meses)", dia_c, hora_ejec, json.dumps(prog_vars), proximo_ejec_dt))

        conn.commit()
        conn.close()
        return jsonify({
            'ok': True,
            'mensaje': f'Gasto histórico redistribuido exitosamente a {meses} meses ({cuotas_generadas} cuota(s) asentadas hasta la fecha).',
            'cuotas_asentadas': cuotas_generadas,
            'cuotas_restantes': cuotas_restantes,
            'doc_base': f"{tipo_doc_orig} #{num_doc_orig}"
        })
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/auditoria', methods=['GET'])
def api_auditoria_contable(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        from .inventarios import _num_documento_limpio, _nombre_tipo_doc
        _td_rows = conn.execute("SELECT id, codigo, nombre FROM tipos_documento_negocio WHERE negocio_id = %s", (negocio_id,)).fetchall()
        _td_nom = {r['id']: r['nombre'] for r in _td_rows}
        _td_cod = {r['id']: r['codigo'] for r in _td_rows}
        _td_por_cod = {str(r['codigo']).lower(): r['nombre'] for r in _td_rows if r['codigo']}
        _td_por_nom = {str(r['nombre']).lower(): r['nombre'] for r in _td_rows if r['nombre']}
        reglas = []

        # Regla 1: Cuentas padre (codigo < 6 chars) en movimientos
        filas = conn.execute("""
            SELECT m.id, m.cuenta_id, p.codigo, p.nombre, p.nivel,
                   m.concepto, m.tipo, m.monto, m.fecha,
                   m.tipo_documento, m.numero_documento, m.comprobante_id, m.tipo_documento_id AS td_id
            FROM movimientos_contables m
            LEFT JOIN cuentas_puc p ON p.id = m.cuenta_id
            WHERE m.negocio_id = %s
              AND p.codigo IS NOT NULL
              AND LENGTH(REPLACE(p.codigo, '.', '')) < 6
            ORDER BY m.fecha DESC, m.id DESC
            LIMIT 100
        """, (negocio_id,)).fetchall()

        if filas:
            items = []
            for f in filas:
                d = dict(f)
                if d.get('fecha'):
                    d['fecha'] = d['fecha'].strftime('%Y-%m-%d') if hasattr(d['fecha'], 'strftime') else str(d['fecha'])
                d['tipo_documento'] = _nombre_tipo_doc(d.get('td_id'), d.get('tipo_documento'), _td_nom, _td_por_cod, _td_por_nom, por_defecto=d.get('tipo_documento'))
                d['numero_documento'] = _num_documento_limpio(d.get('numero_documento'), d.get('td_id'), _td_cod)
                items.append(d)
            reglas.append({
                'codigo': 'CUENTA_PADRE',
                'nombre': 'Cuentas padre en movimientos',
                'descripcion': f'{len(items)} registro(s) usando cuentas de nivel padre (< 6 caracteres). Estas cuentas no deberían tener movimientos directos.',
                'gravedad': 'alta',
                'items': items
            })

        conn.close()
        return jsonify({'ok': True, 'reglas': reglas})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ═════════════════════════════════════════════════════════════════════
# ESTADO DE RESULTADOS GERENCIAL (P&G EN LENGUAJE NATURAL)
# ═════════════════════════════════════════════════════════════════════

@bp.route('/api/contabilidad/<int:negocio_id>/estado-resultados', methods=['GET'])
def api_estado_resultados_get(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
        
    from datetime import datetime, date
    hoy = datetime.now().date()
    primer_dia_mes = hoy.replace(day=1)
    
    fecha_desde = request.args.get('desde') or primer_dia_mes.strftime('%Y-%m-%d')
    fecha_hasta = request.args.get('hasta') or hoy.strftime('%Y-%m-%d')
    centro_utilidad_id = request.args.get('centro_utilidad_id')
    centro_id = None
    if centro_utilidad_id and centro_utilidad_id.strip() not in ('', 'todas', 'todos', 'consolidado'):
        try:
            centro_id = int(centro_utilidad_id)
        except (ValueError, TypeError):
            centro_id = None
    
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        f_d = datetime.strptime(fecha_desde, '%Y-%m-%d').date()
        f_h = datetime.strptime(fecha_hasta, '%Y-%m-%d').date()
        
        # 1. Identificar meses cubiertos y su estado de cierre
        meses_set = []
        cur_y, cur_m = f_d.year, f_d.month
        end_y, end_m = f_h.year, f_h.month
        
        while (cur_y < end_y) or (cur_y == end_y and cur_m <= end_m):
            meses_set.append(f"{cur_y:04d}-{cur_m:02d}")
            cur_m += 1
            if cur_m > 12:
                cur_m = 1
                cur_y += 1
                
        MESES_ES = ["", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]
        periodos_info = []
        for p in meses_set:
            row_cierre = conn.execute("SELECT comprobante_id FROM cierres_periodos WHERE negocio_id = %s AND periodo = %s", (negocio_id, p)).fetchone()
            y, m = int(p[:4]), int(p[5:7])
            periodos_info.append({
                'periodo': p,
                'nombre': f"{MESES_ES[m]} {y}",
                'cerrado': bool(row_cierre)
            })
            
        # 2. Consultar orden guardado por drag & drop
        orden_guardado = {}
        has_pref = conn.execute("SELECT 1 FROM information_schema.tables WHERE table_name = 'preferencias_estado_resultados'").fetchone()
        if has_pref:
            pref_row = conn.execute("SELECT orden_items FROM preferencias_estado_resultados WHERE negocio_id = %s", (negocio_id,)).fetchone()
            if pref_row and pref_row['orden_items']:
                orden_guardado = pref_row['orden_items']
                
        # 3. Consulta exhaustiva de cuentas 4, 5, 6 y 7
        cond_cu = ""
        params_movs = [negocio_id, fecha_desde, fecha_hasta]
        if centro_id:
            cond_cu = " AND mc.centro_utilidad_id = %s"
            params_movs.append(centro_id)

        movs = conn.execute(f"""
            SELECT 
                p.id AS cuenta_id,
                p.codigo AS cuenta_codigo,
                p.nombre AS cuenta_nombre,
                p.naturaleza,
                COALESCE(SUM(CASE WHEN mc.tipo IN ('debito', 'D') THEN mc.monto ELSE 0 END), 0) AS total_debito,
                COALESCE(SUM(CASE WHEN mc.tipo IN ('credito', 'C') THEN mc.monto ELSE 0 END), 0) AS total_credito
            FROM movimientos_contables mc
            JOIN cuentas_puc p ON p.codigo = mc.cuenta
            WHERE mc.negocio_id = %s
              AND mc.fecha >= %s AND mc.fecha <= %s
              AND (mc.origen_tipo != 'cierre' OR mc.origen_tipo IS NULL)
              AND SUBSTRING(mc.cuenta, 1, 1) IN ('4', '5', '6', '7')
              {cond_cu}
            GROUP BY p.id, p.codigo, p.nombre, p.naturaleza
            ORDER BY p.codigo ASC
        """, tuple(params_movs)).fetchall()

        # 3.1 Consulta de detalle de movimientos (notas, comprobantes, terceros y valores)
        movs_detalle = conn.execute(f"""
            SELECT 
                mc.id,
                mc.cuenta AS cuenta_codigo,
                p.id AS cuenta_id,
                mc.fecha,
                mc.numero_documento,
                mc.tipo_documento,
                mc.concepto,
                mc.descripcion_general,
                mc.tipo,
                mc.monto,
                mc.meses_duracion,
                mc.cuota_numero,
                mc.cuota_total,
                mc.movimiento_origen_id,
                t.nombre AS tercero_nombre
            FROM movimientos_contables mc
            JOIN cuentas_puc p ON p.codigo = mc.cuenta
            LEFT JOIN terceros t ON t.id = mc.tercero_id
            WHERE mc.negocio_id = %s
              AND mc.fecha >= %s AND mc.fecha <= %s
              AND (mc.origen_tipo != 'cierre' OR mc.origen_tipo IS NULL)
              AND SUBSTRING(mc.cuenta, 1, 1) IN ('4', '5', '6', '7')
              {cond_cu}
            ORDER BY mc.fecha DESC, mc.id DESC
        """, tuple(params_movs)).fetchall()

        import re
        detalles_por_cuenta = {}
        for row in movs_detalle:
            cid = row['cuenta_id']
            if cid not in detalles_por_cuenta:
                detalles_por_cuenta[cid] = []
            
            raw_concepto = (row['concepto'] or '').strip()
            raw_doc = (row['numero_documento'] or '').strip()
            
            # 1. Extraer soporte si viene en [Soporte: ...]
            soporte = raw_doc
            match_soporte = re.search(r'\[Soporte:\s*([^\]]+)\]', raw_concepto, re.IGNORECASE)
            if match_soporte:
                soporte = match_soporte.group(1).strip()
                concepto_clean = re.sub(r'\[Soporte:\s*[^\]]+\]', '', raw_concepto, flags=re.IGNORECASE).strip()
            else:
                concepto_clean = raw_concepto
                
            # 2. Extraer nota explicativa si viene entre paréntesis (Nota...)
            match_nota = re.search(r'\(([^)]+)\)', concepto_clean)
            if match_nota:
                nota = match_nota.group(1).strip()
                subrubro = re.sub(r'\([^)]+\)', '', concepto_clean).strip()
            else:
                nota = concepto_clean
                subrubro = concepto_clean

            detalles_por_cuenta[cid].append({
                'id': row['id'],
                'fecha': row['fecha'].strftime('%Y-%m-%d') if row['fecha'] else '',
                'soporte': soporte,
                'documento': raw_doc,
                'tipo_documento': row['tipo_documento'],
                'tercero': (row['tercero_nombre'] or '').strip(),
                'subrubro': subrubro,
                'nota': nota,
                'concepto_raw': raw_concepto,
                'tipo': row['tipo'],
                'monto': float(row['monto'] or 0),
                'meses_duracion': row['meses_duracion'],
                'cuota_numero': row['cuota_numero'],
                'cuota_total': row['cuota_total'],
                'movimiento_origen_id': row['movimiento_origen_id'],
                'cuenta_codigo': row['cuenta_codigo']
            })
        
        secciones = {
            'ingresos_ventas': [],
            'ingresos_ajustes_favor': [],
            'costos_ventas_directas': [],
            'costos_ajustes_contra': [],
            'costos_operativos': [],
            'gastos_operacionales': [],
            'no_operacionales_ingresos': [],
            'no_operacionales_gastos': []
        }
        
        for m in movs:
            cod = str(m['cuenta_codigo']).strip()
            nom = str(m['cuenta_nombre']).strip()
            deb = float(m['total_debito'])
            cred = float(m['total_credito'])
            
            if cod.startswith('4'):
                neto = cred - deb
            else:
                neto = deb - cred
                
            if abs(neto) < 0.001:
                continue
                
            item = {
                'cuenta_id': m['cuenta_id'],
                'codigo': cod,
                'nombre': nom,
                'monto': round(neto, 2),
                'detalles': detalles_por_cuenta.get(m['cuenta_id'], [])
            }
            
            if cod.startswith('4141'):
                secciones['ingresos_ajustes_favor'].append(item)
            elif cod.startswith('41'):
                secciones['ingresos_ventas'].append(item)
            elif cod.startswith('42') or cod.startswith('48'):
                secciones['no_operacionales_ingresos'].append(item)
            elif cod.startswith('4'):
                secciones['ingresos_ventas'].append(item)
            elif cod.startswith('6140'):
                secciones['costos_ventas_directas'].append(item)
            elif cod.startswith('6141'):
                secciones['costos_ajustes_contra'].append(item)
            elif cod.startswith('6') or cod.startswith('7'):
                secciones['costos_operativos'].append(item)
            elif cod.startswith('53') or cod.startswith('54') or cod.startswith('59'):
                secciones['no_operacionales_gastos'].append(item)
            elif cod.startswith('5'):
                secciones['gastos_operacionales'].append(item)
                
        # Aplicar orden personalizado si existe
        for sec_key, items in secciones.items():
            if sec_key in orden_guardado:
                order_list = orden_guardado[sec_key]
                order_map = {cid: idx for idx, cid in enumerate(order_list)}
                items.sort(key=lambda x: order_map.get(x['cuenta_id'], 999999))
                
        # Cálculos de Subtotales y Márgenes
        sub_ing_ventas = sum(x['monto'] for x in secciones['ingresos_ventas'])
        sub_ing_ajustes = sum(x['monto'] for x in secciones['ingresos_ajustes_favor'])
        total_ingresos_operacionales = round(sub_ing_ventas + sub_ing_ajustes, 2)
        
        sub_cost_ventas = sum(x['monto'] for x in secciones['costos_ventas_directas'])
        sub_cost_ajustes = sum(x['monto'] for x in secciones['costos_ajustes_contra'])
        total_costo_mercancia = round(sub_cost_ventas + sub_cost_ajustes, 2)
        
        margen_contribucion = round(total_ingresos_operacionales - total_costo_mercancia, 2)
        margen_contribucion_pct = round((margen_contribucion / total_ingresos_operacionales * 100), 2) if total_ingresos_operacionales > 0 else 0.0
        
        total_costos_operativos = round(sum(x['monto'] for x in secciones['costos_operativos']), 2)
        utilidad_operativa = round(margen_contribucion - total_costos_operativos, 2)
        utilidad_operativa_pct = round((utilidad_operativa / total_ingresos_operacionales * 100), 2) if total_ingresos_operacionales > 0 else 0.0
        
        total_gastos = round(sum(x['monto'] for x in secciones['gastos_operacionales']), 2)
        utilidad_antes_no_op = round(utilidad_operativa - total_gastos, 2)
        
        total_no_op_ing = round(sum(x['monto'] for x in secciones['no_operacionales_ingresos']), 2)
        total_no_op_gas = round(sum(x['monto'] for x in secciones['no_operacionales_gastos']), 2)
        
        resultado_neto = round(utilidad_antes_no_op + total_no_op_ing - total_no_op_gas, 2)
        resultado_neto_pct = round((resultado_neto / total_ingresos_operacionales * 100), 2) if total_ingresos_operacionales > 0 else 0.0
        
        # 4. Auditoría Comercial vs Contable (Semáforo)
        from .inventarios import _query_reporte_ventas_costos
        datos_com = _query_reporte_ventas_costos(conn, negocio_id, fecha_desde, fecha_hasta, centro_utilidad_id=centro_id)
        ventas_com = round(sum(d['total_venta'] for d in datos_com), 2)
        costos_com = round(sum(d['total_costo'] for d in datos_com), 2)
        
        dif_v = round(ventas_com - sub_ing_ventas, 2)
        dif_c = round(costos_com - sub_cost_ventas, 2)
        cuadrado = abs(dif_v) < 1.0 and abs(dif_c) < 1.0
        
        # 5. Obtener metadata del centro de utilidad si aplica
        centro_info = None
        if centro_id:
            cu_row = conn.execute("SELECT id, codigo, nombre, color_badge FROM centros_utilidad WHERE id = %s AND negocio_id = %s", (centro_id, negocio_id)).fetchone()
            if cu_row:
                centro_info = {'id': cu_row['id'], 'codigo': cu_row['codigo'], 'nombre': cu_row['nombre'], 'color': cu_row['color_badge']}

        conn.close()
        
        return jsonify({
            'ok': True,
            'rango': {'desde': fecha_desde, 'hasta': fecha_hasta},
            'centro_utilidad': centro_info,
            'periodos': periodos_info,
            'auditoria': {
                'cuadrado': cuadrado,
                'ventas_comercial': ventas_com,
                'ventas_contable': sub_ing_ventas,
                'diferencia_ventas': dif_v,
                'costos_comercial': costos_com,
                'costos_contable': sub_cost_ventas,
                'diferencia_costos': dif_c
            },
            'kpis': {
                'total_ingresos': total_ingresos_operacionales,
                'total_costo_mercancia': total_costo_mercancia,
                'margen_contribucion': margen_contribucion,
                'margen_contribucion_pct': margen_contribucion_pct,
                'total_costos_operativos': total_costos_operativos,
                'utilidad_operativa': utilidad_operativa,
                'utilidad_operativa_pct': utilidad_operativa_pct,
                'total_gastos': total_gastos,
                'total_no_op_ingresos': total_no_op_ing,
                'total_no_op_gastos': total_no_op_gas,
                'resultado_neto': resultado_neto,
                'resultado_neto_pct': resultado_neto_pct
            },
            'subtotales': {
                'ingresos_ventas': sub_ing_ventas,
                'ingresos_ajustes_favor': sub_ing_ajustes,
                'costos_ventas_directas': sub_cost_ventas,
                'costos_ajustes_contra': sub_cost_ajustes,
                'costos_operativos': total_costos_operativos,
                'gastos_operacionales': total_gastos,
                'no_operacionales_ingresos': total_no_op_ing,
                'no_operacionales_gastos': total_no_op_gas
            },
            'secciones': secciones
        })
        
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


_ER_COMP_SECS = ['ingresos_ventas', 'ingresos_ajustes_favor', 'costos_ventas_directas',
                 'costos_ajustes_contra', 'costos_operativos', 'gastos_operacionales',
                 'no_operacionales_ingresos', 'no_operacionales_gastos']


def _er_comp_seccion(cod):
    """Mapeo cuenta->seccion PyG (espejo de api_estado_resultados_get)."""
    if cod.startswith('4141'):
        return 'ingresos_ajustes_favor'
    if cod.startswith('41'):
        return 'ingresos_ventas'
    if cod.startswith('42') or cod.startswith('48'):
        return 'no_operacionales_ingresos'
    if cod.startswith('4'):
        return 'ingresos_ventas'
    if cod.startswith('6140'):
        return 'costos_ventas_directas'
    if cod.startswith('6141'):
        return 'costos_ajustes_contra'
    if cod.startswith('6') or cod.startswith('7'):
        return 'costos_operativos'
    if cod.startswith('53') or cod.startswith('54') or cod.startswith('59'):
        return 'no_operacionales_gastos'
    return 'gastos_operacionales'


def _er_comp_kpis(iv, ia, cv, ca, co, ga, ni, ng):
    """KPIs PyG (espejo de api_estado_resultados_get)."""
    ti = round(iv + ia, 2)
    tc = round(cv + ca, 2)
    mc = round(ti - tc, 2)
    cop = round(co, 2)
    uo = round(mc - cop, 2)
    tg = round(ga, 2)
    uan = round(uo - tg, 2)
    tni = round(ni, 2)
    tng = round(ng, 2)
    rn = round(uan + tni - tng, 2)
    return {
        'total_ingresos': ti,
        'total_costo_mercancia': tc,
        'margen_contribucion': mc,
        'margen_contribucion_pct': round(mc / ti * 100, 2) if ti > 0 else 0.0,
        'total_costos_operativos': cop,
        'utilidad_operativa': uo,
        'utilidad_operativa_pct': round(uo / ti * 100, 2) if ti > 0 else 0.0,
        'total_gastos': tg,
        'total_no_op_ingresos': tni,
        'total_no_op_gastos': tng,
        'resultado_neto': rn,
        'resultado_neto_pct': round(rn / ti * 100, 2) if ti > 0 else 0.0,
    }


def _er_comp_rango(periodo):
    """(desde, hasta) ISO para 'AAAA-MM' (cubre diciembre->enero)."""
    yy, mm = int(periodo[:4]), int(periodo[5:7])
    d1 = _date(yy, mm, 1)
    nxt = _date(yy + (1 if mm == 12 else 0), (1 if mm == 12 else mm + 1), 1)
    return (d1.isoformat(), (nxt - _td(days=1)).isoformat())


@bp.route('/api/contabilidad/<int:negocio_id>/estado-resultados-comparativo', methods=['GET'])
def api_estado_resultados_comparativo(negocio_id):
    """PyG comparativo multi-mes. Espejo de api_estado_resultados_get: mismas
    clases 4-7, sin cierres, mismo mapeo de secciones por prefijo y mismos
    KPIs; matriz por mes para la pagina sobria desk."""
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    import re as _re
    from datetime import datetime as _dtm, date as _date, timedelta as _td
    meses_q = (request.args.get('meses') or '').strip()
    meses = [m.strip() for m in meses_q.split(',') if m.strip()]
    if not meses:
        hoy = _dtm.now().date()
        meses = []
        yy, mm = hoy.year, hoy.month
        for _ in range(3):
            meses.append("%04d-%02d" % (yy, mm))
            mm -= 1
            if mm < 1:
                mm = 12
                yy -= 1
        meses.reverse()
    if len(meses) > 6:
        return jsonify({'ok': False, 'error': 'Maximo 6 meses por consulta'}), 400
    if any(not _re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])', m) for m in meses):
        return jsonify({'ok': False, 'error': 'Mes invalido (AAAA-MM)'}), 400
    centro_id = None
    _cu = request.args.get('centro_utilidad_id')
    if _cu and _cu.strip() not in ('', 'todas', 'todos', 'consolidado'):
        try:
            centro_id = int(_cu)
        except (ValueError, TypeError):
            centro_id = None
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        _MESES = ["", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
                  "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]
        rangos = {}
        for p in meses:
            rangos[p] = _er_comp_rango(p)
        cond_cu = ""
        params = [negocio_id, rangos[meses[0]][0], rangos[meses[-1]][1]]
        if centro_id:
            cond_cu = " AND mc.centro_utilidad_id = %s"
            params.append(centro_id)
        rows = conn.execute("""
            SELECT p.id AS cuenta_id, p.codigo AS cuenta_codigo, p.nombre AS cuenta_nombre,
                   to_char(mc.fecha, 'YYYY-MM') AS mes,
                   COALESCE(SUM(CASE WHEN mc.tipo IN ('debito', 'D') THEN mc.monto ELSE 0 END), 0) AS deb,
                   COALESCE(SUM(CASE WHEN mc.tipo IN ('credito', 'C') THEN mc.monto ELSE 0 END), 0) AS cred
            FROM movimientos_contables mc
            JOIN cuentas_puc p ON p.codigo = mc.cuenta
            WHERE mc.negocio_id = %s
              AND mc.fecha >= %s AND mc.fecha <= %s
              AND (mc.origen_tipo != 'cierre' OR mc.origen_tipo IS NULL)
              AND SUBSTRING(mc.cuenta, 1, 1) IN ('4', '5', '6', '7')
              {cond_cu}
            GROUP BY p.id, p.codigo, p.nombre, to_char(mc.fecha, 'YYYY-MM')
            ORDER BY p.codigo ASC
        """.replace('{cond_cu}', cond_cu), tuple(params)).fetchall()

        cuentas = {}
        for r in rows:
            mes = r['mes']
            if mes not in rangos:
                continue
            cod = str(r['cuenta_codigo']).strip()
            d = float(r['deb'] or 0)
            c = float(r['cred'] or 0)
            neto = (c - d) if cod.startswith('4') else (d - c)
            k = (cod, str(r['cuenta_nombre']).strip())
            e = cuentas.setdefault(k, {'seccion': _er_comp_seccion(cod),
                                      'valores': {m: 0.0 for m in meses}})
            e['valores'][mes] = round(e['valores'][mes] + neto, 2)
        filas = []
        for (cod, nom), e in sorted(cuentas.items()):
            tot = round(sum(e['valores'].values()), 2)
            if abs(tot) < 0.005 and all(abs(v) < 0.005 for v in e['valores'].values()):
                continue
            filas.append({'seccion': e['seccion'], 'codigo': cod, 'nombre': nom,
                          'valores': e['valores'], 'total': tot})

        def _sub(sec):
            per = {m: round(sum(f['valores'][m] for f in filas if f['seccion'] == sec), 2)
                   for m in meses}
            return {'meses': per, 'total': round(sum(per.values()), 2)}

        sub = {s: _sub(s) for s in _ER_COMP_SECS}


        kpis_meses = {m: _er_comp_kpis(*(sub[s]['meses'][m] for s in _ER_COMP_SECS)) for m in meses}
        kpis_total = _er_comp_kpis(*(sub[s]['total'] for s in _ER_COMP_SECS))
        meses_info = []
        for p in meses:
            yy, mm = int(p[:4]), int(p[5:7])
            cer = conn.execute("SELECT comprobante_id FROM cierres_periodos WHERE negocio_id = %s AND periodo = %s",
                               (negocio_id, p)).fetchone()
            meses_info.append({'periodo': p, 'nombre': "%s %d" % (_MESES[mm], yy),
                               'cerrado': bool(cer)})
        conn.close()
        return jsonify({'ok': True, 'meses': meses_info,
                        'centro_utilidad_id': centro_id,
                        'filas': filas, 'subtotales': sub,
                        'kpis': {'meses': kpis_meses, 'total': kpis_total}})
    except Exception as e:
        try:
            conn.close()
        except Exception:
            pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/estado-resultados/orden', methods=['POST'])
def api_estado_resultados_orden_post(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
        
    data = request.get_json() or {}
    orden = data.get('orden') or {}
    
    import json
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS preferencias_estado_resultados (
                negocio_id INTEGER PRIMARY KEY REFERENCES terceros(id),
                orden_items JSONB DEFAULT '{}',
                updated_at TIMESTAMP DEFAULT NOW()
            )
        """)
        conn.execute("""
            INSERT INTO preferencias_estado_resultados (negocio_id, orden_items, updated_at)
            VALUES (%s, %s, NOW())
            ON CONFLICT (negocio_id) DO UPDATE
                SET orden_items = EXCLUDED.orden_items, updated_at = NOW()
        """, (negocio_id, json.dumps(orden)))
        conn.commit()
        conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


def _clean_pdf_text(t):
    if not t:
        return ""
    replacements = {
        "•": "|", "—": "-", "–": "-", "“": '"', "”": '"', "’": "'", "‘": "'",
        "…": "...", "≥": ">=", "≤": "<=", "≠": "!=", "±": "+/-", "×": "x"
    }
    s = str(t)
    for k, v in replacements.items():
        s = s.replace(k, v)
    return s.encode('latin-1', 'replace').decode('latin-1')


def _fmt_money_pdf(val, show_cents=True):
    if val is None:
        val = 0
    val = float(val)
    sign = "-" if val < 0 else ""
    val_abs = abs(val)
    if show_cents:
        parts = f"{val_abs:,.2f}".split(".")
        int_part = parts[0].replace(",", ".")
        dec_part = parts[1]
        return f"{sign}${int_part},{dec_part}"
    else:
        int_part = f"{round(val_abs):,}".replace(",", ".")
        return f"{sign}${int_part}"


def _fmt_pct_pdf(val):
    if val is None:
        return "0.0%"
    return f"{float(val):.1f}%"


@bp.route('/api/contabilidad/<int:negocio_id>/estado-resultados/pdf', methods=['GET'])
def api_estado_resultados_pdf(negocio_id):
    if not session.get('usuario_id'):
        return "No autorizado", 403

    try:
        from datetime import datetime
        from fpdf import FPDF
        from flask import Response
    except ImportError:
        return "PDF no disponible", 500

    resp_json = api_estado_resultados_get(negocio_id).get_json()
    if not resp_json.get('ok'):
        return resp_json.get('error', 'Error al generar reporte'), 500

    from ..db import get_db_connection
    conn = get_db_connection()
    negocio = conn.execute("SELECT nombre, telefono, direccion FROM terceros WHERE id = %s", (negocio_id,)).fetchone()
    conn.close()

    rango = resp_json['rango']
    kpis = resp_json['kpis']
    sec = resp_json['secciones']
    subs = resp_json['subtotales']
    total_ingresos_base = max(kpis['total_ingresos'], 0.001)

    cu_info = resp_json.get('centro_utilidad')

    class FinancialReportPDF(FPDF):
        def __init__(self, *args, **kwargs):
            super().__init__(format='letter', unit='mm', *args, **kwargs)
            self.set_auto_page_break(auto=True, margin=18)
            self.alias_nb_pages()

        def header(self):
            # Línea superior de acento corporativo
            self.set_fill_color(15, 23, 42) # Slate 900
            self.rect(14, 10, 188, 2, style='F')

            # Bloque Izquierdo: Identidad Empresarial
            self.set_xy(14, 14)
            self.set_font('Helvetica', 'B', 15)
            self.set_text_color(15, 23, 42)
            nombre_negocio = _clean_pdf_text(negocio['nombre'] if negocio else 'EMPRESA').upper()
            self.cell(110, 7, nombre_negocio, align='L')

            # Bloque Derecho: Ficha Técnica en tarjeta redondeada
            box_x = 128
            box_y = 14
            box_w = 74
            box_h = 24
            self.set_fill_color(248, 250, 252) # Slate 50
            self.set_draw_color(226, 232, 240) # Slate 200
            self.rect(box_x, box_y, box_w, box_h, style='DF', round_corners=True, corner_radius=2.5)

            self.set_xy(box_x + 3, box_y + 2.5)
            self.set_font('Helvetica', 'B', 9.5)
            self.set_text_color(15, 23, 42)
            self.cell(box_w - 6, 4.5, "ESTADO DE RESULTADOS", align='R')

            self.set_xy(box_x + 3, box_y + 7)
            self.set_font('Helvetica', 'I', 7)
            self.set_text_color(100, 116, 139)
            sub_pg = f"P&G: {cu_info['codigo']} - {cu_info['nombre']}" if cu_info else "P&G Gerencial | Consolidado"
            self.cell(box_w - 6, 3.5, _clean_pdf_text(sub_pg), align='R')

            self.set_xy(box_x + 3, box_y + 11.5)
            self.set_font('Helvetica', 'B', 7.5)
            self.set_text_color(30, 41, 59)
            rango_str = f"Período: {rango.get('desde', '')} al {rango.get('hasta', '')}"
            self.cell(box_w - 6, 4, _clean_pdf_text(rango_str), align='R')

            self.set_xy(box_x + 3, box_y + 16.5)
            self.set_font('Helvetica', '', 6.5)
            self.set_text_color(148, 163, 184)
            emision_str = f"Emisión: {datetime.now().strftime('%d/%m/%Y %H:%M')}"
            self.cell(box_w - 6, 3.5, _clean_pdf_text(emision_str), align='R')

            # Datos secundarios del negocio debajo del nombre
            self.set_xy(14, 21.5)
            self.set_font('Helvetica', 'B', 7.5)
            self.set_text_color(71, 85, 105)
            sub_tit = f"INFORME FINANCIERO — {cu_info['codigo']} ({cu_info['nombre']})" if cu_info else "INFORME FINANCIERO OPERACIONAL — CONSOLIDADO"
            self.cell(110, 4, _clean_pdf_text(sub_tit), align='L')

            self.set_xy(14, 25.5)
            self.set_font('Helvetica', '', 7.5)
            self.set_text_color(100, 116, 139)
            dir_tel = []
            if negocio and negocio.get('telefono'):
                dir_tel.append(f"Tel: {negocio.get('telefono')}")
            if negocio and negocio.get('direccion'):
                dir_tel.append(f"Dir: {negocio.get('direccion')}")
            sub_info = " | ".join(dir_tel) if dir_tel else "Operación Comercial Integrada"
            self.cell(110, 3.5, _clean_pdf_text(sub_info), align='L')

            self.set_xy(14, 29.5)
            self.set_font('Helvetica', 'I', 7)
            self.set_text_color(148, 163, 184)
            self.cell(110, 3.5, _clean_pdf_text("Moneda: Pesos Colombianos (COP) | Base Contable Causación"), align='L')

            self.set_y(41)

        def footer(self):
            self.set_y(-15)
            self.set_draw_color(226, 232, 240)
            self.line(14, self.get_y(), 202, self.get_y())

            self.set_y(-13)
            self.set_font('Helvetica', '', 7)
            self.set_text_color(148, 163, 184)
            self.cell(85, 5, _clean_pdf_text("TUC TUC Contabilidad Inteligente | Reporte Oficial Gerencial"), align='L')
            self.cell(60, 5, "Documento Confidencial de Uso Interno", align='C')
            self.cell(43, 5, f"Página {self.page_no()} de {{nb}}", align='R')

    pdf = FinancialReportPDF()
    pdf.add_page()

    # ═══════════════════════════════════════════════════════════════════
    # TARJETAS EJECUTIVAS RESUMEN (4 CARDS SUPERIORES)
    # ═══════════════════════════════════════════════════════════════════
    cards_y = 40
    card_w = 44.5
    gap = 3.3
    card_h = 20

    # Card 1: Ingresos Operacionales
    c1_x = 14
    pdf.set_fill_color(248, 250, 252)
    pdf.set_draw_color(226, 232, 240)
    pdf.rect(c1_x, cards_y, card_w, card_h, style='DF', round_corners=True, corner_radius=2)
    pdf.set_fill_color(5, 150, 105)
    pdf.rect(c1_x, cards_y, 2, card_h, style='F', round_corners=True, corner_radius=1)
    pdf.set_xy(c1_x + 4, cards_y + 2.5)
    pdf.set_font('Helvetica', 'B', 6.5)
    pdf.set_text_color(100, 116, 139)
    pdf.cell(card_w - 6, 3.5, "INGRESOS TOTALES")
    pdf.set_xy(c1_x + 4, cards_y + 6.5)
    pdf.set_font('Helvetica', 'B', 10)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(card_w - 6, 5.5, _fmt_money_pdf(kpis['total_ingresos']))
    pdf.set_xy(c1_x + 4, cards_y + 12.5)
    pdf.set_font('Helvetica', 'I', 6.5)
    pdf.set_text_color(5, 150, 105)
    pdf.cell(card_w - 6, 3.5, "100.0% Base Operacional")

    # Card 2: Margen de Contribución
    c2_x = c1_x + card_w + gap
    pdf.set_fill_color(255, 251, 235) # Amber 50
    pdf.set_draw_color(254, 215, 170) # Amber 200
    pdf.rect(c2_x, cards_y, card_w, card_h, style='DF', round_corners=True, corner_radius=2)
    pdf.set_fill_color(217, 119, 6) # Amber 600
    pdf.rect(c2_x, cards_y, 2, card_h, style='F', round_corners=True, corner_radius=1)
    pdf.set_xy(c2_x + 4, cards_y + 2.5)
    pdf.set_font('Helvetica', 'B', 6.5)
    pdf.set_text_color(180, 83, 9)
    pdf.cell(card_w - 6, 3.5, _clean_pdf_text("MARGEN CONTRIBUCIÓN"))
    pdf.set_xy(c2_x + 4, cards_y + 6.5)
    pdf.set_font('Helvetica', 'B', 10)
    pdf.set_text_color(146, 64, 14)
    pdf.cell(card_w - 6, 5.5, _fmt_money_pdf(kpis['margen_contribucion']))
    pdf.set_xy(c2_x + 4, cards_y + 12.5)
    pdf.set_font('Helvetica', 'B', 6.5)
    pdf.cell(card_w - 6, 3.5, f"Margen: {_fmt_pct_pdf(kpis['margen_contribucion_pct'])}")

    # Card 3: Utilidad Operativa
    c3_x = c2_x + card_w + gap
    pdf.set_fill_color(239, 246, 255) # Blue 50
    pdf.set_draw_color(191, 219, 254) # Blue 200
    pdf.rect(c3_x, cards_y, card_w, card_h, style='DF', round_corners=True, corner_radius=2)
    pdf.set_fill_color(29, 78, 216) # Blue 700
    pdf.rect(c3_x, cards_y, 2, card_h, style='F', round_corners=True, corner_radius=1)
    pdf.set_xy(c3_x + 4, cards_y + 2.5)
    pdf.set_font('Helvetica', 'B', 6.5)
    pdf.set_text_color(30, 64, 175)
    pdf.cell(card_w - 6, 3.5, "UTILIDAD OPERATIVA")
    pdf.set_xy(c3_x + 4, cards_y + 6.5)
    pdf.set_font('Helvetica', 'B', 10)
    pdf.set_text_color(30, 58, 138)
    pdf.cell(card_w - 6, 5.5, _fmt_money_pdf(kpis['utilidad_operativa']))
    pdf.set_xy(c3_x + 4, cards_y + 12.5)
    pdf.set_font('Helvetica', 'B', 6.5)
    pdf.cell(card_w - 6, 3.5, f"Margen: {_fmt_pct_pdf(kpis['utilidad_operativa_pct'])}")

    # Card 4: Resultado Neto del Periodo
    c4_x = c3_x + card_w + gap
    is_positive = kpis['resultado_neto'] >= 0
    bg_neto = (236, 253, 245) if is_positive else (254, 242, 242)
    brd_neto = (167, 243, 208) if is_positive else (254, 202, 202)
    bar_neto = (5, 150, 105) if is_positive else (225, 29, 72)
    txt_neto = (6, 95, 70) if is_positive else (159, 18, 57)

    pdf.set_fill_color(*bg_neto)
    pdf.set_draw_color(*brd_neto)
    pdf.rect(c4_x, cards_y, card_w, card_h, style='DF', round_corners=True, corner_radius=2)
    pdf.set_fill_color(*bar_neto)
    pdf.rect(c4_x, cards_y, 2, card_h, style='F', round_corners=True, corner_radius=1)
    pdf.set_xy(c4_x + 4, cards_y + 2.5)
    pdf.set_font('Helvetica', 'B', 6.5)
    pdf.set_text_color(*txt_neto)
    pdf.cell(card_w - 6, 3.5, "RESULTADO NETO")
    pdf.set_xy(c4_x + 4, cards_y + 6.5)
    pdf.set_font('Helvetica', 'B', 10)
    pdf.set_text_color(*txt_neto)
    pdf.cell(card_w - 6, 5.5, _fmt_money_pdf(kpis['resultado_neto']))
    pdf.set_xy(c4_x + 4, cards_y + 12.5)
    pdf.set_font('Helvetica', 'B', 6.5)
    pdf.cell(card_w - 6, 3.5, f"Rendimiento: {_fmt_pct_pdf(kpis['resultado_neto_pct'])}")

    pdf.set_y(cards_y + card_h + 5)

    # ═══════════════════════════════════════════════════════════════════
    # TABLA FINANCIERA EDITORIAL (CASCADA P&G)
    # ═══════════════════════════════════════════════════════════════════
    col_w = [118, 46, 24] # Total = 188 mm

    def print_table_header():
        pdf.set_fill_color(15, 23, 42) # Navy Slate 900
        pdf.set_font('Helvetica', 'B', 7.5)
        pdf.set_text_color(255, 255, 255)
        pdf.cell(col_w[0], 6.5, "   CONCEPTO / DETALLE OPERACIONAL", border=0, fill=True)
        pdf.cell(col_w[1], 6.5, "VALOR PERÍODO (COP)   ", border=0, align='R', fill=True)
        pdf.cell(col_w[2], 6.5, "% INCIDENCIA   ", border=0, align='R', fill=True)
        pdf.ln(6.5)

    def print_section_header(num_str, title, accent_color=(5, 150, 105), bg_color=(248, 250, 252), text_color=(15, 23, 42)):
        if pdf.get_y() > 245:
            pdf.add_page()
            print_table_header()
        pdf.ln(2)
        curr_y = pdf.get_y()
        pdf.set_fill_color(*bg_color)
        pdf.set_draw_color(226, 232, 240)
        pdf.rect(14, curr_y, 188, 6.5, style='DF')
        pdf.set_fill_color(*accent_color)
        pdf.rect(14, curr_y, 2.5, 6.5, style='F')
        pdf.set_xy(18, curr_y)
        pdf.set_font('Helvetica', 'B', 8)
        pdf.set_text_color(*text_color)
        pdf.cell(184, 6.5, _clean_pdf_text(f"{num_str}. {title.upper()}"), border=0)
        pdf.ln(6.5)

    def print_item_row(name, amount, is_even=False):
        if pdf.get_y() > 250:
            pdf.add_page()
            print_table_header()
        pct = (amount / total_ingresos_base) * 100
        bg_c = (255, 255, 255) if not is_even else (248, 250, 252)
        pdf.set_fill_color(*bg_c)

        pdf.set_font('Helvetica', '', 8)
        pdf.set_text_color(51, 65, 85) # Slate 700
        pdf.cell(col_w[0], 5.2, _clean_pdf_text(f"      {name}"), border=0, fill=True)

        pdf.set_font('Helvetica', '', 8)
        pdf.set_text_color(30, 41, 59)
        pdf.cell(col_w[1], 5.2, f"{_fmt_money_pdf(amount)}   ", border=0, align='R', fill=True)

        pdf.set_font('Helvetica', '', 7.5)
        pdf.set_text_color(100, 116, 139)
        pdf.cell(col_w[2], 5.2, f"{pct:.1f}%   ", border=0, align='R', fill=True)
        pdf.ln(5.2)

        # Línea divisoria muy suave
        pdf.set_draw_color(241, 245, 249)
        pdf.line(18, pdf.get_y(), 202, pdf.get_y())

    def print_subtotal_row(title, amount, pct_val=None):
        if pdf.get_y() > 248:
            pdf.add_page()
            print_table_header()
        pct = (amount / total_ingresos_base) * 100 if pct_val is None else pct_val
        pdf.set_fill_color(241, 245, 249) # Slate 100
        pdf.set_draw_color(203, 213, 225) # Slate 300
        pdf.line(14, pdf.get_y(), 202, pdf.get_y())

        pdf.set_font('Helvetica', 'B', 7.5)
        pdf.set_text_color(30, 41, 59)
        pdf.cell(col_w[0], 5.5, _clean_pdf_text(f"   TOTAL {title.upper()}"), border=0, fill=True)

        pdf.set_font('Helvetica', 'B', 8)
        pdf.cell(col_w[1], 5.5, f"{_fmt_money_pdf(amount)}   ", border=0, align='R', fill=True)

        pdf.set_font('Helvetica', 'B', 7.5)
        pdf.set_text_color(71, 85, 105)
        pdf.cell(col_w[2], 5.5, f"{pct:.1f}%   ", border=0, align='R', fill=True)
        pdf.ln(6.5)

    def print_milestone_badge(title, amount, pct, bg_c, border_c, text_c, bar_c):
        if pdf.get_y() > 245:
            pdf.add_page()
            print_table_header()
        pdf.ln(1.5)
        curr_y = pdf.get_y()
        pdf.set_fill_color(*bg_c)
        pdf.set_draw_color(*border_c)
        pdf.rect(14, curr_y, 188, 7.5, style='DF', round_corners=True, corner_radius=2)

        pdf.set_fill_color(*bar_c)
        pdf.rect(14, curr_y, 3, 7.5, style='F', round_corners=True, corner_radius=1.5)

        pdf.set_xy(19, curr_y)
        pdf.set_font('Helvetica', 'B', 8.5)
        pdf.set_text_color(*text_c)
        pdf.cell(col_w[0] - 5, 7.5, _clean_pdf_text(title.upper()), border=0)

        pdf.set_font('Helvetica', 'B', 9.5)
        pdf.cell(col_w[1], 7.5, f"{_fmt_money_pdf(amount)}   ", border=0, align='R')

        pdf.set_font('Helvetica', 'B', 8)
        pdf.cell(col_w[2], 7.5, f"{pct:.1f}%   ", border=0, align='R')
        pdf.set_xy(14, curr_y + 9)

    print_table_header()

    # 1. INGRESOS OPERACIONALES
    print_section_header("1", "Ingresos Operacionales", accent_color=(5, 150, 105), bg_color=(236, 253, 245), text_color=(6, 95, 70))
    idx = 0
    for it in sec['ingresos_ventas']:
        print_item_row(it['nombre'], it['monto'], is_even=(idx % 2 == 1))
        idx += 1
    if subs.get('ingresos_ventas') and len(sec['ingresos_ventas']) > 1:
        print_subtotal_row("Ventas del Menú", subs['ingresos_ventas'])

    for it in sec['ingresos_ajustes_favor']:
        print_item_row(f"{it['nombre']} (Ajustes Físicos a Favor +)", it['monto'], is_even=(idx % 2 == 1))
        idx += 1
    print_subtotal_row("Ingresos Operacionales", kpis['total_ingresos'], 100.0)

    # 2. COSTO DE MERCANCÍA E INSUMOS
    print_section_header("2", "Costo de Mercancía e Insumos Consumidos", accent_color=(225, 29, 72), bg_color=(255, 241, 242), text_color=(159, 18, 57))
    idx = 0
    for it in sec['costos_ventas_directas']:
        print_item_row(it['nombre'], it['monto'], is_even=(idx % 2 == 1))
        idx += 1
    for it in sec['costos_ajustes_contra']:
        print_item_row(f"{it['nombre']} (Ajustes en Contra / Mermas -)", it['monto'], is_even=(idx % 2 == 1))
        idx += 1
    print_subtotal_row("Costo de Mercancía e Inventario", kpis['total_costo_mercancia'])

    # ── HITO 1: MARGEN DE CONTRIBUCIÓN ──
    print_milestone_badge("(=) Margen de Contribución Bruto", kpis['margen_contribucion'], kpis['margen_contribucion_pct'],
                          bg_c=(255, 251, 235), border_c=(254, 215, 170), text_c=(146, 64, 14), bar_c=(217, 119, 6))

    # 3. COSTOS OPERATIVOS Y DE ENTREGA
    if sec['costos_operativos']:
        print_section_header("3", "Costos Operativos y de Servicio", accent_color=(217, 119, 6), bg_color=(254, 243, 199), text_color=(146, 64, 14))
        idx = 0
        for it in sec['costos_operativos']:
            print_item_row(it['nombre'], it['monto'], is_even=(idx % 2 == 1))
            idx += 1
        print_subtotal_row("Costos Operativos", kpis['total_costos_operativos'])

    # ── HITO 2: UTILIDAD OPERATIVA ──
    print_milestone_badge("(=) Utilidad Operativa del Negocio", kpis['utilidad_operativa'], kpis['utilidad_operativa_pct'],
                          bg_c=(239, 246, 255), border_c=(191, 219, 254), text_c=(30, 64, 175), bar_c=(29, 78, 216))

    # 4. GASTOS DE ADMINISTRACIÓN Y VENTAS
    if sec['gastos_operacionales']:
        print_section_header("4", "Gastos de Administración y Ventas", accent_color=(100, 116, 139), bg_color=(241, 245, 249), text_color=(51, 65, 85))
        idx = 0
        for it in sec['gastos_operacionales']:
            print_item_row(it['nombre'], it['monto'], is_even=(idx % 2 == 1))
            idx += 1
        print_subtotal_row("Gastos Operacionales", kpis['total_gastos'])

    # 5. NO OPERACIONALES
    if sec['no_operacionales_ingresos'] or sec['no_operacionales_gastos']:
        print_section_header("5", "Resultados No Operacionales", accent_color=(79, 70, 229), bg_color=(238, 242, 255), text_color=(55, 48, 163))
        idx = 0
        for it in sec['no_operacionales_ingresos']:
            print_item_row(f"(+) {it['nombre']}", it['monto'], is_even=(idx % 2 == 1))
            idx += 1
        for it in sec['no_operacionales_gastos']:
            print_item_row(f"(-) {it['nombre']}", it['monto'], is_even=(idx % 2 == 1))
            idx += 1

    # ── HITO FINAL: RESULTADO NETO DEL PERÍODO ──
    if pdf.get_y() > 240:
        pdf.add_page()
        print_table_header()
    pdf.ln(2)
    curr_y = pdf.get_y()
    is_positive = kpis['resultado_neto'] >= 0
    bg_n = (236, 253, 245) if is_positive else (254, 242, 242)
    border_n = (110, 231, 183) if is_positive else (252, 165, 165)
    bar_n = (5, 150, 105) if is_positive else (225, 29, 72)
    txt_n = (6, 95, 70) if is_positive else (159, 18, 57)
    label_n = "(=) RESULTADO NETO DEL PERÍODO (UTILIDAD NETA)" if is_positive else "(=) RESULTADO NETO DEL PERÍODO (PÉRDIDA NETA)"

    pdf.set_fill_color(*bg_n)
    pdf.set_draw_color(*border_n)
    pdf.rect(14, curr_y, 188, 9.5, style='DF', round_corners=True, corner_radius=2.5)

    pdf.set_fill_color(*bar_n)
    pdf.rect(14, curr_y, 3.5, 9.5, style='F', round_corners=True, corner_radius=1.5)

    pdf.set_xy(20, curr_y)
    pdf.set_font('Helvetica', 'B', 9)
    pdf.set_text_color(*txt_n)
    pdf.cell(col_w[0] - 6, 9.5, _clean_pdf_text(label_n), border=0)

    pdf.set_font('Helvetica', 'B', 11)
    pdf.cell(col_w[1], 9.5, f"{_fmt_money_pdf(kpis['resultado_neto'])}   ", border=0, align='R')

    pdf.set_font('Helvetica', 'B', 9)
    pdf.cell(col_w[2], 9.5, f"{_fmt_pct_pdf(kpis['resultado_neto_pct'])}   ", border=0, align='R')
    pdf.set_xy(14, curr_y + 12)


    resp = Response(bytes(pdf.output()), mimetype='application/pdf')
    cu_suffix = f"_{cu_info['codigo']}" if cu_info else "_consolidado"
    resp.headers['Content-Disposition'] = f"inline; filename=estado_resultados{cu_suffix}_{rango['desde']}_{rango['hasta']}.pdf"
    return resp


# ══════════════════════════════════════════════════════════════════════
# ── MÓDULO: CONCILIACIÓN Y NIVELACIÓN DE DISPONIBLE (ARQUEO PROACTIVO)
# ══════════════════════════════════════════════════════════════════════

@bp.route('/admin/conciliacion-disponible/<int:negocio_id>')
def admin_conciliacion_disponible(negocio_id):
    if not session.get('usuario_id'):
        return __import__('flask').redirect('/login')
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        _asegurar_tipos_doc_saldos(conn, negocio_id)
        negocio = conn.execute(
            "SELECT nombre FROM terceros WHERE id=%s AND tipo_tercero='negocio'",
            (negocio_id,)
        ).fetchone()
        conn.close()
        if not negocio:
            return "Negocio no encontrado", 404
        return render_template('conciliacion_disponible.html',
                               negocio_id=negocio_id,
                               negocio_nombre=negocio['nombre'])
    except Exception as e:
        try: conn.close()
        except Exception: pass
        return f"Error: {e}", 500


@bp.route('/api/contabilidad/<int:negocio_id>/conciliacion-disponible/estado', methods=['GET'])
def api_conciliacion_disponible_estado(negocio_id):
    """Consulta el estado del asistente proactivo, saldos calculados y tipo de doc."""
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        _asegurar_tipos_doc_saldos(conn, negocio_id)
        
        # 1. Configuración de activación
        param_row = conn.execute("""
            SELECT valor_booleano FROM parametros_sistema
            WHERE nombre = 'conciliacion_disponible_activo' AND negocio_id = %s
        """, (negocio_id,)).fetchone()
        raw_val = param_row['valor_booleano'] if param_row else None
        activo = str(raw_val).lower() in ('true', 't', '1') if raw_val is not None else False

        # 2. Tipo de documento Nota Contable vinculado por ID
        tipo_doc = obtener_o_crear_tipo_doc_nota_contable(conn, negocio_id)

        # 3. Saldos actuales calculados en cuentas PUC
        # Cuentas clave: 110505 (Caja General) y 112005 (Bancolombia)
        cur_saldos = conn.execute("""
            SELECT cp.id, cp.codigo, cp.nombre,
                   COALESCE(SUM(CASE WHEN mc.tipo IN ('debito', 'D') THEN mc.monto ELSE 0 END), 0) AS debitos,
                   COALESCE(SUM(CASE WHEN mc.tipo IN ('credito', 'C') THEN mc.monto ELSE 0 END), 0) AS creditos,
                   COALESCE(SUM(CASE WHEN mc.tipo IN ('debito', 'D') THEN mc.monto ELSE -mc.monto END), 0) AS saldo
            FROM cuentas_puc cp
            LEFT JOIN movimientos_contables mc ON mc.cuenta_id = cp.id AND mc.negocio_id = %s
            WHERE cp.codigo IN ('110505', '112005')
            GROUP BY cp.id, cp.codigo, cp.nombre
            ORDER BY cp.codigo
        """, (negocio_id,)).fetchall()

        saldos_map = {r['codigo']: float(r['saldo'] or 0) for r in cur_saldos}
        
        # 4. Historial reciente de notas de conciliación
        from .inventarios import _num_documento_limpio, _nombre_tipo_doc
        _td_rows = conn.execute("SELECT id, codigo, nombre FROM tipos_documento_negocio WHERE negocio_id = %s", (negocio_id,)).fetchall()
        _td_nom = {r['id']: r['nombre'] for r in _td_rows}
        _td_cod = {r['id']: r['codigo'] for r in _td_rows}
        _td_por_cod = {str(r['codigo']).lower(): r['nombre'] for r in _td_rows if r['codigo']}
        _td_por_nom = {str(r['nombre']).lower(): r['nombre'] for r in _td_rows if r['nombre']}
        ultimos_ajustes = conn.execute("""
            SELECT mc.id, mc.comprobante_id, mc.fecha, mc.numero_documento, mc.tipo_documento, mc.tipo_documento_id AS td_id,
                   cp.codigo as cuenta_codigo, cp.nombre as cuenta_nombre,
                   mc.tipo, mc.monto, mc.concepto, mc.created_at
            FROM movimientos_contables mc
            JOIN cuentas_puc cp ON cp.id = mc.cuenta_id
            WHERE mc.negocio_id = %s AND mc.origen_tipo = 'conciliacion_disponible'
            ORDER BY mc.id DESC
            LIMIT 20
        """, (negocio_id,)).fetchall()

        for _a in ultimos_ajustes:
            _a['tipo_documento'] = _nombre_tipo_doc(_a.get('td_id'), _a.get('tipo_documento'), _td_nom, _td_por_cod, _td_por_nom, por_defecto=_a.get('tipo_documento'))
            _a['numero_documento'] = _num_documento_limpio(_a.get('numero_documento'), _a.get('td_id'), _td_cod)

        conn.close()
        return jsonify({
            'ok': True,
            'activo': activo,
            'tipo_documento': {
                'id': tipo_doc['id'],
                'codigo': tipo_doc['codigo'],
                'nombre': tipo_doc['nombre'],
                'consecutivo': tipo_doc['consecutivo'] or 0
            },
            'saldos': {
                'caja': saldos_map.get('110505', 0.0),
                'banco': saldos_map.get('112005', 0.0),
                'total': round(saldos_map.get('110505', 0.0) + saldos_map.get('112005', 0.0), 2)
            },
            'ultimos_ajustes': [dict(a) for a in ultimos_ajustes]
        })
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/conciliacion-disponible/toggle', methods=['POST'])
def api_conciliacion_disponible_toggle(negocio_id):
    """Enciende o apaga el asistente proactivo."""
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    activo = bool(data.get('activo', False))
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        
        existing = conn.execute("""
            SELECT 1 FROM parametros_sistema
            WHERE nombre = 'conciliacion_disponible_activo' AND negocio_id = %s
        """, (negocio_id,)).fetchone()
        
        str_activo = 'true' if activo else 'false'
        if existing:
            conn.execute("""
                UPDATE parametros_sistema
                SET valor_booleano = %s, fecha_actualizacion = NOW()
                WHERE nombre = 'conciliacion_disponible_activo' AND negocio_id = %s
            """, (str_activo, negocio_id))
        else:
            conn.execute("""
                INSERT INTO parametros_sistema (nombre, valor_booleano, tipo, descripcion, negocio_id, fecha_actualizacion)
                VALUES ('conciliacion_disponible_activo', %s, 'booleano', 'Activa asistente proactivo de conciliación y nivelación de disponible', %s, NOW())
            """, (str_activo, negocio_id))
            
        conn.commit()
        conn.close()
        return jsonify({'ok': True, 'activo': activo})
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/conciliacion-disponible/registrar-aclaracion', methods=['POST'])
def api_conciliacion_disponible_aclaracion(negocio_id):
    """Registra una aclaración histórica (Saldo Inicial / Aporte o Traslado entre cuentas)."""
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    tipo_aclaracion = (data.get('tipo') or '').strip() # 'saldo_inicial' o 'traslado'
    fecha = (data.get('fecha') or '').strip() or None
    monto = float(data.get('monto') or 0.0)
    cuenta_destino = (data.get('cuenta_destino') or '110505').strip() # '110505' o '112005'
    origen_fondos = (data.get('origen_fondos') or 'aporte').strip() # 'aporte' (3115) o 'prestamo' (2105)
    concepto_usuario = (data.get('concepto') or '').strip()
    
    if monto <= 0:
        return jsonify({'ok': False, 'error': 'El monto debe ser mayor a 0'}), 400
        
    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        _asegurar_tipos_doc_saldos(conn, negocio_id)
        
        # Obtener tipo de documento NOTA_CONTABLE por su ID
        tipo_doc = obtener_o_crear_tipo_doc_nota_contable(conn, negocio_id)
        tipo_doc_id = tipo_doc['id']
        num_doc = max((tipo_doc['consecutivo'] or 0) + 1, (tipo_doc['numero_inicio'] or 1))
        
        # Incrementar consecutivo
        conn.execute("UPDATE tipos_documento_negocio SET consecutivo = %s WHERE id = %s", (num_doc, tipo_doc_id))
        doc_str = str(num_doc)
        
        # Generar comprobante_id
        comp_id = conn.execute("SELECT nextval('seq_comprobante_id')").fetchone()[0]
        uid = session.get('usuario_id')
        
        # Cuentas PUC involucradas
        cta_caja = conn.execute("SELECT id, codigo, nombre FROM cuentas_puc WHERE codigo = '110505'").fetchone()
        cta_banco = conn.execute("SELECT id, codigo, nombre FROM cuentas_puc WHERE codigo = '112005'").fetchone()
        
        movs = []
        if tipo_aclaracion == 'saldo_inicial':
            # Contrapartida según origen de fondos
            if origen_fondos == 'prestamo':
                contra = conn.execute("SELECT id, codigo, nombre FROM cuentas_puc WHERE codigo = '2105'").fetchone()
                desc_contra = "Préstamo / Obligación Financiera Inicial"
            else:
                contra = conn.execute("SELECT id, codigo, nombre FROM cuentas_puc WHERE codigo = '3115'").fetchone()
                desc_contra = "Aporte de Capital Propio"
                
            dest = cta_banco if cuenta_destino == '112005' else cta_caja
            concepto_final = concepto_usuario or f"Saldo Inicial / {desc_contra} a {dest['nombre']}"
            
            # Débito a la cuenta receptora (Caja o Banco)
            movs.append({
                'cuenta_id': dest['id'], 'cuenta': dest['codigo'],
                'concepto': concepto_final, 'tipo': 'debito', 'monto': monto
            })
            # Crédito a la contrapartida (Patrimonio o Pasivo)
            movs.append({
                'cuenta_id': contra['id'], 'cuenta': contra['codigo'],
                'concepto': concepto_final, 'tipo': 'credito', 'monto': monto
            })
            
        elif tipo_aclaracion == 'traslado':
            # Traslado entre Caja y Banco
            direccion = (data.get('direccion') or 'caja_a_banco').strip()
            if direccion == 'caja_a_banco':
                concepto_final = concepto_usuario or "Consignación de Caja General a Cuentas de Ahorro Bancolombia"
                movs.append({'cuenta_id': cta_banco['id'], 'cuenta': cta_banco['codigo'], 'concepto': concepto_final, 'tipo': 'debito', 'monto': monto})
                movs.append({'cuenta_id': cta_caja['id'], 'cuenta': cta_caja['codigo'], 'concepto': concepto_final, 'tipo': 'credito', 'monto': monto})
            else:
                concepto_final = concepto_usuario or "Retiro de Cuentas de Ahorro Bancolombia para Caja General"
                movs.append({'cuenta_id': cta_caja['id'], 'cuenta': cta_caja['codigo'], 'concepto': concepto_final, 'tipo': 'debito', 'monto': monto})
                movs.append({'cuenta_id': cta_banco['id'], 'cuenta': cta_banco['codigo'], 'concepto': concepto_final, 'tipo': 'credito', 'monto': monto})
        else:
            conn.rollback(); conn.close()
            return jsonify({'ok': False, 'error': f'Tipo de aclaración no válido: {tipo_aclaracion}'}), 400

        for m in movs:
            conn.execute("""
                INSERT INTO movimientos_contables
                    (negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto,
                     registrado_por, tipo_documento_id, numero_documento, fecha, tipo_documento,
                     origen_tipo, origen_id, descripcion_general)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s::date, CURRENT_DATE), %s, 'conciliacion_disponible', %s, %s)
            """, (negocio_id, comp_id, m['cuenta_id'], m['cuenta'], m['concepto'], m['tipo'], m['monto'],
                  uid, tipo_doc_id, doc_str, fecha, tipo_doc['nombre'], str(comp_id), "Aclaración Histórica de Disponible"))
                  
        conn.commit()
        conn.close()
        return jsonify({
            'ok': True,
            'mensaje': 'Aclaración registrada con éxito',
            'comprobante_id': comp_id,
            'numero_documento': doc_str
        })
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/conciliacion-disponible/nivelar', methods=['POST'])
def api_conciliacion_disponible_nivelar(negocio_id):
    """Aplica la nivelación contable automática confrontando saldos en libros vs dinero real."""
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    data = request.get_json() or {}
    real_caja = data.get('real_caja')
    real_banco = data.get('real_banco')
    fecha = (data.get('fecha') or '').strip() or None
    justificacion = (data.get('justificacion') or 'Nivelación y Arqueo Físico de Disponible').strip()
    
    if real_caja is None or real_banco is None:
        return jsonify({'ok': False, 'error': 'Debes especificar los valores reales tanto para Caja como para Bancolombia'}), 400
        
    try:
        real_caja = float(real_caja)
        real_banco = float(real_banco)
    except ValueError:
        return jsonify({'ok': False, 'error': 'Los montos reales deben ser números válidos'}), 400

    from ..db import get_db_connection
    try:
        conn = get_db_connection()
        _asegurar_tablas(conn)
        _asegurar_tipos_doc_saldos(conn, negocio_id)
        
        # 1. Consultar saldos actuales exactos
        cur_saldos = conn.execute("""
            SELECT cp.id, cp.codigo, cp.nombre,
                   COALESCE(SUM(CASE WHEN mc.tipo IN ('debito', 'D') THEN mc.monto ELSE -mc.monto END), 0) AS saldo
            FROM cuentas_puc cp
            LEFT JOIN movimientos_contables mc ON mc.cuenta_id = cp.id AND mc.negocio_id = %s
            WHERE cp.codigo IN ('110505', '112005')
            GROUP BY cp.id, cp.codigo, cp.nombre
        """, (negocio_id,)).fetchall()
        
        saldos_db = {r['codigo']: {'id': r['id'], 'nombre': r['nombre'], 'saldo': float(r['saldo'] or 0)} for r in cur_saldos}
        
        caja_db = saldos_db.get('110505', {'id': None, 'nombre': 'Caja general', 'saldo': 0.0})
        banco_db = saldos_db.get('112005', {'id': None, 'nombre': 'Cuentas de ahorro Bancolombia', 'saldo': 0.0})
        
        diff_caja = round(real_caja - caja_db['saldo'], 2)
        diff_banco = round(real_banco - banco_db['saldo'], 2)
        
        if abs(diff_caja) < 0.01 and abs(diff_banco) < 0.01:
            conn.close()
            return jsonify({'ok': True, 'mensaje': 'Los saldos en libros ya coinciden exactamente con los saldos reales. No se requiere ajuste.', 'ajustado': False})

        # Cuentas de contrapartida para ajustes
        # Si la diferencia neta es positiva (hay más dinero físico del registrado) -> Ingreso no operacional por ajuste (4295)
        # Si la diferencia neta es negativa (falta dinero en libros) -> Gasto no operacional por ajuste (5320)
        cta_ingreso_ajuste = conn.execute("SELECT id, codigo, nombre FROM cuentas_puc WHERE codigo = '4295'").fetchone()
        cta_gasto_ajuste = conn.execute("SELECT id, codigo, nombre FROM cuentas_puc WHERE codigo = '5320'").fetchone()

        # Obtener tipo de doc NOTA_CONTABLE por ID
        tipo_doc = obtener_o_crear_tipo_doc_nota_contable(conn, negocio_id)
        tipo_doc_id = tipo_doc['id']
        num_doc = max((tipo_doc['consecutivo'] or 0) + 1, (tipo_doc['numero_inicio'] or 1))
        conn.execute("UPDATE tipos_documento_negocio SET consecutivo = %s WHERE id = %s", (num_doc, tipo_doc_id))
        doc_str = str(num_doc)

        comp_id = conn.execute("SELECT nextval('seq_comprobante_id')").fetchone()[0]
        uid = session.get('usuario_id')
        
        lineas = []
        # Ajuste en Caja
        if abs(diff_caja) >= 0.01:
            if diff_caja > 0:
                lineas.append({
                    'cuenta_id': caja_db['id'], 'cuenta': '110505',
                    'concepto': f"Ajuste Sobrante en Arqueo Físico Caja - {justificacion}",
                    'tipo': 'debito', 'monto': abs(diff_caja)
                })
                lineas.append({
                    'cuenta_id': cta_ingreso_ajuste['id'], 'cuenta': cta_ingreso_ajuste['codigo'],
                    'concepto': f"Ingreso por Ajuste Arqueo Caja - {justificacion}",
                    'tipo': 'credito', 'monto': abs(diff_caja)
                })
            else:
                lineas.append({
                    'cuenta_id': cta_gasto_ajuste['id'], 'cuenta': cta_gasto_ajuste['codigo'],
                    'concepto': f"Gasto / Faltante por Ajuste Arqueo Caja - {justificacion}",
                    'tipo': 'debito', 'monto': abs(diff_caja)
                })
                lineas.append({
                    'cuenta_id': caja_db['id'], 'cuenta': '110505',
                    'concepto': f"Ajuste Faltante en Arqueo Físico Caja - {justificacion}",
                    'tipo': 'credito', 'monto': abs(diff_caja)
                })

        # Ajuste en Banco
        if abs(diff_banco) >= 0.01:
            if diff_banco > 0:
                lineas.append({
                    'cuenta_id': banco_db['id'], 'cuenta': '112005',
                    'concepto': f"Ajuste Nivelación Bancolombia - {justificacion}",
                    'tipo': 'debito', 'monto': abs(diff_banco)
                })
                lineas.append({
                    'cuenta_id': cta_ingreso_ajuste['id'], 'cuenta': cta_ingreso_ajuste['codigo'],
                    'concepto': f"Ingreso por Ajuste Bancolombia - {justificacion}",
                    'tipo': 'credito', 'monto': abs(diff_banco)
                })
            else:
                lineas.append({
                    'cuenta_id': cta_gasto_ajuste['id'], 'cuenta': cta_gasto_ajuste['codigo'],
                    'concepto': f"Gasto / Regularización Bancolombia - {justificacion}",
                    'tipo': 'debito', 'monto': abs(diff_banco)
                })
                lineas.append({
                    'cuenta_id': banco_db['id'], 'cuenta': '112005',
                    'concepto': f"Ajuste Nivelación Bancolombia - {justificacion}",
                    'tipo': 'credito', 'monto': abs(diff_banco)
                })

        # Insercion con estricta partida doble
        sql_ins = (
            "INSERT INTO movimientos_contables "
            "(negocio_id, comprobante_id, cuenta_id, cuenta, concepto, tipo, monto, "
            "registrado_por, tipo_documento_id, numero_documento, fecha, tipo_documento, "
            "origen_tipo, origen_id, descripcion_general) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s::date, CURRENT_DATE), %s, 'conciliacion_disponible', %s, %s)"
        )
        for l in lineas:
            conn.execute(sql_ins, (negocio_id, comp_id, l['cuenta_id'], l['cuenta'], l['concepto'], l['tipo'], l['monto'],
                                  uid, tipo_doc_id, doc_str, fecha, tipo_doc['nombre'], str(comp_id), "Nivelacion y Arqueo Fisico de Disponible"))

        conn.commit()
        conn.close()
        return jsonify({
            'ok': True,
            'ajustado': True,
            'mensaje': 'Nivelación contable aplicada con éxito. Tus saldos en libros ahora coinciden con la realidad.',
            'comprobante_id': comp_id,
            'numero_documento': doc_str,
            'diferencias': {
                'caja': diff_caja,
                'banco': diff_banco
            }
        })
    except Exception as e:
        try: conn.rollback(); conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/punto-equilibrio/datos', methods=['GET'])
def api_punto_equilibrio_datos(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    import json
    
    centro_id = request.args.get('centro_id')
    centro_id = int(centro_id) if centro_id and centro_id.isdigit() else None
    
    try:
        conn = get_db_connection()
        # 1. Centros de utilidad
        centros = conn.execute("""
            SELECT id, codigo, nombre, color_badge
            FROM centros_utilidad
            WHERE negocio_id = %s AND activo = true
            ORDER BY id ASC
        """, (negocio_id,)).fetchall()
        
        # 2. Mezcla de productos vendidos en el último mes (30 días)
        cond_ped_centro = ""
        params_ped = [negocio_id]
        if centro_id:
            cond_ped_centro = " AND ped.centro_utilidad_id = %s"
            params_ped.append(centro_id)

        # Consulta ponderada de ventas reales y costos reales según mezcla de productos
        mix_query = f"""
            SELECT 
                COUNT(DISTINCT ped.id) AS total_pedidos,
                COALESCE(SUM(pi.cantidad), 0) AS total_unidades,
                COALESCE(SUM(pi.cantidad * pi.precio_unitario), 0) AS total_ventas,
                COALESCE(SUM(pi.cantidad * COALESCE(pi.costo_unitario, prod.costo, 0)), 0) AS total_costos
            FROM pedido_items pi
            JOIN pedidos ped ON ped.id = pi.pedido_id
            LEFT JOIN productos prod ON prod.id = pi.producto_id
            WHERE ped.negocio_id = %s
              AND COALESCE(ped.estado, '') != 'cancelado'
              AND ped.created_at >= NOW() - INTERVAL '30 days'
              {cond_ped_centro}
        """
        mix_stats = conn.execute(mix_query, tuple(params_ped)).fetchone()
        
        total_unidades = int(mix_stats['total_unidades'] or 0)
        total_ventas = float(mix_stats['total_ventas'] or 0)
        total_costos = float(mix_stats['total_costos'] or 0)
        total_pedidos = int(mix_stats['total_pedidos'] or 0)

        es_fallback_consolidado = False
        top_productos_mezcla = []

        # Si hubo ventas en el centro en el último mes, calculamos el precio y costo promedio ponderado de la mezcla
        if total_unidades > 0 and total_ventas > 0:
            avg_precio = total_ventas / total_unidades
            avg_costo = total_costos / total_unidades

            # Top 5 productos de la mezcla de este centro (el costo se deja exacto en pesos, sin redondear a miles)
            top_prods_query = f"""
                SELECT 
                    COALESCE(prod.nombre, pi.nombre_producto, 'Plato') AS nombre,
                    SUM(pi.cantidad) AS cantidad,
                    ROUND(AVG(pi.precio_unitario) / 1000.0) * 1000 AS precio,
                    ROUND(AVG(COALESCE(pi.costo_unitario, prod.costo, 0))) AS costo
                FROM pedido_items pi
                JOIN pedidos ped ON ped.id = pi.pedido_id
                LEFT JOIN productos prod ON prod.id = pi.producto_id
                WHERE ped.negocio_id = %s
                  AND COALESCE(ped.estado, '') != 'cancelado'
                  AND ped.created_at >= NOW() - INTERVAL '30 days'
                  {cond_ped_centro}
                GROUP BY COALESCE(prod.nombre, pi.nombre_producto, 'Plato')
                ORDER BY cantidad DESC
                LIMIT 5
            """
            top_prods_rows = conn.execute(top_prods_query, tuple(params_ped)).fetchall()
            top_productos_mezcla = [dict(r) for r in top_prods_rows]
        else:
            # Si el centro específico no tiene ventas (ej. sede nueva en apertura como Envigado),
            # adoptamos automáticamente la mezcla de ventas y costos del CONSOLIDADO del negocio
            mix_cons = conn.execute("""
                SELECT 
                    COUNT(DISTINCT ped.id) AS total_pedidos,
                    COALESCE(SUM(pi.cantidad), 0) AS total_unidades,
                    COALESCE(SUM(pi.cantidad * pi.precio_unitario), 0) AS total_ventas,
                    COALESCE(SUM(pi.cantidad * COALESCE(pi.costo_unitario, prod.costo, 0)), 0) AS total_costos
                FROM pedido_items pi
                JOIN pedidos ped ON ped.id = pi.pedido_id
                LEFT JOIN productos prod ON prod.id = pi.producto_id
                WHERE ped.negocio_id = %s
                  AND COALESCE(ped.estado, '') != 'cancelado'
                  AND ped.created_at >= NOW() - INTERVAL '30 days'
            """, (negocio_id,)).fetchone()

            c_unidades = int(mix_cons['total_unidades'] or 0)
            c_ventas = float(mix_cons['total_ventas'] or 0)
            c_costos = float(mix_cons['total_costos'] or 0)
            c_pedidos = int(mix_cons['total_pedidos'] or 0)

            if c_unidades > 0 and c_ventas > 0:
                avg_precio = c_ventas / c_unidades
                avg_costo = c_costos / c_unidades
                total_unidades = c_unidades
                total_ventas = c_ventas
                total_costos = c_costos
                total_pedidos = c_pedidos
                es_fallback_consolidado = True

                # Top productos de la mezcla consolidada (costo exacto sin redondear a miles)
                top_prods_query = """
                    SELECT 
                        COALESCE(prod.nombre, pi.nombre_producto, 'Plato') AS nombre,
                        SUM(pi.cantidad) AS cantidad,
                        ROUND(AVG(pi.precio_unitario) / 1000.0) * 1000 AS precio,
                        ROUND(AVG(COALESCE(pi.costo_unitario, prod.costo, 0))) AS costo
                    FROM pedido_items pi
                    JOIN pedidos ped ON ped.id = pi.pedido_id
                    LEFT JOIN productos prod ON prod.id = pi.producto_id
                    WHERE ped.negocio_id = %s
                      AND COALESCE(ped.estado, '') != 'cancelado'
                      AND ped.created_at >= NOW() - INTERVAL '30 days'
                    GROUP BY COALESCE(prod.nombre, pi.nombre_producto, 'Plato')
                    ORDER BY cantidad DESC
                    LIMIT 5
                """
                top_prods_rows = conn.execute(top_prods_query, (negocio_id,)).fetchall()
                top_productos_mezcla = [dict(r) for r in top_prods_rows]
            else:
                # Si ningún centro tiene ventas, recurrir al catálogo de productos
                prod_stats = conn.execute("""
                    SELECT COALESCE(AVG(precio), 0) AS avg_precio,
                           COALESCE(AVG(costo), 0) AS avg_costo
                    FROM productos
                    WHERE negocio_id = %s AND disponible = true AND precio > 0
                """, (negocio_id,)).fetchone()
                avg_precio = float(prod_stats['avg_precio'] or 18000.0)
                avg_costo = float(prod_stats['avg_costo'] or 7000.0)
                total_unidades = 500

        # Validación de márgenes
        if avg_precio <= 0:
            avg_precio = 18000.0
        if avg_costo <= 0 or avg_costo >= avg_precio:
            avg_costo = avg_precio * 0.45

        # Redondear precio a miles cerrados (.000). 
        # El costo unitario NO se redondea a miles para no castigar el margen: se deja tal cual (ej. 4350)
        avg_precio = round(avg_precio / 1000.0) * 1000
        avg_costo = round(avg_costo)

        # 3. Gastos Fijos Programados
        puc_rows = conn.execute("SELECT codigo, nombre FROM cuentas_puc WHERE activo = true").fetchall()
        puc_map = {r['codigo']: r['nombre'] for r in puc_rows}

        progs_query = """
            SELECT id, descripcion, frecuencia, variables_h, proximo_ejecutado
            FROM programaciones_contables
            WHERE negocio_id = %s AND activo = true
        """
        progs_rows = conn.execute(progs_query, (negocio_id,)).fetchall()
        
        gastos_fijos_programados = []
        for p in progs_rows:
            vars_data = {}
            if p['variables_h']:
                try:
                    vars_data = json.loads(p['variables_h']) if isinstance(p['variables_h'], str) else p['variables_h']
                except:
                    vars_data = {}
            
            p_centro_id = vars_data.get('centro_utilidad_id')
            distribucion = vars_data.get('distribucion_centros')

            # Si el gasto tiene distribuci?n por centros (ej. USO DE APLICACION)
            monto_cuota = 0.0
            desc_extra = ''
            if isinstance(distribucion, list) and len(distribucion) > 0:
                if centro_id:
                    # Buscar la cuota correspondiente a este centro
                    dist_item = next((d for d in distribucion if int(d.get('centro_utilidad_id') or 0) == centro_id), None)
                    if dist_item:
                        monto_cuota = float(dist_item.get('monto') or 0)
                        pct = dist_item.get('porcentaje')
                        if pct:
                            desc_extra = f" ({pct}% sede)"
                    else:
                        continue
                else:
                    # Consolidado: monto total recurrente
                    monto_val = vars_data.get('monto_recurrente') or vars_data.get('monto_cuota') or vars_data.get('monto') or vars_data.get('valor') or 0
                    monto_cuota = float(monto_val or 0)
            else:
                # Gasto asignado a un centro o sin distribuci?n
                if centro_id and p_centro_id and int(p_centro_id) != centro_id:
                    continue
                monto_val = (
                    vars_data.get('monto_recurrente') or 
                    vars_data.get('monto_cuota') or 
                    vars_data.get('monto') or 
                    vars_data.get('valor') or 
                    0
                )
                try:
                    monto_cuota = float(monto_val)
                except (ValueError, TypeError):
                    monto_cuota = 0.0

            if monto_cuota > 0:
                cuenta_deb = str(vars_data.get('cuenta_debito') or '').strip()
                desc_str = p['descripcion'] or vars_data.get('concepto') or 'Gasto Programado'
                desc_upper = desc_str.upper()
                is_amort = bool(cuenta_deb and (
                    cuenta_deb.startswith('6143') or 
                    vars_data.get('cuota_total') or 
                    vars_data.get('movimiento_origen_id') or 
                    'AMORTIZACION' in desc_upper or 
                    'AMORTIZACI?N' in desc_upper
                ))
                
                cuenta_nom = puc_map.get(cuenta_deb) or ('ADECUACIONES LOCAL' if cuenta_deb == '614304' else puc_map.get(cuenta_deb[:4], 'Amortizaciones'))
                concepto = vars_data.get('concepto') or desc_str
                doc_origen = vars_data.get('doc_origen') or ''
                cuota_total = vars_data.get('cuota_total')
                cuotas_restantes = vars_data.get('cuotas_restantes')

                desc = desc_str + desc_extra
                gastos_fijos_programados.append({
                    'id': p['id'],
                    'descripcion': desc,
                    'monto': round(monto_cuota / 1000.0) * 1000,
                    'monto_exacto': float(monto_cuota),
                    'centro_id': p_centro_id,
                    'es_amortizacion': is_amort,
                    'cuenta_codigo': cuenta_deb if is_amort else None,
                    'cuenta_nombre': cuenta_nom if is_amort else None,
                    'concepto': concepto,
                    'doc_origen': doc_origen,
                    'cuota_total': cuota_total,
                    'cuotas_restantes': cuotas_restantes
                })
        
        # 4. Referencias legales vigentes (Colombia)
        # 2026: SMMLV $1.751.000 + Aux. Transporte $249.000 = $2.000.000
        # 2025: SMMLV $1.424.000 + Aux. Transporte $200.000 = $1.624.000
        # 2024: SMMLV $1.300.000 + Aux. Transporte $162.000 = $1.462.000
        # Factor prestacional y de seguridad social legal sugerido: 50%
        referencias_legales = {
            'salario_minimo_base': 1751000,
            'auxilio_transporte_base': 249000,
            'salario_minimo_2026': 1751000,
            'auxilio_transporte_2026': 249000,
            'salario_minimo_2025': 1424000,
            'auxilio_transporte_2025': 200000,
            'salario_minimo_2024': 1300000,
            'auxilio_transporte_2024': 162000,
            'factor_prestacional_pct': 50
        }
        
        # 5. Simulaciones persistidas por centro de utilidad
        sim_rows = conn.execute("""
            SELECT pes.centro_utilidad_id, pes.datos_simulacion, pes.auditoria, pes.updated_at,
                   pes.ultimo_usuario_id,
                   COALESCE(u.nombre, u.usuario, t.nombre, 'Usuario') AS usuario_nombre
            FROM punto_equilibrio_simulaciones pes
            LEFT JOIN usuarios u ON u.id = pes.ultimo_usuario_id
            LEFT JOIN terceros t ON t.id = pes.ultimo_usuario_id
            WHERE pes.negocio_id = %s
        """, (negocio_id,)).fetchall()

        simulaciones = {}
        for sr in sim_rows:
            c_id = sr['centro_utilidad_id']
            key = str(c_id) if c_id is not None else 'consolidado'
            datos = sr['datos_simulacion'] if isinstance(sr['datos_simulacion'], dict) else json.loads(sr['datos_simulacion'] or '{}')
            audit = sr['auditoria'] if isinstance(sr['auditoria'], dict) else json.loads(sr['auditoria'] or '{}')
            simulaciones[key] = {
                'centro_utilidad_id': c_id,
                'datos': datos,
                'auditoria': audit,
                'updated_at': sr['updated_at'].strftime('%d/%m/%Y %H:%M') if sr['updated_at'] else None,
                'usuario_nombre': sr['usuario_nombre']
            }
        
        conn.close()
        return jsonify({
            'ok': True,
            'centros': [dict(c) for c in centros],
            'precio_promedio': avg_precio,
            'costo_unitario_promedio': avg_costo,
            'unidades_mes_real': total_unidades,
            'ventas_mes_real': round(total_ventas / 1000.0) * 1000,
            'costos_mes_real': round(total_costos / 1000.0) * 1000,
            'total_pedidos_real': total_pedidos,
            'top_productos_mezcla': top_productos_mezcla,
            'es_fallback_consolidado': es_fallback_consolidado,
            'gastos_fijos_programados': gastos_fijos_programados,
            'referencias_legales': referencias_legales,
            'simulaciones': simulaciones
        })
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/punto-equilibrio/guardar', methods=['POST'])
def api_punto_equilibrio_guardar(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    import json
    from datetime import datetime

    usuario_id = session.get('usuario_id')
    body = request.get_json() or {}
    centro_id = body.get('centro_id')
    if centro_id is not None and str(centro_id).strip() != '':
        try:
            centro_id = int(centro_id)
        except (ValueError, TypeError):
            centro_id = None
    else:
        centro_id = None

    estado = body.get('estado') or {}
    campo_modificado = body.get('campo_modificado')

    if not estado:
        return jsonify({'ok': False, 'error': 'Sin datos de simulación'}), 400

    try:
        conn = get_db_connection()
        # Nombre del usuario
        u_row = conn.execute("""
            SELECT COALESCE(u.nombre, u.usuario, t.nombre, 'Usuario') AS nombre
            FROM (SELECT %s::int AS uid) q
            LEFT JOIN usuarios u ON u.id = q.uid
            LEFT JOIN terceros t ON t.id = q.uid
        """, (usuario_id,)).fetchone()
        u_nombre = u_row['nombre'] if (u_row and u_row['nombre']) else 'Usuario'

        # Formato de fecha corto amigable
        meses_es = ['', 'Ene', 'Feb', 'Mar', 'Abr', 'May', 'Jun', 'Jul', 'Ago', 'Sep', 'Oct', 'Nov', 'Dic']
        ahora = datetime.now()
        ahora_fmt = f"{ahora.day} {meses_es[ahora.month]}, {ahora.strftime('%H:%M')}"

        if centro_id is not None:
            prev = conn.execute("""
                SELECT auditoria FROM punto_equilibrio_simulaciones
                WHERE negocio_id = %s AND centro_utilidad_id = %s
            """, (negocio_id, centro_id)).fetchone()
        else:
            prev = conn.execute("""
                SELECT auditoria FROM punto_equilibrio_simulaciones
                WHERE negocio_id = %s AND centro_utilidad_id IS NULL
            """, (negocio_id,)).fetchone()

        audit_dict = {}
        if prev and prev['auditoria']:
            audit_dict = prev['auditoria'] if isinstance(prev['auditoria'], dict) else json.loads(prev['auditoria'])

        if 'campos' not in audit_dict or not isinstance(audit_dict['campos'], dict):
            audit_dict['campos'] = {}

        meta_cambio = {
            'usuario': u_nombre,
            'usuario_id': usuario_id,
            'fecha': ahora_fmt,
            'updated_at': ahora.isoformat()
        }

        if campo_modificado:
            audit_dict['campos'][campo_modificado] = meta_cambio

        audit_dict['general'] = meta_cambio

        if centro_id is not None:
            conn.execute("""
                INSERT INTO punto_equilibrio_simulaciones 
                    (negocio_id, centro_utilidad_id, datos_simulacion, auditoria, ultimo_usuario_id, updated_at)
                VALUES (%s, %s, %s, %s, %s, NOW())
                ON CONFLICT (negocio_id, centro_utilidad_id) WHERE centro_utilidad_id IS NOT NULL
                DO UPDATE SET
                    datos_simulacion = EXCLUDED.datos_simulacion,
                    auditoria = EXCLUDED.auditoria,
                    ultimo_usuario_id = EXCLUDED.ultimo_usuario_id,
                    updated_at = NOW()
            """, (negocio_id, centro_id, json.dumps(estado), json.dumps(audit_dict), usuario_id))
        else:
            conn.execute("""
                INSERT INTO punto_equilibrio_simulaciones 
                    (negocio_id, centro_utilidad_id, datos_simulacion, auditoria, ultimo_usuario_id, updated_at)
                VALUES (%s, NULL, %s, %s, %s, NOW())
                ON CONFLICT (negocio_id) WHERE centro_utilidad_id IS NULL
                DO UPDATE SET
                    datos_simulacion = EXCLUDED.datos_simulacion,
                    auditoria = EXCLUDED.auditoria,
                    ultimo_usuario_id = EXCLUDED.ultimo_usuario_id,
                    updated_at = NOW()
            """, (negocio_id, json.dumps(estado), json.dumps(audit_dict), usuario_id))

        conn.commit()
        conn.close()
        return jsonify({
            'ok': True,
            'auditoria': audit_dict,
            'usuario_nombre': u_nombre,
            'fecha': ahora_fmt
        })
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


@bp.route('/api/contabilidad/<int:negocio_id>/punto-equilibrio/restablecer', methods=['POST'])
def api_punto_equilibrio_restablecer(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403
    from ..db import get_db_connection
    body = request.get_json() or {}
    centro_id = body.get('centro_id')
    if centro_id is not None and str(centro_id).strip() != '':
        try:
            centro_id = int(centro_id)
        except (ValueError, TypeError):
            centro_id = None
    else:
        centro_id = None

    try:
        conn = get_db_connection()
        if centro_id is not None:
            conn.execute("""
                DELETE FROM punto_equilibrio_simulaciones
                WHERE negocio_id = %s AND centro_utilidad_id = %s
            """, (negocio_id, centro_id))
        else:
            conn.execute("""
                DELETE FROM punto_equilibrio_simulaciones
                WHERE negocio_id = %s AND centro_utilidad_id IS NULL
            """, (negocio_id,))
        conn.commit()
        conn.close()
        return jsonify({'ok': True})
    except Exception as e:
        try: conn.close()
        except: pass
        return jsonify({'ok': False, 'error': str(e)}), 500


# ═════════════════════════════════════════════════════════════════════════════
# ── RECLASIFICACIONES: Cuentas, Terceros, Productos, Centros de Utilidad ───
# ═════════════════════════════════════════════════════════════════════════════

def _check_table_has_column(conn, table_name, column_name):
    r = conn.execute("""
        SELECT 1 FROM information_schema.columns 
        WHERE table_schema = 'public' AND table_name = %s AND column_name = %s
    """, (table_name, column_name)).fetchone()
    return bool(r)


@bp.route('/api/contabilidad/<int:negocio_id>/reclasificaciones/previa', methods=['POST'])
def api_reclasificaciones_previa(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403

    data = request.get_json() or {}
    tipo = data.get('tipo', '').strip().lower()
    origen_id = data.get('origen_id')
    destino_id = data.get('destino_id')

    if not origen_id:
        return jsonify({'ok': False, 'error': 'Debe especificar la entidad origen'}), 400

    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        origen_id = int(origen_id)
        if destino_id:
            destino_id = int(destino_id)
            if origen_id == destino_id:
                return jsonify({'ok': False, 'error': 'El origen y el destino no pueden ser el mismo'}), 400

        resumen_tablas = []
        info_origen = {}
        info_destino = {}

        if tipo == 'cuentas':
            # Verificar origen y destino
            o_row = conn.execute("SELECT id, codigo, nombre FROM cuentas_puc WHERE id = %s", (origen_id,)).fetchone()
            if not o_row:
                return jsonify({'ok': False, 'error': 'Cuenta origen no encontrada'}), 404
            info_origen = {'id': o_row['id'], 'codigo': o_row['codigo'], 'nombre': o_row['nombre']}

            if destino_id:
                d_row = conn.execute("SELECT id, codigo, nombre FROM cuentas_puc WHERE id = %s", (destino_id,)).fetchone()
                if not d_row:
                    return jsonify({'ok': False, 'error': 'Cuenta destino no encontrada'}), 404
                info_destino = {'id': d_row['id'], 'codigo': d_row['codigo'], 'nombre': d_row['nombre']}

            # 1. movimientos_contables
            c_movs = conn.execute("""
                SELECT COUNT(*) FROM movimientos_contables 
                WHERE negocio_id = %s AND (cuenta_id = %s OR cuenta = %s)
            """, (negocio_id, origen_id, o_row['codigo'])).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'movimientos_contables',
                'significado': 'Libro Diario y Asientos Contables',
                'registros': c_movs,
                'campo': 'cuenta_id, cuenta',
                'impacto': 'Los débitos y créditos se imputarán a la cuenta destino manteniendo intactos fecha, cuadre y documento.'
            })

            # 2. saldo_por_documentos
            c_saldoc = conn.execute("""
                SELECT COUNT(*) FROM saldo_por_documentos 
                WHERE negocio_id = %s AND cuenta_id = %s
            """, (negocio_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'saldo_por_documentos',
                'significado': 'Control de Cartera y Cuentas por Cobrar/Pagar',
                'registros': c_saldoc,
                'campo': 'cuenta_id',
                'impacto': 'Las obligaciones y saldos pendientes por documento pasarán a controlarse bajo la cuenta receptora.'
            })

            # 3. grupos_inventario
            c_grp = conn.execute("""
                SELECT COUNT(*) FROM grupos_inventario 
                WHERE negocio_id = %s AND (
                    cuenta_inve_id = %s OR cuenta_cos_id = %s OR cuenta_ingre_id = %s 
                    OR cuenta_ajuste_favor_id = %s OR cuenta_ajuste_contra_id = %s
                )
            """, (negocio_id, origen_id, origen_id, origen_id, origen_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'grupos_inventario',
                'significado': 'Parametrización Contable de Grupos de Inventario',
                'registros': c_grp,
                'campo': 'cuentas inventario/costo/ingreso',
                'impacto': 'Las reglas de contabilización automática de inventarios empezarán a usar la cuenta destino.'
            })

            # 4. parametros_metodos_pago_negocio
            c_pago = conn.execute("""
                SELECT COUNT(*) FROM parametros_metodos_pago_negocio 
                WHERE negocio_id = %s AND (
                    cuenta_id = %s OR cuenta_gastos_id = %s OR cuenta_pago_id = %s 
                    OR cuenta_pago_saldos_id = %s OR cuenta_recaudo_id = %s OR cuenta_recaudo_saldos_id = %s
                )
            """, (negocio_id, origen_id, origen_id, origen_id, origen_id, origen_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'parametros_metodos_pago_negocio',
                'significado': 'Cajas y Métodos de Pago POS',
                'registros': c_pago,
                'campo': 'cuenta_id, cuenta_pago/recaudo',
                'impacto': 'Los medios de pago configurados (Efectivo, Nequi, etc.) contabilizarán sus movimientos contra la cuenta destino.'
            })

            # 5. parametros_lineas_contables
            c_parl = conn.execute("""
                SELECT COUNT(*) FROM parametros_lineas_contables plc
                JOIN parametros_contables_negocio pcn ON pcn.id = plc.parametro_id
                WHERE pcn.negocio_id = %s AND plc.cuenta_puc_id = %s
            """, (negocio_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'parametros_lineas_contables',
                'significado': 'Líneas de Plantillas de Contabilización',
                'registros': c_parl,
                'campo': 'cuenta_puc_id',
                'impacto': 'Las plantillas de documentos configuradas se actualizarán para usar la nueva cuenta.'
            })

            # 6. programaciones_contables (Amortizaciones y Gastos Fijos Recurrentes)
            c_progs = conn.execute("""
                SELECT COUNT(*) FROM programaciones_contables 
                WHERE negocio_id = %s AND (
                    variables_h::text LIKE %s OR variables_h::text LIKE %s
                )
            """, (negocio_id, f'%"cuenta_debito": "{o_row["codigo"]}"%', f'%"cuenta_credito": "{o_row["codigo"]}"%')).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'programaciones_contables',
                'significado': 'Amortizaciones y Gastos Fijos del Punto de Equilibrio',
                'registros': c_progs,
                'campo': 'cuenta_debito, cuenta_credito (variables_h)',
                'impacto': 'Las amortizaciones activas pasarán a imputar sus cuotas futuras a la cuenta destino.'
            })

        elif tipo == 'terceros':
            o_row = conn.execute("SELECT id, nombre, telefono, direccion FROM terceros WHERE id = %s", (origen_id,)).fetchone()
            if not o_row:
                return jsonify({'ok': False, 'error': 'Tercero origen no encontrado'}), 404
            info_origen = {'id': o_row['id'], 'nombre': o_row['nombre']}

            if destino_id:
                d_row = conn.execute("SELECT id, nombre FROM terceros WHERE id = %s", (destino_id,)).fetchone()
                if not d_row:
                    return jsonify({'ok': False, 'error': 'Tercero destino no encontrado'}), 404
                info_destino = {'id': d_row['id'], 'nombre': d_row['nombre']}

            # 1. movimientos_contables
            c_movs = conn.execute("SELECT COUNT(*) FROM movimientos_contables WHERE negocio_id = %s AND tercero_id = %s", (negocio_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'movimientos_contables',
                'significado': 'Historial Contable con Terceros',
                'registros': c_movs,
                'campo': 'tercero_id',
                'impacto': 'Todos los comprobantes y asientos se reasignarán a nombre del tercero destino (crucial para reportes fiscales y exógena).'
            })

            # 2. saldo_por_documentos
            c_saldos = conn.execute("SELECT COUNT(*) FROM saldo_por_documentos WHERE negocio_id = %s AND tercero_id = %s", (negocio_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'saldo_por_documentos',
                'significado': 'Cartera Comercial (Cuentas por Cobrar / Pagar)',
                'registros': c_saldos,
                'campo': 'tercero_id',
                'impacto': 'Las deudas y cobros pendientes se unificarán en el estado de cuenta del tercero receptor.'
            })

            # 3. movimientos_inventario
            c_movinv = conn.execute("SELECT COUNT(*) FROM movimientos_inventario WHERE negocio_id = %s AND proveedor_id = %s", (negocio_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'movimientos_inventario',
                'significado': 'Facturas de Compra y Entradas de Proveedor',
                'registros': c_movinv,
                'campo': 'proveedor_id',
                'impacto': 'Las compras y recepciones de almacén se asociarán al proveedor destino conservando costos y cantidades.'
            })

            # 4. pedidos / pedidos_tienda
            c_ped = 0
            if _check_table_has_column(conn, 'pedidos', 'cliente_id'):
                c_ped += conn.execute("SELECT COUNT(*) FROM pedidos WHERE negocio_id = %s AND (cliente_id = %s OR id_tercero_cajero = %s)", (negocio_id, origen_id, origen_id)).fetchone()[0]
            if _check_table_has_column(conn, 'pedidos_tienda', 'cliente_id'):
                c_ped += conn.execute("SELECT COUNT(*) FROM pedidos_tienda WHERE negocio_id = %s AND (cliente_id = %s OR id_tercero_cajero = %s)", (negocio_id, origen_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'pedidos / pedidos_tienda',
                'significado': 'Ventas, Comandas y Turnos POS',
                'registros': c_ped,
                'campo': 'cliente_id, id_tercero_cajero',
                'impacto': 'Las ventas y cierres de caja quedarán adjudicados al nuevo tercero.'
            })

            # 5. cotizaciones
            c_cot = 0
            if _check_table_has_column(conn, 'cotizaciones_tienda', 'cliente_id'):
                c_cot += conn.execute("SELECT COUNT(*) FROM cotizaciones_tienda WHERE negocio_id = %s AND cliente_id = %s", (negocio_id, origen_id)).fetchone()[0]
            if _check_table_has_column(conn, 'cotizaciones_compras', 'tercero_id'):
                c_cot += conn.execute("SELECT COUNT(*) FROM cotizaciones_compras WHERE negocio_id = %s AND tercero_id = %s", (negocio_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'cotizaciones',
                'significado': 'Cotizaciones de Ventas y Compras',
                'registros': c_cot,
                'campo': 'cliente_id / tercero_id',
                'impacto': 'Las cotizaciones registradas se reasignarán al tercero receptor.'
            })

            # 6. tarjeta_estandar
            c_rec = conn.execute("SELECT COUNT(*) FROM tarjeta_estandar WHERE tercero_id = %s", (origen_id,)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'tarjeta_estandar',
                'significado': 'Fichas Técnicas / Proveedor de Recetas',
                'registros': c_rec,
                'campo': 'tercero_id',
                'impacto': 'Los insumos de recetas configurados con este proveedor se actualizarán al nuevo tercero.'
            })

        elif tipo == 'productos':
            o_row = conn.execute("SELECT id, nombre, precio, costo FROM productos WHERE id = %s AND negocio_id = %s", (origen_id, negocio_id)).fetchone()
            if not o_row:
                return jsonify({'ok': False, 'error': 'Producto origen no encontrado en este negocio'}), 404
            info_origen = {'id': o_row['id'], 'nombre': o_row['nombre'], 'precio': float(o_row['precio'] or 0), 'costo': float(o_row['costo'] or 0)}

            if destino_id:
                d_row = conn.execute("SELECT id, nombre, precio, costo FROM productos WHERE id = %s AND negocio_id = %s", (destino_id, negocio_id)).fetchone()
                if not d_row:
                    return jsonify({'ok': False, 'error': 'Producto destino no encontrado en este negocio'}), 404
                info_destino = {'id': d_row['id'], 'nombre': d_row['nombre'], 'precio': float(d_row['precio'] or 0), 'costo': float(d_row['costo'] or 0)}

            # 1. movimientos_inventario (Kardex propio)
            c_kardex = conn.execute("SELECT COUNT(*) FROM movimientos_inventario WHERE negocio_id = %s AND producto_id = %s", (negocio_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'movimientos_inventario',
                'significado': 'Kardex Cronológico (Entradas, Salidas y Ajustes)',
                'registros': c_kardex,
                'campo': 'producto_id',
                'impacto': 'Todo el historial de compras, ventas y ajustes pasará al Kardex del producto destino.'
            })

            # 2. movimientos_inventario (Como producto padre / ensamble)
            c_padre = conn.execute("SELECT COUNT(*) FROM movimientos_inventario WHERE negocio_id = %s AND producto_padre_id = %s", (negocio_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'movimientos_inventario (Ensambles)',
                'significado': 'Producciones / Platos Preparados',
                'registros': c_padre,
                'campo': 'producto_padre_id',
                'impacto': 'Las salidas de insumos donde este producto fue el plato elaborado se vincularán al producto destino.'
            })

            # 3. saldos_inventario
            c_saldos = conn.execute("SELECT COUNT(*) FROM saldos_inventario WHERE negocio_id = %s AND producto_id = %s", (negocio_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'saldos_inventario',
                'significado': 'Existencias Físicas y Costo en Bodegas',
                'registros': c_saldos,
                'campo': 'producto_id, bodega',
                'impacto': 'El stock de cada bodega se fusionará y el sistema ejecutará un recosteo automático para calibrar el nuevo costo unitario.'
            })

            # 4. tarjeta_estandar (Recetas / Escandallos)
            c_bom = conn.execute("SELECT COUNT(*) FROM tarjeta_estandar WHERE producto_id = %s OR componente_id = %s", (origen_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'tarjeta_estandar',
                'significado': 'Fórmulas de Recetas (Platos e Ingredientes)',
                'registros': c_bom,
                'campo': 'producto_id, componente_id',
                'impacto': 'Si es un ingrediente, se sustituirá en todas las recetas donde aparecía; si es un plato, sus componentes se transferirán.'
            })

            # 5. pedido_items / items_pedido_tienda
            c_items = 0
            if _check_table_has_column(conn, 'pedido_items', 'producto_id'):
                c_items += conn.execute("""
                    SELECT COUNT(*) FROM pedido_items pi
                    JOIN pedidos p ON p.id = pi.pedido_id
                    WHERE p.negocio_id = %s AND pi.producto_id = %s
                """, (negocio_id, origen_id)).fetchone()[0]
            if _check_table_has_column(conn, 'items_pedido_tienda', 'producto_id'):
                c_items += conn.execute("""
                    SELECT COUNT(*) FROM items_pedido_tienda ipt
                    JOIN pedidos_tienda pt ON pt.id = ipt.pedido_id
                    WHERE pt.negocio_id = %s AND ipt.producto_id = %s
                """, (negocio_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'pedido_items / ventas',
                'significado': 'Líneas de Venta Históricas y Estadísticas',
                'registros': c_items,
                'campo': 'producto_id',
                'impacto': 'Los consumos y estadísticas de venta se consolidarán bajo la referencia destino para preservar reportes de rotación.'
            })

            # 6. movimientos_contables
            c_mcont = conn.execute("SELECT COUNT(*) FROM movimientos_contables WHERE negocio_id = %s AND (producto_id = %s OR producto_padre_id = %s)", (negocio_id, origen_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'movimientos_contables',
                'significado': 'Asientos de Costo y Venta del Producto',
                'registros': c_mcont,
                'campo': 'producto_id, producto_padre_id',
                'impacto': 'Las partidas contables vinculadas al producto se actualizarán a la referencia destino.'
            })

        elif tipo == 'centros_utilidad':
            o_row = conn.execute("SELECT id, codigo, nombre FROM centros_utilidad WHERE id = %s AND negocio_id = %s", (origen_id, negocio_id)).fetchone()
            if not o_row:
                return jsonify({'ok': False, 'error': 'Centro de utilidad origen no encontrado'}), 404
            info_origen = {'id': o_row['id'], 'codigo': o_row['codigo'], 'nombre': o_row['nombre']}

            if destino_id:
                d_row = conn.execute("SELECT id, codigo, nombre FROM centros_utilidad WHERE id = %s AND negocio_id = %s", (destino_id, negocio_id)).fetchone()
                if not d_row:
                    return jsonify({'ok': False, 'error': 'Centro de utilidad destino no encontrado'}), 404
                info_destino = {'id': d_row['id'], 'codigo': d_row['codigo'], 'nombre': d_row['nombre']}

            # 1. movimientos_inventario (Bodega)
            c_movb = conn.execute("SELECT COUNT(*) FROM movimientos_inventario WHERE negocio_id = %s AND bodega = %s", (negocio_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'movimientos_inventario',
                'significado': 'Kardex de Bodega y Almacén',
                'registros': c_movb,
                'campo': 'bodega',
                'impacto': 'Todos los movimientos de compras, traslados y ventas de esta bodega se reubicarán en la bodega receptora.'
            })

            # 2. saldos_inventario (Stock actual en la bodega)
            c_sbod = conn.execute("SELECT COUNT(*) FROM saldos_inventario WHERE negocio_id = %s AND bodega = %s", (negocio_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'saldos_inventario',
                'significado': 'Existencias Físicas Actuales',
                'registros': c_sbod,
                'campo': 'bodega',
                'impacto': 'El stock almacenado en esta bodega se fusionará con el saldo de la bodega destino.'
            })

            # 3. movimientos_contables (Centro de Costos)
            c_mcu = conn.execute("SELECT COUNT(*) FROM movimientos_contables WHERE negocio_id = %s AND centro_utilidad_id = %s", (negocio_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'movimientos_contables',
                'significado': 'Contabilidad por Centro de Utilidad / Sucursal',
                'registros': c_mcu,
                'campo': 'centro_utilidad_id',
                'impacto': 'Los asientos contables imputados a esta sucursal se reasignarán a la sede destino para informes de resultados.'
            })

            # 4. pedidos / terminales
            c_pedcu = conn.execute("SELECT COUNT(*) FROM pedidos WHERE negocio_id = %s AND centro_utilidad_id = %s", (negocio_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'pedidos / cajas',
                'significado': 'Órdenes de Venta POS y Facturas de Caja',
                'registros': c_pedcu,
                'campo': 'centro_utilidad_id',
                'impacto': 'Las ventas de caja registradas en esta sede pasarán a formar parte de la sede receptora.'
            })

            # 5. traslados_inventario
            c_tras = conn.execute("SELECT COUNT(*) FROM traslados_inventario WHERE bodega_origen_id = %s OR bodega_destino_id = %s", (origen_id, origen_id)).fetchone()[0]
            resumen_tablas.append({
                'tabla': 'traslados_inventario',
                'significado': 'Guías de Traslado entre Sedes',
                'registros': c_tras,
                'campo': 'bodega_origen_id, bodega_destino_id',
                'impacto': 'Los traslados que salieron o llegaron a esta sede actualizarán sus llaves a la nueva bodega.'
            })
        else:
            return jsonify({'ok': False, 'error': f'Tipo de reclasificación no válido: {tipo}'}), 400

        total_registros = sum(t['registros'] for t in resumen_tablas)

        return jsonify({
            'ok': True,
            'tipo': tipo,
            'origen': info_origen,
            'destino': info_destino,
            'tablas': resumen_tablas,
            'total_registros': total_registros
        })
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 500
    finally:
        conn.close()


@bp.route('/api/contabilidad/<int:negocio_id>/reclasificaciones/ejecutar', methods=['POST'])
def api_reclasificaciones_ejecutar(negocio_id):
    if not session.get('usuario_id'):
        return jsonify({'ok': False, 'error': 'No autorizado'}), 403

    data = request.get_json() or {}
    tipo = data.get('tipo', '').strip().lower()
    origen_id = data.get('origen_id')
    destino_id = data.get('destino_id')
    eliminar_origen = bool(data.get('eliminar_origen', False))

    if not origen_id or not destino_id:
        return jsonify({'ok': False, 'error': 'Debe especificar entidad origen y destino'}), 400

    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        origen_id = int(origen_id)
        destino_id = int(destino_id)
        if origen_id == destino_id:
            return jsonify({'ok': False, 'error': 'El origen y el destino no pueden ser el mismo'}), 400

        log_afectados = []
        entidad_eliminada = False

        if tipo == 'cuentas':
            o_row = conn.execute("SELECT id, codigo, nombre FROM cuentas_puc WHERE id = %s", (origen_id,)).fetchone()
            d_row = conn.execute("SELECT id, codigo, nombre FROM cuentas_puc WHERE id = %s", (destino_id,)).fetchone()
            if not o_row or not d_row:
                return jsonify({'ok': False, 'error': 'Cuenta origen o destino no encontrada'}), 404

            # 1. movimientos_contables
            cur = conn.execute("""
                UPDATE movimientos_contables 
                SET cuenta_id = %s, cuenta = %s 
                WHERE negocio_id = %s AND (cuenta_id = %s OR cuenta = %s)
            """, (destino_id, d_row['codigo'], negocio_id, origen_id, o_row['codigo']))
            log_afectados.append({'tabla': 'movimientos_contables', 'significado': 'Libro Diario y Asientos', 'afectados': cur.rowcount})

            # 2. saldo_por_documentos
            # Para evitar violar el índice único (negocio_id, tercero_id, cuenta_id, tipo_documento_id, numero_documento),
            # procesamos combinando saldos si ya existe la fila en la cuenta destino
            rows_saldos = conn.execute("""
                SELECT id, tercero_id, tipo_documento, numero_documento, tipo_documento_id, saldo, monto_original
                FROM saldo_por_documentos
                WHERE negocio_id = %s AND cuenta_id = %s
            """, (negocio_id, origen_id)).fetchall()

            cant_saldos_act = 0
            for s in rows_saldos:
                # Comprobar si ya existe fila para cuenta destino
                existente = conn.execute("""
                    SELECT id FROM saldo_por_documentos 
                    WHERE negocio_id = %s AND cuenta_id = %s AND tercero_id = %s 
                      AND COALESCE(tipo_documento_id, 0) = COALESCE(%s, 0)
                      AND LOWER(TRIM(numero_documento)) = LOWER(TRIM(%s))
                """, (negocio_id, destino_id, s['tercero_id'], s['tipo_documento_id'], s['numero_documento'])).fetchone()

                if existente:
                    conn.execute("""
                        UPDATE saldo_por_documentos 
                        SET saldo = saldo + %s, monto_original = monto_original + %s, updated_at = NOW()
                        WHERE id = %s
                    """, (s['saldo'], s['monto_original'], existente['id']))
                    conn.execute("DELETE FROM saldo_por_documentos WHERE id = %s", (s['id'],))
                else:
                    conn.execute("UPDATE saldo_por_documentos SET cuenta_id = %s, updated_at = NOW() WHERE id = %s", (destino_id, s['id']))
                cant_saldos_act += 1

            log_afectados.append({'tabla': 'saldo_por_documentos', 'significado': 'Cartera por Documento', 'afectados': cant_saldos_act})

            # 3. grupos_inventario
            cur = conn.execute("""
                UPDATE grupos_inventario 
                SET cuenta_inve_id = CASE WHEN cuenta_inve_id = %s THEN %s ELSE cuenta_inve_id END,
                    cuenta_cos_id  = CASE WHEN cuenta_cos_id = %s THEN %s ELSE cuenta_cos_id END,
                    cuenta_ingre_id = CASE WHEN cuenta_ingre_id = %s THEN %s ELSE cuenta_ingre_id END,
                    cuenta_ajuste_favor_id = CASE WHEN cuenta_ajuste_favor_id = %s THEN %s ELSE cuenta_ajuste_favor_id END,
                    cuenta_ajuste_contra_id = CASE WHEN cuenta_ajuste_contra_id = %s THEN %s ELSE cuenta_ajuste_contra_id END
                WHERE negocio_id = %s AND (
                    cuenta_inve_id = %s OR cuenta_cos_id = %s OR cuenta_ingre_id = %s 
                    OR cuenta_ajuste_favor_id = %s OR cuenta_ajuste_contra_id = %s
                )
            """, (origen_id, destino_id, origen_id, destino_id, origen_id, destino_id,
                  origen_id, destino_id, origen_id, destino_id, negocio_id,
                  origen_id, origen_id, origen_id, origen_id, origen_id))
            log_afectados.append({'tabla': 'grupos_inventario', 'significado': 'Configuración de Grupos', 'afectados': cur.rowcount})

            # 4. parametros_metodos_pago_negocio
            cur = conn.execute("""
                UPDATE parametros_metodos_pago_negocio 
                SET cuenta_id = CASE WHEN cuenta_id = %s THEN %s ELSE cuenta_id END,
                    cuenta_gastos_id = CASE WHEN cuenta_gastos_id = %s THEN %s ELSE cuenta_gastos_id END,
                    cuenta_pago_id = CASE WHEN cuenta_pago_id = %s THEN %s ELSE cuenta_pago_id END,
                    cuenta_pago_saldos_id = CASE WHEN cuenta_pago_saldos_id = %s THEN %s ELSE cuenta_pago_saldos_id END,
                    cuenta_recaudo_id = CASE WHEN cuenta_recaudo_id = %s THEN %s ELSE cuenta_recaudo_id END,
                    cuenta_recaudo_saldos_id = CASE WHEN cuenta_recaudo_saldos_id = %s THEN %s ELSE cuenta_recaudo_saldos_id END
                WHERE negocio_id = %s AND (
                    cuenta_id = %s OR cuenta_gastos_id = %s OR cuenta_pago_id = %s 
                    OR cuenta_pago_saldos_id = %s OR cuenta_recaudo_id = %s OR cuenta_recaudo_saldos_id = %s
                )
            """, (origen_id, destino_id, origen_id, destino_id, origen_id, destino_id,
                  origen_id, destino_id, origen_id, destino_id, origen_id, destino_id,
                  negocio_id, origen_id, origen_id, origen_id, origen_id, origen_id, origen_id))
            log_afectados.append({'tabla': 'parametros_metodos_pago_negocio', 'significado': 'Métodos de Pago POS', 'afectados': cur.rowcount})

            # 5. parametros_lineas_contables
            cur = conn.execute("""
                UPDATE parametros_lineas_contables 
                SET cuenta_puc_id = %s 
                WHERE cuenta_puc_id = %s AND parametro_id IN (
                    SELECT id FROM parametros_contables_negocio WHERE negocio_id = %s
                )
            """, (destino_id, origen_id, negocio_id))
            log_afectados.append({'tabla': 'parametros_lineas_contables', 'significado': 'Plantillas Contables', 'afectados': cur.rowcount})

            # 6. programaciones_contables (Actualizar cuenta_debito y cuenta_credito en variables_h)
            cur_progs = conn.execute("""
                UPDATE programaciones_contables
                SET variables_h = regexp_replace(
                    regexp_replace(variables_h::text, %s, %s, 'g'),
                    %s, %s, 'g'
                )::jsonb
                WHERE negocio_id = %s AND (
                    variables_h::text LIKE %s OR variables_h::text LIKE %s
                )
            """, (f'"cuenta_debito": "{o_row["codigo"]}"', f'"cuenta_debito": "{d_row["codigo"]}"',
                  f'"cuenta_credito": "{o_row["codigo"]}"', f'"cuenta_credito": "{d_row["codigo"]}"',
                  negocio_id,
                  f'%"cuenta_debito": "{o_row["codigo"]}"%', f'%"cuenta_credito": "{o_row["codigo"]}"%'))
            log_afectados.append({'tabla': 'programaciones_contables', 'significado': 'Amortizaciones y Gastos Fijos', 'afectados': cur_progs.rowcount})

            # Eliminar origen si solicitado
            if eliminar_origen:
                conn.execute("UPDATE cuentas_puc SET codigo_padre = %s WHERE codigo_padre = %s", (d_row['codigo'], o_row['codigo']))
                conn.execute("DELETE FROM cuentas_puc WHERE id = %s", (origen_id,))
                entidad_eliminada = True

        elif tipo == 'terceros':
            o_row = conn.execute("SELECT id, nombre FROM terceros WHERE id = %s", (origen_id,)).fetchone()
            d_row = conn.execute("SELECT id, nombre FROM terceros WHERE id = %s", (destino_id,)).fetchone()
            if not o_row or not d_row:
                return jsonify({'ok': False, 'error': 'Tercero origen o destino no encontrado'}), 404

            # 1. movimientos_contables
            cur = conn.execute("UPDATE movimientos_contables SET tercero_id = %s WHERE negocio_id = %s AND tercero_id = %s", (destino_id, negocio_id, origen_id))
            log_afectados.append({'tabla': 'movimientos_contables', 'significado': 'Historial Contable', 'afectados': cur.rowcount})

            # 2. saldo_por_documentos (unificando con seguridad de índice único)
            rows_saldos = conn.execute("SELECT id, cuenta_id, tipo_documento_id, numero_documento, saldo, monto_original FROM saldo_por_documentos WHERE negocio_id = %s AND tercero_id = %s", (negocio_id, origen_id)).fetchall()
            cant_saldos = 0
            for s in rows_saldos:
                existente = conn.execute("""
                    SELECT id FROM saldo_por_documentos 
                    WHERE negocio_id = %s AND tercero_id = %s AND cuenta_id = %s 
                      AND COALESCE(tipo_documento_id, 0) = COALESCE(%s, 0)
                      AND LOWER(TRIM(numero_documento)) = LOWER(TRIM(%s))
                """, (negocio_id, destino_id, s['cuenta_id'], s['tipo_documento_id'], s['numero_documento'])).fetchone()
                if existente:
                    conn.execute("""
                        UPDATE saldo_por_documentos 
                        SET saldo = saldo + %s, monto_original = monto_original + %s, updated_at = NOW()
                        WHERE id = %s
                    """, (s['saldo'], s['monto_original'], existente['id']))
                    conn.execute("DELETE FROM saldo_por_documentos WHERE id = %s", (s['id'],))
                else:
                    conn.execute("UPDATE saldo_por_documentos SET tercero_id = %s, updated_at = NOW() WHERE id = %s", (destino_id, s['id']))
                cant_saldos += 1
            log_afectados.append({'tabla': 'saldo_por_documentos', 'significado': 'Cartera Comercial', 'afectados': cant_saldos})

            # 3. movimientos_inventario
            cur = conn.execute("UPDATE movimientos_inventario SET proveedor_id = %s, proveedor_nombre = %s WHERE negocio_id = %s AND proveedor_id = %s", (destino_id, d_row['nombre'], negocio_id, origen_id))
            log_afectados.append({'tabla': 'movimientos_inventario', 'significado': 'Facturas de Compra', 'afectados': cur.rowcount})

            # 4. pedidos y pedidos_tienda
            cant_pedidos = 0
            if _check_table_has_column(conn, 'pedidos', 'cliente_id'):
                cur1 = conn.execute("UPDATE pedidos SET cliente_id = %s WHERE negocio_id = %s AND cliente_id = %s", (destino_id, negocio_id, origen_id))
                cur2 = conn.execute("UPDATE pedidos SET id_tercero_cajero = %s WHERE negocio_id = %s AND id_tercero_cajero = %s", (destino_id, negocio_id, origen_id))
                cant_pedidos += cur1.rowcount + cur2.rowcount
            if _check_table_has_column(conn, 'pedidos_tienda', 'cliente_id'):
                cur1 = conn.execute("UPDATE pedidos_tienda SET cliente_id = %s WHERE negocio_id = %s AND cliente_id = %s", (destino_id, negocio_id, origen_id))
                cur2 = conn.execute("UPDATE pedidos_tienda SET id_tercero_cajero = %s WHERE negocio_id = %s AND id_tercero_cajero = %s", (destino_id, negocio_id, origen_id))
                cant_pedidos += cur1.rowcount + cur2.rowcount
            log_afectados.append({'tabla': 'pedidos / POS', 'significado': 'Ventas y Comandas', 'afectados': cant_pedidos})

            # 5. cotizaciones
            cant_cot = 0
            if _check_table_has_column(conn, 'cotizaciones_tienda', 'cliente_id'):
                c1 = conn.execute("UPDATE cotizaciones_tienda SET cliente_id = %s WHERE negocio_id = %s AND cliente_id = %s", (destino_id, negocio_id, origen_id))
                cant_cot += c1.rowcount
            if _check_table_has_column(conn, 'cotizaciones_compras', 'tercero_id'):
                c2 = conn.execute("UPDATE cotizaciones_compras SET tercero_id = %s WHERE negocio_id = %s AND tercero_id = %s", (destino_id, negocio_id, origen_id))
                cant_cot += c2.rowcount
            log_afectados.append({'tabla': 'cotizaciones', 'significado': 'Cotizaciones Ventas/Compras', 'afectados': cant_cot})

            # 6. tarjeta_estandar
            cur = conn.execute("UPDATE tarjeta_estandar SET tercero_id = %s WHERE tercero_id = %s", (destino_id, origen_id))
            log_afectados.append({'tabla': 'tarjeta_estandar', 'significado': 'Fichas de Costo / Proveedor', 'afectados': cur.rowcount})

            # Tablas satélites de terceros si existen
            for sat in ['terceros_telefonos', 'terceros_direcciones', 'terceros_negocios', 'contactos', 'tienda_cajeros']:
                if _check_table_has_column(conn, sat, 'tercero_id'):
                    try:
                        conn.execute(f"UPDATE {sat} SET tercero_id = %s WHERE tercero_id = %s", (destino_id, origen_id))
                    except Exception: pass

            if eliminar_origen:
                conn.execute("DELETE FROM terceros WHERE id = %s", (origen_id,))
                entidad_eliminada = True

        elif tipo == 'productos':
            o_row = conn.execute("SELECT id, nombre FROM productos WHERE id = %s AND negocio_id = %s", (origen_id, negocio_id)).fetchone()
            d_row = conn.execute("SELECT id, nombre FROM productos WHERE id = %s AND negocio_id = %s", (destino_id, negocio_id)).fetchone()
            if not o_row or not d_row:
                return jsonify({'ok': False, 'error': 'Producto origen o destino no encontrado'}), 404

            # 1. movimientos_inventario (producto_id)
            cur1 = conn.execute("UPDATE movimientos_inventario SET producto_id = %s WHERE negocio_id = %s AND producto_id = %s", (destino_id, negocio_id, origen_id))
            # 2. movimientos_inventario (producto_padre_id)
            cur2 = conn.execute("UPDATE movimientos_inventario SET producto_padre_id = %s WHERE negocio_id = %s AND producto_padre_id = %s", (destino_id, negocio_id, origen_id))
            log_afectados.append({'tabla': 'movimientos_inventario', 'significado': 'Kardex e Insumos Elaborados', 'afectados': cur1.rowcount + cur2.rowcount})

            # 3. pedido_items / items_pedido_tienda
            cant_pitems = 0
            if _check_table_has_column(conn, 'pedido_items', 'producto_id'):
                c1 = conn.execute("""
                    UPDATE pedido_items SET producto_id = %s 
                    WHERE producto_id = %s AND pedido_id IN (SELECT id FROM pedidos WHERE negocio_id = %s)
                """, (destino_id, origen_id, negocio_id))
                cant_pitems += c1.rowcount
            if _check_table_has_column(conn, 'items_pedido_tienda', 'producto_id'):
                c2 = conn.execute("""
                    UPDATE items_pedido_tienda SET producto_id = %s 
                    WHERE producto_id = %s AND pedido_id IN (SELECT id FROM pedidos_tienda WHERE negocio_id = %s)
                """, (destino_id, origen_id, negocio_id))
                cant_pitems += c2.rowcount
            log_afectados.append({'tabla': 'pedido_items / ventas', 'significado': 'Líneas de Venta', 'afectados': cant_pitems})

            # 4. tarjeta_estandar
            cur_bom1 = conn.execute("UPDATE tarjeta_estandar SET producto_id = %s WHERE producto_id = %s", (destino_id, origen_id))
            cur_bom2 = conn.execute("UPDATE tarjeta_estandar SET componente_id = %s WHERE componente_id = %s", (destino_id, origen_id))
            log_afectados.append({'tabla': 'tarjeta_estandar', 'significado': 'Recetas (Platos e Ingredientes)', 'afectados': cur_bom1.rowcount + cur_bom2.rowcount})

            # 5. movimientos_contables
            cur_mc = conn.execute("""
                UPDATE movimientos_contables 
                SET producto_id = CASE WHEN producto_id = %s THEN %s ELSE producto_id END,
                    producto_padre_id = CASE WHEN producto_padre_id = %s THEN %s ELSE producto_padre_id END
                WHERE negocio_id = %s AND (producto_id = %s OR producto_padre_id = %s)
            """, (origen_id, destino_id, origen_id, destino_id, negocio_id, origen_id, origen_id))
            log_afectados.append({'tabla': 'movimientos_contables', 'significado': 'Asientos de Costo de Venta', 'afectados': cur_mc.rowcount})

            # 6. saldos_inventario (Limpiar saldo origen antes del recosteo)
            conn.execute("DELETE FROM saldos_inventario WHERE negocio_id = %s AND producto_id = %s", (negocio_id, origen_id))

            # Ejecutar recosteo integral del producto destino
            try:
                from .inventarios import _recostear_producto
                _recostear_producto(conn, negocio_id, destino_id, bodega=None)
                log_afectados.append({'tabla': 'saldos_inventario (Recosteo)', 'significado': 'Recálculo Cronológico de Kardex', 'afectados': 1})
            except Exception as e_rec:
                log_afectados.append({'tabla': 'saldos_inventario (Recosteo)', 'significado': f'Advertencia: {str(e_rec)}', 'afectados': 0})

            if eliminar_origen:
                conn.execute("DELETE FROM productos WHERE id = %s AND negocio_id = %s", (origen_id, negocio_id))
                entidad_eliminada = True

        elif tipo == 'centros_utilidad':
            o_row = conn.execute("SELECT id, codigo, nombre FROM centros_utilidad WHERE id = %s AND negocio_id = %s", (origen_id, negocio_id)).fetchone()
            d_row = conn.execute("SELECT id, codigo, nombre FROM centros_utilidad WHERE id = %s AND negocio_id = %s", (destino_id, negocio_id)).fetchone()
            if not o_row or not d_row:
                return jsonify({'ok': False, 'error': 'Centro de utilidad origen o destino no encontrado'}), 404

            # 1. movimientos_inventario (bodega)
            cur_mbod = conn.execute("UPDATE movimientos_inventario SET bodega = %s WHERE negocio_id = %s AND bodega = %s", (destino_id, negocio_id, origen_id))
            log_afectados.append({'tabla': 'movimientos_inventario', 'significado': 'Kardex de Bodega', 'afectados': cur_mbod.rowcount})

            # 2. saldos_inventario (Fusionar stocks por producto)
            saldos_o = conn.execute("SELECT producto_id, stock, costo_und, valor_existencia FROM saldos_inventario WHERE negocio_id = %s AND bodega = %s", (negocio_id, origen_id)).fetchall()
            cant_sbod = 0
            for s in saldos_o:
                s_dest = conn.execute("SELECT id, stock, valor_existencia FROM saldos_inventario WHERE negocio_id = %s AND bodega = %s AND producto_id = %s", (negocio_id, destino_id, s['producto_id'])).fetchone()
                if s_dest:
                    stock_nuevo = float(s_dest['stock'] or 0) + float(s['stock'] or 0)
                    valor_nuevo = float(s_dest['valor_existencia'] or 0) + float(s['valor_existencia'] or 0)
                    costo_nuevo = valor_nuevo / stock_nuevo if stock_nuevo > 0 else 0
                    conn.execute("UPDATE saldos_inventario SET stock = %s, costo_und = %s, valor_existencia = %s WHERE id = %s", (stock_nuevo, costo_nuevo, valor_nuevo, s_dest['id']))
                else:
                    conn.execute("INSERT INTO saldos_inventario (negocio_id, producto_id, bodega, stock, costo_und, valor_existencia) VALUES (%s, %s, %s, %s, %s, %s)",
                                 (negocio_id, s['producto_id'], destino_id, s['stock'], s['costo_und'], s['valor_existencia']))
                cant_sbod += 1
            conn.execute("DELETE FROM saldos_inventario WHERE negocio_id = %s AND bodega = %s", (negocio_id, origen_id))
            log_afectados.append({'tabla': 'saldos_inventario', 'significado': 'Existencias Físicas Consolidadas', 'afectados': cant_sbod})

            # 3. movimientos_contables
            cur_mcu = conn.execute("UPDATE movimientos_contables SET centro_utilidad_id = %s WHERE negocio_id = %s AND centro_utilidad_id = %s", (destino_id, negocio_id, origen_id))
            log_afectados.append({'tabla': 'movimientos_contables', 'significado': 'Asientos por Centro de Utilidad', 'afectados': cur_mcu.rowcount})

            # 4. pedidos y comprobantes
            cur_pcu = conn.execute("UPDATE pedidos SET centro_utilidad_id = %s WHERE negocio_id = %s AND centro_utilidad_id = %s", (destino_id, negocio_id, origen_id))
            if _check_table_has_column(conn, 'comprobantes_contables', 'centro_utilidad_id'):
                conn.execute("UPDATE comprobantes_contables SET centro_utilidad_id = %s WHERE negocio_id = %s AND centro_utilidad_id = %s", (destino_id, negocio_id, origen_id))
            log_afectados.append({'tabla': 'pedidos / comprobantes', 'significado': 'Ventas y Comprobantes de Sucursal', 'afectados': cur_pcu.rowcount})

            # 5. traslados_inventario
            cur_tr1 = conn.execute("UPDATE traslados_inventario SET bodega_origen_id = %s WHERE bodega_origen_id = %s", (destino_id, origen_id))
            cur_tr2 = conn.execute("UPDATE traslados_inventario SET bodega_destino_id = %s WHERE bodega_destino_id = %s", (destino_id, origen_id))
            log_afectados.append({'tabla': 'traslados_inventario', 'significado': 'Guías de Traslado', 'afectados': cur_tr1.rowcount + cur_tr2.rowcount})

            if eliminar_origen:
                conn.execute("DELETE FROM centros_utilidad WHERE id = %s AND negocio_id = %s", (origen_id, negocio_id))
                entidad_eliminada = True
        else:
            return jsonify({'ok': False, 'error': 'Tipo no reconocido'}), 400

        conn.commit()

        total_actualizados = sum(x['afectados'] for x in log_afectados)
        return jsonify({
            'ok': True,
            'tipo': tipo,
            'total_actualizados': total_actualizados,
            'tablas_afectadas': log_afectados,
            'origen_eliminado': entidad_eliminada,
            'mensaje': f'Reclasificación de {tipo} ejecutada exitosamente. Total registros reubicados: {total_actualizados}.'
        })
    except Exception as e:
        conn.rollback()
        return jsonify({'ok': False, 'error': f'Error en transacción de reclasificación: {str(e)}'}), 500
    finally:
        conn.close()

