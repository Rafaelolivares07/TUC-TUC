"""API vial: estado del grafo, ruta y tarifa (trazos V1 TukTuk)."""
from flask import Blueprint, jsonify, request

from .. import vial as vial_mod
from ..db import get_db_connection

from .auth import admin_required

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


@bp.get("/api/admin/conexiones-via/stats")
@admin_required
def admin_conexiones_stats():
    vial_mod.asegurar_vial()
    with get_db_connection() as conn:
        return jsonify(ok=True, stats=vial_mod.stats_conexiones(conn))


@bp.get("/api/admin/conexiones-via/distribucion")
@admin_required
def admin_conexiones_distribucion():
    vial_mod.asegurar_vial()
    with get_db_connection() as conn:
        return jsonify(ok=True, **vial_mod.distribucion_conexiones(conn))


@bp.get("/api/admin/conexiones-via")
@admin_required
def admin_conexiones_listar():
    vial_mod.asegurar_vial()
    args = request.args
    with get_db_connection() as conn:
        filas = vial_mod.listar_conexiones(
            conn,
            min_vt=args.get("min_transitado", 1, type=int),
            max_vt=args.get("max_transitado", 0, type=int),
            fuente=args.get("fuente"),
            limite=args.get("limite", 0, type=int),
        )
    return jsonify(ok=True, conexiones=filas, total=len(filas))


@bp.delete("/api/admin/conexiones-via/<int:cid>")
@admin_required
def admin_conexiones_eliminar(cid):
    vial_mod.asegurar_vial()
    with get_db_connection() as conn:
        vial_mod.eliminar_conexion(conn, cid)
    return jsonify(ok=True, mensaje="Conexión eliminada")


@bp.get("/api/admin/peajes")
@admin_required
def admin_peajes_listar():
    vial_mod.asegurar_vial()
    with get_db_connection() as conn:
        return jsonify(ok=True, peajes=vial_mod.listar_peajes(conn))


@bp.post("/api/admin/peajes")
@admin_required
def admin_peajes_crear():
    data = request.get_json(silent=True) or {}
    vial_mod.asegurar_vial()
    try:
        with get_db_connection() as conn:
            peaje = vial_mod.crear_peaje(
                conn, data.get("nombre"), data.get("lat"), data.get("lon"),
                tarifa=data.get("tarifa", 0), direccion=data.get("direccion", 0),
                radio=data.get("radio_deteccion", 50),
            )
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 400
    return jsonify(ok=True, peaje=peaje)


@bp.put("/api/admin/peajes/<int:pid>")
@admin_required
def admin_peajes_actualizar(pid):
    data = request.get_json(silent=True) or {}
    vial_mod.asegurar_vial()
    try:
        with get_db_connection() as conn:
            vial_mod.actualizar_peaje(conn, pid, data)
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 400
    return jsonify(ok=True, mensaje="Peaje actualizado")


@bp.delete("/api/admin/peajes/<int:pid>")
@admin_required
def admin_peajes_eliminar(pid):
    vial_mod.asegurar_vial()
    with get_db_connection() as conn:
        vial_mod.eliminar_peaje(conn, pid)
    return jsonify(ok=True, mensaje="Peaje eliminado")


@bp.post("/api/vial/geocode")
@admin_required
def vial_geocode():
    data = request.get_json(silent=True) or {}
    texto = (data.get("texto") or "").strip()
    if not texto:
        return jsonify(ok=False, error="Texto requerido."), 400
    coords = vial_mod.coords_desde_texto(texto)
    if coords:
        return jsonify(ok=True, lat=coords[0], lon=coords[1], fuente="link")
    coords = vial_mod.geocode_direccion(texto)
    if coords:
        return jsonify(ok=True, lat=coords[0], lon=coords[1], fuente="nominatim")
    return jsonify(ok=False, error="Sin resultados."), 404
