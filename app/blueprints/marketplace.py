"""Portada pública y datos de compra de invitado de Tuc-Tuc."""
import json
import os
from base64 import b64decode
from binascii import Error as ErrorBase64
from decimal import Decimal
from io import BytesIO
import re
import secrets
from time import time
import urllib.request
from urllib.parse import quote, urlencode, urlsplit

from flask import Blueprint, abort, current_app, jsonify, make_response, redirect, render_template, request, session, url_for
from werkzeug.exceptions import Conflict
from itsdangerous import BadData, URLSafeTimedSerializer

from ..asegurar import asegurar_una_vez
from ..db import get_db_connection
from .. import marketplace_comisiones as comercial
from ..tipo_oferta import TIPO_OFERTA_SQL, asegurar_tipo_oferta

bp = Blueprint("marketplace", __name__)
COMPRADOR = "__Host-tuctuc_comprador"
PUBLICACION = "__Host-tuctuc_publicar"
VIGENCIA_PUBLICACION = 30 * 86400
LIMITE_FOTOS_PUBLICACION = 7 * 1024 * 1024
LIMITE_FOTO_PUBLICACION = 450_000
LIMITE_ICONO_OFERTANTE = 160_000
DIMENSION_ICONO_OFERTANTE = 320
VIGENCIA_COMPRADOR = 90 * 24 * 60 * 60
VIGENCIA_CATALOGO = 2 * 60 * 60
CATEGORIAS = {"": "Todo", "restaurantes": "Comida y bebidas",
              "productos": "Productos", "servicios": "Servicios",
              "medicamentos": "Medicamentos", "tecnologia": "Tecnología"}
# Lista curada (canon) de lo que vive bajo Tecnología. Toda entrada debe estar
# sembrada en marketplace_categorias_canon (pin test_lista_tech_sembras_y_sql).
_TECNOLOGIA_CANON = frozenset({
    "tecnologia", "accesorio para celular", "celular", "computador", "portatil",
    "tablet", "audio", "video", "consola", "videojuego", "drone",
    "inversor solar", "panel solar", "bateria solar", "monitoreo y control",
    "accesorio y proteccion", "dispositivo tecnologico",
})
_TECNOLOGIA_SQL = ", ".join("'%s'" % c for c in sorted(_TECNOLOGIA_CANON))
LIMITE = 24
METODO_CONTRAENTREGA = "contraentrega"

_PRODUCTOS_PUBLICOS = """
      FROM productos p
      JOIN tiendas t ON t.tercero_id = p.negocio_id
     WHERE t.activo IS TRUE AND (t.fecha_vence IS NULL OR t.fecha_vence >= CURRENT_DATE)
       AND p.disponible IS TRUE AND p.precio > 0 AND COALESCE(p.es_adicion, FALSE) = FALSE
       AND NOT EXISTS (SELECT 1 FROM negocios n WHERE n.tercero_id = p.negocio_id AND n.activo IS FALSE)
"""
_TIENDAS_PUBLICAS = """
      FROM tiendas t
     WHERE t.activo IS TRUE AND (t.fecha_vence IS NULL OR t.fecha_vence >= CURRENT_DATE)
       AND NOT EXISTS (SELECT 1 FROM negocios n WHERE n.tercero_id = t.tercero_id AND n.activo IS FALSE)
"""
# Doctrina Rafa 2026-12-10: lo unico que muestra u oculta ofertas es el
# master del negocio (negocios.activo). Tarifa/logistica NO apagan display.
_RESTAURANTES_PUBLICOS = """
      FROM restaurantes r
     WHERE r.activo IS TRUE AND COALESCE(r.es_ejemplo, FALSE) = FALSE
       AND NOT EXISTS (SELECT 1 FROM negocios n WHERE n.tercero_id = r.tercero_id AND n.activo IS FALSE)
"""
_FOTO_PRODUCTO = """
    COALESCE(NULLIF(btrim(p.imagen), ''), (
        SELECT pi.imagen FROM producto_imagenes pi
         WHERE pi.producto_id = p.id AND NULLIF(btrim(pi.imagen), '') IS NOT NULL
         ORDER BY pi.orden, pi.id LIMIT 1
    ))
"""
_FORMATOS_FOTO = {
    "data:image/jpeg;base64": "image/jpeg",
    "data:image/png;base64": "image/png",
    "data:image/webp;base64": "image/webp",
    "data:image/gif;base64": "image/gif",
}
_LIMITE_FOTO = 8 * 1024 * 1024

_PUBLICACIONES_APROBADAS = """
      FROM marketplace_solicitudes s JOIN productos p ON p.id=s.producto_id
      JOIN terceros ofertante ON ofertante.id=p.negocio_id
     WHERE p.disponible IS TRUE
"""
_NOMBRE_OFERTANTE = """CASE WHEN s.contacto_aprobado OR ofertante.icono_marketplace IS NOT NULL
                            THEN s.nombre END"""
_ORIGEN_PUBLICACION = f"COALESCE({_NOMBRE_OFERTANTE}, 'Publicación particular')"
_AMBITO_PRODUCTO = f"CASE WHEN p.medicamento_id IS NOT NULL THEN 'medicamentos' WHEN {TIPO_OFERTA_SQL} = 'servicio' THEN 'servicios' WHEN tuctuc_canon(tuctuc_sing(p.categoria)) IN ({_TECNOLOGIA_SQL}) THEN 'tecnologia' ELSE 'productos' END"
_AMBITO_CARTA = f"CASE WHEN {TIPO_OFERTA_SQL} = 'servicio' THEN 'servicios' ELSE 'restaurantes' END"


_PLATOS_PUBLICOS = """
      FROM productos p
      JOIN restaurantes r ON r.tercero_id = p.negocio_id
     WHERE r.activo IS TRUE AND COALESCE(r.es_ejemplo, FALSE) = FALSE
       AND r.tipo_restaurante IN ('carta', 'ambos')
       AND p.disponible IS TRUE AND p.precio > 0 AND COALESCE(p.es_adicion, FALSE) = FALSE
       AND (r.tipo_restaurante = 'carta' OR lower(btrim(COALESCE(p.categoria, '')))
            NOT IN ('sopa', 'proteina', 'proteína', 'principio'))
       AND NOT EXISTS (SELECT 1 FROM negocios n WHERE n.tercero_id = p.negocio_id AND n.activo IS FALSE)
"""
_FICHA_CAMPANA = f"""
    SELECT 'productos' AS tipo, p.id, p.negocio_id, p.nombre, p.categoria, t.nombre AS negocio, t.slug,
           p.precio, left({_FOTO_PRODUCTO},1501) AS imagen, {_AMBITO_PRODUCTO} AS ambito, p.descripcion
      {_PRODUCTOS_PUBLICOS} AND p.id=%s
    UNION ALL
    SELECT 'platos', p.id, p.negocio_id, p.nombre, p.categoria, r.nombre, r.slug,
           p.precio, left({_FOTO_PRODUCTO},1501), {_AMBITO_CARTA}, p.descripcion
      {_PLATOS_PUBLICOS} AND p.id=%s
    ORDER BY tipo, slug LIMIT 1
"""

from ..buscador_motor import FOLD_ACENTOS as _ACENTOS, FOLD_SIN_ACENTOS as _SIN_ACENTOS
_TRADUCCION = str.maketrans(_ACENTOS, _SIN_ACENTOS)


_OFERTAS = f"""
WITH ofertas AS (
    SELECT 'productos' AS tipo, p.id, p.nombre, p.categoria,
           t.nombre AS negocio, t.slug, p.precio, left({_FOTO_PRODUCTO}, 1501) AS imagen,
           {_AMBITO_PRODUCTO} AS ambito
      {_PRODUCTOS_PUBLICOS}
    UNION ALL
    SELECT 'platos', p.id, p.nombre, p.categoria, r.nombre, r.slug, p.precio,
           left({_FOTO_PRODUCTO}, 1501), {_AMBITO_CARTA}
      {_PLATOS_PUBLICOS}
    UNION ALL
    SELECT 'publicaciones', p.id, p.nombre, p.categoria, {_ORIGEN_PUBLICACION}, NULL,
           NULLIF(p.precio,0), left(p.imagen,1501), {_AMBITO_PRODUCTO}
      {_PUBLICACIONES_APROBADAS} AND s.negocio_destino_id IS NULL
)
SELECT tipo, id, nombre, categoria, negocio, slug, precio, imagen, ambito
  FROM ofertas
 WHERE (%s = '' OR ambito = %s)
   AND (%s = '' OR strpos(lower(concat_ws(' ', nombre, categoria, negocio)), lower(%s)) > 0)
 ORDER BY (NULLIF(btrim(imagen), '') IS NOT NULL) DESC, negocio, nombre, tipo, id
 LIMIT %s OFFSET %s
"""


_OFERTAS_SUBS = f"""
WITH ofertas AS (
    SELECT p.categoria, {_AMBITO_PRODUCTO} AS ambito
      {_PRODUCTOS_PUBLICOS}
    UNION ALL
    SELECT p.categoria, {_AMBITO_CARTA}
      {_PLATOS_PUBLICOS}
    UNION ALL
    SELECT p.categoria, {_AMBITO_PRODUCTO} AS ambito
      {_PUBLICACIONES_APROBADAS} AND s.negocio_destino_id IS NULL
),
norms AS (
  SELECT regexp_replace(categoria, '^\\d+\\.\\s*', '') AS categoria, tuctuc_sing(categoria) AS norm, ambito
    FROM ofertas
),
mapped AS (
  SELECT COALESCE(max(m.etiqueta), mode() WITHIN GROUP (ORDER BY n.categoria)) AS categoria, COUNT(*) AS n,
         COALESCE(m.canon, n.norm) AS norm
    FROM norms n
    LEFT JOIN marketplace_categorias_canon m ON m.norm = n.norm
   WHERE n.norm <> '' AND (%s = '' OR n.ambito = %s)
   GROUP BY COALESCE(m.canon, n.norm)
)
SELECT categoria, n, norm FROM mapped ORDER BY n DESC, categoria
"""

_FILTRO_MINIMO_PREVIAS = (
    # OJO: valor_booleano/valor_numerico son TEXT en PG real (legado).
    "((SELECT valor_booleano FROM parametros_sistema "
    f"WHERE nombre='{comercial.PARAM_MINIMO_PREVIAS}') IS DISTINCT FROM 'true' "
    "OR c.comision_pct >= COALESCE((SELECT valor_numerico FROM parametros_sistema "
    f"WHERE nombre='{comercial.PARAM_COMISION_MIN}'), '{float(comercial.COMISION_MINIMA_PCT)}')::numeric)"
)


_CATALOGO = f"""
WITH base AS (
    SELECT 'productos' AS tipo, p.id, p.negocio_id, p.nombre, p.categoria,
           t.nombre AS negocio, t.slug, p.precio, left({_FOTO_PRODUCTO},1501) AS imagen, p.descripcion,
           {_AMBITO_PRODUCTO} AS ambito
      {_PRODUCTOS_PUBLICOS}
    UNION ALL
    SELECT 'platos', p.id, p.negocio_id, p.nombre, p.categoria,
           r.nombre, r.slug, p.precio, left({_FOTO_PRODUCTO},1501), p.descripcion,
           {_AMBITO_CARTA}
      {_PLATOS_PUBLICOS}
)
SELECT b.*, c.comision_pct, c.parte_promotor_pct
  FROM base b
  JOIN marketplace_condiciones c ON c.producto_id=b.id AND c.negocio_id=b.negocio_id AND c.activa AND {_FILTRO_MINIMO_PREVIAS}
 WHERE (%s = '' OR b.ambito = %s)
   AND (%s = '' OR tuctuc_canon(tuctuc_sing(b.categoria)) = %s)
   AND (%s = '' OR NOT EXISTS (
     SELECT 1 FROM unnest(string_to_array(%s, ' ')) AS palabras(palabra)
      WHERE NOT EXISTS (
         SELECT 1 FROM unnest(string_to_array(tuctuc_sing(concat_ws(' ', b.nombre, b.categoria, b.negocio, b.descripcion)), ' ')) AS pool(pp)
          WHERE starts_with(pp, palabra))))
 ORDER BY b.negocio, b.nombre, b.tipo, b.id
 LIMIT %s OFFSET %s
"""

_CATALOGO_SUBS = f"""
WITH base AS (
    SELECT p.id, p.negocio_id, p.categoria, {_AMBITO_PRODUCTO} AS ambito
      {_PRODUCTOS_PUBLICOS}
    UNION ALL
    SELECT p.id, p.negocio_id, p.categoria, {_AMBITO_CARTA}
      {_PLATOS_PUBLICOS}
),
norms AS (
  SELECT regexp_replace(b.categoria, '^\\d+\\.\\s*', '') AS categoria, tuctuc_sing(b.categoria) AS norm
    FROM base b
    JOIN marketplace_condiciones c ON c.producto_id=b.id AND c.negocio_id=b.negocio_id AND c.activa AND {_FILTRO_MINIMO_PREVIAS}
   WHERE (%s = '' OR b.ambito = %s)
),
mapped AS (
  SELECT COALESCE(max(m.etiqueta), mode() WITHIN GROUP (ORDER BY n.categoria)) AS categoria, COUNT(*) AS n,
         COALESCE(m.canon, n.norm) AS norm
    FROM norms n
    LEFT JOIN marketplace_categorias_canon m ON m.norm = n.norm
   WHERE n.norm <> ''
   GROUP BY COALESCE(m.canon, n.norm)
)
SELECT categoria, n, norm FROM mapped ORDER BY n DESC, categoria
"""


def _normalizar_busqueda(texto):
    return " ".join(re.findall(r"\w+", texto.lower().translate(_TRADUCCION)))


_SING_EXC = frozenset({'lunes', 'martes', 'miercoles', 'jueves', 'viernes',
                       'sabado', 'domingo', 'estres', 'interes', 'tres', 'seis', 'diez'})


def _singularizar(texto):
    # Espejo Python de tuctuc_sing(text): misma regla, mismo resultado.
    texto = re.sub(r'^\d+\.\s*', '', texto or '')
    out = []
    for w in _normalizar_busqueda(texto or '').split(' '):
        if len(w) > 3 and w.endswith('s') and w not in _SING_EXC:
            w = w[:-1]
        if w:
            out.append(w)
    return ' '.join(out)


def _rubro_canon(conn, texto):
    base = _singularizar(texto)
    if not base:
        return ""
    fila = conn.execute("SELECT canon FROM marketplace_categorias_canon WHERE norm=%s", (base,)).fetchone()
    return fila["canon"] if fila else base


def _curaduria_ronda2(conn):
    # Migración idempotente ronda 2 (entrevista 2026-12-01): renombres por id +
    # valor anterior; si ya corrió, toca cero filas. Corre una vez por worker.
    conn.execute("UPDATE productos SET categoria='Prendas para motociclistas' WHERE id=371 AND categoria='Personal'")
    conn.execute("UPDATE productos SET categoria='Accesorios para celular' WHERE id=373 AND categoria='Productos'")
    conn.execute("UPDATE productos SET categoria='Dotaciones para restaurantes' WHERE id IN (368,369,370) AND categoria='Restaurantes'")
    conn.execute("UPDATE productos SET nombre='moon night' WHERE id=157 AND nombre='moon nigth'")
    conn.commit()


def _sugerencia_categoria(conn, texto):
    # Sugerir-confirmar sin bloquear: exacta -> usar etiqueta; variante (más
    # palabras bajo un canon) -> confirmar una vez; nueva -> libre.
    base = _singularizar(texto)
    if not base:
        return {"match": "vacia", "norm": ""}
    filas = conn.execute("SELECT norm, canon, etiqueta FROM marketplace_categorias_canon").fetchall()
    for f in filas:
        if f["norm"] == base:
            return {"match": "exacta", "norm": base, "canon": f["canon"], "etiqueta": f["etiqueta"]}
    for f in sorted(filas, key=lambda r: -len(r["canon"])):
        if base.startswith(f["canon"] + " "):
            return {"match": "variante", "norm": base, "canon": f["canon"], "etiqueta": f["etiqueta"]}
    return {"match": "nueva", "norm": base}


_CATEGORIA_BUSQUEDA = """
    btrim(regexp_replace(COALESCE(p.categoria, ''),
          '^[[:space:]]*[0-9]+[.)-][[:space:]]*', ''))
"""


_BUSQUEDA = f"""
WITH clin AS (
    SELECT m.id AS medicamento_id,
           concat_ws(' ', m.nombre, s.t, d.t) AS terminos
      FROM "MEDICAMENTOS" m
      LEFT JOIN (SELECT ms.medicamento_id AS id,
                        string_agg(concat_ws(' ', s.nombre, s.descripcion_lower), ' ') AS t
                   FROM "MEDICAMENTO_SINTOMA" ms
                   JOIN "SINTOMAS" s ON s.id = ms.sintoma_id
                  GROUP BY ms.medicamento_id) s ON s.id = m.id
      LEFT JOIN (SELECT dm.medicamento_id AS id,
                        string_agg(concat_ws(' ', d.descripcion, d.descripcion_lower), ' ') AS t
                   FROM "DIAGNOSTICO_MEDICAMENTO" dm
                   JOIN "DIAGNOSTICOS" d ON d.id = dm.diagnostico_id
                  GROUP BY dm.medicamento_id) d ON d.id = m.id
), venta AS (
    SELECT 'productos' AS tipo, p.id, p.nombre, {_CATEGORIA_BUSQUEDA} AS categoria,
           t.nombre AS negocio, t.slug, p.precio, {_AMBITO_PRODUCTO} AS ambito, 0 AS grupo,
           p.descripcion,
           (SELECT c.terminos FROM clin c WHERE c.medicamento_id = p.medicamento_id) AS clinico
      {_PRODUCTOS_PUBLICOS}
    UNION ALL
    SELECT 'platos', p.id, p.nombre, {_CATEGORIA_BUSQUEDA}, r.nombre, r.slug, p.precio, {_AMBITO_CARTA}, 0,
           p.descripcion, NULL AS clinico
      {_PLATOS_PUBLICOS}
    UNION ALL
    SELECT 'publicaciones', p.id, p.nombre, p.categoria, {_ORIGEN_PUBLICACION},
           NULL, NULLIF(p.precio,0), {_AMBITO_PRODUCTO}, 0, p.descripcion, NULL AS clinico
      {_PUBLICACIONES_APROBADAS} AND s.negocio_destino_id IS NULL
), fichas AS (
    SELECT * FROM venta
    UNION ALL
    SELECT 'categorias', 0, min(categoria), NULL, NULL, NULL, NULL, '', 1, NULL AS descripcion, NULL AS clinico
      FROM venta
     WHERE NULLIF(categoria, '') IS NOT NULL
       AND lower(categoria) NOT IN ('carta', 'sin categoria', 'sin categoría')
       AND (%(ambito)s = '' OR ambito = %(ambito)s)
     GROUP BY tuctuc_canon(tuctuc_sing(categoria))
    UNION ALL
    SELECT 'tiendas', t.id, t.nombre, 'Tienda', t.nombre, t.slug, NULL, 'productos', 2, NULL AS descripcion, NULL AS clinico
      {_TIENDAS_PUBLICAS}
    UNION ALL
    SELECT 'restaurantes', r.id, r.nombre, 'Restaurante', r.nombre, r.slug, NULL, 'restaurantes', 2, NULL AS descripcion, NULL AS clinico
      {_RESTAURANTES_PUBLICOS}
), nombres AS (
    SELECT *, translate(lower(btrim(regexp_replace(nombre, '[^[:alnum:]_]+', ' ', 'g'))),
                        '{_ACENTOS}', '{_SIN_ACENTOS}') AS termino,
           CASE WHEN ambito = 'servicios' THEN
                translate(lower(regexp_replace(negocio, '[^[:alnum:]_]+', ' ', 'g')),
                          '{_ACENTOS}', '{_SIN_ACENTOS}')
           END AS termino_negocio,
           translate(lower(btrim(regexp_replace(COALESCE(descripcion, ''), '[^[:alnum:]_]+', ' ', 'g'))),
                     '{_ACENTOS}', '{_SIN_ACENTOS}') AS termino_descripcion,
           translate(lower(btrim(regexp_replace(COALESCE(clinico, ''), '[^[:alnum:]_]+', ' ', 'g'))),
                     '{_ACENTOS}', '{_SIN_ACENTOS}') AS termino_clinico
      FROM fichas
     WHERE (%(ambito)s = '' OR ambito IN ('', %(ambito)s))
       AND (%(rubro)s = '' OR (grupo = 0 AND
            tuctuc_canon(tuctuc_sing(categoria)) = %(rubro)s))
), coincidencias AS (
    SELECT *, CASE
            WHEN termino = %(q)s THEN 3
            WHEN starts_with(termino, %(q)s) THEN 2
            WHEN strpos(termino, %(q)s) > 0 THEN 1
            ELSE 0 END AS relevancia
      FROM nombres
     WHERE %(q)s = '' OR NOT EXISTS (
        SELECT 1 FROM unnest(string_to_array(%(q)s, ' ')) AS palabras(palabra)
         WHERE NOT EXISTS (
            SELECT 1 FROM unnest(string_to_array(concat_ws(' ', termino, termino_negocio, termino_descripcion, termino_clinico), ' ')) AS nombre(palabra_publica)
             WHERE starts_with(tuctuc_sing(palabra_publica), palabra)
         )
     )
), enumeradas AS (
    SELECT *, row_number() OVER (
        PARTITION BY grupo ORDER BY relevancia DESC, termino, negocio, tipo, id
    ) AS posicion
      FROM coincidencias
), pagina AS (
    SELECT * FROM enumeradas
     WHERE NOT %(sugerencias)s OR posicion <= CASE WHEN grupo = 0 THEN 3 ELSE 2 END
     ORDER BY grupo, posicion
     LIMIT %(limite)s OFFSET %(offset)s
)
SELECT f.*, CASE f.tipo
        WHEN 'productos' THEN (SELECT left({_FOTO_PRODUCTO}, 1501) FROM productos p WHERE p.id = f.id)
        WHEN 'platos' THEN (SELECT left({_FOTO_PRODUCTO}, 1501) FROM productos p WHERE p.id = f.id)
        WHEN 'publicaciones' THEN (SELECT left(p.imagen,1501) FROM productos p WHERE p.id=f.id)
        WHEN 'restaurantes' THEN (SELECT left(r.imagen_header, 1501) FROM restaurantes r WHERE r.id = f.id)
        ELSE NULL END AS imagen
  FROM pagina f
 ORDER BY f.grupo, f.posicion
"""


def _buscar(conn, q, ambito="", rubro="", pagina=1, sugerencias=False):
    return conn.execute(_BUSQUEDA, {
        "q": _singularizar(q), "ambito": ambito,
        "rubro": _rubro_canon(conn, rubro), "sugerencias": sugerencias,
        "limite": 7 if sugerencias else LIMITE + 1,
        "offset": (pagina - 1) * LIMITE,
    }).fetchall()


def asegurar_busqueda(conn):
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("marketplace.busqueda.funcs",))
    conn.execute("""CREATE OR REPLACE FUNCTION tuctuc_norm(text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
  SELECT translate(lower(btrim(regexp_replace(regexp_replace(COALESCE($1, ''), '^\\d+\\.\\s*', ''), '[^[:alnum:]_]+', ' ', 'g'))), 'áéíóúüñ', 'aeiouun')
$$""")
    conn.execute("""CREATE TABLE IF NOT EXISTS marketplace_categorias_canon(
      norm TEXT PRIMARY KEY, canon TEXT NOT NULL, etiqueta TEXT NOT NULL)""")
    conn.execute("""CREATE OR REPLACE FUNCTION tuctuc_canon(text) RETURNS text LANGUAGE sql STABLE AS $$
      SELECT COALESCE((SELECT canon FROM marketplace_categorias_canon WHERE norm = $1), $1)
    $$""")
    conn.execute("""INSERT INTO marketplace_categorias_canon(norm, canon, etiqueta) VALUES 
      ('burger', 'hamburguesa', 'Hamburguesas'),
      ('hamburguesa', 'hamburguesa', 'Hamburguesas'),
      ('tecnologia', 'tecnologia', 'Tecnología'),
      ('accesorio para celular', 'accesorio para celular', 'Accesorios para celular'),
      ('accesorio celular', 'accesorio para celular', 'Accesorios para celular'),
      ('celulare', 'celular', 'Celulares'),
      ('celular', 'celular', 'Celulares'),
      ('telefono', 'celular', 'Celulares'),
      ('telefono celular', 'celular', 'Celulares'),
      ('computadore', 'computador', 'Computadores'),
      ('computador', 'computador', 'Computadores'),
      ('computadora', 'computador', 'Computadores'),
      ('portatile', 'portatil', 'Portátiles'),
      ('portatil', 'portatil', 'Portátiles'),
      ('laptop', 'portatil', 'Portátiles'),
      ('tablet', 'tablet', 'Tablets'),
      ('tableta', 'tablet', 'Tablets'),
      ('audio', 'audio', 'Audio'),
      ('video', 'video', 'Video'),
      ('consola', 'consola', 'Consolas'),
      ('videojuego', 'videojuego', 'Videojuegos'),
      ('drone', 'drone', 'Drones'),
      ('dron', 'drone', 'Drones'),
      ('inversore solare', 'inversor solar', 'Inversores solares'),
      ('panele solare', 'panel solar', 'Paneles solares'),
      ('bateria solare', 'bateria solar', 'Baterías solares'),
      ('monitoreo y control', 'monitoreo y control', 'Monitoreo y control'),
      ('accesorio y proteccione', 'accesorio y proteccion', 'Accesorios y protecciones'),
      ('dispositivo tecnologico', 'dispositivo tecnologico', 'Dispositivos tecnológicos')
      ON CONFLICT (norm) DO UPDATE SET canon = EXCLUDED.canon, etiqueta = EXCLUDED.etiqueta""")
    conn.execute("""CREATE OR REPLACE FUNCTION tuctuc_sing(text) RETURNS text LANGUAGE plpgsql IMMUTABLE AS $$
DECLARE
  w text;
  r text := '';
BEGIN
  FOREACH w IN ARRAY string_to_array(tuctuc_norm($1), ' ') LOOP
    IF w = '' THEN CONTINUE; END IF;
    IF length(w) > 3 AND right(w, 1) = 's'
       AND w NOT IN ('lunes','martes','miercoles','jueves','viernes','sabado','domingo','estres','interes','tres','seis','diez') THEN
      w := left(w, -1);
    END IF;
    r := CASE WHEN r = '' THEN w ELSE r || ' ' || w END;
  END LOOP;
  RETURN r;
END $$""")
    asegurar_una_vez("marketplace.curaduria.ronda2", lambda: _curaduria_ronda2(conn))


_CONSULTAS_FOTO = {
    "publicaciones": f"SELECT p.imagen AS imagen {_PUBLICACIONES_APROBADAS} AND p.id = %s",
    "ofertantes": f"SELECT ofertante.icono_marketplace AS imagen {_PUBLICACIONES_APROBADAS} AND p.id = %s",
    "platos": f"SELECT {_FOTO_PRODUCTO} AS imagen {_PLATOS_PUBLICOS} AND p.id = %s LIMIT 1",
    "productos": f"SELECT {_FOTO_PRODUCTO} AS imagen {_PRODUCTOS_PUBLICOS} AND p.id = %s LIMIT 1",
    "restaurantes": f"SELECT r.imagen_header AS imagen {_RESTAURANTES_PUBLICOS} AND r.id = %s",
}


def _texto(valor, maximo):
    return valor.strip()[:maximo] if isinstance(valor, str) else ""


def _telefono(valor):
    numero = re.sub(r"[^0-9]", "", _texto(valor, 25))
    if len(numero) == 12 and numero.startswith("57"):
        numero = numero[2:]
    return numero if len(numero) == 10 and numero.startswith("3") else ""


def _foto_publica(valor):
    if not isinstance(valor, str) or not valor or len(valor) > 1500:
        return ""
    valor = valor.strip()
    if valor.startswith(("/static/", "/uploads/")) and "\\" not in valor:
        return valor
    try:
        partes = urlsplit(valor)
        if partes.scheme == "https" and partes.hostname and not partes.username and not partes.password:
            return valor
    except ValueError:
        pass
    if "/" not in valor and "\\" not in valor and ":" not in valor and valor not in (".", ".."):
        return "/static/uploads/" + quote(valor)
    return ""


@bp.get("/static/marketplace/fotos/<tipo>/<int:oferta_id>")
def foto(tipo, oferta_id):
    consulta = _CONSULTAS_FOTO.get(tipo)
    if consulta is None or not 1 <= oferta_id <= 2_147_483_647:
        abort(404)
    conn = _conexion_publicaciones() if tipo in ("publicaciones", "ofertantes") else get_db_connection()
    try:
        fila = conn.execute(consulta, (oferta_id,)).fetchone()
    finally:
        conn.close()

    return _servir_imagen(fila, max_age=0 if tipo == "ofertantes" else 300)


def _servir_imagen(fila, max_age=300):
    imagen = fila["imagen"] if fila else None
    if not imagen or len(imagen) > _LIMITE_FOTO:
        abort(404)
    if not imagen.startswith("data:"):
        # Nombre de archivo, ruta estatica o URL (catalogos V1): delega con redireccion.
        nombre = imagen.strip()
        if nombre.startswith(("http://", "https://")):
            try:
                partes = urlsplit(nombre)
            except ValueError:
                abort(404)
            if partes.scheme != "https" or not partes.hostname or partes.username or partes.password:
                abort(404)
            return redirect(nombre, code=302)
        if nombre.startswith(("/static/", "/uploads/")) and "\\" not in nombre:
            return redirect(nombre, code=302)
        if "/" in nombre or "\\" in nombre or ":" in nombre or nombre in (".", ".."):
            abort(404)
        return redirect("/static/uploads/" + quote(nombre), code=302)
    encabezado, separador, contenido = imagen.partition(",")
    formato = _FORMATOS_FOTO.get(encabezado.lower())
    if not separador or not formato:
        abort(404)
    try:
        datos = b64decode(contenido, validate=True)
    except ErrorBase64:
        abort(404)
    if not datos:
        abort(404)

    respuesta = make_response(datos)
    respuesta.mimetype = formato
    respuesta.headers["X-Content-Type-Options"] = "nosniff"
    respuesta.cache_control.public = True
    respuesta.cache_control.max_age = max_age
    if max_age == 0:
        respuesta.cache_control.must_revalidate = True
    respuesta.add_etag()
    return respuesta.make_conditional(request)


_OG_ANCHO, _OG_ALTO, _OG_CINTA = 1200, 630, 130


def _og_bytes_foto(tipo, oferta_id):
    consulta = _CONSULTAS_FOTO.get(tipo)
    if consulta is None:
        return None
    conn = _conexion_publicaciones() if tipo in ("publicaciones", "ofertantes") else get_db_connection()
    try:
        fila = conn.execute(consulta, (oferta_id,)).fetchone()
    finally:
        conn.close()
    imagen = (fila["imagen"] if fila else None) or ""
    if not imagen or len(imagen) > _LIMITE_FOTO:
        return None
    if imagen.startswith("data:"):
        encabezado, sep, contenido = imagen.partition(",")
        if not sep or encabezado.lower() not in _FORMATOS_FOTO:
            return None
        try:
            return b64decode(contenido, validate=True) or None
        except ErrorBase64:
            return None
    nombre = imagen.strip()
    if nombre.startswith("https://"):
        try:
            partes = urlsplit(nombre)
        except ValueError:
            return None
        if not partes.hostname or partes.username or partes.password:
            return None
        try:
            req = urllib.request.Request(nombre, headers={"User-Agent": "TucTuc-OG/1.0"})
            with urllib.request.urlopen(req, timeout=8) as r:
                if not (r.headers.get_content_type() or "").startswith("image/"):
                    return None
                datos = r.read(_LIMITE_FOTO + 1)
                return datos if datos and len(datos) <= _LIMITE_FOTO else None
        except Exception:
            return None
    if "\\" in nombre or nombre in (".", ".."):
        return None
    if nombre.startswith("/static/"):
        rel = nombre[len("/static/"):]
    elif nombre.startswith("/uploads/"):
        rel = "uploads/" + nombre[len("/uploads/"):]
    elif "/" in nombre or ":" in nombre:
        return None
    else:
        rel = "uploads/" + nombre
    base = os.path.normpath(current_app.static_folder)
    ruta = os.path.normpath(os.path.join(base, rel))
    if not ruta.startswith(base + os.sep):
        return None
    try:
        with open(ruta, "rb") as f:
            datos = f.read(_LIMITE_FOTO + 1)
            return datos if datos and len(datos) <= _LIMITE_FOTO else None
    except OSError:
        return None


def _og_compuesta(foto_bytes):
    from PIL import Image
    try:
        with open(os.path.join(current_app.static_folder, "marketplace", "og_cinta.png"), "rb") as f:
            cinta = Image.open(BytesIO(f.read())).convert("RGB")
    except OSError:
        cinta = Image.new("RGB", (_OG_ANCHO, _OG_CINTA), (22, 55, 44))
    lienzo = Image.new("RGB", (_OG_ANCHO, _OG_ALTO), (255, 255, 255))
    if foto_bytes:
        try:
            foto = Image.open(BytesIO(foto_bytes)).convert("RGB")
        except Exception:
            foto = None
        if foto is not None:
            foto.thumbnail((_OG_ANCHO, _OG_ALTO - _OG_CINTA), Image.LANCZOS)
            lienzo.paste(foto, ((_OG_ANCHO - foto.width) // 2, (_OG_ALTO - _OG_CINTA - foto.height) // 2))
    lienzo.paste(cinta.resize((_OG_ANCHO, _OG_CINTA)), (0, _OG_ALTO - _OG_CINTA))
    salida = BytesIO()
    lienzo.save(salida, "PNG")
    return salida.getvalue()


@bp.get("/static/marketplace/og/<tipo>/<int:oferta_id>")
def foto_og(tipo, oferta_id):
    if tipo not in _CONSULTAS_FOTO or not 1 <= oferta_id <= 2_147_483_647:
        abort(404)
    datos = _og_bytes_foto(tipo, oferta_id)
    if not datos:
        try:
            with open(os.path.join(current_app.static_folder, "marketplace", "comercios-zona.webp"), "rb") as f:
                datos = f.read(_LIMITE_FOTO + 1)
        except OSError:
            datos = None
    respuesta = make_response(_og_compuesta(datos))
    respuesta.mimetype = "image/png"
    respuesta.headers["X-Content-Type-Options"] = "nosniff"
    respuesta.cache_control.public = True
    respuesta.cache_control.max_age = 3600
    return respuesta


def _precio_visible(precio):
    return ("$" + f"{precio:,.2f}".rstrip("0").rstrip(".").replace(",", "X").replace(".", ",").replace("X", ".")) if precio is not None else ""


_HOSTS_MARKETPLACE_PROD = ("tuc-tuc.co", "www.tuc-tuc.co")


def _en_prod_marketplace():
    try:
        return request.host.split(":", 1)[0].lower() in _HOSTS_MARKETPLACE_PROD
    except RuntimeError:
        return False


def _url_negocio(slug, **params):
    base = f"https://{slug}.tuc-tuc.co/"
    return base + ("?" + urlencode(params) if params else "")


def _oferta(fila, ambito=""):
    tipo = fila["tipo"]
    externa = tipo in ("productos", "platos", "tiendas", "restaurantes")
    absoluta = externa and _en_prod_marketplace()
    if tipo == "productos":
        if absoluta:
            enlace = _url_negocio(fila["slug"], producto=fila["id"], origen="marketplace")
        else:
            enlace = url_for("tiendas.tienda_publica", slug=fila["slug"],
                             producto=fila["id"], origen="marketplace")
    elif tipo == "platos":
        if absoluta:
            enlace = _url_negocio(fila["slug"], plato=fila["id"], origen="marketplace")
        else:
            enlace = url_for("restaurantes.restaurante_publico", slug=fila["slug"],
                             plato=fila["id"], origen="marketplace")
    elif tipo == "publicaciones":
        enlace = url_for("marketplace.portada", oferta=fila["id"])
    elif tipo == "categorias":
        enlace = url_for("marketplace.portada", categoria=ambito, rubro=fila["nombre"], _anchor="explorar")
    elif tipo == "tiendas":
        if absoluta:
            enlace = _url_negocio(fila["slug"], origen="marketplace")
        else:
            enlace = url_for("tiendas.tienda_publica", slug=fila["slug"], origen="marketplace")
    else:
        if absoluta:
            enlace = _url_negocio(fila["slug"], origen="marketplace")
        else:
            enlace = url_for("restaurantes.restaurante_publico", slug=fila["slug"], origen="marketplace")

    origen_foto = fila["imagen"] or ""
    if origen_foto.partition(",")[0].lower() in _FORMATOS_FOTO:
        imagen = url_for("marketplace.foto", tipo=tipo, oferta_id=fila["id"])
    else:
        imagen = _foto_publica(origen_foto)
    try:
        precio_num = float(fila["precio"]) if fila["precio"] is not None else None
    except (TypeError, ValueError):
        precio_num = None
    return dict(
        nombre=fila["nombre"], categoria=fila["categoria"], negocio=fila["negocio"],
        descripcion=fila.get("descripcion") or "",
        tipo=tipo, enlace=enlace, imagen=imagen, es_servicio=fila.get("ambito") == "servicios",
        precio=_precio_visible(fila["precio"]), externa=externa,
        comprable=tipo in ("productos", "platos"),
        negocio_slug=fila.get("slug"), oferta_id=fila.get("id"), precio_num=precio_num,
    )


def _detalle_publicacion(producto_id):
    conn = _conexion_publicaciones()
    try:
        fila = conn.execute(f"""
            SELECT p.id,p.nombre,p.categoria,p.descripcion, NULLIF(p.precio,0) AS precio,
                   left(p.imagen,1501) AS imagen,
                   (SELECT nombre FROM metodos_pago_catalogo
                     WHERE id=s.metodo_pago_aprobado_id AND activo IS TRUE) AS metodo_pago,
                   CASE WHEN s.contacto_aprobado THEN s.telefono ELSE NULL END AS contacto,
                   {_NOMBRE_OFERTANTE} AS nombre_ofertante, s.negocio_destino_id,
                   ofertante.icono_marketplace IS NOT NULL AS tiene_icono_ofertante
              {_PUBLICACIONES_APROBADAS} AND p.id=%s
        """, (producto_id,)).fetchone()
        if not fila:
            abort(404)
        galeria = conn.execute(
            "SELECT id FROM producto_imagenes WHERE producto_id=%s ORDER BY orden,id", (producto_id,)
        ).fetchall()
    finally:
        conn.close()
    if fila.get("negocio_destino_id"):
        with get_db_connection() as conn:
            ficha = _ficha_campana(conn, producto_id)
        if not ficha:
            abort(404)
        return _render_oferta_compra(ficha)
    fotos = []
    if fila["imagen"]:
        fotos.append(url_for("marketplace.foto", tipo="publicaciones", oferta_id=producto_id))
    fotos.extend(url_for("marketplace.foto_publicacion_extra", producto_id=producto_id, foto_id=img["id"])
                 for img in galeria)
    return render_template("marketplace_oferta.html", producto=fila, fotos=fotos,
                           precio=_precio_visible(fila["precio"]))


@bp.get("/static/marketplace/fotos/publicaciones/<int:producto_id>/<int:foto_id>")
def foto_publicacion_extra(producto_id, foto_id):
    if not 1 <= producto_id <= 2_147_483_647 or not 1 <= foto_id <= 2_147_483_647:
        abort(404)
    conn = _conexion_publicaciones()
    try:
        fila = conn.execute(f"""
            SELECT (SELECT pi.imagen FROM producto_imagenes pi
                        WHERE pi.producto_id=p.id AND pi.id=%s) AS imagen
              {_PUBLICACIONES_APROBADAS} AND p.id=%s
        """, (foto_id, producto_id)).fetchone()
    finally:
        conn.close()
    return _servir_imagen(fila)


@bp.get("/marketplace")
def portada():
    if "campana" in request.args:
        return _portada_campana(request.args["campana"])
    producto_id = request.args.get("oferta", type=int)
    if producto_id is not None:
        if not 1 <= producto_id <= 2_147_483_647:
            abort(404)
        return _detalle_publicacion(producto_id)
    busqueda = _texto(request.args.get("q"), 100)
    categoria = _texto(request.args.get("categoria"), 20)
    categoria = categoria if categoria in CATEGORIAS else ""
    rubro = _texto(request.args.get("rubro"), 100)
    sugerencias = request.args.get("sugerencias") == "1"
    pagina = 1 if sugerencias else min(max(request.args.get("pagina", 1, type=int), 1), 1000)
    if sugerencias and len(_normalizar_busqueda(busqueda)) < 2:
        return jsonify(sugerencias=[])
    conn = _conexion_publicaciones()
    rubro_norm = _singularizar(rubro)
    try:
        asegurar_busqueda(conn)
        rubro_norm = _rubro_canon(conn, rubro)
        if busqueda and not _normalizar_busqueda(busqueda):
            filas = []
        elif busqueda or rubro:
            filas = _buscar(conn, busqueda, categoria, rubro, pagina, sugerencias)
        else:
            filas = conn.execute(
                _OFERTAS, (categoria, categoria, "", "", LIMITE + 1, (pagina - 1) * LIMITE)
            ).fetchall()
        subs = []
        if not sugerencias:
            subs = conn.execute(_OFERTAS_SUBS, (categoria, categoria)).fetchall()
    finally:
        conn.close()
    ofertas = [_oferta(fila, categoria) for fila in filas[:LIMITE]]
    if sugerencias:
        return jsonify(sugerencias=ofertas)
    respuesta = make_response(render_template(
        "marketplace.html", ofertas=ofertas, busqueda=busqueda, categoria=categoria, categorias=CATEGORIAS,
        rubro=rubro, rubro_norm=rubro_norm,
        subcategorias=[dict(s) for s in subs],
        pagina=pagina, siguiente=len(filas) > LIMITE, comprador=datos_comprador(),
        usuario=usuario_sesion(),
        aviso=request.args.get("publicacion") == "recibida",
    ))
    respuesta.headers["Cache-Control"] = "private, no-store"
    return respuesta


def _ficha_campana(conn, producto_id):
    return conn.execute(_FICHA_CAMPANA, (producto_id, producto_id)).fetchone()


def _og_oferta(oferta):
    # Tarjeta para compartir (WhatsApp): titulo + "Pídelo aquí en Tuc-Tuc" + foto
    # absoluta. Sin tienda ni token visible (codigo solo en og:url).
    nombre = oferta.get("nombre") or "Oferta"
    precio = oferta.get("precio") or ""
    titulo = ("%s · %s" % (nombre, precio)) if precio else nombre
    desc = " ".join((oferta.get("descripcion") or "").split())[:200]
    if desc:
        mensaje = "Pídelo aquí en Tuc-Tuc: %s" % desc
    else:
        mensaje = "Pídelo aquí en Tuc-Tuc"
    if oferta.get("tipo") in _CONSULTAS_FOTO and oferta.get("oferta_id"):
        foto = url_for("marketplace.foto_og", tipo=oferta["tipo"],
                       oferta_id=oferta["oferta_id"], _external=True)
    else:
        foto = url_for("static", filename="marketplace/comercios-zona.webp", _external=True)
    return {"titulo": titulo, "mensaje": mensaje, "foto": foto, "url": request.url}


def _render_oferta_compra(ficha):
    oferta = _oferta(ficha)
    og = _og_oferta(oferta)
    return render_template("marketplace.html", ofertas=[oferta], campana=oferta, pagina=1,
                           comprador=datos_comprador(), usuario=usuario_sesion(), og=og)


def _portada_campana(codigo):
    comercial.asegurar_comisiones()
    origenes = _campanas_navegador()
    with get_db_connection() as conn:
        campana = comercial.buscar_campana(conn, codigo)
        if not campana:
            abort(404)
        ficha = _ficha_campana(conn, campana["producto_id"])
        if not ficha or ficha["negocio_id"] != campana["negocio_id"]:
            abort(404)
        previo = origenes.get(str(ficha["id"]))
        if (request.method == "GET" and request.headers.get("Sec-Fetch-Mode") == "navigate"
                and request.headers.get("Sec-Fetch-Dest") == "document"
                and not (previo and previo[0] == codigo)):
            conn.execute("UPDATE marketplace_campanas SET visitas=visitas+1 WHERE codigo=%s", (codigo,))
            conn.commit()
    respuesta = make_response(_render_oferta_compra(ficha))
    respuesta.headers["Cache-Control"] = "private, no-store"
    if request.method == "HEAD":
        return respuesta
    origenes[str(ficha["id"])] = [codigo, int(time())]
    recientes = dict(sorted(origenes.items(), key=lambda item: item[1][1], reverse=True)[:10])
    respuesta.set_cookie(comercial.COOKIE_CAMPANA, _firma("campanas-origen").dumps(recientes),
                         max_age=comercial.VIGENCIA_CAMPANA,
                         secure=True, httponly=True, samesite="Lax")
    return respuesta


def _campanas_navegador():
    valor = request.cookies.get(comercial.COOKIE_CAMPANA)
    if not valor:
        return {}
    try:
        origenes = _firma("campanas-origen").loads(valor, max_age=comercial.VIGENCIA_CAMPANA)
    except BadData:
        return {}
    limite = time() - comercial.VIGENCIA_CAMPANA
    return {producto: dato for producto, dato in origenes.items() if dato[1] > limite}


def origenes_campana():
    return {producto: dato[0] for producto, dato in _campanas_navegador().items()}


def _firma(uso):
    clave = os.environ.get("MARKETPLACE_SIGNING_KEY") or current_app.secret_key
    if not clave or clave == "dev-secret-key":
        abort(503)
    return URLSafeTimedSerializer(clave, salt="tuctuc-marketplace-" + uso)


def _firma_comprador():
    return _firma("comprador")


def _perfil_comprador():
    token = request.cookies.get(COMPRADOR)
    if not token:
        return None
    try:
        return _firma_comprador().loads(token, max_age=VIGENCIA_COMPRADOR)
    except BadData:
        return None


def datos_comprador():
    perfil = _perfil_comprador()
    return {campo: perfil[campo] for campo in ("nombre", "telefono")} if perfil else None


def usuario_sesion():
    """Tercero identificado por la sesión TucTuc (admin, negocio, cliente, SU).

    chat_tercero_id manda (lo escriben admin, core, crm, compras); si falta,
    usuario_id vale cuando el rol no es Administrador (tienda, restaurante,
    cliente, SU). Todo se valida contra terceros: lo que no existe se ignora.
    Incluye los negocios donde vende (tiendas y restaurantes propios).
    """
    candidatos = [session.get("chat_tercero_id")]
    if session.get("rol") != "Administrador":
        candidatos.append(session.get("usuario_id"))
    candidatos = [c for c in candidatos if type(c) is int and c > 0]
    if not candidatos:
        return None
    conn = get_db_connection()
    try:
        for tid in candidatos:
            fila = conn.execute(
                "SELECT id, nombre, telefono, direccion FROM terceros WHERE id = %s",
                (tid,),
            ).fetchone()
            if not fila:
                continue
            negs = conn.execute(
                "SELECT 'tienda' AS tipo, nombre, slug FROM tiendas "
                "WHERE tercero_id = %s AND activo IS TRUE "
                "UNION ALL SELECT 'restaurante', nombre, slug FROM restaurantes "
                "WHERE tercero_id = %s AND activo IS TRUE ORDER BY nombre",
                (fila["id"], fila["id"]),
            ).fetchall()
            return {"id": fila["id"], "nombre": fila["nombre"],
                    "telefono": fila["telefono"] or "", "direccion": fila["direccion"] or "",
                    "negocios": [{"tipo": n["tipo"], "nombre": n["nombre"], "slug": n["slug"]}
                                 for n in negs]}
    finally:
        conn.close()
    return None


def _recordar(respuesta, nombre, telefono, cliente_id=None):
    actual = _perfil_comprador() or {}
    if cliente_id is None and actual.get("telefono") == telefono:
        cliente_id = actual.get("cliente_id")
    comprador = dict(nombre=nombre, telefono=telefono, cliente_id=cliente_id)
    if comprador != actual:
        respuesta.set_cookie(COMPRADOR, _firma_comprador().dumps(comprador),
                             max_age=VIGENCIA_COMPRADOR, secure=True, httponly=True, samesite="Lax")
    return respuesta


def _entero(valor, maximo=2_147_483_647):
    return valor if type(valor) is int and 1 <= valor <= maximo else None


def _coordenada(valor, limite):
    if type(valor) in (int, float) and -limite <= valor <= limite:
        return valor
    return None


def _lineas_pedido(lineas, clave, *, restaurante=False):
    if not isinstance(lineas, list) or not lineas or len(lineas) > 40:
        raise ValueError("Revisa los productos de tu pedido.")
    resultado = []
    for item in lineas:
        if not isinstance(item, dict):
            raise ValueError("Revisa los productos de tu pedido.")
        identidad = _entero(item.get(clave))
        cantidad = _entero(item.get("cantidad", 1), 99)
        if not identidad or not cantidad:
            raise ValueError("Revisa las cantidades de tu pedido.")
        linea = {clave: identidad, "cantidad": cantidad}
        if restaurante:
            linea["nota"] = _texto(item.get("nota"), 200)
            if item.get("adiciones"):
                linea["adiciones"] = _lineas_pedido(item["adiciones"], "producto_id")
        elif item.get("variante_id") is not None:
            variante = _entero(item["variante_id"])
            if not variante:
                raise ValueError("Revisa la variante de tu producto.")
            linea["variante_id"] = variante
        resultado.append(linea)
    return resultado


def validar_modo_domicilio(data, entrega):
    """Modo express|reparto cuando es domicilio; None en otro caso."""
    if entrega != "domicilio":
        return None
    modo = (data.get("modo_domicilio") or "express")
    if modo not in ("express", "reparto"):
        raise ValueError("Elige express o reparto.")
    return modo


def cotizar_domicilio(conn, tercero_id, lat, lon):
    """Doctrina 2 switches + precios en vivo. Todo leido, nada fijo.
    Retorna dict(resuelve, negocio:{valor,estado}|None,
    tuctuc:{express,reparto:{tarifa,km,fuente}}|None)."""
    from app import vial as vial_mod
    res = vial_mod.quien_resuelve(conn, tercero_id)
    out = {"resuelve": res["resuelve"], "negocio": None, "tuctuc": None}
    if res["resuelve"] == "negocio":
        from .tiendas import _calcular_domicilio
        valor, estado = _calcular_domicilio(conn, tercero_id, "domicilio",
                                            _coordenada(lat, 90), _coordenada(lon, 180))
        out["negocio"] = {"valor": float(valor or 0), "estado": estado}
        return out
    if res["resuelve"] != "tuctuc":
        return out
    o_lat, o_lon = vial_mod._coords_negocio(conn, tercero_id)
    d_lat, d_lon = _coordenada(lat, 90), _coordenada(lon, 180)
    km = None
    if None not in (o_lat, o_lon, d_lat, d_lon):
        try:
            ruta = vial_mod.ruta_con_fallback(conn, float(o_lat), float(o_lon), d_lat, d_lon)
        except Exception:
            ruta = None
        if ruta:
            km = ruta["distancia_metros"] / 1000.0
    modos = {}
    for modo in ("express", "reparto"):
        calc = vial_mod.calcular_tarifa(conn, "mercancia", distancia_km=km, modo=modo)
        modos[modo] = {"tarifa": calc["tarifa"], "km": calc["desglose"]["distancia_km"],
                       "fuente": calc["desglose"]["distancia_fuente"]}
    out["tuctuc"] = modos
    return out


def datos_pedido(data, *, restaurante=False):
    perfil = _perfil_comprador()
    if not perfil or not perfil.get("cliente_id"):
        raise ValueError("Confirma de nuevo tus datos de contacto.")
    if not isinstance(data, dict):
        raise ValueError("Revisa los datos de tu pedido.")
    entrega = data.get("tipo_entrega")
    direccion = _texto(data.get("direccion_cliente"), 250)
    _lat = _coordenada(data.get("cliente_lat"), 90)
    _lon = _coordenada(data.get("cliente_lon"), 180)
    if entrega not in ("domicilio", "recoger"):
        raise ValueError("Elige cómo quieres recibir tu pedido.")
    if entrega == "domicilio" and not direccion and (_lat is None or _lon is None):
        raise ValueError("Escribe tu dirección o marca tu ubicación.")
    pedido = dict(
        cliente_id=perfil["cliente_id"], nombre_cliente=perfil["nombre"],
        telefono_cliente=perfil["telefono"], tipo_entrega=entrega,
        direccion_cliente=direccion, notas=_texto(data.get("notas"), 500),
        metodo_pago=_texto(data.get("metodo_pago"), 50) or "efectivo",
        cliente_lat=_lat,
        cliente_lon=_lon,
        modo_domicilio=validar_modo_domicilio(data, entrega),
    )
    if not restaurante:
        pedido["items"] = _lineas_pedido(data.get("items"), "producto_id")
    elif data.get("platos"):
        pedido["platos"] = _lineas_pedido(data["platos"], "plato_id", restaurante=True)
    else:
        tipo_menu = data.get("tipo")
        if tipo_menu not in ("completo", "bandeja", "sopa"):
            raise ValueError("Elige un tipo de menú.")
        pedido["tipo"] = tipo_menu
        for campo in ("sopa_id", "proteina_id", "principio_id"):
            pedido[campo] = _entero(data.get(campo))
        if not any(pedido[campo] for campo in ("sopa_id", "proteina_id", "principio_id")):
            raise ValueError("Selecciona las opciones de tu menú.")
    return pedido


@bp.post("/api/marketplace/identificar")
def identificar_comprador():
    return _entrar_con_pin(request.get_json(silent=True))


def _asegurar_intentos_pin():
    with get_db_connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('marketplace.pin.esquema'))")
        conn.execute("""
            ALTER TABLE terceros ADD COLUMN IF NOT EXISTS pin_fallos integer NOT NULL DEFAULT 0,
                ADD COLUMN IF NOT EXISTS pin_reintentar_en timestamptz
        """)
        conn.commit()


def _entrar_con_pin(data, *, catalogo=False):
    from werkzeug.security import check_password_hash, generate_password_hash
    from ..asegurar import asegurar_una_vez

    data = data if isinstance(data, dict) else {}
    telefono = _telefono(data.get("telefono"))
    nombre = _texto(data.get("nombre"), 100)
    pin = _texto(data.get("pin"), 10)
    if not telefono:
        return jsonify(ok=False, error="Escribe un celular colombiano válido."), 400
    if not re.fullmatch(r"[0-9]{4}", pin):
        return jsonify(ok=False, error="El PIN debe tener 4 números."), 400
    if session.get("rol") in ("Administrador", "ClienteVFP", "Restaurante", "Tienda"):
        return jsonify(ok=False, error="Ya tienes una sesión de trabajo abierta."), 409
    asegurar_una_vez("marketplace.pin", _asegurar_intentos_pin)
    with get_db_connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("comprador:" + telefono,))
        cuentas = conn.execute("""
            SELECT id,nombre,pin_seguridad,pin_fallos,pin_reintentar_en > NOW() AS bloqueado,
                   pin_reintentar_en IS NOT NULL AND pin_reintentar_en <= NOW() AS vencido
              FROM terceros
             WHERE regexp_replace(COALESCE(telefono,''),'[^0-9]','','g') IN (%s,%s)
               AND es_empresa IS NOT TRUE AND COALESCE(tipo_tercero,'') <> 'negocio'
             ORDER BY id LIMIT 2 FOR UPDATE
        """, (telefono, "57" + telefono)).fetchall()
        if len(cuentas) > 1:
            return jsonify(ok=False, error="Hay varias cuentas con ese celular. Usa tu dispositivo reconocido o pide ayuda a Tuc-Tuc."), 409
        if cuentas:
            tercero = cuentas[0]
            if tercero["bloqueado"]:
                return jsonify(ok=False, error="Intenta nuevamente en 15 minutos o usa tu dispositivo reconocido."), 429
            if not tercero["pin_seguridad"]:
                if session.get("chat_tercero_id") != tercero["id"]:
                    return jsonify(ok=False, error="Esta cuenta ya existe. Abre Tuc-Tuc en un dispositivo reconocido o solicita un enlace de acceso."), 401
                conn.execute("UPDATE terceros SET pin_seguridad=%s WHERE id=%s", (generate_password_hash(pin), tercero["id"]))
            elif not check_password_hash(tercero["pin_seguridad"], pin):
                fallos = (0 if tercero["vencido"] else tercero["pin_fallos"]) + 1
                conn.execute("""
                    UPDATE terceros SET pin_fallos=%s,
                        pin_reintentar_en=CASE WHEN %s >= 5 THEN NOW() + INTERVAL '15 minutes' END
                     WHERE id=%s
                """, (fallos, fallos, tercero["id"]))
                conn.commit()
                return jsonify(ok=False, error="PIN incorrecto."), 401
            conn.execute("UPDATE terceros SET pin_fallos=0,pin_reintentar_en=NULL WHERE id=%s", (tercero["id"],))
        else:
            if not nombre:
                return jsonify(ok=False, error="Escribe tu nombre para crear tu cuenta."), 400
            tercero = conn.execute("""
                INSERT INTO terceros (nombre,telefono,pin_seguridad,tipo_tercero)
                VALUES (%s,%s,%s,'invitado') RETURNING id,nombre
            """, (nombre, telefono, generate_password_hash(pin))).fetchone()
        conn.commit()
    session.update(usuario_id=tercero["id"], nombre=tercero["nombre"], telefono=telefono,
                   rol="Cliente", marketplace_pin_id=tercero["id"])
    session.pop("chat_tercero_id", None)
    session.permanent = True
    datos = dict(ok=True, tercero_id=tercero["id"], nombre=tercero["nombre"])
    if catalogo:
        datos["promotor_id"] = tercero["id"]
    return jsonify(datos)


@bp.post("/api/marketplace/cotizar-domicilio")
def cotizar_domicilio_api():
    """Precios domicilio en vivo (doctrina 2 switches). Publico, sin sesion."""
    data = request.get_json(silent=True) or {}
    tercero_id = None
    if data.get("tercero_id") is not None:
        try:
            tercero_id = int(data.get("tercero_id"))
        except (TypeError, ValueError):
            return jsonify(ok=False, error="tercero_id inválido"), 400
    slug = (data.get("slug") or "").strip()
    canal = (data.get("canal") or "tienda").strip().lower()
    if tercero_id is None and not slug:
        return jsonify(ok=False, error="Falta negocio (tercero_id o canal+slug)."), 400
    if canal not in ("tienda", "restaurante"):
        return jsonify(ok=False, error="Canal inválido."), 400
    lat = data.get("lat", data.get("cliente_lat"))
    lon = data.get("lon", data.get("cliente_lon"))
    with get_db_connection() as conn:
        if tercero_id is None:
            if canal == "tienda":
                row = conn.execute("SELECT tercero_id FROM tiendas WHERE slug = %s",
                                   (slug,)).fetchone()
            else:
                row = conn.execute("SELECT tercero_id FROM restaurantes WHERE slug = %s",
                                   (slug,)).fetchone()
            if not row or not row["tercero_id"]:
                return jsonify(ok=False, error="Negocio no encontrado."), 404
            tercero_id = row["tercero_id"]
        cot = cotizar_domicilio(conn, tercero_id, lat, lon)
    return jsonify(ok=True, **cot)


@bp.post("/api/marketplace/comprador")
def registrar_comprador():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(ok=False, error="Envía los datos del pedido."), 400
    nombre = _texto(data.get("nombre"), 100)
    telefono = _telefono(data.get("telefono"))
    if not nombre or not telefono:
        return jsonify(ok=False, error="Escribe tu nombre y un celular colombiano válido."), 400

    conn = get_db_connection()
    try:
        # Serializa las altas de invitado del mismo celular.
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("comprador:" + telefono,))
        tercero = conn.execute(
            """SELECT id FROM terceros
                WHERE telefono IN (%s, %s, %s)
                  AND COALESCE(tipo_tercero, '') <> 'negocio' AND es_empresa IS NOT TRUE
                ORDER BY CASE WHEN telefono = %s THEN 0 ELSE 1 END, id LIMIT 1""",
            (telefono, "57" + telefono, "+57" + telefono, telefono),
        ).fetchone()
        if not tercero:
            tercero = conn.execute(
                """INSERT INTO terceros (nombre, telefono, tipo_tercero, fecha_creacion)
                   VALUES (%s, %s, 'cliente', NOW()) RETURNING id""",
                (nombre, telefono),
            ).fetchone()
        conn.commit()
    except Exception:
        current_app.logger.exception("Error al registrar comprador del Marketplace")
        conn.rollback()
        return jsonify(ok=False, error="No pudimos registrar los datos del pedido. Intenta otra vez."), 503
    finally:
        conn.close()
    return _recordar(jsonify(ok=True, cliente_id=tercero["id"]), nombre, telefono, tercero["id"])

def _firma_pedidos():
    return _firma("pedidos")


def _pedidos_navegador():
    token = request.cookies.get("__Host-tuctuc_pedidos")
    if token:
        try:
            return _firma_pedidos().loads(token, max_age=86400)
        except BadData:
            pass
    return {}


def respuesta_pedido(tipo, pedido_id, cuerpo, pedidos=None):
    historial = _pedidos_navegador()
    historial[str(pedido_id)] = [tipo, pedidos or [pedido_id]]
    permitidos = dict(list(historial.items())[-6:])
    cuerpo["url_pago"] = url_for("negocios.pagar_marketplace", pedido_id=pedido_id, tipo=tipo)
    respuesta = jsonify(cuerpo)
    respuesta.set_cookie("__Host-tuctuc_pedidos", _firma_pedidos().dumps(permitidos),
                         max_age=86400, secure=True, httponly=True, samesite="Lax")
    return respuesta


def ids_pago(pedido_id, tipo):
    permiso = _pedidos_navegador().get(str(pedido_id))
    return permiso[1] if permiso and permiso[0] == tipo else ()


def _crear_solicitudes(conn):
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("marketplace.solicitudes.schema",))
    conn.execute("""
        CREATE TABLE IF NOT EXISTS marketplace_solicitudes (
            id bigserial PRIMARY KEY,
            token text NOT NULL UNIQUE,
            nombre text NOT NULL,
            telefono text NOT NULL,
            tipo text NOT NULL CHECK (tipo IN ('producto', 'servicio')),
            titulo text NOT NULL,
            descripcion text NOT NULL,
            estado text NOT NULL DEFAULT 'recibida',
            creado_en timestamptz NOT NULL DEFAULT now()
        )
    """)
    conn.execute("""
        ALTER TABLE marketplace_solicitudes
        ADD COLUMN IF NOT EXISTS fotos jsonb NOT NULL DEFAULT '[]'::jsonb,
        ADD COLUMN IF NOT EXISTS producto_id integer REFERENCES productos(id),
        ADD COLUMN IF NOT EXISTS nombre_negocio text,
        ADD COLUMN IF NOT EXISTS titular_id integer REFERENCES terceros(id),
        ADD COLUMN IF NOT EXISTS negocio_destino_id integer REFERENCES terceros(id),
        ADD COLUMN IF NOT EXISTS revision integer NOT NULL DEFAULT 1,
        ADD COLUMN IF NOT EXISTS contacto_publico boolean NOT NULL DEFAULT FALSE,
        ADD COLUMN IF NOT EXISTS contacto_aprobado boolean NOT NULL DEFAULT FALSE,
        ADD COLUMN IF NOT EXISTS icono_ofertante text,
        ADD COLUMN IF NOT EXISTS cambiar_icono_ofertante boolean NOT NULL DEFAULT FALSE,
        ADD COLUMN IF NOT EXISTS icono_ofertante_aprobado text,
        ADD COLUMN IF NOT EXISTS precio numeric(10,2) CHECK (precio > 0),
        ADD COLUMN IF NOT EXISTS comision_pct numeric(4,2) CHECK (comision_pct > 0 AND comision_pct < 100),
        ADD COLUMN IF NOT EXISTS acepta_contraentrega boolean,
        ADD COLUMN IF NOT EXISTS metodo_pago_aprobado_id integer REFERENCES metodos_pago_catalogo(id)
    """)
    if not conn.execute("""
        SELECT 1 FROM pg_attribute
         WHERE attrelid='terceros'::regclass AND attname='icono_marketplace' AND NOT attisdropped
    """).fetchone():
        conn.execute("ALTER TABLE terceros ADD COLUMN IF NOT EXISTS icono_marketplace text")
        conn.execute("""
            UPDATE terceros t SET icono_marketplace=anterior.icono_ofertante_aprobado
              FROM (
                  SELECT DISTINCT ON (p.negocio_id) p.negocio_id, s.icono_ofertante_aprobado
                    FROM marketplace_solicitudes s JOIN productos p ON p.id=s.producto_id
                   WHERE s.icono_ofertante_aprobado IS NOT NULL
                   ORDER BY p.negocio_id, s.id DESC
              ) anterior
             WHERE t.id=anterior.negocio_id
        """)
        conn.execute("""
            UPDATE marketplace_solicitudes SET cambiar_icono_ofertante=TRUE
             WHERE estado='recibida' AND icono_ofertante IS NOT NULL
               AND icono_ofertante IS DISTINCT FROM icono_ofertante_aprobado
        """)
    conn.commit()


def _fotos_publicacion(fotos, *, limite_foto=LIMITE_FOTO_PUBLICACION, dimension=800):
    if sum(map(len, fotos)) > LIMITE_FOTOS_PUBLICACION:
        raise ValueError("Las fotos superan el tamaño total permitido.")
    if not fotos:
        return fotos
    from PIL import Image

    for foto in fotos:
        encabezado, separador, contenido = foto.partition(",")
        if (len(foto) > limite_foto or not separador
                or encabezado != "data:image/jpeg;base64"):
            raise ValueError("Una foto supera el tamaño permitido o tiene un formato inválido.")
        try:
            datos = b64decode(contenido, validate=True)
            with Image.open(BytesIO(datos), formats=("JPEG",)) as imagen:
                if max(imagen.size) > dimension:
                    raise ValueError("Una foto supera el tamaño permitido. Vuelve a seleccionarla.")
                imagen.load()
        except (ErrorBase64, OSError, Image.DecompressionBombError):
            raise ValueError("No se pudo leer una de las fotos. Vuelve a seleccionarla.") from None
    return fotos


def _contacto_publicar():
    """Contacto por defecto del formulario: usuario logueado, luego invitado."""
    u = usuario_sesion() or {}
    c = datos_comprador() or {}
    return {"nombre": u.get("nombre") or c.get("nombre") or "",
            "telefono": u.get("telefono") or c.get("telefono") or ""}


def _asegurar_tiendas_publicacion():
    from .tiendas import _crear_tablas

    with get_db_connection() as conn:
        _crear_tablas(conn)


def _negocios_del_titular(conn, titular_id):
    return conn.execute("""
        SELECT t.tercero_id AS id, t.nombre, t.slug, t.activo, t.plan_marketplace
          FROM tiendas t
         WHERE t.admin_id=%s AND t.tercero_id IS NOT NULL AND (t.activo OR t.plan_marketplace)
        UNION ALL
        SELECT r.tercero_id, r.nombre, r.slug, r.activo, FALSE
          FROM restaurantes r
         WHERE r.admin_id=%s AND r.activo AND r.tercero_id IS NOT NULL
           AND r.tipo_restaurante IN ('carta','ambos')
        ORDER BY nombre, id
    """, (titular_id, titular_id)).fetchall()


def _negocio_para_publicar(conn, titular_id, nombre, titular_nombre, telefono, negocio_elegido=None):
    from .tiendas import _generar_slug, crear_tienda_para_titular

    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"marketplace.titular:{titular_id}",))
    negocios = _negocios_del_titular(conn, titular_id)
    if negocio_elegido is not None:
        destino = next((fila for fila in negocios if fila["id"] == negocio_elegido), None)
        if not destino:
            abort(409, "El negocio seleccionado debe pertenecer al titular de la publicación.")
        return destino
    if len(negocios) > 1:
        abort(409, "Elige en cuál de tus negocios se publicará la oferta.")
    if negocios:
        return negocios[0]

    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("tuc-tuc.tiendas.slug",))
    base = _generar_slug(nombre)[:52].rstrip("-") or "negocio"
    reservados = {"www", "desk", "admin", "api", "bistro", "mail", "marketplace", "static", "rockola", "go"}
    slug = base if base not in reservados else f"{base}-tienda"
    sufijo = 2
    while conn.execute("""
        SELECT 1 FROM tiendas WHERE slug=%s UNION ALL SELECT 1 FROM restaurantes WHERE slug=%s LIMIT 1
    """, (slug, slug)).fetchone():
        slug = f"{base}-{sufijo}"
        sufijo += 1
    negocio_id, _ = crear_tienda_para_titular(conn, nombre, slug, titular_id, titular_nombre, telefono,
                                           marketplace=True)
    return {"id": negocio_id, "nombre": nombre, "slug": slug, "activo": False, "plan_marketplace": True}


def _formulario_publicacion(token, datos, error=None, solicitudes=(), aviso=False):
    negocios = []
    usuario = usuario_sesion() if token and not datos.get("id") else None
    if usuario:
        _asegurar_tiendas_publicacion()
        with get_db_connection() as conn:
            negocios = _negocios_del_titular(conn, usuario["id"])
    return render_template(
        "marketplace_publicar.html", token=token, comprador=_contacto_publicar(), datos=datos,
        error=error, limite_fotos=LIMITE_FOTOS_PUBLICACION, limite_foto=LIMITE_FOTO_PUBLICACION,
        solicitudes=solicitudes, aviso=aviso, limite_icono=LIMITE_ICONO_OFERTANTE,
        dimension_icono=DIMENSION_ICONO_OFERTANTE, negocios=negocios,
        comision_minima=comercial.comision_minima_db(),
    )


def _sesion_publicacion():
    valor = request.cookies.get(PUBLICACION)
    if not valor:
        return {}
    try:
        datos = _firma("publicar").loads(valor, max_age=VIGENCIA_PUBLICACION)
    except BadData:
        return {}
    # Los navegadores que ya tenían abierto el formulario conservan su token.
    return {"token": datos} if isinstance(datos, str) else datos


def _cookie_editor(respuesta, sesion, solicitud_id=None):
    if solicitud_id is not None:
        anteriores = sesion.get("solicitudes", [])
        sesion["solicitudes"] = [x for x in anteriores if x != solicitud_id][-49:] + [solicitud_id]
    respuesta.set_cookie(PUBLICACION, _firma("publicar").dumps(sesion),
                         max_age=VIGENCIA_PUBLICACION, secure=True, httponly=True, samesite="Lax")
    return respuesta


def asegurar_medicamento_id(conn):
    def migrar():
        conn.execute("ALTER TABLE productos ADD COLUMN IF NOT EXISTS medicamento_id INTEGER")
        conn.commit()
    asegurar_una_vez("productos.medicamento_id", migrar)


def _conexion_publicaciones():
    conn = get_db_connection()
    asegurar_tipo_oferta(conn)
    asegurar_medicamento_id(conn)
    asegurar_una_vez("marketplace.solicitudes", lambda: _crear_solicitudes(conn))
    return conn


def _solicitudes_editor(identidades, actual=None):
    if not identidades:
        return None, []
    conn = _conexion_publicaciones()
    try:
        resumen = conn.execute(
            """SELECT id, titulo, estado FROM marketplace_solicitudes
                WHERE id = ANY(%s) ORDER BY id DESC""", (identidades,)
        ).fetchall()
        seleccion = conn.execute(
            """SELECT s.id, s.nombre, s.telefono, s.tipo, s.titulo, s.descripcion, s.fotos, s.estado,
                      s.revision, s.contacto_publico, s.acepta_contraentrega, s.comision_pct,
                      COALESCE(titular_negocio.nombre, s.nombre_negocio, s.nombre) AS nombre_negocio,
                      s.negocio_destino_id, tienda.slug AS slug_negocio, s.producto_id,
                      CASE WHEN s.cambiar_icono_ofertante THEN COALESCE(s.icono_ofertante,'') END AS icono_ofertante,
                      ofertante.icono_marketplace AS icono_actual,
                      COALESCE(s.precio, NULLIF(p.precio,0)) AS precio
                 FROM marketplace_solicitudes s LEFT JOIN productos p ON p.id=s.producto_id
                 LEFT JOIN terceros ofertante ON ofertante.id=p.negocio_id
                 LEFT JOIN terceros titular_negocio ON titular_negocio.id=s.negocio_destino_id
                 LEFT JOIN tiendas tienda ON tienda.tercero_id=s.negocio_destino_id AND tienda.activo
                WHERE s.id = %s""", (actual,)
        ).fetchone() if actual is not None else None
        return seleccion, resumen
    finally:
        conn.close()


@bp.get("/marketplace/publicar")
def publicar():
    sesion = _sesion_publicacion()
    renovar = not sesion.get("token")
    if renovar:
        sesion["token"] = secrets.token_urlsafe(32)
    acceso = request.args.get("acceso")
    if acceso:
        try:
            solicitud_id = _firma("enlace-edicion").loads(acceso, max_age=7 * 86400)
        except BadData:
            return _formulario_publicacion(None, {}, "Este enlace venció. Pide un nuevo enlace de edición."), 400
        conn = _conexion_publicaciones()
        try:
            existe = conn.execute("SELECT 1 FROM marketplace_solicitudes WHERE id = %s", (solicitud_id,)).fetchone()
        finally:
            conn.close()
        if not existe:
            abort(404)
        respuesta = redirect(url_for("marketplace.publicar", solicitud=solicitud_id), code=303)
        respuesta.headers["Referrer-Policy"] = "no-referrer"
        return _cookie_editor(respuesta, sesion, solicitud_id)

    solicitud_id = request.args.get("solicitud", type=int)
    acceso_local = sesion.get("solicitudes", [])
    usuario = usuario_sesion()
    if usuario:
        with _conexion_publicaciones() as conn:
            propias = conn.execute("""
                SELECT id FROM marketplace_solicitudes WHERE titular_id=%s ORDER BY id DESC LIMIT 50
            """, (usuario["id"],)).fetchall()
        acceso_local = list(set(acceso_local) | {fila["id"] for fila in propias})
    if solicitud_id is not None and solicitud_id not in acceso_local:
        abort(404)
    actual, solicitudes = _solicitudes_editor(acceso_local, solicitud_id)
    if solicitud_id is not None and actual is None:
        abort(404)
    respuesta = make_response(_formulario_publicacion(
        sesion["token"], actual or {}, solicitudes=solicitudes, aviso=request.args.get("guardada") == "1",
    ))
    if solicitud_id is not None and solicitud_id not in sesion.get("solicitudes", []):
        return _cookie_editor(respuesta, sesion, solicitud_id)
    if renovar:
        return _cookie_editor(respuesta, sesion)
    return respuesta


@bp.post("/marketplace/publicar")
def recibir_publicacion():
    sesion = _sesion_publicacion()
    token = sesion.get("token")
    if request.content_length and request.content_length > 8 * 1024 * 1024:
        return _formulario_publicacion(token, {}, "Las fotos superan el tamaño total permitido."), 413
    if not token or not secrets.compare_digest(token.encode(), _texto(request.form.get("token"), 60).encode()):
        return _formulario_publicacion(None, {}, "Abre de nuevo el formulario para guardar tu publicación."), 400
    solicitud_id = request.form.get("solicitud", type=int)
    editando = solicitud_id is not None
    if editando and solicitud_id not in sesion.get("solicitudes", []):
        abort(404)
    datos = {clave: _texto(request.form.get(clave), limite) for clave, limite in
             (("nombre", 100), ("telefono", 25), ("tipo", 12), ("titulo", 120), ("descripcion", 1000))}
    datos["telefono"] = _telefono(datos["telefono"])
    datos["nombre_negocio"] = _texto(request.form.get("nombre_negocio"), 100) or datos["nombre"]
    datos["negocio_destino_id"] = request.form.get("negocio", type=int)
    datos["id"] = solicitud_id
    datos["revision"] = request.form.get("revision", type=int)
    datos["contacto_publico"] = request.form.get("contacto_publico") == "1"
    datos["precio"] = request.form.get("precio", "").strip()
    datos["comision_pct"] = request.form.get("comision_pct", "").strip().replace(",", ".")
    datos["acepta_contraentrega"] = {"si": True, "no": False}.get(request.form.get("contraentrega"))
    icono = request.form.get("icono_ofertante")
    if icono:
        try:
            _fotos_publicacion([icono], limite_foto=LIMITE_ICONO_OFERTANTE, dimension=DIMENSION_ICONO_OFERTANTE)
        except ValueError:
            return _formulario_publicacion(token, datos, "Vuelve a seleccionar el ícono del ofertante."), 400
    datos["icono_ofertante"] = icono
    if not all(datos[k] for k in ("nombre", "telefono", "tipo", "titulo", "descripcion")) or datos["tipo"] not in ("producto", "servicio"):
        return _formulario_publicacion(token, datos, "Completa los datos y escribe un celular colombiano válido."), 400
    try:
        fotos = _fotos_publicacion(request.form.getlist("fotos"))
    except ValueError as error:
        return _formulario_publicacion(token, datos, str(error)), 400
    datos["fotos"] = fotos
    monto = datos["precio"].replace(",", ".")
    if not re.fullmatch(r"[0-9]{1,8}(\.[0-9]{1,2})?", monto) or Decimal(monto) <= 0:
        return _formulario_publicacion(token, datos, "Ingresa un precio en pesos colombianos mayor a cero."), 400
    precio = Decimal(monto)
    if datos["acepta_contraentrega"] is None:
        return _formulario_publicacion(token, datos, "Indica si aceptas pago contra entrega."), 400
    try:
        comision = comercial.porcentaje_comision(datos["comision_pct"])
    except ValueError as error:
        return _formulario_publicacion(token, datos, str(error)), 400
    usuario = usuario_sesion() if not editando else None
    titular = usuario if usuario and _telefono(usuario["telefono"]) == datos["telefono"] else None
    if titular:
        _asegurar_tiendas_publicacion()
    conn = _conexion_publicaciones()
    try:
        if editando:
            # El enlace conserva la identidad ya comprobada por quien lo entregó.
            fila = conn.execute(
                """UPDATE marketplace_solicitudes
                      SET tipo=%s, titulo=%s, descripcion=%s, fotos=%s::jsonb,
                          nombre_negocio=CASE WHEN negocio_destino_id IS NULL THEN %s ELSE nombre_negocio END,
                          precio=%s, acepta_contraentrega=%s, comision_pct=%s,
                          contacto_publico=%s, contacto_aprobado=contacto_aprobado AND %s,
                          icono_ofertante=CASE WHEN %s THEN %s ELSE icono_ofertante END,
                          cambiar_icono_ofertante=CASE WHEN %s THEN %s OR producto_id IS NOT NULL
                                                       ELSE cambiar_icono_ofertante END,
                          estado='recibida', revision=revision+1
                    WHERE id=%s AND revision=%s RETURNING id, nombre, telefono""",
                (datos["tipo"], datos["titulo"], datos["descripcion"], json.dumps(fotos), datos["nombre_negocio"],
                 precio, datos["acepta_contraentrega"], comision, datos["contacto_publico"],
                 datos["contacto_publico"], icono is not None, icono or None, icono is not None, bool(icono),
                 solicitud_id, datos["revision"]),
            ).fetchone()
            if not fila:
                return _formulario_publicacion(token, datos, "La publicación cambió. Ábrela de nuevo antes de guardar."), 409
        else:
            destino = None
            if titular:
                confirmados = _terceros_de_publicacion(conn, datos["telefono"])
                if any(t["id"] == titular["id"] for t in confirmados):
                    destino = _negocio_para_publicar(conn, titular["id"], datos["nombre_negocio"], titular["nombre"],
                                                    datos["telefono"], datos["negocio_destino_id"])
                else:
                    titular = None
            fila = conn.execute(
                """INSERT INTO marketplace_solicitudes
                          (token, nombre, telefono, tipo, titulo, descripcion, fotos, contacto_publico,
                           precio, acepta_contraentrega, icono_ofertante, cambiar_icono_ofertante, comision_pct,
                           nombre_negocio, titular_id, negocio_destino_id)
                   VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (token) DO NOTHING RETURNING id, nombre, telefono""",
                (token, datos["nombre"], datos["telefono"], datos["tipo"], datos["titulo"],
                 datos["descripcion"], json.dumps(fotos), datos["contacto_publico"], precio,
                 datos["acepta_contraentrega"], icono or None, bool(icono), comision,
                 destino["nombre"] if destino else datos["nombre_negocio"],
                 titular["id"] if titular else None, destino["id"] if destino else None),
            ).fetchone()
            if not fila:
                fila = conn.execute(
                    "SELECT id, nombre, telefono FROM marketplace_solicitudes WHERE token=%s", (token,)
                ).fetchone()
        conn.commit()
    except Conflict as error:
        conn.rollback()
        return _formulario_publicacion(token, datos, error.description), 409
    except Exception:
        current_app.logger.exception("Error al guardar solicitud de Marketplace")
        conn.rollback()
        return _formulario_publicacion(token, datos, "No pudimos guardar tu solicitud. Intenta otra vez."), 503
    finally:
        conn.close()
    respuesta = redirect(url_for("marketplace.publicar", solicitud=fila["id"], guardada=1), code=303)
    sesion["token"] = secrets.token_urlsafe(32)
    _cookie_editor(respuesta, sesion, fila["id"])
    return _recordar(respuesta, fila["nombre"], fila["telefono"])


VIGENCIA_FORMULARIO_REVISION = 2 * 3600


def _es_host_revision(host):
    return host.split(":", 1)[0].lower().rstrip(".") in ("admin.tuc-tuc.co", "desk.tuc-tuc.co")


def _host_revision():
    if not _es_host_revision(request.host) and not current_app.testing:
        abort(404)


@bp.get("/admin/marketplace")
def revisar_publicaciones():
    _host_revision()
    from .auth import administrador_autenticado

    moderador = administrador_autenticado()
    if moderador is None:
        if not session.get("usuario_id"):
            return redirect(url_for("auth.entrar", destino="revision-marketplace"))
        return render_template("marketplace_revision.html", autenticado=False), 403
    pagina = max(1, min(request.args.get("pagina", 1, type=int), 1000))
    solicitud_id = request.args.get("solicitud", type=int)
    if solicitud_id:
        _asegurar_tiendas_publicacion()
    conn = _conexion_publicaciones()
    try:
        if not conn.execute("SELECT 1 FROM usuarios WHERE id=%s AND rol='Administrador'", (moderador,)).fetchone():
            return render_template("marketplace_revision.html", autenticado=False), 403
        solicitudes = conn.execute(
            """SELECT id, titulo, nombre, tipo, estado, jsonb_array_length(fotos) AS n_fotos
                 FROM marketplace_solicitudes
                ORDER BY (estado='recibida') DESC, id DESC LIMIT 31 OFFSET %s""",
            ((pagina - 1) * 30,),
        ).fetchall()
        solicitud = conn.execute(
            """SELECT id, titulo, nombre, telefono, tipo, estado, descripcion, fotos, revision,
                      producto_id, contacto_publico, precio, acepta_contraentrega, comision_pct,
                      icono_ofertante, cambiar_icono_ofertante, nombre_negocio, titular_id, negocio_destino_id
                 FROM marketplace_solicitudes WHERE id=%s""",
            (solicitud_id,),
        ).fetchone() if solicitud_id is not None else None
        terceros = ()
        destinos = []
        if solicitud and solicitud["estado"] != "aprobada" and not solicitud["negocio_destino_id"]:
            terceros = _terceros_de_publicacion(conn, solicitud["telefono"])
            for titular in terceros:
                destinos.extend(_negocios_del_titular(conn, titular["id"]))
    finally:
        conn.close()
    if solicitud_id is not None and solicitud is None:
        abort(404)

    enlace = None
    oferta = None
    if solicitud:
        codigo = _firma("enlace-edicion").dumps(solicitud["id"])
        enlace = "https://tuc-tuc.co" + url_for("marketplace.publicar", acceso=codigo)
        if solicitud["producto_id"]:
            oferta = "https://tuc-tuc.co" + url_for("marketplace.portada", oferta=solicitud["producto_id"])
    return render_template(
        "marketplace_revision.html", autenticado=True, solicitudes=solicitudes[:30], solicitud=solicitud,
        enlace=enlace, oferta=oferta, terceros=terceros, destinos=destinos, aviso=request.args.get("aprobada") == "1",
        precio=_precio_visible(solicitud["precio"]) if solicitud else "",
        token=_firma("revision-csrf").dumps(moderador), pagina=pagina, siguiente=len(solicitudes) > 30,
    )


@bp.route("/admin/marketplace/campanas", methods=["GET", "POST"])
def campanas_marketplace():
    _host_revision()
    from .auth import administrador_autenticado

    moderador = administrador_autenticado()
    if moderador is None:
        return redirect(url_for("auth.entrar", destino="revision-marketplace"))
    comercial.asegurar_comisiones()
    producto_id = request.values.get("producto", type=int)
    if producto_id is not None and not _entero(producto_id):
        abort(400)
    with get_db_connection() as conn:
        if not conn.execute("SELECT 1 FROM usuarios WHERE id=%s AND rol='Administrador'", (moderador,)).fetchone():
            abort(403)
        ficha = _ficha_campana(conn, producto_id) if producto_id else None
        if producto_id and not ficha:
            ficha = conn.execute("""
                SELECT c.producto_id AS id,c.negocio_id,TRUE AS historica,
                       COALESCE(p.nombre,'Producto #' || c.producto_id::text) AS nombre,
                       t.nombre AS negocio
                  FROM marketplace_comisiones_pedido c
                  LEFT JOIN productos p ON p.id=c.producto_id
                  JOIN terceros t ON t.id=c.negocio_id
                 WHERE c.producto_id=%s ORDER BY c.pedido_id DESC LIMIT 1
            """, (producto_id,)).fetchone()
            if not ficha:
                abort(404, "No hay una oferta ni comisiones registradas para ese producto.")
        condiciones = None
        if ficha:
            condiciones = conn.execute("""
                SELECT * FROM marketplace_condiciones WHERE producto_id=%s AND negocio_id=%s
            """, (producto_id, ficha["negocio_id"])).fetchone()
        if request.method == "POST":
            return _guardar_campana(conn, ficha, condiciones, moderador)
        campanas = []
        ventas = []
        if condiciones and not ficha.get("historica"):
            campanas = conn.execute("""
                SELECT c.*, t.nombre AS promotor FROM marketplace_campanas c
                  LEFT JOIN terceros t ON t.id=c.promotor_id
                 WHERE c.producto_id=%s AND c.negocio_id=%s ORDER BY creada_en DESC LIMIT 30
            """, (producto_id, ficha["negocio_id"])).fetchall()
        if ficha:
            ventas = conn.execute("""
                SELECT c.*, p.estado FROM marketplace_comisiones_pedido c JOIN pedidos p ON p.id=c.pedido_id
                 WHERE c.producto_id=%s AND c.negocio_id=%s ORDER BY c.pedido_id DESC LIMIT 30
            """, (producto_id, ficha["negocio_id"])).fetchall()
    return render_template("marketplace_campanas.html", ficha=ficha, condiciones=condiciones,
                           campanas=campanas, ventas=ventas, canales=comercial.CANALES,
                           parte_promotor=comercial.parte_promotor_db(conn),
                           comision_minima=comercial.comision_minima_db(conn),
                           token=_firma("campanas-csrf").dumps(moderador), enlace_nuevo=request.args.get("enlace"))


def _guardar_campana(conn, ficha, condiciones, moderador):
    try:
        titular = _firma("campanas-csrf").loads(request.form.get("token", ""), max_age=VIGENCIA_FORMULARIO_REVISION)
    except BadData:
        abort(403)
    if titular != moderador:
        abort(403)
    if not ficha:
        abort(400)
    producto_id, negocio_id = ficha["id"], ficha["negocio_id"]
    accion = request.form.get("accion")
    if ficha.get("historica") and accion not in ("verificar_cobro", "registrar_liquidacion"):
        abort(409, "La oferta se encuentra fuera del catálogo.")
    codigo = None
    if accion == "condiciones":
        try:
            comision = comercial.porcentaje_comision(request.form.get("comision_pct"))
            parte = comercial.porcentaje(request.form.get("parte_promotor_pct"))
        except ValueError as error:
            abort(400, str(error))
        if parte <= 50 or request.form.get("acuerdo") != "1":
            abort(400, "Confirma el acuerdo con el ofertante y asigna al promotor más de la mitad de la comisión.")
        comercial.activar_condiciones(conn, producto_id, negocio_id, comision, parte, activa=True)
    elif accion == "enlace":
        canal = request.form.get("canal")
        if not condiciones or not condiciones["activa"] or canal not in comercial.CANALES:
            abort(400, "Activa las condiciones de la oferta y elige un canal válido.")
        promotor_id = None
        if canal != "tuctuc":
            promotor_id = request.form.get("promotor", type=int)
            if (not _entero(promotor_id) or promotor_id == negocio_id or not conn.execute(
                """SELECT 1 FROM terceros WHERE id=%s AND es_empresa IS NOT TRUE
                     AND COALESCE(tipo_tercero,'') <> 'negocio'""", (promotor_id,)
            ).fetchone()):
                abort(400, "Selecciona el ID de un tercero particular distinto del ofertante.")
        codigo = comercial.crear_campana(conn, producto_id, negocio_id, canal, promotor_id)
    elif accion in ("verificar_cobro", "registrar_liquidacion"):
        pedido_id = request.form.get("pedido", type=int)
        if not _entero(pedido_id):
            abort(400, "Selecciona un pedido válido.")
        if accion == "verificar_cobro":
            fila = conn.execute("""
                UPDATE marketplace_comisiones_pedido c
                   SET cobro_verificado_en=COALESCE(c.cobro_verificado_en,NOW()),
                       cobro_verificado_por=COALESCE(c.cobro_verificado_por,%s)
                  FROM pedidos p
                 WHERE c.pedido_id=p.id AND c.pedido_id=%s AND c.producto_id=%s AND c.negocio_id=%s
                   AND NOT c.anulada AND p.estado NOT IN ('anulado','cancelado')
                 RETURNING c.pedido_id
            """, (moderador, pedido_id, producto_id, negocio_id)).fetchone()
        else:
            fila = conn.execute("""
                UPDATE marketplace_comisiones_pedido c
                   SET liquidada_en=COALESCE(c.liquidada_en,NOW()),
                       liquidada_por=COALESCE(c.liquidada_por,%s)
                  FROM pedidos p
                 WHERE c.pedido_id=p.id AND c.pedido_id=%s AND c.producto_id=%s AND c.negocio_id=%s
                   AND NOT c.anulada AND p.estado NOT IN ('anulado','cancelado')
                   AND c.cobro_verificado_en IS NOT NULL AND c.promotor_cop > 0
                 RETURNING c.pedido_id
            """, (moderador, pedido_id, producto_id, negocio_id)).fetchone()
        if not fila:
            abort(409, "La comisión cambió de estado. Revisa el pedido.")
    elif accion == "pausar_condiciones":
        conn.execute("""
            UPDATE marketplace_condiciones SET activa=FALSE WHERE producto_id=%s AND negocio_id=%s
        """, (producto_id, negocio_id))
    elif accion == "pausar":
        conn.execute("""
            UPDATE marketplace_campanas SET activa=FALSE WHERE codigo=%s AND producto_id=%s AND negocio_id=%s
        """, (_texto(request.form.get("codigo"), 24), producto_id, negocio_id))
    else:
        abort(400)
    conn.commit()
    return redirect(url_for("marketplace.campanas_marketplace", producto=producto_id, enlace=codigo), code=303)


# ---------------------------------------------------------------------------
# Tablero admin: pedidos de promotores (2026-12-03, orden Rafa).
# Lee pedido_vendedor_temporal + reparto + comisiones. Solo lectura (v1):
# ver confirmados, promotor, ganancia, flete y semaforo. Acciones logisticas
# (despachar/recibir/agrupar/retiro) en la siguiente iteracion.
# ---------------------------------------------------------------------------

def _moderador_marketplace():
    _host_revision()
    from .auth import administrador_autenticado
    moderador = administrador_autenticado()
    if moderador is None:
        return None
    with get_db_connection() as conn:
        ok = conn.execute(
            "SELECT 1 FROM usuarios WHERE id=%s AND rol='Administrador'",
            (moderador,)).fetchone()
    return moderador if ok else None


def _semaforo_despacho(total, despacho_min):
    # Gris = minimo sin definir (param NULL). Verde = cubre el minimo (el
    # flete se absorbe pero igual se muestra). Amarillo = bajo el minimo
    # (ese flete se cobra).
    if despacho_min is None:
        return "indefinido"
    return "verde" if total >= despacho_min else "amarillo"


def _margen_tuctuc(tuctuc_cop, flete, semaforo):
    # Margen neto Tuc-Tuc por pedido (2026-12-04, orden Rafa): la parte
    # Tuc-Tuc de la comision menos el flete solo cuando se absorbe
    # (semaforo verde). En amarillo el flete se cobra y en gris no hay
    # minimo definido: el margen es la parte integra.
    margen = float(tuctuc_cop or 0)
    if semaforo == "verde":
        margen -= float(flete or 0)
    return round(margen, 2)


@bp.route("/admin/marketplace/pedidos")
def pedidos_promotores():
    if _moderador_marketplace() is None:
        return redirect(url_for("auth.entrar", destino="revision-marketplace"))
    return render_template("marketplace_pedidos.html")


@bp.get("/api/admin/marketplace/pedidos")
def api_pedidos_promotores():
    if _moderador_marketplace() is None:
        return jsonify(ok=False, error="sin_permiso"), 403
    estado = (request.args.get("estado") or "todos").strip().lower()
    if estado not in ("todos", "abierto", "confirmado", "despachado", "recibido", "anulado"):
        return jsonify(ok=False, error="estado_invalido"), 400
    comercial.asegurar_comisiones()
    with get_db_connection() as conn:
        from .vendedor import _asegurar_temporal as _aseg_tv
        _aseg_tv(conn)
        despacho_min = comercial._leer_param_numerico(conn, comercial.PARAM_DESPACHO_MIN)
        filas = conn.execute("""
            SELECT p.id, p.numero, p.estado, p.confirmado_en,
                   t.nombre AS promotor, t.telefono AS promotor_telefono,
                   p.promotor_lat, p.promotor_lon,
                   COUNT(l.id) AS n_lineas,
                   COALESCE(SUM(l.precio * l.cantidad), 0) AS total,
                   COALESCE(SUM(l.ganas * l.cantidad), 0) AS ganas
              FROM pedido_vendedor_temporal p
              JOIN terceros t ON t.id = p.vendedor_id
              LEFT JOIN pedido_vendedor_temporal_linea l ON l.pedido_id = p.id
             WHERE (%s = 'todos' OR p.estado = %s)
             GROUP BY p.id, t.nombre, t.telefono
             ORDER BY p.confirmado_en DESC NULLS LAST, p.id DESC
             LIMIT 200
        """, (estado, estado)).fetchall()
        ids = [r["id"] for r in filas]
        negocios, reparto, comisiones = {}, {}, {}
        if ids:
            for r in conn.execute("""
                SELECT l.pedido_id, n.nombre
                  FROM pedido_vendedor_temporal_linea l
                  JOIN terceros n ON n.id = l.negocio_id
                 WHERE l.pedido_id = ANY(%s)
                 GROUP BY l.pedido_id, n.nombre
                 ORDER BY n.nombre
            """, (ids,)).fetchall():
                negocios.setdefault(r["pedido_id"], []).append(r["nombre"])
            for r in conn.execute("""
                SELECT r.pedido_id, r.pedido_real_id, pr.estado,
                       pr.total, COALESCE(pr.valor_domicilio, 0) AS flete
                  FROM pedido_vendedor_temporal_reparto r
                  JOIN pedidos pr ON pr.id = r.pedido_real_id
                 WHERE r.pedido_id = ANY(%s)
            """, (ids,)).fetchall():
                reparto.setdefault(r["pedido_id"], []).append({
                    "real_id": r["pedido_real_id"], "estado": r["estado"],
                    "total": float(r["total"] or 0), "flete": float(r["flete"] or 0)})
            for r in conn.execute("""
                SELECT r.pedido_id, COALESCE(SUM(c.promotor_cop), 0) AS promotor_cop,
                       COALESCE(SUM(c.tuctuc_cop), 0) AS tuctuc_cop
                  FROM marketplace_comisiones_pedido c
                  JOIN pedido_vendedor_temporal_reparto r ON r.pedido_real_id = c.pedido_id
                 WHERE r.pedido_id = ANY(%s) AND COALESCE(c.anulada, FALSE) = FALSE
                 GROUP BY r.pedido_id
            """, (ids,)).fetchall():
                comisiones[r["pedido_id"]] = {
                    "promotor": float(r["promotor_cop"] or 0),
                    "tuctuc": float(r["tuctuc_cop"] or 0)}
    salida = []
    for r in filas:
        total = float(r["total"] or 0)
        rep = reparto.get(r["id"], [])
        com = comisiones.get(r["id"], {"promotor": 0, "tuctuc": 0})
        flete = round(sum(x["flete"] for x in rep), 2)
        sem = _semaforo_despacho(total, despacho_min)
        salida.append({
            "id": r["id"], "numero": r["numero"], "estado": r["estado"],
            "confirmado_en": r["confirmado_en"].isoformat() if r["confirmado_en"] else None,
            "promotor": r["promotor"], "promotor_telefono": r["promotor_telefono"],
            "promotor_lat": float(r["promotor_lat"]) if r["promotor_lat"] is not None else None,
            "promotor_lon": float(r["promotor_lon"]) if r["promotor_lon"] is not None else None,
            "n_lineas": int(r["n_lineas"] or 0), "total": total,
            "ganas": float(r["ganas"] or 0),
            "negocios": negocios.get(r["id"], []),
            "flete": flete,
            "semaforo": sem,
            "margen": _margen_tuctuc(com["tuctuc"], flete, sem),
            "despacho_min": despacho_min,
            "comision_promotor": com["promotor"], "comision_tuctuc": com["tuctuc"],
        })
    return jsonify(ok=True, pedidos=salida)


@bp.get("/api/admin/marketplace/pedidos/<int:pedido_id>")
def api_pedido_promotor_detalle(pedido_id):
    if _moderador_marketplace() is None:
        return jsonify(ok=False, error="sin_permiso"), 403
    if not _entero(pedido_id):
        return jsonify(ok=False, error="pedido_invalido"), 400
    comercial.asegurar_comisiones()
    with get_db_connection() as conn:
        from .vendedor import _asegurar_temporal as _aseg_tv
        _aseg_tv(conn)
        cab = conn.execute("""
            SELECT p.id, p.numero, p.estado, p.confirmado_en,
                   t.nombre AS promotor, t.telefono AS promotor_telefono,
                   p.promotor_lat, p.promotor_lon
              FROM pedido_vendedor_temporal p
              JOIN terceros t ON t.id = p.vendedor_id
             WHERE p.id = %s
        """, (pedido_id,)).fetchone()
        if not cab:
            return jsonify(ok=False, error="no_encontrado"), 404
        lineas = conn.execute("""
            SELECT l.nombre, l.precio, l.cantidad, l.ganas, n.nombre AS negocio,
                   l.contacto_nombre, l.contacto_telefono, l.entregado, l.pagado, l.contacto_direccion
              FROM pedido_vendedor_temporal_linea l
              JOIN terceros n ON n.id = l.negocio_id
             WHERE l.pedido_id = %s ORDER BY l.id
        """, (pedido_id,)).fetchall()
        rep = conn.execute("""
            SELECT r.negocio_id, n.nombre AS negocio, r.pedido_real_id,
                   pr.estado, pr.total, COALESCE(pr.valor_domicilio, 0) AS flete,
                   COALESCE((SELECT SUM(c.promotor_cop) FROM marketplace_comisiones_pedido c
                              WHERE c.pedido_id = r.pedido_real_id
                                AND COALESCE(c.anulada, FALSE) = FALSE), 0) AS promotor_cop,
                   COALESCE((SELECT SUM(c.tuctuc_cop) FROM marketplace_comisiones_pedido c
                              WHERE c.pedido_id = r.pedido_real_id
                                AND COALESCE(c.anulada, FALSE) = FALSE), 0) AS tuctuc_cop
              FROM pedido_vendedor_temporal_reparto r
              JOIN terceros n ON n.id = r.negocio_id
              JOIN pedidos pr ON pr.id = r.pedido_real_id
             WHERE r.pedido_id = %s ORDER BY r.id
        """, (pedido_id,)).fetchall()
        despacho_min = comercial._leer_param_numerico(conn, comercial.PARAM_DESPACHO_MIN)
    out_lineas = [{
        "producto": x["nombre"], "negocio": x["negocio"],
        "precio": float(x["precio"] or 0), "cantidad": float(x["cantidad"] or 0),
        "ganas": float(x["ganas"] or 0),
        "contacto": x["contacto_nombre"], "contacto_telefono": x["contacto_telefono"],
        "contacto_direccion": x["contacto_direccion"],
        "entregado": bool(x["entregado"]), "pagado": bool(x["pagado"]),
    } for x in lineas]
    out_rep = [{
        "negocio": x["negocio"], "real_id": x["pedido_real_id"],
        "estado": x["estado"], "total": float(x["total"] or 0),
        "flete": float(x["flete"] or 0),
        "promotor_cop": float(x["promotor_cop"] or 0),
        "tuctuc_cop": float(x["tuctuc_cop"] or 0),
    } for x in rep]
    total = round(sum(x["precio"] * x["cantidad"] for x in out_lineas), 2)
    return jsonify(ok=True, pedido={
        "id": cab["id"], "numero": cab["numero"], "estado": cab["estado"],
        "confirmado_en": cab["confirmado_en"].isoformat() if cab["confirmado_en"] else None,
        "promotor": cab["promotor"], "promotor_telefono": cab["promotor_telefono"],
        "total": total,
        "ganas": round(sum(x["ganas"] * x["cantidad"] for x in out_lineas), 2),
        "flete": round(sum(x["flete"] for x in out_rep), 2),
        "promotor_lat": float(cab["promotor_lat"]) if cab["promotor_lat"] is not None else None,
        "promotor_lon": float(cab["promotor_lon"]) if cab["promotor_lon"] is not None else None,
        "margen": _margen_tuctuc(round(sum(x["tuctuc_cop"] for x in out_rep), 2), round(sum(x["flete"] for x in out_rep), 2), _semaforo_despacho(total, despacho_min)),
    }, lineas=out_lineas, reparto=out_rep)


# ---------------------------------------------------------------------------
# Catalogo de promotores (P1, 2026-11-30): tuc-tuc.co/catalogo
# Mundo aparte del comprador: aqui SI se ven comisiones y enlaces propios.
# ---------------------------------------------------------------------------

def datos_promotor():
    if not _sesion_con_candidatos():
        return None
    with get_db_connection() as conn:
        return _promotor_por_sesion(conn)


def _promotor_por_sesion(conn):
    """Tercero particular de la sesion TucTuc, si la hay (admin, cliente, SU...)."""
    try:
        usuario = usuario_sesion()
    except Exception:
        return None
    if not usuario:
        return None
    fila = conn.execute(
        """SELECT id, nombre, telefono FROM terceros WHERE id=%s
             AND es_empresa IS NOT TRUE AND COALESCE(tipo_tercero,'') <> 'negocio'""",
        (usuario["id"],)).fetchone()
    if not fila:
        return None
    return {"promotor_id": fila["id"], "nombre": fila["nombre"] or usuario["nombre"],
            "telefono": fila["telefono"] or ""}


def _sesion_con_candidatos():
    if type(session.get("chat_tercero_id")) is int and session["chat_tercero_id"] > 0:
        return True
    return session.get("rol") != "Administrador" and type(session.get("usuario_id")) is int and session["usuario_id"] > 0


def _ganas_promotor(precio, comision_pct, parte_pct):
    try:
        ganas = comercial.importe_promotor(precio, Decimal(str(comision_pct)), Decimal(str(parte_pct)))
    except Exception:
        return ""
    return _precio_visible(ganas)


@bp.get("/api/admin/negocios")
def api_negocios_list():
    if _moderador_marketplace() is None:
        return jsonify(ok=False, error="sin_permiso"), 403
    from .negocios import init_config_negocio
    with get_db_connection() as conn:
        init_config_negocio(conn)
        filas = conn.execute("""
            SELECT n.tercero_id, n.tipo, n.nombre, n.activo, n.estado,
                   cn.modalidades, cn.domicilio_tarifa,
                   COALESCE(cn.domicilio_propio, FALSE) AS domicilio_propio
              FROM negocios n
              LEFT JOIN config_negocio cn ON cn.tercero_id = n.tercero_id
             ORDER BY n.nombre, n.tercero_id
        """).fetchall()
    out = []
    for f in filas:
        mods = f["modalidades"]
        if isinstance(mods, str):
            try:
                mods = json.loads(mods)
            except ValueError:
                mods = []
        mods = mods or ["domicilio", "recoger"]
        out.append({
            "tercero_id": f["tercero_id"], "tipo": f["tipo"],
            "nombre": f["nombre"], "activo": bool(f["activo"]),
            "estado": f["estado"],
            "recoger": "recoger" in mods,
            "domicilio": "domicilio" in mods,
            "domicilio_propio": bool(f["domicilio_propio"]),
            "tarifa": float(f["domicilio_tarifa"] or 0),
        })
    return jsonify(ok=True, negocios=out)


@bp.post("/api/admin/negocios/<int:tercero_id>/toggle")
def api_negocios_toggle(tercero_id):
    if _moderador_marketplace() is None:
        return jsonify(ok=False, error="sin_permiso"), 403
    data = request.get_json(silent=True) or {}
    if not isinstance(data.get("activo"), bool):
        return jsonify(ok=False, error="activo_invalido"), 400
    with get_db_connection() as conn:
        cur = conn.execute(
            "UPDATE negocios SET activo=%s WHERE tercero_id=%s",
            (data["activo"], tercero_id))
        if cur.rowcount == 0:
            conn.rollback()
            return jsonify(ok=False, error="negocio_no_encontrado"), 404
        conn.commit()
    return jsonify(ok=True, activo=data["activo"])

@bp.post("/api/catalogo/promotor")
def registrar_promotor():
    return _entrar_con_pin(request.get_json(silent=True), catalogo=True)


@bp.get("/api/marketplace/categoria-sugerencia")
def sugerencia_categoria():
    conn = _conexion_publicaciones()
    try:
        asegurar_busqueda(conn)
        return jsonify(ok=True, **_sugerencia_categoria(conn, _texto(request.args.get("q"), 100)))
    finally:
        conn.close()


@bp.get("/api/catalogo/sugerencias")
def sugerencias_catalogo():
    busqueda = _texto(request.args.get("q"), 100)
    if len(_normalizar_busqueda(busqueda)) < 2:
        return jsonify(ok=True, sugerencias=[])
    categoria = _texto(request.args.get("categoria"), 20)
    categoria = categoria if categoria in CATEGORIAS else ""
    rubro = _texto(request.args.get("rubro"), 100)
    with get_db_connection() as conn:
        asegurar_busqueda(conn)
        canon = _rubro_canon(conn, rubro)
        sing = _singularizar(busqueda)
        filas = conn.execute(_CATALOGO, (categoria, categoria, canon, canon,
                                         sing, sing, 7, 0)).fetchall()
    items = []
    for fila in filas:
        oferta = _oferta(fila)
        items.append({"nombre": oferta["nombre"], "negocio": oferta["negocio"],
                      "imagen": oferta["imagen"], "precio": oferta["precio"],
                      "ganas": _ganas_promotor(fila["precio"], fila["comision_pct"],
                                              fila["parte_promotor_pct"])})
    return jsonify(ok=True, sugerencias=items)


@bp.get("/catalogo")
def catalogo_promotor():
    comercial.asegurar_comisiones()
    promotor = datos_promotor()
    categoria = _texto(request.args.get("categoria"), 20)
    categoria = categoria if categoria in CATEGORIAS else ""
    rubro = _texto(request.args.get("rubro"), 100)
    rubro_norm = _singularizar(rubro)
    busqueda = _texto(request.args.get("q"), 100)
    q_sing = _singularizar(busqueda)
    try:
        pagina = max(1, min(100, int(request.args.get("pagina", 1))))
    except (TypeError, ValueError):
        pagina = 1
    with get_db_connection() as conn:
        asegurar_busqueda(conn)
        rubro_norm = _rubro_canon(conn, rubro)
        filas = conn.execute(_CATALOGO, (categoria, categoria, rubro_norm, rubro_norm,
                                         q_sing, q_sing, LIMITE + 1, (pagina - 1) * LIMITE)).fetchall()
        subs = conn.execute(_CATALOGO_SUBS, (categoria, categoria)).fetchall()
        codigos = {}
        if promotor:
            for enlace in conn.execute(
                    """SELECT producto_id, codigo FROM marketplace_campanas
                        WHERE promotor_id=%s AND canal='promotor' AND activa""",
                    (promotor["promotor_id"],)).fetchall():
                codigos.setdefault(enlace["producto_id"], enlace["codigo"])
    ofertas = []
    for fila in filas[:LIMITE]:
        oferta = _oferta(fila)
        oferta["ganas"] = _ganas_promotor(fila["precio"], fila["comision_pct"], fila["parte_promotor_pct"])
        oferta["ambito"] = fila["ambito"]
        codigo = codigos.get(fila["id"])
        oferta["mi_enlace"] = ("https://tuc-tuc.co" + url_for("marketplace.portada", campana=codigo)) if codigo else ""
        ofertas.append(oferta)
    token = _firma("catalogo-csrf").dumps(promotor["promotor_id"]) if promotor else ""
    respuesta = make_response(render_template("catalogo_promotor.html", ofertas=ofertas,
                                              promotor=promotor, pagina=pagina, hay_mas=len(filas) > LIMITE,
                                              token=token, categorias=CATEGORIAS, categoria=categoria,
                                              rubro=rubro, rubro_norm=rubro_norm, subcategorias=[dict(s) for s in subs],
                                              busqueda=busqueda))
    respuesta.headers["Cache-Control"] = "private, no-store"
    return respuesta


@bp.post("/api/catalogo/enlace")
def enlace_promotor():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(ok=False, error="Envía la oferta."), 400
    promotor = datos_promotor()
    if not promotor:
        return jsonify(ok=False, error="Entra con tu celular y PIN para vender."), 401
    try:
        titular = _firma("catalogo-csrf").loads(data.get("token", ""), max_age=VIGENCIA_CATALOGO)
    except BadData:
        abort(403)
    if titular != promotor["promotor_id"]:
        abort(403)
    producto_id = _entero(data.get("producto_id"))
    if not producto_id:
        return jsonify(ok=False, error="Oferta inválida."), 400
    comercial.asegurar_comisiones()
    conn = get_db_connection()
    try:
        ficha = _ficha_campana(conn, producto_id)
        if not ficha:
            return jsonify(ok=False, error="La oferta ya no está disponible."), 404
        if ficha["negocio_id"] == promotor["promotor_id"]:
            return jsonify(ok=False, error="Esa oferta es de tu propio negocio; se vende directo."), 400
        valido = conn.execute(
            """SELECT 1 FROM terceros WHERE id=%s AND es_empresa IS NOT TRUE
                 AND COALESCE(tipo_tercero,'') <> 'negocio'""", (promotor["promotor_id"],)).fetchone()
        if not valido:
            return jsonify(ok=False, error="Tu registro ya no es válido."), 403
        activa = conn.execute(
            """SELECT 1 FROM marketplace_condiciones c
                WHERE c.producto_id=%s AND c.negocio_id=%s AND c.activa AND """ + _FILTRO_MINIMO_PREVIAS,
            (producto_id, ficha["negocio_id"])).fetchone()
        if not activa:
            return jsonify(ok=False, error="La oferta ya no tiene comisión."), 400
        codigo, nuevo = comercial.obtener_o_crear_campana(
            conn, producto_id, ficha["negocio_id"], "promotor", promotor["promotor_id"])
        conn.commit()
    finally:
        conn.close()
    url = "https://tuc-tuc.co" + url_for("marketplace.portada", campana=codigo)
    respuesta = jsonify(ok=True, url=url, nuevo=nuevo)
    return respuesta


@bp.get("/catalogo/mis-ventas")
def mis_ventas_promotor():
    promotor = datos_promotor()
    if not promotor:
        return redirect(url_for("marketplace.catalogo_promotor"))
    comercial.asegurar_comisiones()
    with get_db_connection() as conn:
        enlaces = conn.execute("""
            SELECT c.codigo,c.activa,c.visitas,p.nombre AS producto,
                   COALESCE(t.nombre,r.nombre,'Oferta') AS negocio,
                   COUNT(DISTINCT m.pedido_id) FILTER (
                       WHERE NOT m.anulada AND ped.estado NOT IN ('anulado','cancelado')
                         AND m.cobro_verificado_en IS NOT NULL
                         AND ped.tipo IS DISTINCT FROM 'pedido_vendedor'
                   ) AS pagos_por_enlace
              FROM marketplace_campanas c
              JOIN productos p ON p.id=c.producto_id
              LEFT JOIN tiendas t ON t.tercero_id=c.negocio_id
              LEFT JOIN restaurantes r ON r.tercero_id=c.negocio_id
              LEFT JOIN marketplace_comisiones_pedido m ON m.codigo_campana=c.codigo
              LEFT JOIN pedidos ped ON ped.id=m.pedido_id
             WHERE c.promotor_id=%s AND c.canal IN ('promotor','pauta_promotor')
             GROUP BY c.codigo,p.nombre,t.nombre,r.nombre
             ORDER BY c.creada_en DESC LIMIT 50
        """, (promotor["promotor_id"],)).fetchall()
        estados = conn.execute("""
            SELECT CASE
                     WHEN m.anulada OR p.estado IN ('anulado','cancelado') THEN 'anulada'
                     WHEN m.liquidada_en IS NOT NULL THEN 'pagada'
                     WHEN m.cobro_verificado_en IS NOT NULL THEN 'lista'
                     ELSE 'pendiente'
                   END AS estado,
                   COALESCE(SUM(m.promotor_cop),0) AS valor,
                   COUNT(DISTINCT m.pedido_id) AS pedidos
              FROM marketplace_comisiones_pedido m JOIN pedidos p ON p.id=m.pedido_id
             WHERE m.promotor_id=%s
             GROUP BY 1
        """, (promotor["promotor_id"],)).fetchall()
    filas = [dict(e, url="https://tuc-tuc.co" + url_for("marketplace.portada", campana=e["codigo"]))
             for e in enlaces]
    por_estado = {e["estado"]: e for e in estados}
    etiquetas = {"pendiente": "Pendiente de verificación", "lista": "Lista para liquidar",
                 "pagada": "Comisión pagada", "anulada": "Comisión anulada"}
    resumen = [dict(etiqueta=etiqueta, valor=_precio_visible(por_estado.get(estado, {}).get("valor", 0)),
                    pedidos=por_estado.get(estado, {}).get("pedidos", 0))
               for estado, etiqueta in etiquetas.items()]
    respuesta = make_response(render_template("catalogo_mis_ventas.html", promotor=promotor,
                                                enlaces=filas, resumen=resumen))
    respuesta.headers["Cache-Control"] = "private, no-store"
    return respuesta


def _terceros_de_publicacion(conn, telefono):
    return conn.execute(
        """SELECT id,nombre,tipo_tercero,
                  NULLIF(btrim(pin_seguridad),'') IS NOT NULL AS tiene_pin
             FROM terceros
            WHERE regexp_replace(COALESCE(telefono,''),'[^0-9]','','g') IN (%s,%s)
              AND COALESCE(tipo_tercero,'') <> 'negocio' AND es_empresa IS NOT TRUE
            ORDER BY tiene_pin DESC, id""",
        (telefono, "57" + telefono),
    ).fetchall()


def _resolver_titular(conn, solicitud, titular_elegido):
    telefono = solicitud["telefono"]
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("comprador:" + telefono,))
    coincidencias = _terceros_de_publicacion(conn, telefono)
    if titular_elegido is not None:
        titular = next((t for t in coincidencias if t["id"] == titular_elegido), None)
        if not titular:
            abort(409, "El titular ya no coincide con el celular de la publicación.")
        return titular
    if len(coincidencias) > 1:
        abort(409, "Elige el usuario correcto entre los que comparten este celular.")
    if coincidencias:
        return coincidencias[0]
    return conn.execute("""
        INSERT INTO terceros (nombre, telefono, tipo_tercero, fecha_creacion)
        VALUES (%s,%s,'persona',NOW()) RETURNING id, nombre
    """, (solicitud["nombre"], telefono)).fetchone()


def _producto_con_historial(conn, producto_id):
    return conn.execute("""
        SELECT 1 FROM pedido_items WHERE producto_id=%(id)s
        UNION ALL SELECT 1 FROM movimientos_inventario WHERE producto_id=%(id)s
        UNION ALL SELECT 1 FROM saldos_inventario WHERE producto_id=%(id)s
        UNION ALL SELECT 1 FROM pedidos WHERE %(id)s IN (plato_id,sopa_id,proteina_id,principio_id)
        LIMIT 1
    """, {"id": producto_id}).fetchone() is not None


def _aprobar_publicacion(conn, solicitud, tercero_elegido=None, negocio_elegido=None):
    from .inventarios import _sync_precio

    precio = solicitud["precio"]
    acepta = solicitud["acepta_contraentrega"]
    if not precio or acepta is None:
        abort(409, "El autor debe confirmar el precio y el pago contra entrega.")
    metodo_pago = None
    if acepta:
        fila = conn.execute(
            "SELECT id FROM metodos_pago_catalogo WHERE codigo=%s AND activo IS TRUE", (METODO_CONTRAENTREGA,),
        ).fetchone()
        if not fila:
            abort(409, "El método de pago contra entrega no está disponible.")
        metodo_pago = fila["id"]
    telefono = solicitud["telefono"]
    fotos = solicitud["fotos"] or []
    categoria = "Servicios" if solicitud["tipo"] == "servicio" else "Productos"
    producto_id = solicitud["producto_id"]
    datos = (solicitud["titulo"], categoria, solicitud["descripcion"], fotos[0] if fotos else None, precio,
             solicitud["tipo"])
    titular_fijado = solicitud.get("titular_id")
    destino_fijado = solicitud.get("negocio_destino_id")
    negocio_anterior = None
    if producto_id:
        negocio_anterior = conn.execute("SELECT negocio_id FROM productos WHERE id=%s FOR UPDATE", (producto_id,)).fetchone()
        if not negocio_anterior:
            abort(409, "El producto de la publicación ya no existe.")
        negocio_anterior = negocio_anterior["negocio_id"]

    titular = _resolver_titular(conn, solicitud, titular_fijado or negocio_anterior or tercero_elegido)
    destino = _negocio_para_publicar(
        conn, titular["id"], solicitud.get("nombre_negocio") or solicitud["nombre"],
        titular.get("nombre") or solicitud["nombre"], telefono, destino_fijado or negocio_elegido,
    )
    negocio_id = destino["id"]
    if negocio_anterior is not None and negocio_anterior != negocio_id:
        if destino_fijado or _producto_con_historial(conn, producto_id):
            abort(409, "La ficha tiene historial o ya está vinculada a otro negocio.")
        conn.execute("DELETE FROM precios WHERE negocio_id=%s AND producto_id=%s", (negocio_anterior, producto_id))

    if producto_id is None:
        producto_id = conn.execute(
            """INSERT INTO productos (negocio_id,nombre,categoria,descripcion,imagen,precio,tipo_oferta,disponible)
               VALUES (%s,%s,%s,%s,%s,%s,%s,TRUE) RETURNING id""",
            (negocio_id, *datos),
        ).fetchone()["id"]
    else:
        conn.execute("""
            UPDATE productos SET nombre=%s,categoria=%s,descripcion=%s,imagen=%s,precio=%s,tipo_oferta=%s,
                                 negocio_id=%s WHERE id=%s
        """, (*datos, negocio_id, producto_id))
        conn.execute("DELETE FROM producto_imagenes WHERE producto_id=%s", (producto_id,))
    _sync_precio(conn, negocio_id, producto_id)
    if solicitud.get("comision_pct"):
        comercial.activar_condiciones(conn, producto_id, negocio_id, solicitud["comision_pct"], activa=True)
    if solicitud.get("cambiar_icono_ofertante"):
        conn.execute("UPDATE terceros SET icono_marketplace=%s WHERE id=%s",
                     (solicitud["icono_ofertante"], titular["id"]))
        if destino["plan_marketplace"]:
            conn.execute("UPDATE terceros SET foto_perfil=%s, icono_marketplace=%s WHERE id=%s",
                         (solicitud["icono_ofertante"], solicitud["icono_ofertante"], negocio_id))
    elif destino["plan_marketplace"] and not destino["activo"]:
        conn.execute("""
            UPDATE terceros negocio SET foto_perfil=persona.icono_marketplace,
                                       icono_marketplace=persona.icono_marketplace
              FROM terceros persona WHERE negocio.id=%s AND persona.id=%s
        """, (negocio_id, titular["id"]))
    if destino["plan_marketplace"] and not destino["activo"]:
        conn.execute("""
            UPDATE tiendas SET activo=TRUE
             WHERE tercero_id=%s AND plan_marketplace AND NOT activo
               AND NOT EXISTS (
                   SELECT 1 FROM marketplace_solicitudes WHERE negocio_destino_id=%s AND producto_id IS NOT NULL
               )
        """, (negocio_id, negocio_id))
    for orden, foto in enumerate(fotos[1:], 1):
        conn.execute("INSERT INTO producto_imagenes (producto_id,imagen,orden) VALUES (%s,%s,%s)",
                     (producto_id, foto, orden))
    conn.execute(
        """UPDATE marketplace_solicitudes
              SET producto_id=%s, titular_id=%s, negocio_destino_id=%s, estado='aprobada', revision=revision+1,
                  contacto_aprobado=contacto_publico,
                  metodo_pago_aprobado_id=%s, icono_ofertante=NULL, cambiar_icono_ofertante=FALSE
            WHERE id=%s""",
        (producto_id, titular["id"], negocio_id, metodo_pago, solicitud["id"]),
    )


@bp.post("/admin/marketplace/aprobar")
def aprobar_publicacion():
    _host_revision()
    from .auth import administrador_autenticado

    moderador = administrador_autenticado()
    if moderador is None:
        abort(403)
    try:
        validez = _firma("revision-csrf").loads(request.form.get("token", ""), max_age=VIGENCIA_FORMULARIO_REVISION)
    except BadData:
        abort(403)
    if validez != moderador:
        abort(403)
    solicitud_id = request.form.get("solicitud", type=int)
    revision = request.form.get("revision", type=int)
    if not solicitud_id or not revision:
        abort(400)
    comercial.asegurar_comisiones()
    _asegurar_tiendas_publicacion()
    conn = _conexion_publicaciones()
    try:
        if not conn.execute("SELECT 1 FROM usuarios WHERE id=%s AND rol='Administrador'", (moderador,)).fetchone():
            abort(403)
        solicitud = conn.execute(
            """SELECT id,nombre,telefono,titulo,tipo,descripcion,fotos,estado,revision,producto_id,
                      precio,acepta_contraentrega,icono_ofertante,cambiar_icono_ofertante,comision_pct,
                      titular_id, negocio_destino_id, nombre_negocio
                 FROM marketplace_solicitudes WHERE id=%s FOR UPDATE""",
            (solicitud_id,),
        ).fetchone()
        if not solicitud:
            abort(404)
        if solicitud["estado"] != "aprobada":
            if solicitud["revision"] != revision:
                abort(409, "La solicitud cambió. Vuelve a abrirla para revisar la versión más reciente.")
            if not solicitud["comision_pct"]:
                abort(409, "El ofertante debe confirmar la comisión antes de aprobar.")
            _aprobar_publicacion(conn, solicitud, request.form.get("tercero", type=int),
                                 request.form.get("negocio", type=int))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return redirect(url_for("marketplace.revisar_publicaciones", solicitud=solicitud_id, aprobada=1), code=303)
