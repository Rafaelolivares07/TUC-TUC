"""Resumen comercial de clientes de restaurantes sin crear nuevos terceros."""
from collections import Counter
from datetime import date
import re

_GENERICOS = {"", "tercero ocasional", "venta en caja", "mostrador", "anonimo",
             "anónimo", "cliente general", "cliente en local", "consumo"}

# Mantener una fila por pedido. Los pagos divididos y los artículos se agrupan
# por separado antes de unirlos para no multiplicar cantidades ni cobros.
COMPRAS = """
    WITH periodo AS (
        SELECT id, nombre_cliente, telefono_cliente, created_at, plato_id, cantidad,
               estado, total, tipo_documento_id, negocio_id
        FROM pedidos
        WHERE restaurante_id = %s AND (negocio_id IS NULL OR negocio_id = %s)
          AND created_at >= CURRENT_DATE - %s AND created_at < CURRENT_DATE + 1
          AND (estado = 'cobrado' OR (estado IS NULL AND total > 0))
    ), cobrados AS (
        SELECT p.* FROM periodo p
        WHERE p.estado = 'cobrado' OR (
            EXISTS (SELECT 1 FROM tipos_documento_negocio t
                    WHERE t.id = p.tipo_documento_id AND t.negocio_id = p.negocio_id
                      AND t.tipo_movimiento = 'venta')
            AND (SELECT SUM(pp.monto) FROM pedido_pagos pp
                 WHERE pp.pedido_id = p.id) >= p.total
        )
    ), items AS (
        SELECT i.pedido_id, json_agg(json_build_array(i.nombre_producto, i.cantidad)) AS productos
        FROM pedido_items i JOIN cobrados c ON c.id = i.pedido_id
        WHERE i.cantidad > 0 AND NULLIF(TRIM(i.nombre_producto), '') IS NOT NULL
        GROUP BY i.pedido_id
    )
    SELECT c.nombre_cliente, c.telefono_cliente, c.created_at::date AS dia,
           pr.nombre AS plato_nombre, c.cantidad, i.productos
    FROM cobrados c
    LEFT JOIN items i ON i.pedido_id = c.id
    LEFT JOIN productos pr ON pr.id = c.plato_id AND pr.negocio_id = %s
    ORDER BY c.created_at DESC, c.id DESC
"""


def telefono_colombia(valor):
    """Identificador de contacto declarado en el pedido, no identidad verificada."""
    numero = re.sub(r"[^0-9]", "", str(valor or ""))
    if len(numero) == 12 and numero.startswith("57"):
        numero = numero[2:]
    return numero if len(numero) == 10 and numero.startswith("3") else None


def resumir_clientes(filas, limite=200, hoy=None):
    clientes = {}
    populares = Counter()
    sin_contacto = 0
    total = 0
    for fila in filas:
        total += 1
        productos = fila.get("productos") or [(fila["plato_nombre"], fila["cantidad"])]
        unidades = Counter()
        for producto, cantidad in productos:
            if producto and (cantidad is None or cantidad > 0):
                unidades[producto] += int(cantidad if cantidad is not None else 1)
        populares.update(unidades)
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
        cliente["productos"].update(unidades)
    resultado = []
    for telefono, cliente in clientes.items():
        preferido = sorted(cliente["productos"], key=lambda p: (-cliente["productos"][p], p))
        resultado.append({
            "nombre": cliente["nombre"],
            "dias_desde_compra": (hoy - date.fromisoformat(cliente["ultima"])).days if hoy else None,
            "telefono": "••••••" + telefono[-4:],
            "dias_compra": len(cliente["dias"]),
            "ultima_compra": cliente["ultima"],
            "producto_preferido": preferido[0] if preferido else "",
        })
    resultado.sort(key=lambda c: (c["dias_compra"], c["ultima_compra"], c["nombre"]), reverse=True)
    return {
        "contactos": len(resultado),
        "mas_vendidos": [{"nombre": nombre, "unidades": n}
                         for nombre, n in populares.most_common(3)],
        "sin_volver_30": sum((c["dias_desde_compra"] or 0) >= 30 for c in resultado),
        "recurrentes": sum(c["dias_compra"] > 1 for c in resultado),
        "lineas_cobradas": total,
        "lineas_sin_contacto": sin_contacto,
        "clientes": resultado[:limite],
        "truncado": len(resultado) > limite,
    }
