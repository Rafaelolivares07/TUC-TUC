"""API vial: estado del grafo, ruta y tarifa (trazos V1 TukTuk)."""
from flask import Blueprint, jsonify, make_response, redirect, render_template, request, session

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


# ---------------------------------------------------------------------------
# Colaboradores y solicitudes (port V1 acordeon admin_parametros 2026-12-07).
# ---------------------------------------------------------------------------

def _tercero_sesion(conn):
    """chat_tercero_id manda; usuario_id solo si es tercero real y no admin."""
    tid = session.get("chat_tercero_id")
    if type(tid) is int and tid > 0:
        return tid
    uid = session.get("usuario_id")
    if type(uid) is int and uid > 0 and session.get("rol") != "Administrador":
        row = conn.execute("SELECT id FROM terceros WHERE id = %s", (uid,)).fetchone()
        if row:
            return row["id"]
    return None


@bp.get("/api/colaboradores-entrega")
@admin_required
def rep_listar():
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        return jsonify(ok=True, colaboradores=vial_mod.listar_colaboradores(conn))


@bp.post("/api/colaboradores-entrega")
@admin_required
def rep_agregar():
    data = request.get_json(silent=True) or {}
    vial_mod.asegurar_transporte()
    try:
        with get_db_connection() as conn:
            vial_mod.agregar_colaborador(conn, data.get("tercero_id"), data.get("telefono"))
    except LookupError:
        return jsonify(ok=False, error="Tercero no encontrado"), 404
    except ValueError as e:
        if str(e) == "ya_existe":
            return jsonify(ok=False, error="Ese tercero ya es colaborador"), 409
        if str(e) == "telefono_en_uso":
            return jsonify(ok=False, error="Ese celular ya es de otro tercero"), 409
        return jsonify(ok=False, error=str(e)), 400
    return jsonify(ok=True, message="Colaborador agregado correctamente")


@bp.post("/api/colaboradores-entrega/crear-y-agregar")
@admin_required
def rep_crear_agregar():
    data = request.get_json(silent=True) or {}
    vial_mod.asegurar_transporte()
    try:
        with get_db_connection() as conn:
            tid, reconocido = vial_mod.crear_y_agregar_colaborador(conn, data.get("nombre"), data.get("telefono"))
    except ValueError as e:
        if str(e) == "ya_existe":
            return jsonify(ok=False, error="Ese celular ya es colaborador"), 409
        return jsonify(ok=False, error=str(e)), 400
    if reconocido:
        return jsonify(ok=True, message="Celular reconocido y agregado como colaborador",
                       tercero_id=tid, reconocido=True)
    return jsonify(ok=True, message="Colaborador creado y agregado correctamente",
                   tercero_id=tid, reconocido=False)


@bp.post("/api/colaboradores-entrega/<int:cid>/toggle")
@admin_required
def rep_toggle(cid):
    data = request.get_json(silent=True) or {}
    vial_mod.asegurar_transporte()
    try:
        with get_db_connection() as conn:
            n = vial_mod.toggle_colaborador(conn, cid, data.get("activo"))
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 400
    if not n:
        return jsonify(ok=False, error="Colaborador no encontrado"), 404
    return jsonify(ok=True, message="Estado actualizado correctamente")


@bp.delete("/api/colaboradores-entrega/<int:cid>")
@admin_required
def rep_eliminar(cid):
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        n = vial_mod.eliminar_colaborador(conn, cid)
    if not n:
        return jsonify(ok=False, error="Colaborador no encontrado"), 404
    return jsonify(ok=True, message="Colaborador eliminado correctamente")


@bp.get("/api/terceros/buscar")
@admin_required
def rep_buscar_terceros():
    vial_mod.asegurar_transporte()
    try:
        with get_db_connection() as conn:
            res = vial_mod.buscar_terceros(conn, request.args.get("q", ""))
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 400
    return jsonify(ok=True, terceros=res)


@bp.post("/api/colaboradores/heartbeat")
def col_heartbeat():
    data = request.get_json(silent=True) or {}
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify(ok=False, error="No hay sesión activa"), 401
        try:
            vivo = vial_mod.heartbeat_colaborador(conn, tid, data.get("lat"), data.get("lon"))
        except ValueError as e:
            return jsonify(ok=False, error=str(e)), 400
        if vivo == "desconectado":
            return jsonify(ok=False, error="Desconectado: pulsa Conectarme"), 409
        if not vivo:
            return jsonify(ok=False, error="Usuario no es colaborador activo"), 403
    return jsonify(ok=True, message="Heartbeat registrado")


@bp.post("/api/colaboradores/iniciar-sesion")
def col_iniciar():
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify(ok=False, error="No hay sesión activa"), 401
        es = vial_mod.iniciar_sesion_colaborador(conn, tid)
    if es:
        return jsonify(ok=True, es_colaborador=True, mensaje="Sesión de colaborador iniciada")
    return jsonify(ok=True, es_colaborador=False)


@bp.post("/api/colaboradores/cerrar-sesion")
def col_cerrar():
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        tid = _tercero_sesion(conn)
        if tid:
            vial_mod.cerrar_sesion_colaborador(conn, tid)
    return jsonify(ok=True, mensaje="Sesión cerrada")


@bp.post("/api/admin/colaboradores/<int:cid>/simular-heartbeat")
@admin_required
def rep_simular_heartbeat(cid):
    """Solo pruebas: heartbeat como un colaborador (sin su sesion)."""
    data = request.get_json(silent=True) or {}
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        col = conn.execute("SELECT tercero_id FROM colaboradores_entrega WHERE id = %s", (cid,)).fetchone()
        if not col:
            return jsonify(ok=False, error="Colaborador no encontrado"), 404
        try:
            vivo = vial_mod.heartbeat_colaborador(conn, col["tercero_id"], data.get("lat"), data.get("lon"))
        except ValueError as e:
            return jsonify(ok=False, error=str(e)), 400
        if vivo == "desconectado":
            return jsonify(ok=False, error="Desconectado: simula la conexión primero"), 409
        if not vivo:
            return jsonify(ok=False, error="Colaborador inactivo"), 403
    return jsonify(ok=True, message="Heartbeat simulado")


@bp.post("/api/admin/colaboradores/<int:cid>/simular-sesion")
@admin_required
def rep_simular_sesion(cid):
    """Solo pruebas: iniciar/cerrar sesion como un colaborador."""
    data = request.get_json(silent=True) or {}
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        col = conn.execute("SELECT tercero_id FROM colaboradores_entrega WHERE id = %s", (cid,)).fetchone()
        if not col:
            return jsonify(ok=False, error="Colaborador no encontrado"), 404
        accion = (data.get("accion") or "").strip()
        if accion == "iniciar":
            es = vial_mod.iniciar_sesion_colaborador(conn, col["tercero_id"])
            return jsonify(ok=True, es_colaborador=es)
        if accion == "cerrar":
            vial_mod.cerrar_sesion_colaborador(conn, col["tercero_id"])
            return jsonify(ok=True, mensaje="Sesión cerrada")
    return jsonify(ok=False, error="accion inválida (iniciar|cerrar)"), 400


@bp.get("/r/pos")
def colaborador_pos():
    """Pagina movil del colaborador: PIN o link, conexión y posición."""
    resp = make_response(render_template("repartidor_pos.html"))
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.get("/r/repartidor/<token>")
def colaborador_acceso_token(token):
    """Link personal: reconoce al colaborador y abre /r/pos con sesion."""
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        col = vial_mod.colaborador_por_token(conn, token)
    if not col:
        return "Enlace inválido o revocado", 404
    session["usuario_id"] = col["tercero_id"]
    session["nombre"] = col["nombre"]
    session["telefono"] = col["telefono"] or ""
    session["rol"] = "Cliente"
    session["marketplace_pin_id"] = col["tercero_id"]
    session.pop("chat_tercero_id", None)
    session.permanent = True
    return redirect("/r/pos")


@bp.post("/api/admin/colaboradores/<int:cid>/link")
@admin_required
def rep_link(cid):
    """Genera/devuelve el link personal del colaborador (enviar por WhatsApp)."""
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        token = vial_mod.asegurar_token_colaborador(conn, cid)
    if not token:
        return jsonify(ok=False, error="Colaborador no encontrado"), 404
    return jsonify(ok=True, link="%sr/repartidor/%s" % (request.host_url, token))


@bp.post("/api/admin/colaboradores/<int:cid>/enviar-link")
@admin_required
def rep_enviar_link(cid):
    """Envia el link personal por whatsapp (URL directa al chat) o telegram (bot)."""
    data = request.get_json(silent=True) or {}
    canal = (data.get("canal") or "").strip().lower()
    if canal not in ("whatsapp", "telegram"):
        return jsonify(ok=False, error="canal inválido (whatsapp|telegram)"), 400
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        col = conn.execute("""SELECT c.id, c.tercero_id, t.nombre, t.telefono
                              FROM colaboradores_entrega c
                              INNER JOIN terceros t ON t.id = c.tercero_id
                              WHERE c.id = %s""", (cid,)).fetchone()
        if not col:
            return jsonify(ok=False, error="Colaborador no encontrado"), 404
        token = vial_mod.asegurar_token_colaborador(conn, cid)
        link = "%sr/repartidor/%s" % (request.host_url, token)
        if canal == "whatsapp":
            url = vial_mod.url_whatsapp_link(col["nombre"], col["telefono"], link)
            if not url:
                return jsonify(ok=False, error="Celular no válido para WhatsApp"), 400
            return jsonify(ok=True, wa_url=url)
        resultado = vial_mod.enviar_link_telegram(conn, col["tercero_id"], col["nombre"], link)
        if resultado is None:
            return jsonify(ok=False, necesita_telegram=True,
                           error="Sin Telegram vinculado: pídele que abra TucTuc en Telegram primero"), 409
        if not resultado:
            return jsonify(ok=False, error="El bot no pudo enviar el mensaje"), 502
    return jsonify(ok=True, message="Link enviado por Telegram")


@bp.get("/api/colaboradores/yo")
def col_yo():
    """Estado propio de sesion para /r/pos."""
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify(ok=False, error="No hay sesión activa"), 401
        datos = vial_mod.datos_sesion_colaborador(conn, tid)
    return jsonify(ok=True, **datos)


@bp.get("/api/colaboradores/mi-viaje")
def col_mi_viaje():
    """Viaje activo propio (destino) para /r/pos."""
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify(ok=False, error="No hay sesión activa"), 401
        viaje = vial_mod.mi_viaje_activo(conn, tid)
        oferta = vial_mod.mi_oferta(conn, tid)
    return jsonify(ok=True, viaje=viaje, oferta=oferta)


@bp.post("/api/colaboradores/mi-viaje/avanzar")
def col_mi_viaje_avanzar():
    """Avanza un paso el viaje activo propio."""
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify(ok=False, error="No hay sesión activa"), 401
        ok, res = vial_mod.avanzar_mi_viaje(conn, tid)
    if not ok:
        return jsonify(ok=False, error="Sin viaje activo"), 404
    return jsonify(ok=True, nuevo=res)


@bp.post("/api/colaboradores/mi-viaje/responder")
def col_mi_viaje_responder():
    """Acepta o rechaza la oferta abierta propia."""
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify(ok=False, error="No hay sesión activa"), 401
        data = request.get_json(silent=True) or {}
        ok, res = vial_mod.responder_oferta(conn, tid, bool(data.get("acepta")))
    if not ok:
        return jsonify(ok=False, error="Sin oferta abierta"), 404
    return jsonify(ok=True, resultado=res)


@bp.post("/api/colaboradores/mi-viaje/cancelar")
def col_mi_viaje_cancelar():
    """Cancela el viaje aceptado propio (antes de recoger)."""
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify(ok=False, error="No hay sesión activa"), 401
        data = request.get_json(silent=True) or {}
        ok, res = vial_mod.cancelar_mi_viaje(conn, tid, data.get("motivo"), data.get("detalle", ""))
    errores = {"sin_viaje": ("Sin viaje activo", 404),
               "no_cancelable": ("Solo se puede cancelar antes de recoger.", 400),
               "motivo_invalido": ("Motivo inválido.", 400),
               "detalle_requerido": ("Explica el motivo.", 400)}
    if not ok:
        msg, code = errores.get(res, ("No se pudo cancelar.", 400))
        return jsonify(ok=False, error=msg), code
    return jsonify(ok=True, resultado=res)


@bp.get("/api/colaboradores/activos")
def col_activos():
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        if request.args.get("detalle") == "1":
            return jsonify(ok=True, activos=vial_mod.listar_activos_detalle(conn))
        n = vial_mod.contar_colaboradores_activos(conn)
    return jsonify(ok=True, colaboradores_activos=n)


@bp.get("/api/admin/solicitudes/mapa")
@admin_required
def admin_solicitudes_mapa():
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        sols = vial_mod.listar_solicitudes_mapa(conn)
    return jsonify(ok=True, solicitudes=sols)


@bp.post("/api/solicitar-servicio")
def solicitar_servicio():
    data = request.get_json(silent=True) or {}
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        tid = _tercero_sesion(conn)
        nuevo = False
        if tid:
            row = conn.execute("SELECT nombre, telefono FROM terceros WHERE id = %s", (tid,)).fetchone()
            nombre, telefono = row["nombre"], row["telefono"]
        else:
            nombre = (data.get("nombre") or "").strip()
            telefono = (data.get("telefono") or "").strip()
            if not nombre or not telefono:
                return jsonify(ok=False, error="Teléfono y nombre son requeridos"), 400
            ex = conn.execute("SELECT id, nombre FROM terceros WHERE telefono = %s", (telefono,)).fetchone()
            if ex:
                tid, nombre = ex["id"], ex["nombre"]
            else:
                ins = conn.execute("INSERT INTO terceros (nombre, telefono, tipo_tercero) VALUES (%s, %s, 'persona') RETURNING id",
                                   (nombre, telefono)).fetchone()
                tid = ins["id"]
                conn.commit()
                nuevo = True
            session["usuario_id"] = tid
            session["chat_tercero_id"] = tid
            session["nombre"] = nombre
            session["telefono"] = telefono
            session["rol"] = "Cliente"
            session.permanent = True
        try:
            sid = vial_mod.crear_solicitud_servicio(conn, tid, data)
        except ValueError as e:
            return jsonify(ok=False, error=str(e)), 400
        vial_mod.avisar_solicitud_telegram(conn, sid, nombre, telefono, data)
    return jsonify(ok=True, solicitud_id=sid, mensaje="Solicitud creada exitosamente",
                   usuario={"id": tid, "nombre": nombre, "telefono": telefono, "nuevo": nuevo})
