"""API vial: estado del grafo, ruta y tarifa (trazos V1 TukTuk)."""
from flask import Blueprint, jsonify, make_response, redirect, render_template, request, session
from flask import Response
import json
import threading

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
                modo=data.get("modo"),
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


# ── PWA Equipo Colaborador ───────────────────────────────────────────────
# Patron: manifest + SW servidos por ruta (igual que rockola pwa_*).
# Al subir version: bump EQUIPO_PWA_VERSION + '?v=' en CORE (van juntos).

EQUIPO_PWA_VERSION = "equipo-pwa-v1"

EQUIPO_SW_JS = """
const CACHE = 'equipo-pwa-v1';
const CORE = [
  '/',
  '/r/pos',
  '/r/pwa/offline',
  '/r/pwa/manifest.json?v=1',
  '/static/equipo-icon-192.png',
  '/static/equipo-icon-512.png',
  '/static/equipo-icon-maskable-512.png'
];

self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(CACHE).then(async cache => {
      for (const url of CORE) {
        try {
          await cache.add(url);
        } catch (e) {
          console.warn('[SW] No se pudo precachear:', url, e);
        }
      }
    }).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys().then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', event => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);

  // Navegacion: red primero, cache despues, pagina offline al final
  if (req.mode === 'navigate') {
    event.respondWith(
      fetch(req)
        .then(res => {
          if (res && res.status === 200) {
            const copy = res.clone();
            caches.open(CACHE).then(cache => cache.put(req, copy)).catch(() => {});
          }
          return res;
        })
        .catch(async () => {
          const hit = await caches.match(req);
          if (hit) return hit;
          const offlinePage = await caches.match('/r/pwa/offline');
          if (offlinePage) return offlinePage;
          return caches.match('/r/pos');
        })
    );
    return;
  }

  // Estaticos: cache primero
  if (url.pathname.startsWith('/static/') || url.pathname.startsWith('/r/pwa/')) {
    event.respondWith(
      caches.match(req).then(hit => {
        if (hit) return hit;
        return fetch(req).then(res => {
          if (res && res.status === 200) {
            const copy = res.clone();
            caches.open(CACHE).then(cache => cache.put(req, copy)).catch(() => {});
          }
          return res;
        }).catch(() => null);
      })
    );
  }
});

// Push de ofertas/novedades (llega con el navegador minimizado)
self.addEventListener('push', (event) => {
  let payload = {};
  if (event.data) {
    try {
      payload = event.data.json();
    } catch (e) {
      payload = { title: 'Equipo Tuc-Tuc', body: event.data.text() };
    }
  }
  const title = payload.title || 'Equipo Tuc-Tuc';
  const body = payload.body || 'Tienes una novedad.';
  const icon = payload.icon || '/static/equipo-icon-192.png';
  const targetUrl = payload.url || '/r/pos';
  const options = {
    body: body,
    icon: icon,
    badge: '/static/equipo-icon-192.png',
    tag: payload.tag || 'equipo-oferta',
    renotify: true,
    silent: false,
    timestamp: Date.now(),
    vibrate: [500, 150, 500, 150, 500],
    requireInteraction: true,
    data: { url: targetUrl, timestamp: Date.now() },
    actions: [{ action: 'abrir', title: 'Abrir' }]
  };
  event.waitUntil(
    Promise.all([
      self.registration.showNotification(title, options),
      clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clientList) => {
        for (const client of clientList) {
          try {
            client.postMessage({ type: 'equipo_push_recibido', title: title, body: body, url: targetUrl });
          } catch (e) {}
        }
      })
    ])
  );
});

// Clic en la notificacion: enfoca o abre /r/pos
self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const data = event.notification.data || {};
  const targetUrl = data.url || '/r/pos';
  event.waitUntil(
    clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clientList) => {
      for (const client of clientList) {
        if (client.url && client.url.includes(self.location.origin) && 'focus' in client) {
          if ('navigate' in client && client.url.indexOf(targetUrl) === -1) {
            client.navigate(targetUrl);
          }
          return client.focus();
        }
      }
      if (clients.openWindow) {
        return clients.openWindow(targetUrl);
      }
    })
  );
});
"""

EQUIPO_OFFLINE_HTML = """<!DOCTYPE html>
<html lang="es">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="theme-color" content="#16372c">
<title>Equipo Tuc-Tuc - Sin conexi&oacute;n</title>
<style>
body{margin:0;min-height:100vh;display:grid;place-items:center;background:#f3f4f6;font-family:Arial,sans-serif}
.tarjeta{background:#fff;border-radius:14px;padding:28px 24px;max-width:320px;text-align:center;box-shadow:0 4px 16px rgba(0,0,0,.08)}
.marca{display:inline-grid;place-items:center;width:52px;height:52px;border-radius:14px;background:#16372c;color:#d6f45f;font-weight:800;font-size:22px;margin-bottom:12px}
h1{font-size:17px;color:#16372c;margin:0 0 8px}
p{font-size:14px;color:#6b7280;margin:0 0 16px}
button{background:#16a34a;color:#fff;border:0;border-radius:12px;padding:12px 0;width:100%;font-size:15px;font-weight:700}
</style>
</head>
<body>
<div class="tarjeta">
<div class="marca">tt</div>
<h1>Sin conexi&oacute;n</h1>
<p>Revisa tu internet y reintenta. Tu posici&oacute;n se enviar&aacute; al volver la se&ntilde;al.</p>
<button onclick="location.reload()">Reintentar</button>
</div>
</body>
</html>"""


@bp.get("/r/pwa/manifest.json")
def equipo_pwa_manifest():
    """Manifest PWA Equipo: instalable desde equipo.tuc-tuc.co (start '/')."""
    host_limpio = (request.host or '').split(':')[0].strip().lower().rstrip('.')
    es_equipo = (host_limpio == 'equipo.tuc-tuc.co')
    manifest = {
        "id": "/r/pos",
        "name": "Equipo Tuc-Tuc Colaborador",
        "short_name": "Equipo",
        "description": "Posicion, ofertas y entregas del colaborador Tuc-Tuc",
        "start_url": "/" if es_equipo else "/r/pos",
        "scope": "/",
        "display": "standalone",
        "background_color": "#f3f4f6",
        "theme_color": "#16372c",
        "icons": [
            {"src": "/static/equipo-icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "/static/equipo-icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "/static/equipo-icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }
    return Response(json.dumps(manifest, ensure_ascii=False), mimetype='application/manifest+json')


@bp.get("/r/pwa/sw.js")
def equipo_pwa_sw():
    """Service Worker Equipo: offline + push (solo se registra en equipo host)."""
    resp = Response(EQUIPO_SW_JS, mimetype='application/javascript')
    resp.headers['Service-Worker-Allowed'] = '/'
    resp.headers['Cache-Control'] = 'no-cache'
    return resp


@bp.get("/r/pwa/offline")
def equipo_pwa_offline():
    """Pagina offline autocontenida (cero dependencias externas)."""
    resp = make_response(EQUIPO_OFFLINE_HTML)
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    return resp


@bp.post("/api/admin/colaboradores/<int:cid>/link")
@admin_required
def rep_link(cid):
    """Genera/devuelve el link personal del colaborador (enviar por WhatsApp)."""
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        token = vial_mod.asegurar_token_colaborador(conn, cid)
    if not token:
        return jsonify(ok=False, error="Colaborador no encontrado"), 404
    return jsonify(ok=True, link=vial_mod.link_acceso_colaborador(token))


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
        link = vial_mod.link_acceso_colaborador(token)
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
    if res.get("resultado") == "rechazada":
        try:
            vial_mod.asegurar_transporte()
            with get_db_connection() as conn:
                ok2, det2 = vial_mod.continuar_cascada_tras_rechazo(conn, res["solicitud_id"])
            if ok2:
                _push_oferta(det2)
                _armar_timer_cascada(res["solicitud_id"], det2["colaborador_id"])
        except Exception as e:
            print("[cascada] tras-rechazo: %s" % e)
    return jsonify(ok=True, resultado=res["resultado"], solicitud_id=res["solicitud_id"])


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


def _texto_push_oferta(det):
    return vial_mod.texto_push_oferta(det)


def _push_oferta(det):
    from .crm import _despachar_push_asincrono
    _despachar_push_asincrono(det["tercero_id"], "Nueva oferta",
                              vial_mod.texto_push_oferta(det), url="/r/pos",
                              icono="/static/equipo-icon-192.png")


def _armar_timer_cascada(sid, cid):
    t = threading.Timer(vial_mod.CASCADA_TIMEOUT_SEG, _timer_cascada, args=(sid, cid))
    t.daemon = True
    t.start()


def _timer_cascada(sid, cid_esperado):
    try:
        vial_mod.asegurar_transporte()
        with get_db_connection() as conn:
            ok, res = vial_mod.avanzar_cascada(conn, sid, cid_esperado)
            if not ok:
                if res == "sin_candidatos":
                    try:
                        vial_mod.avisar_bolsa_telegram(conn, sid)
                    except Exception:
                        pass
                return
            det = res
        _push_oferta(det)
        _armar_timer_cascada(sid, det["colaborador_id"])
    except Exception as e:
        print("[cascada] timer: %s" % e)


def lanzar_logistica_pedido(pedido_id):
    """Best-effort: solicitud + oferta #1 + push + timer. Nunca levanta."""
    try:
        vial_mod.asegurar_transporte()
        with get_db_connection() as conn:
            ok_sol, sid = vial_mod.crear_solicitud_pedido(conn, pedido_id)
            if not ok_sol:
                return
            ok_of, det = vial_mod.disparar_cascada(conn, sid)
            if not ok_of:
                if det == "sin_candidatos":
                    try:
                        vial_mod.avisar_bolsa_telegram(conn, sid)
                    except Exception:
                        pass
                return
        _push_oferta(det)
        _armar_timer_cascada(sid, det["colaborador_id"])
    except Exception as e:
        print("[cascada] lanzar: %s" % e)


@bp.post("/api/admin/solicitudes/<int:sid>/ofertar")
@admin_required
def admin_ofertar_solicitud(sid):
    """Oferta la solicitud de la bolsa a un colaborador + push. Idempotente."""
    data = request.get_json(silent=True) or {}
    try:
        cid = int(data.get("colaborador_id"))
    except (TypeError, ValueError):
        return jsonify(ok=False, error="colaborador_id inválido"), 400
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        ok, res = vial_mod.ofertar_solicitud(conn, sid, cid)
    if not ok:
        errores = {"sin_solicitud": ("Solicitud no encontrada", 404),
                   "no_ofertable": ("Solo se puede ofertar una solicitud pendiente", 400),
                   "sin_colaborador": ("Colaborador no encontrado", 404),
                   "colaborador_inactivo": ("Colaborador inactivo", 400),
                   "con_oferta_abierta": ("Ese colaborador ya tiene una oferta abierta", 409)}
        msg, code = errores.get(res, ("No se pudo ofertar", 400))
        return jsonify(ok=False, error=msg), code
    push = False
    if not res.get("ya_ofertada"):
        from .crm import _despachar_push_asincrono
        _despachar_push_asincrono(res["tercero_id"], "Nueva oferta",
                                  _texto_push_oferta(res), url="/r/pos",
                                  icono="/static/equipo-icon-192.png")
        push = True
    return jsonify(ok=True, solicitud_id=sid, colaborador_id=cid,
                   ya_ofertada=bool(res.get("ya_ofertada")),
                   reasignada=bool(res.get("reasignada")), push=push)


@bp.post("/api/colaboradores/push/suscribir")
def col_push_suscribir():
    """Guarda suscripcion push del colaborador (reusa tabla chat)."""
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        if not _tercero_sesion(conn):
            return jsonify(ok=False, error="No hay sesión activa"), 401
    from .crm import api_chat_push_suscribir
    return api_chat_push_suscribir()


@bp.post("/api/colaboradores/push/desuscribir")
def col_push_desuscribir():
    vial_mod.asegurar_transporte()
    with get_db_connection() as conn:
        if not _tercero_sesion(conn):
            return jsonify(ok=False, error="No hay sesión activa"), 401
    from .crm import api_chat_push_desuscribir
    return api_chat_push_desuscribir()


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
