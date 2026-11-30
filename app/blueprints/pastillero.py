# -*- coding: utf-8 -*-
"""Pastillero V2: botiquin por tercero. Port fiel de V1 (1_medicamentos.py).

Fase 1 (este archivo): tablas + CRUD + tomar + alertas + config de recordatorio.
Fase 2 (pendiente): tick en app/scheduler.py + envio Telegram (bot por definir).
Identidad: usuario_id = terceros.id (validado); pastillero activo en sesion.
Solo stdlib+flask.
"""
from datetime import datetime, timedelta
from decimal import Decimal

from flask import Blueprint, jsonify, request, session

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
              WHERE p.pastillero_id = %s """ + where + """
              GROUP BY p.id """ + _order_by(orden), tuple(params)).fetchall()
        out = []
        for m in _jsonable(meds):
            m["sintomas"] = m.pop("sintomas_str").split(",") if m.pop("sintomas_str") else []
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
