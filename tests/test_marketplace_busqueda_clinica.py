"""Pin: el buscador del marketplace matchea sintoma/diagnostico/medicamento (clinico V1).

Usa el Postgres local de desarrollo con tablas TEMPORALES que sombrean a las
reales solo dentro de la sesion; todo se revierte con ROLLBACK (cero escrituras).
URL desde TEST_DATABASE_URL o ../.env (DATABASE_URL).

Corre con:  cd tests ; $env:PYTHONPATH='..' ; python test_marketplace_busqueda_clinica.py
"""
import os
import unittest

import psycopg2

from app.db import PostgreSQLConnection
from app.blueprints import marketplace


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
CREATE TEMP TABLE productos(
    id serial PRIMARY KEY, negocio_id integer, nombre text, categoria text,
    descripcion text, imagen text, precio numeric, disponible boolean,
    es_adicion boolean, tipo_oferta text, medicamento_id integer);
CREATE TEMP TABLE tiendas(
    id serial PRIMARY KEY, tercero_id integer, nombre text, slug text,
    activo boolean, fecha_vence date);
CREATE TEMP TABLE restaurantes(
    id serial PRIMARY KEY, tercero_id integer, nombre text, slug text,
    activo boolean, es_ejemplo boolean, tipo_restaurante text, imagen_header text);
CREATE TEMP TABLE terceros(
    id serial PRIMARY KEY, icono_marketplace text);
CREATE TEMP TABLE marketplace_solicitudes(
    id serial PRIMARY KEY, producto_id integer, contacto_aprobado boolean,
    nombre text, negocio_destino_id integer);
CREATE TEMP TABLE producto_imagenes(
    id serial PRIMARY KEY, producto_id integer, imagen text, orden integer);
CREATE TEMP TABLE "MEDICAMENTOS"(id integer PRIMARY KEY, nombre text);
CREATE TEMP TABLE "SINTOMAS"(id integer PRIMARY KEY, nombre text, descripcion_lower text);
CREATE TEMP TABLE "DIAGNOSTICOS"(id integer PRIMARY KEY, descripcion text, descripcion_lower text);
CREATE TEMP TABLE "MEDICAMENTO_SINTOMA"(medicamento_id integer, sintoma_id integer);
CREATE TEMP TABLE "DIAGNOSTICO_MEDICAMENTO"(diagnostico_id integer, medicamento_id integer);
INSERT INTO tiendas(tercero_id, nombre, slug, activo)
    VALUES (100, 'Tienda Prueba', 'prueba', TRUE);
INSERT INTO terceros(id, icono_marketplace) VALUES (100, NULL);
INSERT INTO productos(negocio_id, nombre, categoria, descripcion, precio, disponible, medicamento_id)
    VALUES (100, 'Acetaminofen 500mg x 20', 'Farmacia',
            'Analgesico para dolor y fiebre', 8000, TRUE, 7),
           (100, 'Arroz blanco x 5kg', 'Mercado',
            'Bulto de arroz blanco de la finca', 20000, TRUE, NULL);
INSERT INTO "MEDICAMENTOS"(id, nombre) VALUES (7, 'Acido acetilsalicilico');
INSERT INTO "SINTOMAS"(id, nombre, descripcion_lower) VALUES (50, 'cefalea persistente', 'jaqueca brutal');
INSERT INTO "DIAGNOSTICOS"(id, descripcion) VALUES (60, 'resfriado comun');
INSERT INTO "MEDICAMENTO_SINTOMA"(medicamento_id, sintoma_id) VALUES (7, 50);
INSERT INTO "DIAGNOSTICO_MEDICAMENTO"(diagnostico_id, medicamento_id) VALUES (60, 7);
"""


class BusquedaClinicaTest(unittest.TestCase):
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

    def ids(self, q, **kw):
        return [f["id"] for f in marketplace._buscar(self.conn, q, **kw)
                if f["tipo"] in ("productos", "platos", "publicaciones")]

    def test_sintoma_trae_oferta(self):
        self.assertEqual(self.ids("cefalea"), [1])

    def test_diagnostico_trae_oferta(self):
        self.assertEqual(self.ids("resfriado"), [1])

    def test_nombre_med_trae_oferta(self):
        self.assertEqual(self.ids("acetilsalicilico"), [1])

    def test_sintoma_multi_palabra(self):
        self.assertEqual(self.ids("cefalea persistente"), [1])

    def test_sintoma_descripcion_lower(self):
        self.assertEqual(self.ids("jaqueca"), [1])

    def test_sugerencias_incluyen_clinico(self):
        self.assertEqual(self.ids("cefalea", sugerencias=True), [1])

    def test_ambito_medicamentos_clinico(self):
        self.assertEqual(self.ids("cefalea", ambito="medicamentos"), [1])
        self.assertEqual(self.ids("cefalea", ambito="productos"), [])

    def test_control_sin_clinico(self):
        self.assertEqual(self.ids("bulto"), [2])
        self.assertNotIn(2, self.ids("cefalea"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
