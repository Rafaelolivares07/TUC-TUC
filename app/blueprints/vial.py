"""API vial: estado del grafo, ruta y tarifa (trazos V1 TukTuk)."""
from flask import Blueprint, jsonify, request

from .. import vial as vial_mod
from ..db import get_db_connection

bp = Blueprint("vial", __name__)


def _coord(valor, limite):
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return None
    if abs(numero) > limite:
        return None
    return numero


@bp.get("/api/vial/estado")
def estado():
    vial_mod.asegurar_vial()
    with get_db_connection() as conn:
        inter = conn.execute("SELECT COUNT(*) AS n FROM intersecciones_cali").fetchone()["n"]
        conex = conn.execute("SELECT COUNT(*) AS n FROM conexiones_via").fetchone()["n"]
        peajes = conn.execute("SELECT COUNT(*) AS n FROM peajes").fetchone()["n"]
    return jsonify(ok=True, intersecciones=int(inter), conexiones=int(conex), peajes=int(peajes))


@bp.get("/api/vial/ruta")
def ruta():
    o_lat = _coord(request.args.get("o_lat"), 90)
    o_lon = _coord(request.args.get("o_lon"), 180)
    d_lat = _coord(request.args.get("d_lat"), 90)
    d_lon = _coord(request.args.get("d_lon"), 180)
    if None in (o_lat, o_lon, d_lat, d_lon):
        return jsonify(ok=False, error="Coordenadas invalidas."), 400
    vial_mod.asegurar_vial()
    with get_db_connection() as conn:
        hallada = vial_mod.ruta_con_fallback(conn, o_lat, o_lon, d_lat, d_lon)
    if not hallada:
        return jsonify(ok=False, error="Sin ruta."), 404
    resp = {"ok": True, "distancia_metros": hallada["distancia_metros"], "fuente": hallada["fuente"]}
    if request.args.get("geo") == "1":
        resp["geometria"] = hallada["geometria"]
    return jsonify(resp)


@bp.post("/api/vial/tarifa")
def tarifa():
    data = request.get_json(silent=True) or {}
    try:
        with get_db_connection() as conn:
            calc = vial_mod.calcular_tarifa(
                conn,
                data.get("tipo_servicio"),
                distancia_km=data.get("distancia_km"),
                horas=data.get("horas_acompanamiento"),
                o_lat=data.get("o_lat"),
                o_lon=data.get("o_lon"),
                d_lat=data.get("d_lat"),
                d_lon=data.get("d_lon"),
                fecha_programada=data.get("fecha_programada"),
            )
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 400
    return jsonify(ok=True, tarifa=calc["tarifa"], desglose=calc["desglose"])
