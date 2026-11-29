"""Buscador clinico de la drogueria: sintoma/diagnostico -> medicamentos -> ofertas. Publico, stdlib+flask."""
from decimal import Decimal

from flask import Blueprint, jsonify, request

bp = Blueprint("farmacia", __name__)
NEGOCIO_DROGUERIA = 178


def _like(q):
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def buscar_clinico(conn, q, limite=50):
    """Match clinico que expande a TODAS las ofertas del medicamento (regla Rafa)."""
    patron = _like(q)
    sintomas = conn.execute(
        'SELECT id, nombre FROM "SINTOMAS" WHERE nombre ILIKE %s OR descripcion_lower ILIKE %s'
        " ORDER BY id LIMIT 10", (patron, patron)).fetchall()
    diagnosticos = conn.execute(
        'SELECT id, descripcion FROM "DIAGNOSTICOS" WHERE descripcion ILIKE %s'
        " ORDER BY id LIMIT 10", (patron,)).fetchall()
    directos = conn.execute(
        'SELECT id, nombre FROM "MEDICAMENTOS" WHERE nombre ILIKE %s'
        " ORDER BY id LIMIT 10", (patron,)).fetchall()
    ids_directos = [r["id"] for r in directos]
    ids_sint = [r["id"] for r in sintomas]
    ids_diag = [r["id"] for r in diagnosticos]
    meds = set(ids_directos)
    if ids_sint:
        meds.update(r["medicamento_id"] for r in conn.execute(
            'SELECT DISTINCT medicamento_id FROM "MEDICAMENTO_SINTOMA" WHERE sintoma_id = ANY(%s)',
            (ids_sint,)).fetchall())
    if ids_diag:
        meds.update(r["medicamento_id"] for r in conn.execute(
            'SELECT DISTINCT medicamento_id FROM "DIAGNOSTICO_MEDICAMENTO" WHERE diagnostico_id = ANY(%s)',
            (ids_diag,)).fetchall())
    ofertas = []
    if meds:
        ofertas = conn.execute(
            """SELECT p.id, p.nombre, p.precio, p.imagen, p.descripcion, p.categoria,
                      p.medicamento_id, t.nombre AS tienda, t.slug AS tienda_slug
               FROM productos p JOIN tiendas t ON t.tercero_id = p.negocio_id
              WHERE p.medicamento_id = ANY(%s) AND t.activo IS TRUE
                AND (t.fecha_vence IS NULL OR t.fecha_vence >= CURRENT_DATE)
                AND p.disponible IS TRUE AND p.precio > 0
              ORDER BY CASE WHEN p.medicamento_id = ANY(%s) THEN 0 ELSE 1 END, p.precio
              LIMIT %s""", (sorted(meds), ids_directos or [-1], limite)).fetchall()
    return {"sintomas": _jsonable(sintomas), "diagnosticos": _jsonable(diagnosticos),
            "medicamentos": _jsonable(directos), "ofertas": _jsonable(ofertas),
            "total": len(ofertas)}


def _jsonable(rows):
    """PostgreSQLRow/Decimal -> dict/float (jsonify no los serializa)."""
    out = []
    for r in rows:
        d = dict(r.items()) if hasattr(r, "items") else dict(r)
        for k, v in d.items():
            if isinstance(v, Decimal):
                d[k] = float(v)
        out.append(d)
    return out


@bp.get("/api/farmacia/buscar")
def api_farmacia_buscar():
    q = (request.args.get("q") or "").strip()
    try:
        limite = max(1, min(int(request.args.get("limite", 50)), 200))
    except ValueError:
        return jsonify({"ok": False, "error": "limite invalido"}), 400
    if len(q) < 2:
        return jsonify({"ok": False, "error": "q minimo 2 caracteres"}), 400
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        data = buscar_clinico(conn, q, limite)
    finally:
        try:
            conn.close()
        except Exception:
            pass
    data.update({"ok": True, "q": q})
    return jsonify(data)
