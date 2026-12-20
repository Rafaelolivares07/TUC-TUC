"""Resumen comercial de clientes de restaurantes sin crear nuevos terceros."""
from collections import Counter
import re

_GENERICOS = {"", "tercero ocasional", "venta en caja", "mostrador", "anonimo",
             "anónimo", "cliente general", "cliente en local", "consumo"}

def telefono_colombia(valor):
    """Identificador de contacto declarado en el pedido, no identidad verificada."""
    numero = re.sub(r"[^0-9]", "", str(valor or ""))
    if len(numero) == 12 and numero.startswith("57"):
        numero = numero[2:]
    return numero if len(numero) == 10 and numero.startswith("3") else None


def resumir_clientes(filas, limite=200):
    clientes = {}
    sin_contacto = 0
    total = 0
    for fila in filas:
        total += 1
        telefono = telefono_colombia(fila["telefono_cliente"])
        nombre = str(fila["nombre_cliente"] or "").strip()
        if not telefono or nombre.casefold() in _GENERICOS:
            sin_contacto += 1
            continue
        dia = str(fila["dia"])
        cliente = clientes.setdefault(telefono, {
            "nombre": nombre, "dias": set(), "ultima": dia, "productos": Counter(),
        })
        cliente["dias"].add(dia)
        if dia > cliente["ultima"]:
            cliente["ultima"] = dia
            cliente["nombre"] = nombre
        if fila["plato_nombre"]:
            cliente["productos"][fila["plato_nombre"]] += float(fila["cantidad"] or 1)
    resultado = []
    for telefono, cliente in clientes.items():
        preferido = sorted(cliente["productos"], key=lambda p: (-cliente["productos"][p], p))
        resultado.append({
            "nombre": cliente["nombre"],
            "telefono": "••••••" + telefono[-4:],
            "dias_compra": len(cliente["dias"]),
            "ultima_compra": cliente["ultima"],
            "producto_preferido": preferido[0] if preferido else "",
        })
    resultado.sort(key=lambda c: (c["dias_compra"], c["ultima_compra"], c["nombre"]), reverse=True)
    return {
        "contactos": len(resultado),
        "recurrentes": sum(c["dias_compra"] > 1 for c in resultado),
        "lineas_cobradas": total,
        "lineas_sin_contacto": sin_contacto,
        "clientes": resultado[:limite],
        "truncado": len(resultado) > limite,
    }
