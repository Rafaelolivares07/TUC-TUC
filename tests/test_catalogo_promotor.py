"""Pin: catalogo de promotores P1 (alta, enlaces, autocompra, mis ventas).

Corre con:  cd tests ; $env:PYTHONPATH='..' ; python test_catalogo_promotor.py
El test de autocompra usa Postgres local (TEST_DATABASE_URL o ../.env) con
tablas TEMP que sombrean a las reales; todo se revierte (cero escrituras).
"""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4
from decimal import Decimal
from unittest.mock import patch

from flask import Blueprint, Flask
from werkzeug.security import generate_password_hash

from app import marketplace_comisiones as comercial
from app.blueprints import auth, marketplace, vendedor
from app.db import PostgreSQLConnection


class Registro:
    def __init__(self):
        self.sql = []
        self.ficha = None
        self.tercero = None
        self.nuevo_id = 51
        self.codigo = None
        self.ofertas = []
        self.enlaces = []
        self.estados = []
        self.sesion = {"id": 19, "nombre": "Pedro", "telefono": "3151112222", "direccion": ""}
        self.fila_sesion = self.sesion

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
        return None

    def fetchall(self):
        s = self._u
        if "pin_fallos" in s and self.tercero:
            return [dict(self.tercero, pin_fallos=0, bloqueado=False, vencido=False)]
        if "GROUP BY 1" in s and "marketplace_comisiones_pedido" in s:
            return self.estados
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
        self.enterContext(patch.object(marketplace.comercial, "asegurar_comisiones"))
        self.app = Flask(__name__, template_folder="../templates")
        self.app.secret_key = "llave-de-pruebas"
        self.app.config.update(SESSION_COOKIE_SECURE=True)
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
            self.token = marketplace._firma("catalogo-csrf").dumps(19)

    def _headers(self):
        self._con_sesion(19)
        return {}

    def test_alta_crea_tercero_y_cookie_segura(self):
        conn = Registro()
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.post("/api/catalogo/promotor",
                                 json={"nombre": "Pedro", "telefono": "315 111 2222", "pin": "1234"})
        self.assertEqual(r.json, {"ok": True, "promotor_id": 51, "tercero_id": 51, "nombre": "Nuevo"})
        cookie = r.headers["Set-Cookie"]
        self.assertIn("session=", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("Secure", cookie)
        self.assertNotIn("Domain=", cookie)
        self.assertTrue(any("pg_advisory_xact_lock" in s for s, _ in conn.sql))

    def test_alta_reutiliza_tercero_existente(self):
        conn = Registro()
        conn.tercero = {"id": 19, "nombre": "Pedro", "pin_seguridad": generate_password_hash("1234")}
        with patch.object(marketplace, "get_db_connection", return_value=conn):
            r = self.client.post("/api/catalogo/promotor",
                                 json={"telefono": "3151112222", "pin": "1234"})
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

    def test_tarjeta_comparte_y_abre_tablero_sin_reemplazar_catalogo(self):
        for codigo in (None, "H" * 24):
            conn = Registro()
            conn.ofertas = [_oferta_row()]
            conn.codigo = codigo
            with patch.object(marketplace, "get_db_connection", return_value=conn):
                r = self.client.get("/catalogo", headers=self._headers())
            html = r.get_data(as_text=True)
            self.assertIn(">Compartir<", html)
            self.assertIn(">Tomar pedido<", html)
            self.assertNotIn(">Comprar para mí<", html)
            self.assertIn("window.open(tablero.href, '_blank', 'noopener')", html)
            self.assertIn("navigator.share({url: url})", html)
            self.assertIn("navigator.clipboard.writeText(url)", html)
            self.assertIn("tablero.searchParams.set('volver'", html)
            self.assertNotIn("encodeURIComponent(token)", html)

    def test_mis_ventas_redirige_anonimo(self):
        r = self.client.get("/catalogo/mis-ventas")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/catalogo", r.headers["Location"])

    def test_mis_ventas_muestra_totales(self):
        conn = Registro()
        conn.enlaces = [{"codigo": "V" * 24, "activa": True, "creada_en": "2026-11-30",
                         "producto": "Cable USB-C", "negocio": "Tienda Prueba",
                         "visitas": 8, "pagos_por_enlace": 2}]
        conn.estados = [{"estado": "lista", "valor": Decimal("32000"), "pedidos": 2}]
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
        self.assertFalse(r.headers.getlist("Set-Cookie"))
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
        self.assertFalse(r.headers.getlist("Set-Cookie"))

    def test_mis_ventas_via_sesion(self):
        conn = Registro()
        conn.sesion = {"id": 38, "nombre": "Rafa", "telefono": "3175718658", "direccion": ""}
        conn.fila_sesion = {"id": 38, "nombre": "Rafa", "telefono": "3175718658"}
        conn.enlaces = [{"codigo": "S" * 24, "activa": True, "creada_en": "2026-11-30",
                         "producto": "Cable USB-C", "negocio": "Tienda Prueba",
                         "visitas": 4, "pagos_por_enlace": 1}]
        conn.estados = [{"estado": "pagada", "valor": Decimal("16000"), "pedidos": 1}]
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

        with patch.object(marketplace, "get_db_connection", return_value=C()), \
                patch.object(marketplace, "datos_promotor", return_value={"promotor_id": 19, "nombre": "Pedro"}), \
                patch.object(marketplace.comercial, "asegurar_comisiones"):
            r = self.client.get("/catalogo/mis-ventas")
        self.assertEqual(r.status_code, 200)
        tocadas = [s for s in sqls if "marketplace_comisiones_pedido" in s]
        self.assertEqual(len(tocadas), 2)
        for s in tocadas:
            self.assertIn("anulada", s)



class PedidoPromotorTest(unittest.TestCase):
    def setUp(self):
        import psycopg2
        from psycopg2.extensions import parse_dsn

        dsn = os.environ.get("TEST_DATABASE_URL")
        if not dsn or parse_dsn(dsn).get("host") not in ("127.0.0.1", "localhost", "::1"):
            self.skipTest("Se requiere PostgreSQL local en TEST_DATABASE_URL")
        self.esquema = "vendedor_test_" + uuid4().hex
        self.conectar = lambda: PostgreSQLConnection(psycopg2.connect(
            dsn, connect_timeout=5, options="-c search_path=" + self.esquema))
        with PostgreSQLConnection(psycopg2.connect(dsn, connect_timeout=5)) as conn:
            conn.execute("CREATE SCHEMA " + self.esquema)
            conn.commit()
        self.addCleanup(self.eliminar_esquema)
        with self.conectar() as conn:
            conn.execute("""
                CREATE TABLE terceros(id serial PRIMARY KEY,nombre text,telefono text,
                    tipo_tercero text,es_empresa boolean,pin_seguridad text);
                CREATE TABLE productos(id int PRIMARY KEY, nombre text);
                CREATE TABLE tiendas(tercero_id int,nombre text);
                CREATE TABLE restaurantes(tercero_id int,nombre text);
                CREATE TABLE pedidos(id serial PRIMARY KEY,negocio_id int,cliente_id int,
                    nombre_cliente text,telefono_cliente text,estado text,total numeric,
                    subtotal_productos numeric,fecha timestamp,tipo text);
                CREATE TABLE pedido_items(pedido_id int,producto_id int,nombre_producto text,
                    cantidad numeric,precio_unitario numeric);
                CREATE TABLE contactos(id serial PRIMARY KEY,negocio_id int,tercero_id int,
                    nombre text,telefono text);
                CREATE TABLE movimientos_inventario(negocio_id int,producto_id int,tipo text);
                INSERT INTO terceros(id,nombre,telefono) VALUES (19,'Promotor','3151112222'),(100,'Tienda','');
                INSERT INTO productos(id,nombre) VALUES (5,'Cable');
            """)
            conn.commit()
            vendedor._asegurar_temporal_impl(conn)
            vendedor._asegurar_temporal2_impl(conn)
        self.enterContext(patch.object(comercial, "get_db_connection", self.conectar))
        self.enterContext(patch.object(marketplace, "get_db_connection", self.conectar))
        self.enterContext(patch.object(vendedor, "get_db_connection", self.conectar))
        self.enterContext(patch.object(comercial, "asegurar_comisiones"))
        self.enterContext(patch.object(vendedor, "_asegurar_temporal"))
        comercial._crear_tablas()
        comercial._anulada_p3()
        comercial._seguimiento_p4()
        self.ficha = {"tipo": "productos", "id": 5, "negocio_id": 100, "nombre": "Cable",
                      "categoria": "Accesorios", "negocio": "Tienda", "slug": "tienda",
                      "precio": 20000, "imagen": ""}
        self.enterContext(patch.object(marketplace, "_ficha_campana", return_value=self.ficha))
        with self.conectar() as conn:
            conn.execute("INSERT INTO marketplace_condiciones VALUES (5,100,20,80,TRUE)")
            conn.commit()
        self.app = Flask(__name__, template_folder="../templates")
        self.app.secret_key = "solo-pruebas"
        self.app.register_blueprint(vendedor.bp)
        self.app.register_blueprint(marketplace.bp)
        self.app.add_url_rule("/t/<slug>", "tiendas.tienda_publica", lambda slug: slug)

    def eliminar_esquema(self):
        with self.conectar() as conn:
            conn.execute("DROP SCHEMA " + self.esquema + " CASCADE")
            conn.commit()

    def cliente(self):
        cliente = self.app.test_client()
        with cliente.session_transaction() as sesion:
            sesion.update(usuario_id=19, marketplace_pin_id=19, rol="Cliente")
        return cliente

    def test_actualiza_precio_y_evitar_confirmacion_duplicada(self):
        cliente = self.cliente()
        respuesta = cliente.post("/api/vendedor/temporal/agregar", json={"producto_id": 5})
        self.assertEqual(respuesta.status_code, 200, respuesta.json)
        pedido = respuesta.json["pedido"]
        self.assertEqual(pedido["subtotales"], [{"nombre": "Tienda", "subtotal": 20000.0}])
        linea = "/api/vendedor/temporal/linea/" + str(pedido["lineas"][0]["id"])
        self.assertEqual(cliente.post(linea + "/contacto", json={"nuevo": {
            "nombre": "Cliente", "telefono": "3100000010"}}).status_code, 200)
        url = "/api/vendedor/temporal/" + str(pedido["id"])
        self.ficha["precio"] = 22000
        self.assertEqual(cliente.post(url + "/confirmar", json={}).status_code, 409)
        actual = cliente.get("/api/vendedor/temporal/actual").json["pedido"]
        self.assertEqual(actual["total"], 22000)
        self.assertEqual(actual["lineas"][0]["ganas"], 3520)

        def confirmar():
            return self.cliente().post(url + "/confirmar", json={})

        with ThreadPoolExecutor(max_workers=2) as pool:
            respuestas = [pool.submit(confirmar) for _ in range(2)]
            a, b = [r.result(timeout=10) for r in respuestas]
        self.assertEqual(a.status_code, 200, a.json)
        self.assertEqual(b.status_code, 200, b.json)
        self.assertEqual(a.json, b.json)
        self.assertEqual(cliente.post(linea + "/marca", json={"pagado": True}).status_code, 200)
        fila = cliente.get(url).json["pedido"]["lineas"][0]
        self.assertEqual(fila["contacto_nombre"], "Cliente")
        self.assertTrue(fila["pagado"])
        self.assertTrue(fila["pagado_en"])
        self.assertIn("despacho_hasta", cliente.get("/api/vendedor/temporales").json["pedidos"][0]["limites"])
        with self.conectar() as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM pedidos").fetchone()["n"], 1)
            comision = conn.execute("SELECT promotor_cop FROM marketplace_comisiones_pedido").fetchone()
            self.assertEqual(comision["promotor_cop"], 3520)
        self.verificar_liquidacion(a.json["pedidos"][0])

    def test_compra_personal_convive_con_otro_destinatario(self):
        cliente = self.cliente()
        agregar = "/api/vendedor/temporal/agregar"
        pedido = cliente.post(agregar, json={"producto_id": 5}).json["pedido"]
        linea = "/api/vendedor/temporal/linea/" + str(pedido["lineas"][0]["id"])
        self.assertEqual(cliente.post(linea + "/contacto", json={"para_mi": True}).status_code, 200)
        pedido = cliente.post(agregar, json={"producto_id": 5}).json["pedido"]
        propia, otra = pedido["lineas"]
        self.assertEqual(propia["cantidad"], 1)
        self.assertTrue(propia["para_mi"])
        self.assertFalse(otra["para_mi"])
        self.assertEqual(otra["cantidad"], 1)
        destino = "/api/vendedor/temporal/linea/" + str(otra["id"]) + "/contacto"
        self.assertEqual(cliente.post(destino, json={"nuevo": {
            "nombre": "Otro cliente", "telefono": "3100000010"}}).status_code, 200)
        url = "/api/vendedor/temporal/" + str(pedido["id"])
        self.assertEqual(cliente.post(url + "/confirmar", json={}).status_code, 200)
        propia, otra = cliente.get(url).json["pedido"]["lineas"]
        self.assertTrue(propia["para_mi"])
        self.assertIsNone(propia["contacto_id"])
        self.assertEqual(otra["contacto_nombre"], "Otro cliente")

    def verificar_liquidacion(self, pedido):
        with self.conectar() as conn:
            codigo = conn.execute("SELECT codigo FROM marketplace_campanas").fetchone()["codigo"]
        visitante = self.app.test_client()
        visita = "/marketplace?campana=" + codigo
        with patch.object(marketplace, "_render_oferta_compra", return_value="Oferta"):
            self.assertEqual(visitante.head(visita).status_code, 200)
            visitante = self.app.test_client()
            headers = {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
            for _ in range(2):
                self.assertEqual(visitante.get(visita, headers=headers).status_code, 200)
        with self.conectar() as conn:
            self.assertEqual(conn.execute("SELECT visitas FROM marketplace_campanas").fetchone()["visitas"], 1)
        for accion in ("verificar_cobro", "registrar_liquidacion"):
            with self.app.test_request_context(method="POST"):
                token = marketplace._firma("campanas-csrf").dumps(42)
            with self.app.test_request_context(method="POST", data={
                "accion": accion, "pedido": pedido, "token": token
            }), self.conectar() as conn:
                self.assertEqual(marketplace._guardar_campana(conn, self.ficha, None, 42).status_code, 303)
        with patch.object(marketplace, "datos_promotor", return_value={"promotor_id": 19, "nombre": "Promotor"}):
            ventas = self.cliente().get("/catalogo/mis-ventas")
        self.assertEqual(ventas.status_code, 200)
        self.assertIn("Comisión pagada<br><strong>$3.520", ventas.get_data(as_text=True))

    def test_pin_compartido_y_bloqueo_de_reintentos(self):
        from werkzeug.security import generate_password_hash

        marketplace._asegurar_intentos_pin()
        with self.conectar() as conn:
            conn.execute("UPDATE terceros SET pin_seguridad=%s WHERE id=19", (generate_password_hash("1234"),))
            conn.commit()
        cliente = self.app.test_client()
        def entrar(pin):
            return cliente.post("/api/catalogo/promotor", json={"telefono": "+57 3151112222", "pin": pin})
        self.assertEqual(entrar("1234").json["promotor_id"], 19)
        self.assertEqual(cliente.get("/api/vendedor/temporal/actual").status_code, 200)
        for _ in range(5):
            self.assertEqual(entrar("7777").status_code, 401)
        self.assertEqual(entrar("1234").status_code, 429)

if __name__ == "__main__":
    unittest.main(verbosity=1)
