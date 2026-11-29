"""Pin: imagenes de tienda (drogueria 29-11).

1. Categorias: backfill idempotente de tienda_categorias.imagen desde la
   tabla V1 `categorias` (URLs Cloudinary), match insensible a tildes;
   respeta imagenes puestas a mano y no falla si V1 ya no existe.
2. Productos: el API resuelve nombres de archivo sueltos a
   /static/uploads/< quoted > (misma regla que marketplace._foto_publica).

Postgres local dev, tablas TEMPORALES + ROLLBACK (cero escrituras).
URL desde TEST_DATABASE_URL o ../.env (DATABASE_URL).

Corre con:  cd tests ; $env:PYTHONPATH='..' ; python test_tienda_imagenes.py
"""
import base64
import os
import unittest
from unittest.mock import patch

import psycopg2
from flask import Flask

from app.db import PostgreSQLConnection
from app.blueprints import tiendas
from app.blueprints.tiendas import _asegurar_imagenes_categorias
from app.blueprints.marketplace import _foto_publica


def _db_url():
    url = os.environ.get("TEST_DATABASE_URL")
    if url:
        return url
    env = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env")
    with open(env, encoding="utf-8") as f:
        for linea in f:
            linea = linea.strip()
            if linea.startswith("DATABASE_URL="):
                return linea.split("=", 1)[1].strip().strip('"').strip("'")
    raise unittest.SkipTest("sin DATABASE_URL (TEST_DATABASE_URL o ../.env)")


ESQUEMA = """
CREATE TEMP TABLE tiendas(id integer PRIMARY KEY, tercero_id integer);
CREATE TEMP TABLE productos(
    id serial PRIMARY KEY, negocio_id integer, nombre text, categoria text, imagen text);
CREATE TEMP TABLE tienda_categorias(
    tienda_id integer, categoria text, imagen text, updated_at timestamptz,
    UNIQUE(tienda_id, categoria));
CREATE TEMP TABLE categorias(nombre text PRIMARY KEY, imagen text);
INSERT INTO tiendas(id, tercero_id) VALUES (9, 178);
INSERT INTO categorias(nombre, imagen) VALUES
    ('Botiquín', 'https://res.cloudinary.com/x/Botiquin.jpg'),
    ('Belleza', 'https://res.cloudinary.com/x/Belleza.jpg');
INSERT INTO productos(negocio_id, nombre, categoria, imagen) VALUES
    (178, 'Alcohol', 'Botiquin', 'alcohol.jpg'),
    (178, 'Labial', 'Belleza', 'labial.jpg'),
    (178, 'Genérico', 'DROGUERIA', 'generico.jpg');
INSERT INTO tienda_categorias(tienda_id, categoria, imagen)
    VALUES (9, 'Belleza', 'https://puesta-a-mano/x.jpg');
"""


class TiendaImagenesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.conn = PostgreSQLConnection(psycopg2.connect(
                _db_url(), connect_timeout=6))
        except Exception as e:
            raise unittest.SkipTest("Postgres local no disponible: %s" % e)
        cls.conn.execute(ESQUEMA)

    @classmethod
    def tearDownClass(cls):
        cls.conn.rollback()
        cls.conn.close()

    def media(self):
        rows = self.conn.execute(
            "SELECT categoria, imagen FROM tienda_categorias WHERE tienda_id = 9"
        ).fetchall()
        return {r["categoria"]: r["imagen"] for r in rows}

    def test_backfill_tildes_y_faltantes(self):
        _asegurar_imagenes_categorias(self.conn, 9, 178)
        m = self.media()
        self.assertEqual(m.get("Botiquin"), "https://res.cloudinary.com/x/Botiquin.jpg")
        self.assertIn("DROGUERIA", m)
        self.assertFalse(m.get("DROGUERIA"))

    def test_respeta_puesta_a_mano(self):
        _asegurar_imagenes_categorias(self.conn, 9, 178)
        self.assertEqual(self.media().get("Belleza"), "https://puesta-a-mano/x.jpg")

    def test_idempotente(self):
        _asegurar_imagenes_categorias(self.conn, 9, 178)
        antes = self.media()
        _asegurar_imagenes_categorias(self.conn, 9, 178)
        self.assertEqual(self.media(), antes)

    def test_normaliza_archivo_suelto(self):
        self.assertEqual(_foto_publica("a b.jpg"), "/static/uploads/a%20b.jpg")
        self.assertEqual(_foto_publica(None), "")
        self.assertEqual(_foto_publica("javascript:alert(1)"), "")
        self.assertEqual(_foto_publica("https://x.io/y.jpg"), "https://x.io/y.jpg")

    def test_api_tienda_usa_normalizacion(self):
        ruta = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "..", "app", "blueprints", "tiendas.py")
        with open(ruta, encoding="utf-8") as f:
            src = f.read()
        self.assertIn("'imagen': _foto_producto_tienda(p['imagen'], slug, pid)", src)


class _ConexionFalsa:
    def __init__(self, fila):
        self.fila = fila
        self.sql = []

    def execute(self, sql, params=None):
        self.sql.append((sql, params))
        return self

    def fetchone(self):
        return self.fila

    def close(self):
        pass


class FotoProductoTiendaTest(unittest.TestCase):
    """Pin: foto principal del producto en vitrina (caso 373, 29-11).

    La foto guardada como data: base64 (flujo publicar de marketplace) se
    sirve por la ruta /foto del API tienda; _foto_publica la recortaba a ""
    y la tarjeta quedaba con el icono gris.
    Sin DB: cliente Flask + conexion falsa.
    """

    DATA_JPEG = "data:image/jpeg;base64," + base64.b64encode(b"foto-falsa").decode()

    def setUp(self):
        self.app = Flask(__name__)
        self.app.secret_key = "llave-de-pruebas"
        self.app.register_blueprint(tiendas.bp)
        self.client = self.app.test_client()

    def test_helper_data_apunta_a_ruta_foto(self):
        with self.app.test_request_context():
            url = tiendas._foto_producto_tienda(self.DATA_JPEG, "mi-tienda", 373)
        self.assertEqual(url, "/api/tienda/mi-tienda/producto/373/foto")

    def test_helper_otros_formatos_igual_que_antes(self):
        with self.app.test_request_context():
            self.assertEqual(tiendas._foto_producto_tienda("a b.jpg", "t", 1),
                             "/static/uploads/a%20b.jpg")
            self.assertEqual(tiendas._foto_producto_tienda("", "t", 1), "")
            self.assertEqual(tiendas._foto_producto_tienda(None, "t", 1), "")
            self.assertEqual(tiendas._foto_producto_tienda("https://x.io/y.jpg", "t", 1),
                             "https://x.io/y.jpg")
            self.assertEqual(tiendas._foto_producto_tienda("javascript:alert(1)", "t", 1), "")

    def test_ruta_foto_sirve_bytes(self):
        conn = _ConexionFalsa({"imagen": self.DATA_JPEG})
        with patch.object(tiendas, "get_db_connection", return_value=conn):
            r = self.client.get("/api/tienda/mi-tienda/producto/373/foto")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.mimetype, "image/jpeg")
        self.assertEqual(r.data, b"foto-falsa")

    def test_ruta_foto_404_sin_producto(self):
        conn = _ConexionFalsa(None)
        with patch.object(tiendas, "get_db_connection", return_value=conn):
            r = self.client.get("/api/tienda/mi-tienda/producto/999/foto")
        self.assertEqual(r.status_code, 404)
        self.assertIn("t.slug = %s", conn.sql[-1][0])
        self.assertIn("p.id = %s", conn.sql[-1][0])


if __name__ == "__main__":
    unittest.main(verbosity=1)
