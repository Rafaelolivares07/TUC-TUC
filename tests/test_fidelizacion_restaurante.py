import unittest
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

if __name__ == '__main__':
    unittest.main()
