"""Pin: catalogo de promotores P1 (alta, enlaces, autocompra, mis ventas).

Corre con:  cd tests ; $env:PYTHONPATH='..' ; python test_catalogo_promotor.py
El test de autocompra usa Postgres local (TEST_DATABASE_URL o ../.env) con
tablas TEMP que sombrean a las reales; todo se revierte (cero escrituras).
"""
import os
import unittest
from decimal import Decimal
from unittest.mock import patch

from flask import Blueprint, Flask

from app.blueprints import auth, marketplace


class Registro:
    def __init__(self):
        self.sql = []
        self.ficha = None
        self.tercero = None
        self.nuevo_id = 51
        self.codigo = None
        self.ofertas = []
        self.enlaces = []
        self.total = {"ganado": Decimal("0"), "ventas": 0}
        self.sesion = None
        self.fila_sesion = None

    def execute(self, sql, params=()):
        self.sql.append((sql, params))
        self._u = sql
        return self

    def fetchone(self):
        s = self._u
        if "direccion FROM terceros" in s:
            return self.sesion
        if "SELECT id, nombre, telefono FROM terceros" in s:
            return self.fila_sesion
        if "INSERT INTO terceros" in s:
            return {"id": self.nuevo_id, "nombre": "Nuevo"}
        if "telefono IN" in s:
            return self.tercero
        if "FROM terceros WHERE id=" in s:
            return {"1": 1} if self.tercero is not False else None
        if "SELECT codigo FROM marketplace_campanas" in s:
            return {"codigo": self.codigo} if self.codigo else None
        if "FROM marketplace_condiciones" in s and "SELECT 1" in s:
            return {"1": 1}
        if "ORDER BY tipo, slug LIMIT 1" in s:
            return self.ficha
        if "FROM marketplace_comisiones_pedido WHERE promotor_id" in s:
            return self.total
        return None

    def fetchall(self):
        s = self._u
        if "FROM base b" in s:
            return self.ofertas
        if "producto_id, codigo FROM marketplace_campanas" in s:
            return [{"producto_id": 5, "codigo": self.codigo}] if self.codigo else []
        if "FROM marketplace_campanas c" in s:
            return self.enlaces
        return []

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


def _oferta_row():
    return {"tipo": "productos", "id": 5, "negocio_id": 100, "nombre": "Cable USB-C",
            "categoria": "Accesorios", "negocio": "Tienda Prueba", "slug": "prueba",
            "precio": Decimal("100000"), "imagen": "", "ambito": "productos",
            "comision_pct": Decimal("20"), "parte_promotor_pct": Decimal("80")}


def _ficha_row(negocio_id=100):
    return {"tipo": "productos", "id": 5, "negocio_id": negocio_id, "nombre": "Cable USB-C",
            "categoria": "Accesorios", "negocio": "Tienda Prueba", "slug": "prueba",
            "precio": Decimal("100000"), "imagen": "", "ambito": "productos"}


class CatalogoTest(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__, template_folder="../templates")
        self.app.secret_key = "llave-de-pruebas"
        self.app.register_blueprint(marketplace.bp)
        self.app.register_blueprint(auth.bp)
        tiendas = Blueprint("tiendas", __name__)

        @tiendas.get("/t/<slug>", endpoint="tienda_publica")
        def _tp(slug):
            return ""

        rest = Blueprint("restaurantes", __name__)

        @rest.get("/r/<slug>", endpoint="restaurante_publico")
        def _rp(slug):
            return ""

        self.app.register_blueprint(tiendas)
        self.app.register_blueprint(rest)
        self.client = self.app.test_client()
        with self.app.test_request_context():
            self.galleta = marketplace._firma_promotor().dumps(
                {"nombre": "Pedro", "telefono": "3151112222", "promotor_id": 19})
            self.token = marketplace._firma("catalogo-csrf").dumps(19)

    def _headers(self):
        # Flask 3.1 ignora el header Cookie crudo: hay que usar el jar.
        self.client.set_cookie(marketplace.PROMOTOR, self.galleta)
        return {}

    def test_alta_crea_tercero_y_cookie_segura(self):
        conn = Registro()
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.post("/api/catalogo/promotor",
                                 json={"nombre": "Pedro", "telefono": "315 111 2222"})
        self.assertEqual(r.json, {"ok": True, "promotor_id": 51, "nombre": "Nuevo"})
        cookie = r.headers["Set-Cookie"]
        self.assertIn(marketplace.PROMOTOR + "=", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("Secure", cookie)
        self.assertNotIn("Domain=", cookie)
        self.assertTrue(any("pg_advisory_xact_lock" in s for s, _ in conn.sql))

    def test_alta_reutiliza_tercero_existente(self):
        conn = Registro()
        conn.tercero = {"id": 19, "nombre": "Pedro"}
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.post("/api/catalogo/promotor",
                                 json={"nombre": "Pedro", "telefono": "3151112222"})
        self.assertEqual(r.json["promotor_id"], 19)
        self.assertFalse(any("INSERT INTO terceros" in s for s, _ in conn.sql))

    def test_alta_rechaza_datos_malos(self):
        conn = Registro()
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            self.assertEqual(self.client.post("/api/catalogo/promotor",
                                              json={"nombre": "P", "telefono": "2"}).status_code, 400)
            self.assertEqual(self.client.post("/api/catalogo/promotor",
                                              json={"telefono": "3151112222"}).status_code, 400)
            self.assertEqual(self.client.post("/api/catalogo/promotor", json=["x"]).status_code, 400)

    def test_enlace_requiere_registro(self):
        r = self.client.post("/api/catalogo/enlace", json={"producto_id": 5, "token": "x"})
        self.assertEqual(r.status_code, 401)
        self.assertFalse(r.json["ok"])

    def test_enlace_rechaza_token_ajeno(self):
        with self.app.test_request_context():
            otro = marketplace._firma("catalogo-csrf").dumps(77)
        conn = Registro()
        conn.ficha = _ficha_row()
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.post("/api/catalogo/enlace", headers=self._headers(),
                                 json={"producto_id": 5, "token": otro})
        self.assertEqual(r.status_code, 403)

    def test_enlace_crea_y_devuelve_url(self):
        conn = Registro()
        conn.ficha = _ficha_row()
        conn.tercero = {"id": 19, "nombre": "Pedro"}
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            with patch.object(marketplace.comercial, "crear_campana", return_value="C" * 24) as crear:
                r = self.client.post("/api/catalogo/enlace", headers=self._headers(),
                                     json={"producto_id": 5, "token": self.token})
        self.assertTrue(r.json["ok"])
        self.assertTrue(r.json["nuevo"])
        self.assertIn("campana=" + "C" * 24, r.json["url"])
        self.assertTrue(r.json["url"].startswith("https://tuc-tuc.co/marketplace?"))
        crear.assert_called_once()

    def test_enlace_reutiliza_activo(self):
        conn = Registro()
        conn.ficha = _ficha_row()
        conn.tercero = {"id": 19, "nombre": "Pedro"}
        conn.codigo = "R" * 24
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            with patch.object(marketplace.comercial, "crear_campana") as crear:
                r = self.client.post("/api/catalogo/enlace", headers=self._headers(),
                                     json={"producto_id": 5, "token": self.token})
        self.assertTrue(r.json["ok"])
        self.assertFalse(r.json["nuevo"])
        self.assertIn("R" * 24, r.json["url"])
        crear.assert_not_called()

    def test_enlace_rechaza_negocio_propio_y_ficha_muerta(self):
        conn = Registro()
        conn.ficha = _ficha_row(negocio_id=19)
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.post("/api/catalogo/enlace", headers=self._headers(),
                                 json={"producto_id": 5, "token": self.token})
        self.assertEqual(r.status_code, 400)
        conn.ficha = None
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.post("/api/catalogo/enlace", headers=self._headers(),
                                 json={"producto_id": 5, "token": self.token})
        self.assertEqual(r.status_code, 404)

    def test_catalogo_muestra_ganas_y_no_cachea(self):
        conn = Registro()
        conn.ofertas = [_oferta_row()]
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.get("/catalogo", headers=self._headers())
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("Cable USB-C", html)
        self.assertIn("Te ganas $16.000", html)
        self.assertIn("Mis ventas", html)
        self.assertEqual(r.headers.get("Cache-Control"), "private, no-store")

    def test_catalogo_tarjeta_muestra_descripcion(self):
        conn = Registro()
        fila = _oferta_row()
        fila["descripcion"] = "Algodón peinado, tallas S a XL"
        conn.ofertas = [fila]
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.get("/catalogo")
        html = r.get_data(as_text=True)
        self.assertIn("Algodón peinado, tallas S a XL", html)

    def test_sugerencias_devuelven_foto_y_ganas(self):
        conn = Registro()
        fila = _oferta_row()
        fila["imagen"] = "foto.jpg"
        conn.ofertas = [fila]
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.get("/api/catalogo/sugerencias?q=cable")
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertTrue(data["ok"])
        (s,) = data["sugerencias"]
        self.assertEqual(s["nombre"], "Cable USB-C")
        self.assertEqual(s["imagen"], "/static/uploads/foto.jpg")
        self.assertEqual(s["ganas"], "$16.000")
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.get("/api/catalogo/sugerencias?q=x")
        self.assertEqual(r.get_json()["sugerencias"], [])

    def test_catalogo_dropdown_hooks(self):
        conn = Registro()
        conn.ofertas = [_oferta_row()]
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.get("/catalogo")
        html = r.get_data(as_text=True)
        self.assertIn('data-sugerencias="/api/catalogo/sugerencias"', html)
        self.assertIn('id="cbusq"', html)
        self.assertIn('id="csub-menu"', html)
        self.assertIn("marketplace/busqueda.css", html)
        self.assertIn("'Precio ' + item.precio", html)

    def test_catalogo_encabezado_con_logo(self):
        conn = Registro()
        conn.ofertas = [_oferta_row()]
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.get("/catalogo")
        html = r.get_data(as_text=True)
        self.assertIn('class="logo"', html)
        self.assertIn("logo-mark", html)
        self.assertIn("<strong>tuc-tuc</strong>", html)
        self.assertIn("<em>Catálogo</em>", html)

    def test_catalogo_foto_completa_sin_recorte(self):
        conn = Registro()
        conn.ofertas = [_oferta_row()]
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.get("/catalogo")
        html = r.get_data(as_text=True)
        self.assertIn(".catalogo .card img{width:100%;height:150px;object-fit:contain", html)

    def test_catalogo_anonimo_pide_alta(self):
        conn = Registro()
        conn.ofertas = [_oferta_row()]
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.get("/catalogo")
        html = r.get_data(as_text=True)
        self.assertIn("Quiero vender", html)
        self.assertNotIn("Mi enlace", html)

    def test_comprar_para_mi_vive_en_portal(self):
        # Decision Rafa 2026-12-02: la autocompra se mudó a la ficha del portal.
        conn = Registro()
        conn.ofertas = [_oferta_row()]
        conn.codigo = "N" * 24
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.get("/catalogo", headers=self._headers())
        html = r.get_data(as_text=True)
        self.assertNotIn("Comprar para mí", html)
        self.assertNotIn("js-comprar", html)

    def test_tarjeta_dos_acciones_homogenea(self):
        # Decision Rafa 2026-12-02: Compartir navega al portal (?oferta=&t=);
        # el menu de redes vive en el portal (pin test_vendedor_portal_oferta).
        for codigo in (None, "H" * 24):
            conn = Registro()
            conn.ofertas = [_oferta_row()]
            conn.codigo = codigo
            with patch.object(marketplace, "get_db_connection", return_value=conn):
                r = self.client.get("/catalogo", headers=self._headers())
            html = r.get_data(as_text=True)
            self.assertIn("js-copiar-enlace", html)
            self.assertIn("js-compartir", html)
            self.assertIn("Mi tablero", html)
            self.assertIn("/vendedor?oferta=", html)
            self.assertIn("window.open(", html)
            self.assertIn("'_blank'", html)
            self.assertIn("cAsegurar", html)
            self.assertNotIn(">Compartir<", html)
            self.assertNotIn("window.location.href = 'https://admin.tuc-tuc.co/vendedor", html)
            self.assertNotIn("Mi enlace", html)
            self.assertNotIn("linkzone", html)
            self.assertNotIn("js-enlace", html)
            self.assertNotIn("compartir-menu", html)
            self.assertNotIn("Comprar para mí", html)

    def test_mis_ventas_redirige_anonimo(self):
        r = self.client.get("/catalogo/mis-ventas")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/catalogo", r.headers["Location"])

    def test_mis_ventas_muestra_totales(self):
        conn = Registro()
        conn.enlaces = [{"codigo": "V" * 24, "activa": True, "creada_en": "2026-11-30",
                         "producto": "Cable USB-C", "negocio": "Tienda Prueba",
                         "ventas": 2, "ganado": Decimal("32000")}]
        conn.total = {"ganado": Decimal("32000"), "ventas": 2}
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.get("/catalogo/mis-ventas", headers=self._headers())
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("$32.000", html)
        self.assertIn("V" * 24, html)

    def test_ganas_calculo(self):
        self.assertEqual(marketplace._ganas_promotor(100000, 20, 80), "$16.000")
        self.assertEqual(marketplace._ganas_promotor("mal", 20, 80), "")

    def _con_sesion(self, tercero_id=38):
        with self.client.session_transaction() as sesion:
            sesion["chat_tercero_id"] = tercero_id

    def test_sesion_reconoce_usuario_preexistente(self):
        conn = Registro()
        conn.ofertas = [_oferta_row()]
        conn.sesion = {"id": 38, "nombre": "Rafa", "telefono": "3175718658", "direccion": ""}
        conn.fila_sesion = {"id": 38, "nombre": "Rafa", "telefono": "3175718658"}
        self._con_sesion(38)
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.get("/catalogo")
        html = r.get_data(as_text=True)
        self.assertIn("Hola Rafa", html)
        self.assertIn("Mis ventas", html)
        self.assertIn(marketplace.PROMOTOR + "=", ";".join(r.headers.getlist("Set-Cookie")))
        self.assertFalse(any("INSERT INTO terceros" in s for s, _ in conn.sql))

    def test_sesion_negocio_no_vincula(self):
        conn = Registro()
        conn.ofertas = [_oferta_row()]
        conn.sesion = {"id": 100, "nombre": "Tienda", "telefono": "", "direccion": ""}
        conn.fila_sesion = None
        self._con_sesion(100)
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.get("/catalogo")
        html = r.get_data(as_text=True)
        self.assertIn("Quiero vender", html)
        self.assertNotIn(marketplace.PROMOTOR + "=", ";".join(r.headers.getlist("Set-Cookie")))

    def test_mis_ventas_via_sesion(self):
        conn = Registro()
        conn.sesion = {"id": 38, "nombre": "Rafa", "telefono": "3175718658", "direccion": ""}
        conn.fila_sesion = {"id": 38, "nombre": "Rafa", "telefono": "3175718658"}
        conn.enlaces = [{"codigo": "S" * 24, "activa": True, "creada_en": "2026-11-30",
                         "producto": "Cable USB-C", "negocio": "Tienda Prueba",
                         "ventas": 1, "ganado": Decimal("16000")}]
        conn.total = {"ganado": Decimal("16000"), "ventas": 1}
        self._con_sesion(38)
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.get("/catalogo/mis-ventas")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Hola Rafa", r.get_data(as_text=True))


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
CREATE TEMP TABLE pedidos(id serial PRIMARY KEY, negocio_id integer, cliente_id integer, estado text);
CREATE TEMP TABLE pedido_items(pedido_id integer, producto_id integer, precio_unitario numeric, cantidad numeric);
CREATE TEMP TABLE marketplace_condiciones(
    producto_id integer, negocio_id integer, comision_pct numeric,
    parte_promotor_pct numeric, activa boolean);
CREATE TEMP TABLE marketplace_campanas(
    codigo text, producto_id integer, negocio_id integer, canal text,
    promotor_id integer, activa boolean);
CREATE TEMP TABLE marketplace_comisiones_pedido(
    pedido_id integer, producto_id integer, negocio_id integer, canal text,
    codigo_campana text, promotor_id integer, base_cop numeric, comision_pct numeric,
    promotor_cop numeric, tuctuc_cop numeric, PRIMARY KEY (pedido_id, producto_id));
INSERT INTO pedidos(id, negocio_id, cliente_id, estado) VALUES (9001, 100, 19, 'nuevo');
INSERT INTO pedido_items(pedido_id, producto_id, precio_unitario, cantidad)
    VALUES (9001, 5, 50000, 2);
INSERT INTO marketplace_condiciones(producto_id, negocio_id, comision_pct, parte_promotor_pct, activa)
    VALUES (5, 100, 20, 80, TRUE);
INSERT INTO marketplace_campanas(codigo, producto_id, negocio_id, canal, promotor_id, activa)
    VALUES ('AAAAAAAAAAAAAAAAAAAAAAAA', 5, 100, 'promotor', 19, TRUE);
"""


class AutocompraTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg2
        from app.db import PostgreSQLConnection
        try:
            cls.conn = PostgreSQLConnection(psycopg2.connect(_db_url(), connect_timeout=6))
        except Exception as e:
            raise unittest.SkipTest("Postgres local no disponible: %s" % e)
        cls.conn.execute(ESQUEMA)

    @classmethod
    def tearDownClass(cls):
        cls.conn.rollback()
        cls.conn.close()

    def test_autocompra_registra_comision_al_promotor(self):
        import json
        from app import marketplace_comisiones as comercial
        comercial.registrar_comisiones(
            self.conn, 9001, {"5": "AAAAAAAAAAAAAAAAAAAAAAAA"})
        fila = self.conn.execute(
            "SELECT * FROM marketplace_comisiones_pedido WHERE pedido_id=9001").fetchone()
        self.assertEqual(fila["canal"], "promotor")
        self.assertEqual(fila["promotor_id"], 19)
        self.assertEqual(fila["base_cop"], Decimal("100000"))
        self.assertEqual(fila["promotor_cop"], Decimal("16000"))
        self.assertEqual(fila["tuctuc_cop"], Decimal("4000"))
        # Idempotente: segundo registro no duplica.
        comercial.registrar_comisiones(
            self.conn, 9001, {"5": "AAAAAAAAAAAAAAAAAAAAAAAA"})
        n = self.conn.execute(
            "SELECT COUNT(*) c FROM marketplace_comisiones_pedido WHERE pedido_id=9001").fetchone()["c"]
        self.assertEqual(n, 1)


class MisVentasAnuladaTest(unittest.TestCase):
    # Pin regresion: mis-ventas excluye comisiones anuladas (P3 2026-12-02).
    def setUp(self):
        self.app = Flask(__name__, template_folder="../templates")
        self.app.secret_key = "llave-de-pruebas"
        self.app.register_blueprint(marketplace.bp)
        self.client = self.app.test_client()
        with self.app.test_request_context():
            self.galleta = marketplace._firma_promotor().dumps(
                {"nombre": "Pedro", "telefono": "3151112222", "promotor_id": 19})
        self.client.set_cookie(marketplace.PROMOTOR, self.galleta)

    def test_mis_ventas_filtra_anuladas(self):
        sqls = []

        class C:
            def execute(self, sql, params=()):
                sqls.append(sql)
                return self

            def fetchone(self):
                return {"ganado": 0, "ventas": 0}

            def fetchall(self):
                return []

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

        with patch.object(marketplace, "get_db_connection", return_value=C()):
            r = self.client.get("/catalogo/mis-ventas")
        self.assertEqual(r.status_code, 200)
        tocadas = [s for s in sqls if "marketplace_comisiones_pedido" in s]
        self.assertEqual(len(tocadas), 2)
        for s in tocadas:
            self.assertIn("anulada", s)


if __name__ == "__main__":
    unittest.main(verbosity=1)
