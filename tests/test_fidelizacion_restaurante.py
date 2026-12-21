import unittest
from datetime import date
from app.fidelizacion_restaurante import resumir_clientes, telefono_colombia

def fila(nombre, tel, dia, plato=None, cantidad=1):
    return dict(nombre_cliente=nombre, telefono_cliente=tel, dia=dia, plato_nombre=plato, cantidad=cantidad)

class TestFidelizacion(unittest.TestCase):
    def test_telefono(self):
        self.assertEqual(telefono_colombia("+57 300 123 4567"), "3001234567")
        self.assertIsNone(telefono_colombia("123"))
        self.assertIsNone(telefono_colombia("0000000000"))

    def test_dias_y_productos(self):
        r = resumir_clientes([
            fila("Ana", "3001234567", "2026-12-19", "Pollo", 2),
            fila("Ana", "+57 300 123 4567", "2026-12-19", "Bondiola"),
            fila("Ana", "3001234567", "2026-12-18", "Pollo"),
            fila("Tercero Ocasional", "", "2026-12-19"),
            fila("Ana", "3011234567", "2026-12-19", "Pollo"),
        ])
        self.assertEqual((r["contactos"], r["recurrentes"], r["lineas_cobradas"], r["lineas_sin_contacto"]), (2,1,5,1))
        self.assertEqual(r["clientes"][0]["dias_compra"], 2)
        self.assertEqual(r["clientes"][0]["producto_preferido"], "Pollo")
        self.assertEqual(r["clientes"][0]["telefono"], "••••••4567")
        self.assertNotIn("3001234567", str(r))

    def test_vacio_y_limite(self):
        self.assertEqual(resumir_clientes([])["contactos"], 0)
        r = resumir_clientes([fila("A","3001234567","2026-12-19"),fila("B","3011234567","2026-12-19")], limite=1)
        self.assertTrue(r["truncado"])
        self.assertEqual(r["contactos"], 2)

    def test_ausencia_y_dias(self):
        filas = [
            fila("Luz", "3001234567", "2026-12-01"),
            fila("Luz", "3001234567", "2026-11-30"),
            fila("Sol", "3102345678", "2026-12-02"),
        ]
        r = resumir_clientes(iter(filas), hoy=date(2026, 12, 31))
        self.assertEqual(r["sin_volver_30"], 1)
        self.assertEqual([c["dias_desde_compra"] for c in r["clientes"]], [30, 29])

    def test_articulos_sin_duplicar_pedidos(self):
        a = fila("Luz", "3001234567", "2026-12-01", "No sumar dos veces", 2)
        a["productos"] = [["Pan", 2], ["Café", 1], ["Pan", 1]]
        b = fila("Tercero ocasional", "", "2026-12-02", "Café", 4)
        r = resumir_clientes([a, b])
        self.assertEqual((r["lineas_cobradas"], r["lineas_sin_contacto"]), (2, 1))
        self.assertEqual(r["clientes"][0]["producto_preferido"], "Pan")
        self.assertEqual(r["mas_vendidos"], [{"nombre": "Café", "unidades": 5},
                                             {"nombre": "Pan", "unidades": 3}])

    def test_permiso_coincide_con_pestana(self):
        from flask import Flask, session
        from app.blueprints.restaurantes import _puede_ver_clientes
        rest = dict(admin_id=41, tercero_id=42)
        app = Flask(__name__)
        app.secret_key = 'test-session-only'
        with app.test_request_context():
            session["restaurante_token"] = "solo-panel"
            self.assertFalse(_puede_ver_clientes(rest))
            for uid in (41,42):
                session["usuario_id"] = uid
                self.assertTrue(_puede_ver_clientes(rest))
            session["usuario_id"] = 43
            self.assertFalse(_puede_ver_clientes(rest))
            session["rol"] = "Administrador"
            self.assertTrue(_puede_ver_clientes(rest))


if __name__ == '__main__':
    unittest.main()
