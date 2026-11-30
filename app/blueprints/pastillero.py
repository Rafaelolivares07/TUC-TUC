# -*- coding: utf-8 -*-
"""Pastillero V2: botiquin por tercero. Port fiel de V1 (1_medicamentos.py).

Fase 1: tablas + CRUD + tomar + alertas + config de recordatorio.
Fase 2: tick + envio Telegram (mismo bot, links SI/NO firmados, vincular A1).
Identidad: usuario_id = terceros.id (validado); pastillero activo en sesion.
Toque doble descuenta doble (paridad V1, sin single-use).
Solo stdlib+flask (+itsdangerous, dependencia de flask).
"""
import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from decimal import Decimal

from flask import Blueprint, jsonify, redirect, render_template, request, session
from itsdangerous import BadData, URLSafeTimedSerializer

bp = Blueprint("pastillero", __name__)

DDL = [
    """CREATE TABLE IF NOT EXISTS pastilleros (
        id SERIAL PRIMARY KEY,
        nombre TEXT,
        creado_por_usuario_id INTEGER,
        fecha_creacion TIMESTAMP DEFAULT NOW()
    )""",
    """CREATE TABLE IF NOT EXISTS pastillero_usuarios (
        id SERIAL PRIMARY KEY,
        usuario_id INTEGER,
        medicamento_id INTEGER,
        nombre TEXT,
        cantidad NUMERIC,
        unidad TEXT DEFAULT 'pastillas',
        fecha_agregado TIMESTAMP DEFAULT NOW(),
        fecha_actualizado TIMESTAMP DEFAULT NOW(),
        horas_entre_tomas INTEGER,
        proxima_toma TIMESTAMP,
        recordatorio_activo BOOLEAN DEFAULT FALSE,
        pastillero_id INTEGER REFERENCES pastilleros(id),
        tipo_medicamento TEXT DEFAULT 'botiquin',
        alerta_reposicion BOOLEAN DEFAULT TRUE,
        nivel_minimo_alerta INTEGER DEFAULT 3,
        fecha_inicio_tratamiento TIMESTAMP,
        fecha_fin_tratamiento TIMESTAMP,
        tomas_completadas INTEGER DEFAULT 0,
        alerta_pospuesta_hasta TIMESTAMP
    )""",
    """CREATE TABLE IF NOT EXISTS relaciones_pastillero (
        id SERIAL PRIMARY KEY,
        pastillero_id INTEGER REFERENCES pastilleros(id),
        usuario_id INTEGER,
        tipo TEXT,
        fecha_agregado TIMESTAMP DEFAULT NOW(),
        UNIQUE(pastillero_id, usuario_id)
    )""",
    """CREATE TABLE IF NOT EXISTS pastillero_contactos_adicionales (
        id SERIAL PRIMARY KEY,
        usuario_id INTEGER,
        contacto_id INTEGER,
        fecha_agregado TIMESTAMP DEFAULT NOW()
    )""",
    "CREATE INDEX IF NOT EXISTS idx_pastillero_usuario ON pastillero_usuarios(pastillero_id)",
    "CREATE INDEX IF NOT EXISTS idx_pastillero_med ON pastillero_usuarios(medicamento_id)",
    "CREATE INDEX IF NOT EXISTS idx_rel_pastillero_usuario ON relaciones_pastillero(usuario_id)",
    "CREATE INDEX IF NOT EXISTS idx_pastillero_recordatorio ON pastillero_usuarios(recordatorio_activo)",
    "CREATE INDEX IF NOT EXISTS idx_pastillero_proxima ON pastillero_usuarios(proxima_toma)",
    # Red por si la tabla existe parcial (V1 la evoluco con ALTERs):
    "ALTER TABLE pastillero_usuarios ADD COLUMN IF NOT EXISTS horas_entre_tomas INTEGER",
    "ALTER TABLE pastillero_usuarios ADD COLUMN IF NOT EXISTS proxima_toma TIMESTAMP",
    "ALTER TABLE pastillero_usuarios ADD COLUMN IF NOT EXISTS recordatorio_activo BOOLEAN DEFAULT FALSE",
    "ALTER TABLE pastillero_usuarios ADD COLUMN IF NOT EXISTS tipo_medicamento TEXT DEFAULT 'botiquin'",
    "ALTER TABLE pastillero_usuarios ADD COLUMN IF NOT EXISTS alerta_reposicion BOOLEAN DEFAULT TRUE",
    "ALTER TABLE pastillero_usuarios ADD COLUMN IF NOT EXISTS nivel_minimo_alerta INTEGER DEFAULT 3",
    "ALTER TABLE pastillero_usuarios ADD COLUMN IF NOT EXISTS fecha_inicio_tratamiento TIMESTAMP",
    "ALTER TABLE pastillero_usuarios ADD COLUMN IF NOT EXISTS fecha_fin_tratamiento TIMESTAMP",
    "ALTER TABLE pastillero_usuarios ADD COLUMN IF NOT EXISTS tomas_completadas INTEGER DEFAULT 0",
    "ALTER TABLE pastillero_usuarios ADD COLUMN IF NOT EXISTS alerta_pospuesta_hasta TIMESTAMP",
    # Migración de forma V1->V2 (prod ya traía las tablas sin secuencias ni defaults):
    "CREATE SEQUENCE IF NOT EXISTS pastilleros_id_seq",
    "SELECT setval('pastilleros_id_seq', COALESCE((SELECT MAX(id) FROM pastilleros), 0))",
    "ALTER TABLE pastilleros ALTER COLUMN id SET DEFAULT nextval('pastilleros_id_seq')",
    "CREATE SEQUENCE IF NOT EXISTS pastillero_usuarios_id_seq",
    "SELECT setval('pastillero_usuarios_id_seq', COALESCE((SELECT MAX(id) FROM pastillero_usuarios), 0))",
    "ALTER TABLE pastillero_usuarios ALTER COLUMN id SET DEFAULT nextval('pastillero_usuarios_id_seq')",
    "CREATE SEQUENCE IF NOT EXISTS relaciones_pastillero_id_seq",
    "SELECT setval('relaciones_pastillero_id_seq', COALESCE((SELECT MAX(id) FROM relaciones_pastillero), 0))",
    "ALTER TABLE relaciones_pastillero ALTER COLUMN id SET DEFAULT nextval('relaciones_pastillero_id_seq')",
    "CREATE SEQUENCE IF NOT EXISTS pastillero_contactos_id_seq",
    "SELECT setval('pastillero_contactos_id_seq', COALESCE((SELECT MAX(id) FROM pastillero_contactos_adicionales), 0))",
    "ALTER TABLE pastillero_contactos_adicionales ALTER COLUMN id SET DEFAULT nextval('pastillero_contactos_id_seq')",
    "ALTER TABLE pastilleros ALTER COLUMN fecha_creacion SET DEFAULT NOW()",
    "ALTER TABLE pastillero_usuarios ALTER COLUMN unidad SET DEFAULT 'pastillas'",
    "ALTER TABLE pastillero_usuarios ALTER COLUMN fecha_agregado SET DEFAULT NOW()",
    "ALTER TABLE pastillero_usuarios ALTER COLUMN fecha_actualizado SET DEFAULT NOW()",
    "ALTER TABLE pastillero_usuarios ALTER COLUMN recordatorio_activo SET DEFAULT FALSE",
    "ALTER TABLE pastillero_usuarios ALTER COLUMN tipo_medicamento SET DEFAULT 'botiquin'",
    "ALTER TABLE pastillero_usuarios ALTER COLUMN alerta_reposicion SET DEFAULT TRUE",
    "ALTER TABLE pastillero_usuarios ALTER COLUMN nivel_minimo_alerta SET DEFAULT 3",
    "ALTER TABLE pastillero_usuarios ALTER COLUMN tomas_completadas SET DEFAULT 0",
    "ALTER TABLE relaciones_pastillero ALTER COLUMN fecha_agregado SET DEFAULT NOW()",
    "ALTER TABLE pastillero_contactos_adicionales ALTER COLUMN fecha_agregado SET DEFAULT NOW()",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_rel_pastillero_unique ON relaciones_pastillero(pastillero_id, usuario_id)",
    "DO $$ BEGIN IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='pastillero_usuarios' AND column_name='alerta_pospuesta_hasta' AND data_type='text') THEN ALTER TABLE pastillero_usuarios ALTER COLUMN alerta_pospuesta_hasta TYPE TIMESTAMP USING NULLIF(alerta_pospuesta_hasta,'')::timestamp; END IF; END $$",
]


def _asegurar_tablas(conn):
    for sql in DDL:
        try:
            conn.execute(sql)
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass


_ACENTOS = "áéíóúüñÁÉÍÓÚÜÑ"
_SIN = "aeiouunAEIOUUN"


def _norm(s):
    return "".join(_SIN[_ACENTOS.index(c)] if c in _ACENTOS else c.lower()
                   for c in (s or ""))


def _where_tipo(tipo):
    """Pura: filtro SQL por Botiquín (stock) o Pastillero (tratamiento)."""
    if tipo == "tratamiento":
        return "AND p.tipo_medicamento = 'tratamiento'"
    if tipo == "botiquin":
        return "AND p.tipo_medicamento = 'botiquin'"
    return ""


def _split_sintomas(s):
    """Pura: 'a,b' -> ['a','b']; None/'' -> []."""
    return s.split(",") if s else []


def _order_by(orden):
    if orden == "alfabetico":
        return "ORDER BY LOWER(p.nombre) ASC"
    return "ORDER BY p.fecha_actualizado DESC"


def _parse_sintomas(value):
    if not value:
        return []
    if isinstance(value, str):
        value = value.split(",")
    return [_norm(s.strip()) for s in value if s and s.strip()]


def _tras_toma(cantidad, tomas, nivel):
    """Pura: que queda tras confirmar una toma + si dispara alerta."""
    quedan = max(0, (cantidad or 0) - 1)
    return quedan, (tomas or 0) + 1, bool(nivel is not None and quedan <= nivel)


def _tomas_pendientes(horas, fecha_fin, ahora):
    """Pura: tomas que faltan hasta fin de tratamiento (None si no aplica)."""
    if not horas or not fecha_fin:
        return None
    fin = fecha_fin.date() if isinstance(fecha_fin, datetime) else fecha_fin
    hoy = ahora.date() if isinstance(ahora, datetime) else ahora
    dias = (fin - hoy).days
    if dias < 0:
        return 0
    return (dias * 24 // horas) + 1


def _jsonable(rows):
    out = []
    for r in rows:
        d = dict(r.items()) if hasattr(r, "items") else dict(r)
        for k, v in d.items():
            if isinstance(v, Decimal):
                d[k] = float(v)
            elif isinstance(v, datetime):
                d[k] = v.isoformat()
        out.append(d)
    return out


def _tercero_sesion(conn):
    """Tercero de la sesion TucTuc (chat_tercero_id manda; usuario_id si no admin)."""
    cands = [session.get("chat_tercero_id")]
    if session.get("rol") != "Administrador":
        cands.append(session.get("usuario_id"))
    for tid in cands:
        if type(tid) is int and tid > 0:
            f = conn.execute("SELECT id FROM terceros WHERE id = %s", (tid,)).fetchone()
            if f:
                return tid
    return None


def _pastillero_activo(conn, tid):
    pid = session.get("pastillero_activo_id")
    if type(pid) is int and pid > 0 and _tiene_acceso(conn, tid, pid):
        return pid
    f = conn.execute(
        """SELECT p.id FROM pastilleros p
           JOIN relaciones_pastillero rp ON rp.pastillero_id = p.id
          WHERE rp.usuario_id = %s AND rp.tipo IN ('propietario', 'miembro')
          ORDER BY rp.tipo DESC, p.id ASC LIMIT 1""", (tid,)).fetchone()
    if f:
        session["pastillero_activo_id"] = f["id"]
        return f["id"]
    return None


def _asegurar_pastillero(conn, tid):
    pid = _pastillero_activo(conn, tid)
    if pid:
        return pid
    f = conn.execute(
        "INSERT INTO pastilleros (nombre, creado_por_usuario_id) VALUES (%s, %s) RETURNING id",
        ("Mi pastillero", tid)).fetchone()
    conn.execute(
        "INSERT INTO relaciones_pastillero (pastillero_id, usuario_id, tipo) VALUES (%s, %s, 'propietario')",
        (f["id"], tid))
    conn.commit()
    session["pastillero_activo_id"] = f["id"]
    return f["id"]


def _tiene_acceso(conn, tid, pid):
    f = conn.execute(
        """SELECT 1 FROM relaciones_pastillero
           WHERE pastillero_id = %s AND usuario_id = %s
             AND tipo IN ('propietario', 'miembro')""", (pid, tid)).fetchone()
    return bool(f)


def _es_dueno(conn, tid, pid):
    f = conn.execute(
        """SELECT 1 FROM relaciones_pastillero
           WHERE pastillero_id = %s AND usuario_id = %s AND tipo = 'propietario'""",
        (pid, tid)).fetchone()
    return bool(f)


def _med_del_activo(conn, tid, pid, mid):
    return conn.execute(
        """SELECT p.* FROM pastillero_usuarios p
           WHERE p.id = %s AND p.pastillero_id = %s
             AND EXISTS (SELECT 1 FROM relaciones_pastillero rp
                         WHERE rp.pastillero_id = p.pastillero_id AND rp.usuario_id = %s
                           AND rp.tipo IN ('propietario', 'miembro'))""",
        (mid, pid, tid)).fetchone()


# ── Fase 2: recordatorios por Telegram (mismo bot, links SI/NO, A1) ──

VIGENCIA_TOMA_SEG = 2 * 86400


def _base_links():
    return os.environ.get("PASTILLERO_BASE_URL", "https://tuc-tuc.co").rstrip("/")


def _token_bot(conn):
    """Token del bot unico: CONFIGURACION_SISTEMA (ambas cajas) o env."""
    for tabla in ('"CONFIGURACION_SISTEMA"', "configuracion_sistema"):
        try:
            f = conn.execute(
                "SELECT telegram_token FROM %s WHERE id = 1" % tabla).fetchone()
            if f:
                try:
                    tok = f["telegram_token"]
                except Exception:
                    tok = f[0]
                if tok:
                    return tok
        except Exception:
            pass
    return os.environ.get("TELEGRAM_BOT_TOKEN", "")


def _enviar_telegram(token, chat_id, texto):
    """stdlib: POST sendMessage HTML. True si Telegram dijo ok."""
    try:
        payload = json.dumps({"chat_id": str(chat_id), "text": texto,
                              "parse_mode": "HTML",
                              "disable_web_page_preview": True}).encode("utf-8")
        req = urllib.request.Request(
            "https://api.telegram.org/bot%s/sendMessage" % token,
            data=payload, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.load(resp).get("ok", False)
    except Exception as e:
        print("[pastillero telegram] envio fallido: %s" % e)
        return False


def _firma_toma():
    """Firmador de links SI/NO. Sin contexto Flask: solo env (el job no tiene)."""
    clave = os.environ.get("MARKETPLACE_SIGNING_KEY")
    if not clave:
        try:
            from flask import current_app, has_app_context
            if has_app_context():
                clave = current_app.secret_key
        except Exception:
            pass
    if not clave or clave == "dev-secret-key":
        raise RuntimeError("sin clave de firma (MARKETPLACE_SIGNING_KEY)")
    return URLSafeTimedSerializer(clave, salt="tuctuc-pastillero-toma")


def _link_toma(mid, accion):
    token = _firma_toma().dumps({"mid": int(mid), "accion": accion})
    return "%s/api/pastillero/confirmar/%s" % (_base_links(), token)


def _leer_toma(token):
    try:
        d = _firma_toma().loads(token, max_age=VIGENCIA_TOMA_SEG)
    except BadData:
        return None
    try:
        if d["accion"] not in ("si", "no"):
            return None
        return {"mid": int(d["mid"]), "accion": d["accion"]}
    except (TypeError, ValueError, KeyError):
        return None


def _texto_recordatorio(nombre, quedan, unidad, horas, link_si, link_no):
    return (
        "⏰ <b>Recordatorio de medicamento</b>\n\n"
        "Es hora de tomar:\n<b>%s</b>\n\n"
        "Quedan: <b>%s %s</b>\nFrecuencia: cada %s horas\n\n"
        '<a href="%s">✓ SÍ, ya tomé</a>    <a href="%s">✗ NO, cancelar hoy</a>'
    ) % (nombre, quedan, unidad, horas, link_si, link_no)


def _vencidos(conn):
    return conn.execute(
        """SELECT p.id, p.nombre, p.cantidad, p.unidad, p.horas_entre_tomas,
                  t.telegram_chat_id
           FROM pastillero_usuarios p
           JOIN terceros t ON t.id = p.usuario_id
          WHERE p.recordatorio_activo IS TRUE AND p.proxima_toma <= NOW()
            AND t.telegram_chat_id IS NOT NULL AND t.telegram_chat_id <> ''"""
    ).fetchall()


def _procesar_vencidos(conn, enviar=_enviar_telegram):
    """Nucleo testeable: envia recordatorios y avanza proxima toma (regla V1:
    avanza al ENVIAR, no al confirmar). Retorna (enviados, fallos)."""
    token = _token_bot(conn)
    if not token:
        print("[pastillero] sin token de bot; no se envia")
        return 0, 0
    enviados, fallos = 0, 0
    for v in _vencidos(conn):
        try:
            link_si = _link_toma(v["id"], "si")
            link_no = _link_toma(v["id"], "no")
        except RuntimeError as e:
            print("[pastillero] %s; %s sale sin links" % (e, v["id"]))
            link_si = link_no = _base_links() + "/pastillero"
        texto = _texto_recordatorio(v["nombre"], float(v["cantidad"] or 0),
                                    v["unidad"] or "pastillas",
                                    v["horas_entre_tomas"], link_si, link_no)
        ok = enviar(token, v["telegram_chat_id"], texto)
        try:
            conn.execute(
                """UPDATE pastillero_usuarios
                   SET proxima_toma = NOW() + (horas_entre_tomas || ' hours')::interval
                   WHERE id = %s""", (v["id"],))
            conn.commit()
        except Exception as e:
            print("[pastillero] no avanza proxima_toma %s: %s" % (v["id"], e))
            try:
                conn.rollback()
            except Exception:
                pass
        if ok:
            enviados += 1
        else:
            fallos += 1
    return enviados, fallos


def job_verificar_recordatorios_pastillero():
    """Tick APScheduler (lider): envia recordatorios vencidos. Sin contexto Flask."""
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        enviados, fallos = _procesar_vencidos(conn)
        if enviados or fallos:
            print("[pastillero] recordatorios enviados=%d fallos=%d" % (enviados, fallos))
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.get("/api/pastillero/confirmar/<token>")
def api_pastillero_confirmar(token):
    """Link SI/NO del recordatorio: pagina minima de confirmacion (el token
    firmado ES la credencial; vale 2 dias)."""
    from ..db import get_db_connection
    d = _leer_toma(token)
    if not d:
        return ("<html><body><h3>Enlace inválido o vencido</h3>"
                "<p>Pide un nuevo recordatorio o abre tu pastillero.</p></body></html>"), 400
    conn = get_db_connection()
    try:
        med = conn.execute(
            "SELECT * FROM pastillero_usuarios WHERE id = %s", (d["mid"],)).fetchone()
        if not med:
            return "<html><body><h3>Medicamento no encontrado</h3></body></html>", 404
        if d["accion"] == "no":
            return ("<html><body><h3>❌ Toma cancelada por hoy</h3>"
                    "<p>Te recordaré en la próxima toma programada.</p></body></html>")
        quedan, tomas, alerta = _tras_toma(
            float(med["cantidad"] or 0), med["tomas_completadas"],
            med["nivel_minimo_alerta"] if med["alerta_reposicion"] else None)
        conn.execute(
            """UPDATE pastillero_usuarios SET cantidad = %s, tomas_completadas = %s,
               fecha_actualizado = NOW() WHERE id = %s""", (quedan, tomas, d["mid"]))
        conn.commit()
        extra = ""
        if alerta:
            extra = ("<p>⚠️ ¡Te quedan solo %s %s! "
                     '<a href="%s">Pedir en la tienda</a></p>'
                     % (quedan, med["unidad"], _base_links()))
        return ("<html><body><h3>✅ Confirmado</h3><p><b>%s</b></p>"
                "<p>Quedan: %s %s</p>%s</body></html>"
                % (med["nombre"], quedan, med["unidad"], extra))
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.get("/api/medicamentos/buscar")
def api_medicamentos_buscar():
    """Autocomplete del alta (V1): existentes para elegir; si no está, se crea libre."""
    from ..db import get_db_connection
    q = (request.args.get("q") or "").strip()
    if len(q) < 2:
        return jsonify({"ok": False, "error": "q minimo 2 caracteres"}), 400
    conn = get_db_connection()
    try:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify({"ok": False, "error": "No autenticado"}), 401
        patron = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        filas = conn.execute(
            '''SELECT id, nombre, presentacion, concentracion FROM "MEDICAMENTOS"
               WHERE nombre ILIKE %s ORDER BY nombre LIMIT 20''', (patron,)).fetchall()
        return jsonify({"ok": True, "medicamentos": _jsonable(filas)})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.post("/api/pastillero/vincular-telegram")
def api_pastillero_vincular():
    """A1: el usuario pega su chat_id (de @userinfobot) en la web."""
    from ..db import get_db_connection
    data = request.get_json() or {}
    chat = "".join(c for c in str(data.get("chat_id") or "") if c.isdigit())
    if len(chat) < 5:
        return jsonify({"ok": False, "error": "chat_id invalido"}), 400
    conn = get_db_connection()
    try:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify({"ok": False, "error": "No autenticado"}), 401
        conn.execute("UPDATE terceros SET telegram_chat_id = %s WHERE id = %s", (chat, tid))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.get("/api/pastillero")
def api_pastillero_listar():
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify({"ok": False, "error": "No autenticado"}), 401
        pid = _pastillero_activo(conn, tid)
        if not pid:
            return jsonify({"ok": True, "medicamentos": []})
        orden = request.args.get("orden", "recientes")
        filtros = _parse_sintomas(request.args.get("sintomas"))
        filtro_tipo = _where_tipo((request.args.get("tipo") or "").strip().lower())
        where, params = "", [pid]
        if filtros:
            conds = []
            for _ in filtros:
                conds.append("translate(lower(s.nombre), %s, %s) LIKE %s")
                params.extend([_ACENTOS, _SIN, None])
            where = "AND (" + " OR ".join(conds) + ")"
            params = [pid]
            for s in filtros:
                params.extend([_ACENTOS, _SIN, "%" + s + "%"])
        meds = conn.execute(
            """SELECT p.id, p.nombre, p.cantidad, p.unidad, p.medicamento_id,
                      p.horas_entre_tomas, p.proxima_toma, p.recordatorio_activo,
                      p.tipo_medicamento, p.tomas_completadas,
                      STRING_AGG(DISTINCT s.nombre, ',') AS sintomas_str
               FROM pastillero_usuarios p
               LEFT JOIN "MEDICAMENTO_SINTOMA" ms ON ms.medicamento_id = p.medicamento_id
               LEFT JOIN "SINTOMAS" s ON s.id = ms.sintoma_id
              WHERE p.pastillero_id = %s """ + where + " " + filtro_tipo + """
              GROUP BY p.id """ + _order_by(orden), tuple(params)).fetchall()
        out = []
        for m in _jsonable(meds):
            m["sintomas"] = _split_sintomas(m.pop("sintomas_str"))
            out.append(m)
        return jsonify({"ok": True, "medicamentos": out})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.post("/api/pastillero/agregar")
def api_pastillero_agregar():
    from ..db import get_db_connection
    data = request.get_json() or {}
    conn = get_db_connection()
    try:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify({"ok": False, "error": "No autenticado"}), 401
        pid = _asegurar_pastillero(conn, tid)
        mid = data.get("medicamento_id")
        nombre = (data.get("nombre") or "").strip()
        if mid is not None:
            try:
                mid = int(mid)
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "medicamento_id invalido"}), 400
            f = conn.execute('SELECT nombre FROM "MEDICAMENTOS" WHERE id = %s', (mid,)).fetchone()
            if not f:
                return jsonify({"ok": False, "error": "medicamento inexistente"}), 400
            if not nombre:
                nombre = f["nombre"]
        if not nombre:
            return jsonify({"ok": False, "error": "nombre requerido"}), 400
        try:
            cantidad = float(data.get("cantidad", 1))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "cantidad invalida"}), 400
        tipo = data.get("tipo_medicamento", "botiquin")
        if tipo not in ("botiquin", "tratamiento"):
            return jsonify({"ok": False, "error": "tipo invalido"}), 400
        f = conn.execute(
            """INSERT INTO pastillero_usuarios
               (usuario_id, medicamento_id, nombre, cantidad, unidad, pastillero_id,
                tipo_medicamento, horas_entre_tomas, nivel_minimo_alerta,
                fecha_inicio_tratamiento, fecha_fin_tratamiento)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (tid, mid, nombre, cantidad, data.get("unidad") or "pastillas", pid, tipo,
             data.get("horas_entre_tomas"), data.get("nivel_minimo_alerta", 3),
             data.get("fecha_inicio_tratamiento"), data.get("fecha_fin_tratamiento"))).fetchone()
        conn.commit()
        return jsonify({"ok": True, "id": f["id"]})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.get("/botiquin")
def pagina_botiquin():
    return render_template("botiquin.html")


@bp.get("/pastillero")
def pagina_pastillero_alias():
    return redirect("/botiquin")


@bp.post("/api/pastillero/<int:mid>/sumar")
def api_pastillero_sumar(mid):
    """Agrega existencias al botiquín (compra/reposición)."""
    from ..db import get_db_connection
    data = request.get_json() or {}
    conn = get_db_connection()
    try:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify({"ok": False, "error": "No autenticado"}), 401
        pid = _pastillero_activo(conn, tid)
        if not pid or not _med_del_activo(conn, tid, pid, mid):
            return jsonify({"ok": False, "error": "no encontrado"}), 404
        try:
            mas = float(data.get("cantidad", 0))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "cantidad invalida"}), 400
        if mas <= 0:
            return jsonify({"ok": False, "error": "cantidad debe ser positiva"}), 400
        f = conn.execute(
            """UPDATE pastillero_usuarios SET cantidad = COALESCE(cantidad, 0) + %s,
               fecha_actualizado = NOW() WHERE id = %s RETURNING cantidad""",
            (mas, mid)).fetchone()
        conn.commit()
        return jsonify({"ok": True, "quedan": float(f["cantidad"])})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.post("/api/pastillero/<int:mid>/eliminar")
def api_pastillero_eliminar(mid):
    """Borra el medicamento del botiquín de un toque (orden Rafa)."""
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify({"ok": False, "error": "No autenticado"}), 401
        pid = _pastillero_activo(conn, tid)
        med = _med_del_activo(conn, tid, pid, mid) if pid else None
        if not med:
            return jsonify({"ok": False, "error": "no encontrado"}), 404
        conn.execute("DELETE FROM pastillero_usuarios WHERE id = %s", (mid,))
        conn.commit()
        return jsonify({"ok": True, "nombre": med["nombre"]})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.post("/api/pastillero/<int:mid>/tomar")
def api_pastillero_tomar(mid):
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify({"ok": False, "error": "No autenticado"}), 401
        pid = _pastillero_activo(conn, tid)
        if not pid:
            return jsonify({"ok": False, "error": "sin pastillero"}), 400
        med = _med_del_activo(conn, tid, pid, mid)
        if not med:
            return jsonify({"ok": False, "error": "no encontrado"}), 404
        quedan, tomas, alerta = _tras_toma(
            float(med["cantidad"] or 0), med["tomas_completadas"],
            med["nivel_minimo_alerta"] if med["alerta_reposicion"] else None)
        conn.execute(
            """UPDATE pastillero_usuarios SET cantidad = %s, tomas_completadas = %s,
               fecha_actualizado = NOW() WHERE id = %s""", (quedan, tomas, mid))
        conn.commit()
        return jsonify({"ok": True, "quedan": quedan, "tomas": tomas, "alerta": alerta})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.post("/api/pastillero/<int:mid>/activar-recordatorio")
def api_pastillero_activar(mid):
    from ..db import get_db_connection
    data = request.get_json() or {}
    conn = get_db_connection()
    try:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify({"ok": False, "error": "No autenticado"}), 401
        pid = _pastillero_activo(conn, tid)
        if not pid or not _med_del_activo(conn, tid, pid, mid):
            return jsonify({"ok": False, "error": "no encontrado"}), 404
        try:
            horas = int(data.get("horas_entre_tomas"))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "horas_entre_tomas invalido"}), 400
        if horas not in (4, 6, 8, 12, 24):
            return jsonify({"ok": False, "error": "frecuencia invalida (4/6/8/12/24)"}), 400
        proxima = data.get("proxima_toma")
        if not proxima:
            return jsonify({"ok": False, "error": "proxima_toma requerida"}), 400
        conn.execute(
            """UPDATE pastillero_usuarios SET horas_entre_tomas = %s, proxima_toma = %s,
               recordatorio_activo = TRUE, fecha_actualizado = NOW() WHERE id = %s""",
            (horas, proxima, mid))
        conn.commit()
        return jsonify({"ok": True, "mensaje": "Recordatorio activado"})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.post("/api/pastillero/<int:mid>/desactivar-recordatorio")
def api_pastillero_desactivar(mid):
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify({"ok": False, "error": "No autenticado"}), 401
        pid = _pastillero_activo(conn, tid)
        if not pid or not _med_del_activo(conn, tid, pid, mid):
            return jsonify({"ok": False, "error": "no encontrado"}), 404
        conn.execute(
            "UPDATE pastillero_usuarios SET recordatorio_activo = FALSE WHERE id = %s", (mid,))
        conn.commit()
        return jsonify({"ok": True, "mensaje": "Recordatorio desactivado"})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.get("/api/pastillero/alertas")
def api_pastillero_alertas():
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify({"ok": False, "error": "No autenticado"}), 401
        pid = _pastillero_activo(conn, tid)
        if not pid:
            return jsonify({"ok": True, "alertas": []})
        ahora = datetime.now()
        bot = conn.execute(
            """SELECT id, nombre, cantidad, unidad, nivel_minimo_alerta
               FROM pastillero_usuarios
              WHERE pastillero_id = %s AND tipo_medicamento = 'botiquin'
                AND alerta_reposicion IS TRUE AND cantidad <= nivel_minimo_alerta
                AND (alerta_pospuesta_hasta IS NULL OR alerta_pospuesta_hasta < %s)
              ORDER BY cantidad ASC""", (pid, ahora)).fetchall()
        trat = conn.execute(
            """SELECT id, nombre, cantidad, unidad, horas_entre_tomas,
                      fecha_inicio_tratamiento, fecha_fin_tratamiento, tomas_completadas
               FROM pastillero_usuarios
              WHERE pastillero_id = %s AND tipo_medicamento = 'tratamiento'
                AND fecha_fin_tratamiento IS NOT NULL AND fecha_fin_tratamiento >= %s
                AND (alerta_pospuesta_hasta IS NULL OR alerta_pospuesta_hasta < %s)""",
            (pid, ahora, ahora)).fetchall()
        alertas = []
        for b in _jsonable(bot):
            b.update({"tipo_alerta": "botiquin",
                      "mensaje": "Quedan %s %s (minimo: %s)" % (
                          b["cantidad"], b["unidad"], b["nivel_minimo_alerta"])})
            alertas.append(b)
        for t in trat:
            pend = _tomas_pendientes(t["horas_entre_tomas"], t["fecha_fin_tratamiento"], ahora)
            cant = float(t["cantidad"] or 0)
            if pend is not None and cant < pend:
                d = _jsonable([t])[0]
                d.update({"tipo_alerta": "tratamiento", "tomas_pendientes": pend,
                          "mensaje": "Faltan %d tomas y quedan %s %s" % (pend, d["cantidad"], d["unidad"])})
                alertas.append(d)
        return jsonify({"ok": True, "alertas": alertas})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.post("/api/pastillero/alertas/posponer/<int:mid>")
def api_pastillero_posponer(mid):
    from ..db import get_db_connection
    data = request.get_json() or {}
    conn = get_db_connection()
    try:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify({"ok": False, "error": "No autenticado"}), 401
        pid = _pastillero_activo(conn, tid)
        if not pid or not _med_del_activo(conn, tid, pid, mid):
            return jsonify({"ok": False, "error": "no encontrado"}), 404
        try:
            minutos = int(data.get("minutos", 60))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "minutos invalidos"}), 400
        conn.execute(
            "UPDATE pastillero_usuarios SET alerta_pospuesta_hasta = %s WHERE id = %s",
            (datetime.now() + timedelta(minutes=minutos), mid))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.post("/api/pastillero/alertas/desactivar/<int:mid>")
def api_pastillero_sin_alerta(mid):
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify({"ok": False, "error": "No autenticado"}), 401
        pid = _pastillero_activo(conn, tid)
        if not pid or not _med_del_activo(conn, tid, pid, mid):
            return jsonify({"ok": False, "error": "no encontrado"}), 404
        conn.execute(
            "UPDATE pastillero_usuarios SET alerta_reposicion = FALSE WHERE id = %s", (mid,))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.get("/api/pastilleros/mis-pastilleros")
def api_pastilleros_mios():
    from ..db import get_db_connection
    conn = get_db_connection()
    try:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify({"ok": False, "error": "No autenticado"}), 401
        filas = conn.execute(
            """SELECT p.id, p.nombre, rp.tipo FROM pastilleros p
               JOIN relaciones_pastillero rp ON rp.pastillero_id = p.id
              WHERE rp.usuario_id = %s ORDER BY p.id""", (tid,)).fetchall()
        activo = _pastillero_activo(conn, tid)
        out = []
        for f in _jsonable(filas):
            f["activo"] = (f["id"] == activo)
            out.append(f)
        return jsonify({"ok": True, "pastilleros": out})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.post("/api/pastilleros/crear")
def api_pastilleros_crear():
    from ..db import get_db_connection
    data = request.get_json() or {}
    nombre = (data.get("nombre") or "").strip()
    if not nombre:
        return jsonify({"ok": False, "error": "nombre requerido"}), 400
    conn = get_db_connection()
    try:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify({"ok": False, "error": "No autenticado"}), 401
        f = conn.execute(
            "INSERT INTO pastilleros (nombre, creado_por_usuario_id) VALUES (%s, %s) RETURNING id",
            (nombre, tid)).fetchone()
        conn.execute(
            "INSERT INTO relaciones_pastillero (pastillero_id, usuario_id, tipo) VALUES (%s, %s, 'propietario')",
            (f["id"], tid))
        conn.commit()
        session["pastillero_activo_id"] = f["id"]
        return jsonify({"ok": True, "id": f["id"]})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.post("/api/pastilleros/cambiar-activo")
def api_pastilleros_activo():
    from ..db import get_db_connection
    data = request.get_json() or {}
    conn = get_db_connection()
    try:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify({"ok": False, "error": "No autenticado"}), 401
        try:
            pid = int(data.get("pastillero_id"))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "pastillero_id invalido"}), 400
        if not _tiene_acceso(conn, tid, pid):
            return jsonify({"ok": False, "error": "sin acceso"}), 403
        session["pastillero_activo_id"] = pid
        return jsonify({"ok": True})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.post("/api/pastilleros/compartir")
def api_pastilleros_compartir():
    from ..db import get_db_connection
    data = request.get_json() or {}
    conn = get_db_connection()
    try:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify({"ok": False, "error": "No autenticado"}), 401
        try:
            pid = int(data.get("pastillero_id"))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "pastillero_id invalido"}), 400
        if not _es_dueno(conn, tid, pid):
            return jsonify({"ok": False, "error": "solo el propietario comparte"}), 403
        telefono = "".join(c for c in str(data.get("telefono") or "") if c.isdigit())
        if len(telefono) < 7:
            return jsonify({"ok": False, "error": "telefono invalido"}), 400
        dest = conn.execute(
            "SELECT id FROM terceros WHERE regexp_replace(telefono, '[^0-9]', '', 'g') = %s LIMIT 1",
            (telefono,)).fetchone()
        if not dest:
            return jsonify({"ok": False, "error": "telefono sin cuenta TucTuc"}), 400
        if dest["id"] == tid:
            return jsonify({"ok": False, "error": "no te puedes invitar a ti mismo"}), 400
        conn.execute(
            """INSERT INTO relaciones_pastillero (pastillero_id, usuario_id, tipo)
               VALUES (%s, %s, 'invitado') ON CONFLICT (pastillero_id, usuario_id) DO NOTHING""",
            (pid, dest["id"]))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.post("/api/pastilleros/responder-invitacion")
def api_pastilleros_responder():
    from ..db import get_db_connection
    data = request.get_json() or {}
    conn = get_db_connection()
    try:
        tid = _tercero_sesion(conn)
        if not tid:
            return jsonify({"ok": False, "error": "No autenticado"}), 401
        try:
            pid = int(data.get("pastillero_id"))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "pastillero_id invalido"}), 400
        inv = conn.execute(
            """SELECT 1 FROM relaciones_pastillero
               WHERE pastillero_id = %s AND usuario_id = %s AND tipo = 'invitado'""",
            (pid, tid)).fetchone()
        if not inv:
            return jsonify({"ok": False, "error": "sin invitacion"}), 404
        if data.get("acepta"):
            conn.execute(
                """UPDATE relaciones_pastillero SET tipo = 'miembro'
                   WHERE pastillero_id = %s AND usuario_id = %s""", (pid, tid))
        else:
            conn.execute(
                "DELETE FROM relaciones_pastillero WHERE pastillero_id = %s AND usuario_id = %s",
                (pid, tid))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        try:
            conn.close()
        except Exception:
            pass
