"""Editor clinico admin (port V1 editar_medicamento + asociar diagnosticos)."""
import json
import os
import re
import urllib.parse
import urllib.request

from flask import Blueprint, abort, jsonify, render_template, request, session

bp = Blueprint("clinico", __name__)

UPLOADS = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "static", "uploads"))
EXT_IMG = {"jpg", "jpeg", "png", "webp"}
GOOGLE_CSE_KEY = "AIzaSyCiAtNFl95bJJFuqiNsiYynBS3LuDisq9g"
GOOGLE_CSE_CX = "40c8305664a9147e"
PALABRAS_PROHIBIDAS = {
    'adultos', 'adulto', 'ninos', 'nino', 'hijo', 'hijos', 'paciente', 'pacientes',
    'persona', 'personas', 'indicaciones', 'tratamiento', 'medicamento', 'medicina',
    'dosis', 'tomar', 'usar', 'recibir', 'depende', 'muchos', 'algunos', 'estos',
    'esos', 'aquellos', 'cir', 'antes', 'despues', 'durante', 'siempre', 'nunca',
    'sintomas', 'sintomas', 'causa', 'causas', 'cuidado', 'alivio', 'aliviar',
}
PATRONES_SINTOMAS = [
    r'(?:alivia|trata|reduce|calma|combate)\s+(?:el|la)?\s*([a-z]{4,20}(?:\s+[a-z]{4,20})?)',
    r'\b(dolor|fiebre|inflamacion|picazon|nauseas|vomitos|tos|mareos|diarrea)\s+(?:de|en)?\s*([a-z\s]{0,20})',
    r'para\s+(?:el|la)\s+([a-z]{4,20}(?:\s+[a-z]{4,20})?)\b',
]


DDL_CLINICO = [
    'ALTER TABLE "CONFIGURACION_SISTEMA" ADD COLUMN IF NOT EXISTS google_cse_key TEXT',
    'ALTER TABLE "CONFIGURACION_SISTEMA" ADD COLUMN IF NOT EXISTS google_cse_cx TEXT',
]


def _asegurar_tablas(conn):
    for sql in DDL_CLINICO:
        try:
            conn.execute(sql)
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass


def _cse_config(conn):
    try:
        r = conn.execute(
            'SELECT google_cse_key, google_cse_cx FROM "CONFIGURACION_SISTEMA" LIMIT 1').fetchone()
    except Exception:
        return GOOGLE_CSE_KEY, GOOGLE_CSE_CX
    if not r:
        return GOOGLE_CSE_KEY, GOOGLE_CSE_CX
    return r["google_cse_key"] or GOOGLE_CSE_KEY, r["google_cse_cx"] or GOOGLE_CSE_CX


def _es_admin():
    return session.get("rol") == "Administrador"


def _db():
    from ..db import get_db_connection
    return get_db_connection()


def _close(conn):
    try:
        conn.close()
    except Exception:
        pass


def _siguiente_id(conn, tabla):
    r = conn.execute('SELECT COALESCE(MAX(id), 0) + 1 AS nid FROM "%s"' % tabla).fetchone()
    return r["nid"]


def _jsonable(rows):
    out = []
    for r in rows:
        d = dict(r.items()) if hasattr(r, "items") else dict(r)
        for k, v in d.items():
            if hasattr(v, "strftime"):
                d[k] = v.strftime("%d/%m/%y")
        out.append(d)
    return out


def _guardar_set(conn, tabla, col_med, col_otro, med_id, ids):
    """Reemplaza el set asociado (V1 guardar_sintomas): DELETE + INSERT dedup."""
    conn.execute('DELETE FROM "%s" WHERE %s = %%s' % (tabla, col_med), (med_id,))
    n = 0
    for otro in dict.fromkeys(int(i) for i in (ids or [])):
        conn.execute(
            'INSERT INTO "%s" (%s, %s) VALUES (%%s, %%s) ON CONFLICT DO NOTHING'
            % (tabla, col_med, col_otro), (med_id, otro))
        n += 1
    return n


def _limpiar_nombre(texto):
    """Port V1 limpiar_nombre_para_sintomas: quita presentacion y concentracion."""
    t = (texto or "").lower()
    for p in ('inyeccion', 'comprimido', 'comprimidos', 'capsula', 'capsulas', 'gotas',
              'gota', 'ampolla', 'ampollas', 'jarabe', 'solucion', 'suspension', 'crema',
              'unguento', 'gel', 'polvo', 'tableta', 'pastilla', 'tabletas', 'pastillas',
              'spray', 'aerosol', 'locion', 'pomada', 'supositorios', 'supositorio',
              'parche', 'parches', 'paquete', 'pack', 'caja', 'frasco', 'botella'):
        t = re.sub(r'\b' + p + r'\b', '', t)
    t = re.sub(r'\b\d+\s*(mg|ml|g|gr|%|ui|mcg)\b', '', t)
    t = re.sub(r'\/?\s*(mg|ml|g|gr|%|ui|mcg)\b', '', t)
    t = re.sub(r'\b(paquete|pack)\s+[x]\s+\d+\b', '', t)
    t = re.sub(r'\s+', ' ', t).strip()
    return t if t else "medicamento"


def _detectar_en_texto(texto, sintomas_bd, rechazadas):
    """Port V1: existentes por nombre/sinonimo + nuevos por patrones - rechazadas."""
    vistos = {}
    tl = (texto or "").lower()
    for sid, nombre, desc in sintomas_bd:
        nom = (nombre or "").lower()
        if nom and re.search(r'\b' + re.escape(nom) + r'\b', tl):
            vistos[sid] = {"id": sid, "nombre": nombre, "confianza": "alta",
                           "motivo": 'Encontrado: "%s"' % nombre, "tipo": "existente"}
            continue
        for term in [x.strip() for x in (desc or "").split(",") if len(x.strip()) > 3]:
            if re.search(r'\b' + re.escape(term.lower()) + r'\b', tl):
                vistos.setdefault(sid, {"id": sid, "nombre": nombre, "confianza": "media",
                                        "motivo": 'Termino: "%s"' % term, "tipo": "existente"})
                break
    existentes = sorted(vistos.values(), key=lambda x: 0 if x["confianza"] == "alta" else 1)
    cand = set()
    for pat in PATRONES_SINTOMAS:
        for m in re.finditer(pat, tl, re.IGNORECASE):
            if m.lastindex and m.lastindex >= 1:
                c = (m.group(1) or "").strip()
                if m.lastindex >= 2 and m.group(2):
                    c = ("%s %s" % (c, m.group(2))).strip()
                c = re.sub(r'\b(el|la|los|las|de|del|en|con|por|para|y|o|su|tu|mi)\b', '', c)
                c = re.sub(r'\s+', ' ', c).strip()
                if c and 4 <= len(c) <= 35 and 1 <= len(c.split()) <= 3:
                    cand.add(c)
    nuevos = []
    for c in cand:
        limpio = " ".join(p for p in c.lower().split() if p not in PALABRAS_PROHIBIDAS)
        if limpio and len(limpio) >= 4 and limpio[0].isalpha():
            cap = " ".join(w.capitalize() for w in limpio.split())
            if not any(s["nombre_sugerido"].lower() == limpio for s in nuevos):
                nuevos.append({"nombre_sugerido": cap, "descripcion_sugerida": limpio,
                               "tipo": "nuevo", "confianza": "sugerencia"})
    nuevos = nuevos[:8]
    rech = set((r or "").lower() for r in (rechazadas or []))
    return existentes, [s for s in nuevos if s["descripcion_sugerida"].lower() not in rech]


def _texto_google(nombre, componente=None, key=None, cx=None):
    txt = ""
    for q in ([nombre] + ([componente] if componente else [])):
        url = ("https://www.googleapis.com/customsearch/v1?key=%s&cx=%s&q=%s&num=10"
               % (key or GOOGLE_CSE_KEY, cx or GOOGLE_CSE_CX,
                  urllib.parse.quote("%s para que sirve indicaciones sintomas trata alivia" % q)))
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
            for it in data.get("items", []):
                txt += " %s %s" % (it.get("title", ""), it.get("snippet", ""))
        except Exception:
            pass
    return txt


@bp.get("/admin/medicamento")
def pagina_buscar_med():
    if not _es_admin():
        abort(403)
    return render_template("editor_clinico.html", med=None)


@bp.get("/admin/medicamento/<int:mid>")
def pagina_editar_med(mid):
    if not _es_admin():
        abort(403)
    conn = _db()
    try:
        m = conn.execute('SELECT * FROM "MEDICAMENTOS" WHERE id = %s', (mid,)).fetchone()
    finally:
        _close(conn)
    if not m:
        abort(404)
    return render_template("editor_clinico.html", med=dict(m))


@bp.get("/api/clinico/buscar-med")
def api_buscar_med():
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    q = (request.args.get("q") or "").strip()
    if len(q) < 2:
        return jsonify({"ok": False, "error": "q minimo 2 caracteres"}), 400
    conn = _db()
    try:
        rows = conn.execute(
            'SELECT id, nombre FROM "MEDICAMENTOS" WHERE nombre ILIKE %s ORDER BY id LIMIT 20',
            ("%" + q + "%",)).fetchall()
        return jsonify({"ok": True, "medicamentos": [dict(r) for r in rows]})
    finally:
        _close(conn)


@bp.post("/api/clinico/medicamento")
def api_guardar_med():
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    data = request.get_json() or {}
    nombre = (data.get("nombre") or "").strip()
    if not nombre:
        return jsonify({"ok": False, "error": "nombre requerido"}), 400
    mid = data.get("id")
    try:
        mid = int(mid) if mid else None
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "id invalido"}), 400
    comp = data.get("componente_activo_id")
    try:
        comp = int(comp) if comp else None
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "componente invalido"}), 400
    if mid and comp and comp == mid:
        return jsonify({"ok": False, "error": "no puede ser su propio componente"}), 400
    pres = (data.get("presentacion") or "").strip()
    conc = (data.get("concentracion") or "").strip()
    atc = (data.get("codigo_atc_puro") or "").upper().strip()
    desc_atc = data.get("descripcion_tecnica_atc") or ""
    activo = bool(data.get("activo", True))
    conn = _db()
    try:
        if comp:
            if not conn.execute('SELECT id FROM "MEDICAMENTOS" WHERE id = %s', (comp,)).fetchone():
                return jsonify({"ok": False, "error": "componente no existe"}), 400
        if mid and comp:
            usados = conn.execute(
                'SELECT id FROM "MEDICAMENTOS" WHERE componente_activo_id = %s AND id != %s LIMIT 1',
                (mid, mid)).fetchone()
            if usados:
                return jsonify({"ok": False, "error": "es componente de otros"}), 400
        if mid:
            conn.execute(
                """UPDATE "MEDICAMENTOS" SET nombre = %s, presentacion = %s, concentracion = %s,
                   codigo_atc_puro = %s, descripcion_tecnica_atc = %s, componente_activo_id = %s,
                   activo = %s WHERE id = %s""",
                (nombre, pres, conc, atc, desc_atc, comp, activo, mid))
        else:
            mid = _siguiente_id(conn, "MEDICAMENTOS")
            conn.execute(
                """INSERT INTO "MEDICAMENTOS" (id, nombre, presentacion, concentracion,
                   codigo_atc_puro, descripcion_tecnica_atc, componente_activo_id, activo)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (mid, nombre, pres, conc, atc, desc_atc, comp, activo))
        conn.commit()
        return jsonify({"ok": True, "id": mid})
    finally:
        _close(conn)


@bp.get("/api/clinico/sintomas")
def api_sintomas():
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    conn = _db()
    try:
        rows = conn.execute(
            'SELECT id, nombre, descripcion_lower FROM "SINTOMAS" ORDER BY nombre').fetchall()
        return jsonify({"ok": True, "sintomas": [
            {"id": r["id"], "nombre": r["nombre"], "sinonimos": r["descripcion_lower"] or ""}
            for r in rows]})
    finally:
        _close(conn)


@bp.get("/api/clinico/diagnosticos")
def api_diagnosticos():
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    conn = _db()
    try:
        rows = conn.execute('SELECT id, descripcion FROM "DIAGNOSTICOS" ORDER BY id').fetchall()
        return jsonify({"ok": True, "diagnosticos": [dict(r) for r in rows]})
    finally:
        _close(conn)


@bp.get("/api/clinico/medicamento/<int:mid>/sintomas")
def api_med_sintomas(mid):
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    conn = _db()
    try:
        rows = conn.execute(
            """SELECT ms.sintoma_id, s.nombre, s.descripcion_lower FROM "MEDICAMENTO_SINTOMA" ms
               JOIN "SINTOMAS" s ON s.id = ms.sintoma_id
               WHERE ms.medicamento_id = %s ORDER BY s.nombre""", (mid,)).fetchall()
        return jsonify({"ok": True, "sintomas": [
            {"sintoma_id": r["sintoma_id"], "nombre": r["nombre"],
             "sinonimos": r["descripcion_lower"] or ""} for r in rows]})
    finally:
        _close(conn)


@bp.post("/api/clinico/medicamento/<int:mid>/sintomas")
def api_med_sintomas_guardar(mid):
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    data = request.get_json() or {}
    conn = _db()
    try:
        n = _guardar_set(conn, "MEDICAMENTO_SINTOMA", "medicamento_id", "sintoma_id",
                         mid, data.get("sintomas", []))
        conn.commit()
        return jsonify({"ok": True, "mensaje": "Se guardaron %d sintomas" % n})
    finally:
        _close(conn)


@bp.get("/api/clinico/medicamento/<int:mid>/diagnosticos")
def api_med_diagnosticos(mid):
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    conn = _db()
    try:
        rows = conn.execute(
            """SELECT dm.diagnostico_id, d.descripcion FROM "DIAGNOSTICO_MEDICAMENTO" dm
               JOIN "DIAGNOSTICOS" d ON d.id = dm.diagnostico_id
               WHERE dm.medicamento_id = %s ORDER BY dm.diagnostico_id""", (mid,)).fetchall()
        return jsonify({"ok": True, "diagnosticos": [dict(r) for r in rows]})
    finally:
        _close(conn)


@bp.post("/api/clinico/medicamento/<int:mid>/diagnosticos")
def api_med_diagnosticos_guardar(mid):
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    data = request.get_json() or {}
    conn = _db()
    try:
        n = _guardar_set(conn, "DIAGNOSTICO_MEDICAMENTO", "medicamento_id", "diagnostico_id",
                         mid, data.get("diagnosticos", []))
        conn.commit()
        return jsonify({"ok": True, "mensaje": "Se guardaron %d diagnosticos" % n})
    finally:
        _close(conn)


@bp.get("/api/clinico/medicamento/<int:mid>/hermanos")
def api_med_hermanos(mid):
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    try:
        comp = int(request.args.get("componente_activo_id", 0) or 0) or None
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "componente invalido"}), 400
    conn = _db()
    try:
        if not comp:
            m = conn.execute('SELECT componente_activo_id FROM "MEDICAMENTOS" WHERE id = %s',
                             (mid,)).fetchone()
            comp = m["componente_activo_id"] if m else None
        if not comp:
            return jsonify({"ok": True, "componente_id": None, "componente_nombre": None,
                            "medicamentos_hermanos": [], "sintomas_actuales": []})
        c = conn.execute('SELECT nombre FROM "MEDICAMENTOS" WHERE id = %s', (comp,)).fetchone()
        hermanos = conn.execute(
            'SELECT id, nombre FROM "MEDICAMENTOS" WHERE componente_activo_id = %s AND id != %s'
            " ORDER BY nombre", (comp, mid)).fetchall()
        out = []
        for h in hermanos:
            ss = conn.execute(
                """SELECT ms.sintoma_id, s.nombre FROM "MEDICAMENTO_SINTOMA" ms
                   JOIN "SINTOMAS" s ON s.id = ms.sintoma_id
                   WHERE ms.medicamento_id = %s ORDER BY s.nombre""", (h["id"],)).fetchall()
            out.append({"id": h["id"], "nombre": h["nombre"],
                        "sintomas": [{"id": s["sintoma_id"], "nombre": s["nombre"]} for s in ss],
                        "cantidad_sintomas": len(ss)})
        act = conn.execute('SELECT sintoma_id FROM "MEDICAMENTO_SINTOMA" WHERE medicamento_id = %s',
                           (mid,)).fetchall()
        return jsonify({"ok": True, "componente_id": comp,
                        "componente_nombre": c["nombre"] if c else None,
                        "medicamentos_hermanos": out,
                        "sintomas_actuales": [s["sintoma_id"] for s in act]})
    finally:
        _close(conn)


@bp.get("/api/clinico/componentes")
def api_componentes():
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    try:
        mid = int(request.args.get("medicamento_id", 0) or 0) or None
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "parametros invalidos"}), 400
    conn = _db()
    try:
        if mid:
            rows = conn.execute(
                'SELECT id, nombre FROM "MEDICAMENTOS" WHERE componente_activo_id IS NULL'
                " AND id != %s ORDER BY LOWER(nombre)", (mid,)).fetchall()
        else:
            rows = conn.execute(
                'SELECT id, nombre FROM "MEDICAMENTOS" WHERE componente_activo_id IS NULL'
                " ORDER BY LOWER(nombre)").fetchall()
        return jsonify({"ok": True, "componentes_activos": [dict(r) for r in rows]})
    finally:
        _close(conn)


@bp.get("/api/clinico/medicamento/<int:mid>/es-componente")
def api_es_componente(mid):
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    conn = _db()
    try:
        rows = conn.execute(
            'SELECT id, nombre FROM "MEDICAMENTOS" WHERE componente_activo_id = %s ORDER BY nombre',
            (mid,)).fetchall()
        usos = [dict(r) for r in rows]
        return jsonify({"ok": True, "es_componente_activo": len(usos) > 0,
                        "medicamentos_que_lo_usan": usos})
    finally:
        _close(conn)


@bp.get("/api/clinico/buscar-sintomas")
def api_buscar_sintomas():
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    nombre = (request.args.get("nombre") or "").strip()
    if not nombre:
        return jsonify({"ok": False, "error": "Falta el nombre del medicamento"}), 400
    nombre = _limpiar_nombre(nombre)
    try:
        mid = int(request.args.get("medicamento_id", 0) or 0) or None
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "parametros invalidos"}), 400
    conn = _db()
    try:
        comp_nombre = None
        if mid:
            r = conn.execute(
                """SELECT m.nombre FROM "MEDICAMENTOS" m WHERE m.id = (
                       SELECT componente_activo_id FROM "MEDICAMENTOS" WHERE id = %s)""",
                (mid,)).fetchone()
            if r and r["nombre"]:
                comp_nombre = r["nombre"].split()[0]
        _key, _cx = _cse_config(conn)
        texto = _texto_google(nombre, comp_nombre, _key, _cx)
        if not texto.strip():
            return jsonify({"ok": True, "sintomas_encontrados": [],
                            "sintomas_nuevos_sugeridos": [], "total": 0})
        bd = conn.execute('SELECT id, nombre, descripcion_lower FROM "SINTOMAS"').fetchall()
        rej = conn.execute("SELECT indicacion_nombre FROM indicaciones_rechazadas").fetchall()
        ex, nuevos = _detectar_en_texto(
            texto, [(s["id"], s["nombre"], s["descripcion_lower"]) for s in bd],
            [r["indicacion_nombre"] for r in rej])
        return jsonify({"ok": True, "medicamento": nombre, "sintomas_encontrados": ex,
                        "sintomas_nuevos_sugeridos": nuevos, "total": len(ex) + len(nuevos),
                        "fuente": "Google Custom Search API"})
    finally:
        _close(conn)


@bp.post("/api/clinico/procesar-texto/<int:mid>")
def api_procesar_texto(mid):
    """Port V1 procesar_texto_pegado: match real contra sintomiomas/diagnosticos."""
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    from ..sugerir_helpers import (detectar_diagnosticos_en_texto,
                                   extraer_sugeridos_de_texto_avanzado, normalizar,
                                   validar_texto_medicamento)
    data = request.get_json() or {}
    texto = (data.get("texto") or "").strip()
    if not texto or len(texto) < 20:
        return jsonify({"ok": False, "error": "Texto muy corto (minimo 20 caracteres)"}), 400
    conn = _db()
    try:
        m = conn.execute(
            """SELECT m.id, m.nombre, ca.nombre AS componente FROM "MEDICAMENTOS" m
               LEFT JOIN "MEDICAMENTOS" ca ON ca.id = m.componente_activo_id
               WHERE m.id = %s""", (mid,)).fetchone()
        if not m:
            return jsonify({"ok": False, "error": "Medicamento no encontrado"}), 404
        coincide, confianza = validar_texto_medicamento(texto, m["componente"] or m["nombre"])
        diag_raw = detectar_diagnosticos_en_texto(texto)
        diags, derivados = [], set()
        for d in diag_raw:
            f = conn.execute('SELECT id FROM "DIAGNOSTICOS" WHERE LOWER(descripcion) = %s',
                             (d["nombre"].lower(),)).fetchone()
            diags.append({"nombre": d["nombre"].title(), "id": f["id"] if f else None,
                          "sintomas": d["sintomas"], "nuevo": not f})
            for s in d["sintomas"]:
                derivados.add(normalizar(s))
        for s in extraer_sugeridos_de_texto_avanzado(texto):
            derivados.add(normalizar(s))
        bd = conn.execute('SELECT id, nombre FROM "SINTOMAS"').fetchall()
        sints = []
        for norm in sorted(derivados):
            f = next((x for x in bd if normalizar(x["nombre"]) == norm), None)
            sints.append({"label": f["nombre"] if f else norm.title(),
                          "id": f["id"] if f else None, "nuevo": not f})
        return jsonify({"ok": True,
                        "validacion": {"coincide": coincide, "confianza": confianza,
                                       "mensaje": "Texto validado" if coincide
                                       else "Confianza: %d%%" % confianza},
                        "diagnosticos": diags, "sintomas": sints})
    finally:
        _close(conn)


@bp.post("/api/clinico/guardar-sugeridos/<int:mid>")
def api_guardar_sugeridos(mid):
    """Port V1 guardar_sugerencias: crea nuevos + asocia + texto fuente + siguiente."""
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    data = request.get_json() or {}
    conn = _db()
    try:
        cre_s, cre_d = [], []
        for nom in data.get("nuevos_sintomas", []) or []:
            nom = (nom or "").strip()
            if not nom:
                continue
            if not conn.execute('SELECT id FROM "SINTOMAS" WHERE LOWER(nombre) = LOWER(%s)',
                                (nom,)).fetchone():
                sid = _siguiente_id(conn, "SINTOMAS")
                conn.execute('INSERT INTO "SINTOMAS" (id, nombre, descripcion_lower)'
                             " VALUES (%s, %s, %s)", (sid, nom.title(), nom.lower()))
                cre_s.append(sid)
        for dg in data.get("nuevos_diagnosticos", []) or []:
            nom = ((dg or {}).get("nombre") or "").strip()
            if not nom:
                continue
            if not conn.execute('SELECT id FROM "DIAGNOSTICOS" WHERE LOWER(descripcion) = LOWER(%s)',
                                (nom,)).fetchone():
                nid = _siguiente_id(conn, "DIAGNOSTICOS")
                conn.execute('INSERT INTO "DIAGNOSTICOS" (id, descripcion) VALUES (%s, %s)',
                             (nid, nom.title()))
                cre_d.append(nid)
        todos_s = [int(i) for i in (data.get("sintomas", []) or [])] + cre_s
        todos_d = [int(i) for i in (data.get("diagnosticos", []) or [])] + cre_d
        for sid in todos_s:
            conn.execute('INSERT INTO "MEDICAMENTO_SINTOMA" (medicamento_id, sintoma_id)'
                         " VALUES (%s, %s) ON CONFLICT DO NOTHING", (mid, sid))
        for did in todos_d:
            conn.execute('INSERT INTO "DIAGNOSTICO_MEDICAMENTO" (medicamento_id, diagnostico_id)'
                         " VALUES (%s, %s) ON CONFLICT DO NOTHING", (mid, did))
        tf = (data.get("texto_fuente") or "").strip()
        if tf:
            conn.execute('UPDATE "MEDICAMENTOS" SET texto_fuente = %s WHERE id = %s', (tf, mid))
        sig = conn.execute(
            """SELECT m.id FROM "MEDICAMENTOS" m
               LEFT JOIN "MEDICAMENTO_SINTOMA" ms ON ms.medicamento_id = m.id
               WHERE ms.sintoma_id IS NULL AND m.id != %s
               ORDER BY CASE WHEN m.componente_activo_id IS NULL THEN 1 ELSE 0 END,
                 (SELECT CASE WHEN EXISTS (SELECT 1 FROM productos p
                    WHERE p.medicamento_id = m.id AND COALESCE(p.precio, 0) > 0)
                    THEN 0 ELSE 1 END), m.nombre LIMIT 1""", (mid,)).fetchone()
        conn.commit()
        return jsonify({"ok": True, "siguiente_id": sig["id"] if sig else None,
                        "sintomas_guardados": len(todos_s),
                        "diagnosticos_guardados": len(todos_d)})
    finally:
        _close(conn)


@bp.post("/api/clinico/sintomas/crear")
def api_crear_sintoma():
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    data = request.get_json() or {}
    nombre = (data.get("nombre") or "").strip()
    desc = (data.get("descripcion") or "").strip()
    mid = data.get("medicamento_id")
    if not nombre:
        return jsonify({"ok": False, "error": "Falta el nombre del sintoma"}), 400
    conn = _db()
    try:
        ex = conn.execute('SELECT id FROM "SINTOMAS" WHERE LOWER(nombre) = LOWER(%s)',
                          (nombre,)).fetchone()
        if ex:
            sid, accion = ex["id"], "encontrado"
        else:
            sid = _siguiente_id(conn, "SINTOMAS")
            conn.execute('INSERT INTO "SINTOMAS" (id, nombre, descripcion_lower) VALUES (%s, %s, %s)',
                         (sid, nombre, desc if desc else nombre))
            accion = "creado"
        if mid:
            ya = conn.execute(
                'SELECT 1 FROM "MEDICAMENTO_SINTOMA" WHERE medicamento_id = %s AND sintoma_id = %s',
                (mid, sid)).fetchone()
            if not ya:
                conn.execute('INSERT INTO "MEDICAMENTO_SINTOMA" (medicamento_id, sintoma_id)'
                             " VALUES (%s, %s) ON CONFLICT DO NOTHING", (mid, sid))
        conn.commit()
        return jsonify({"ok": True, "id": sid, "accion": accion})
    finally:
        _close(conn)


@bp.post("/api/clinico/sintomas/<int:sid>/actualizar")
def api_actualizar_sintoma(sid):
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    data = request.get_json() or {}
    nombre = (data.get("nombre") or "").strip()
    desc = (data.get("descripcion") or "").strip()
    if not nombre:
        return jsonify({"ok": False, "error": "El nombre es obligatorio"}), 400
    conn = _db()
    try:
        if not conn.execute('SELECT id FROM "SINTOMAS" WHERE id = %s', (sid,)).fetchone():
            return jsonify({"ok": False, "error": "Sintoma no encontrado"}), 404
        conn.execute('UPDATE "SINTOMAS" SET nombre = %s, descripcion_lower = %s WHERE id = %s',
                     (nombre, desc, sid))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        _close(conn)


@bp.post("/api/clinico/indicaciones/rechazar")
def api_rechazar_indicacion():
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    data = request.get_json() or {}
    nom = (data.get("indicacion_nombre") or "").strip().lower()
    if not nom:
        return jsonify({"ok": False, "error": "Falta nombre de indicacion"}), 400
    conn = _db()
    try:
        if conn.execute("SELECT id FROM indicaciones_rechazadas WHERE indicacion_nombre = %s",
                        (nom,)).fetchone():
            return jsonify({"ok": True, "mensaje": "Ya estaba rechazada"})
        nid = _siguiente_id(conn, "indicaciones_rechazadas")
        conn.execute("INSERT INTO indicaciones_rechazadas (id, indicacion_nombre, admin_id)"
                     " VALUES (%s, %s, %s)", (nid, nom, session.get("usuario_id", 1)))
        conn.commit()
        return jsonify({"ok": True, "mensaje": "Indicacion rechazada exitosamente"})
    finally:
        _close(conn)


@bp.post("/api/clinico/medicamento/<int:mid>/imagen")
def api_med_imagen(mid):
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    if "imagen" not in request.files:
        return jsonify({"ok": False, "error": "No se envio imagen"}), 400
    f = request.files["imagen"]
    if not f or not f.filename:
        return jsonify({"ok": False, "error": "Archivo vacio"}), 400
    ext = f.filename.rsplit(".", 1)[1].lower() if "." in f.filename else "jpg"
    if ext not in EXT_IMG:
        return jsonify({"ok": False, "error": "Extension no permitida: %s" % ext}), 400
    conn = _db()
    try:
        m = conn.execute('SELECT nombre FROM "MEDICAMENTOS" WHERE id = %s', (mid,)).fetchone()
        if not m:
            return jsonify({"ok": False, "error": "Medicamento no encontrado"}), 404
        seguro = re.sub(r'[\\/:"*?<>|]+', "_", m["nombre"]).strip()
        fname = "%s.%s" % (seguro, ext)
        try:
            os.makedirs(UPLOADS, exist_ok=True)
            f.stream.seek(0)
            f.save(os.path.join(UPLOADS, fname))
        except Exception as e:
            return jsonify({"ok": False, "error": "No se pudo guardar: %s" % e}), 500
        conn.execute('UPDATE "MEDICAMENTOS" SET imagen = %s WHERE id = %s', (fname, mid))
        conn.commit()
        return jsonify({"ok": True, "imagen": fname})
    finally:
        _close(conn)


# --- Consulta de sintomas + receta (port V1 /prueba_consulta, F4 01-12) ---


@bp.get("/consulta")
def pagina_consulta():
    return render_template("consulta_receta.html")


def _like_consulta(q):
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _ids_set(ids):
    out = set()
    for i in (ids or []):
        try:
            out.add(int(i))
        except (TypeError, ValueError):
            continue
    return out


def _buscar_sintomas(conn, q):
    q = (q or "").strip()
    if not q:
        return []
    pat = _like_consulta(q)
    rows = conn.execute(
        'SELECT id, nombre FROM "SINTOMAS" '
        "WHERE nombre ILIKE %s OR descripcion_lower ILIKE %s "
        "ORDER BY nombre LIMIT 10", (pat, pat)).fetchall()
    return [{"id": r["id"], "nombre": r["nombre"]} for r in rows]


@bp.get("/api/sintomas/buscar")
def api_sintomas_buscar():
    conn = _db()
    try:
        return jsonify({"ok": True, "sintomas": _buscar_sintomas(conn, request.args.get("q", ""))})
    finally:
        _close(conn)


def _crear_sintoma(conn, nombre):
    nombre = (nombre or "").strip()
    if not nombre:
        return {"ok": False, "error": "El nombre del síntoma es obligatorio."}
    ex = conn.execute('SELECT id, nombre FROM "SINTOMAS" WHERE LOWER(nombre) = LOWER(%s)',
                      (nombre,)).fetchone()
    if ex:
        return {"ok": True, "mensaje": "Síntoma ya existente.",
                "id": ex["id"], "nombre": ex["nombre"]}
    nid = _siguiente_id(conn, "SINTOMAS")
    conn.execute('INSERT INTO "SINTOMAS" (id, nombre, descripcion_lower) VALUES (%s, %s, %s)',
                 (nid, nombre, nombre.lower()))
    conn.commit()
    return {"ok": True, "mensaje": "Síntoma creado exitosamente.", "id": nid, "nombre": nombre}


@bp.post("/api/sintomas/crear")
def api_sintomas_crear():
    if not session.get("usuario_id"):
        return jsonify({"ok": False, "error": "Entra a TucTuc primero."}), 401
    data = request.get_json(force=True, silent=True) or {}
    conn = _db()
    try:
        out = _crear_sintoma(conn, data.get("nombre", ""))
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        return jsonify({"ok": False, "error": "Error interno al crear el síntoma."}), 500
    finally:
        _close(conn)
    return jsonify(out), (200 if out["ok"] else 400)


def _diag_para_sintomas(conn, ids):
    objetivo = _ids_set(ids)
    if not objetivo:
        return []
    filas = conn.execute(
        'SELECT ds.diagnostico_id, d.descripcion, ds.sintoma_id FROM "DIAGNOSTICO_SINTOMA" ds '
        'JOIN "DIAGNOSTICOS" d ON d.id = ds.diagnostico_id '
        "ORDER BY ds.diagnostico_id, ds.sintoma_id").fetchall()
    mapa = {}
    for f in filas:
        did = f["diagnostico_id"]
        mapa.setdefault(did, {"descripcion": f["descripcion"], "req": set()})
        mapa[did]["req"].add(f["sintoma_id"])
    out = []
    for did, info in mapa.items():
        if objetivo.issubset(info["req"]):
            falt = sorted(info["req"] - objetivo)
            nombres = []
            if falt:
                noms = conn.execute('SELECT id, nombre FROM "SINTOMAS" WHERE id = ANY(%s)',
                                    (falt,)).fetchall()
                nombres = [{"id": r["id"], "nombre": r["nombre"]} for r in noms]
            out.append({"id": did, "descripcion": info["descripcion"],
                        "sintomas_faltantes": nombres, "cantidad_faltantes": len(falt)})
    out.sort(key=lambda x: x["cantidad_faltantes"])
    return out


@bp.post("/api/diagnosticos/buscar_simple")
def api_diag_buscar():
    data = request.get_json(force=True, silent=True) or {}
    ids = data.get("ids_sintomas_usuario", [])
    if not ids:
        return jsonify({"ok": True, "diagnosticos": [],
                        "mensaje": "No se proporcionaron síntomas."})
    conn = _db()
    try:
        return jsonify({"ok": True, "diagnosticos": _diag_para_sintomas(conn, ids)})
    finally:
        _close(conn)


def _ofertas_para_sintomas(conn, ids, precio_min="", precio_max=""):
    objetivo = _ids_set(ids)
    if not objetivo:
        return []
    sql = (
        "SELECT p.id AS precio_id, p.medicamento_id, p.fabricante_id, p.precio, "
        "p.imagen AS imagen_precio, m.nombre AS medicamento_nombre, m.presentacion, "
        "m.concentracion, m.imagen AS imagen_medicamento, m.componente_activo_id, "
        "ca.nombre AS componente_activo_nombre, f.nombre AS fabricante_nombre, "
        "t.nombre AS tienda_nombre, t.slug AS tienda_slug, "
        'ms.sintoma_id AS sintoma_id, s.nombre AS sintoma_nombre '
        "FROM productos p "
        "JOIN tiendas t ON t.tercero_id = p.negocio_id "
        'JOIN "MEDICAMENTOS" m ON m.id = p.medicamento_id '
        'LEFT JOIN "FABRICANTES" f ON f.id = p.fabricante_id '
        'LEFT JOIN "MEDICAMENTOS" ca ON ca.id = m.componente_activo_id '
        'LEFT JOIN "MEDICAMENTO_SINTOMA" ms ON ms.medicamento_id = m.id '
        'LEFT JOIN "SINTOMAS" s ON s.id = ms.sintoma_id '
        "WHERE p.medicamento_id IS NOT NULL "
        "AND p.disponible IS TRUE AND p.precio > 0 AND m.activo IS NOT FALSE "
        "AND t.activo IS TRUE AND (t.fecha_vence IS NULL OR t.fecha_vence >= CURRENT_DATE) "
        'AND m.id IN (SELECT medicamento_id FROM "MEDICAMENTO_SINTOMA" '
        "WHERE sintoma_id = ANY(%s))"
    )
    params = [sorted(objetivo)]
    if precio_min:
        try:
            sql += " AND p.precio >= %s"
            params.append(float(precio_min))
        except (TypeError, ValueError):
            pass
    if precio_max:
        try:
            sql += " AND p.precio <= %s"
            params.append(float(precio_max))
        except (TypeError, ValueError):
            pass
    sql += " ORDER BY m.nombre, f.nombre NULLS FIRST, p.id"
    rows = conn.execute(sql, params).fetchall()
    agrupados = {}
    for row in rows:
        pid = row["precio_id"]
        if pid not in agrupados:
            agrupados[pid] = {"precio": row, "sintomas": []}
        if row["sintoma_id"]:
            agrupados[pid]["sintomas"].append({"id": row["sintoma_id"],
                                               "nombre": row["sintoma_nombre"]})
    return _detalle_productos(list(agrupados.values()), objetivo)


def _detalle_productos(grupos, objetivo):
    objetivo = set(objetivo)
    out = []
    for g in grupos:
        p = g["precio"]
        sins = g["sintomas"]
        ids_med = {s["id"] for s in sins}
        coinc = objetivo & ids_med
        sobr = ids_med - objetivo
        n = len(ids_med)
        espec = 1000 / n if n else 0
        out.append({
            "precio_id": p["precio_id"], "medicamento_id": p["medicamento_id"],
            "fabricante_id": p["fabricante_id"], "nombre": p["medicamento_nombre"],
            "presentacion": p["presentacion"] or "", "concentracion": p["concentracion"] or "",
            "fabricante": p["fabricante_nombre"], "precio": float(p["precio"]),
            "tienda": p["tienda_nombre"], "tienda_slug": p["tienda_slug"],
            "imagen": p["imagen_precio"] or p["imagen_medicamento"],
            "componente_activo": p["componente_activo_nombre"] or None,
            "sintomas_totales": [s["nombre"] for s in sins],
            "sintomas_ids_asociados": [s["id"] for s in sins],
            "ids_coincidentes": coinc,
            "sintomas_coincidentes_nombres": [s["nombre"] for s in sins if s["id"] in coinc],
            "ids_sobrantes": sobr,
            "sintomas_sobrantes_nombres": [s["nombre"] for s in sins if s["id"] in sobr],
            "coincidencias": len(coinc), "sintomas_totales_count": n,
            "especificidad_score": espec,
        })
    return out


def _greedy_seleccion(detalle, objetivo):
    objetivo = set(objetivo)
    cubiertos = set()
    orden = []
    rest = list(detalle)
    while rest and len(cubiertos) < len(objetivo):
        best = None
        best_v = float("-inf")
        best_i = -1
        for i, prod in enumerate(rest):
            coinc = prod.get("ids_coincidentes", set())
            if not isinstance(coinc, set):
                continue
            nuevos = coinc - cubiertos
            if not nuevos:
                val = -1000
            else:
                sobr = prod.get("ids_sobrantes", set())
                if not isinstance(sobr, set):
                    continue
                val = len(nuevos) * 100 - len(sobr) * 10 + prod["especificidad_score"] * 0.1
            if val > best_v:
                best_v, best, best_i = val, prod, i
        if best is None:
            break
        fin = best.get("ids_coincidentes", set())
        if not isinstance(fin, set):
            break
        cubiertos |= fin
        orden.append(best)
        rest.pop(best_i)
    orden.extend(rest)
    for p in orden:
        sobr = p.get("ids_sobrantes", set())
        pen = len(sobr) if isinstance(sobr, set) else 0
        p["score"] = p["coincidencias"] * 100 - pen * 10 + p["especificidad_score"]
        if isinstance(p.get("ids_coincidentes"), set):
            p["ids_coincidentes"] = list(p["ids_coincidentes"])
        if isinstance(p.get("ids_sobrantes"), set):
            p["ids_sobrantes"] = list(p["ids_sobrantes"])
    return orden


def _economica_seleccion(detalle, objetivo):
    objetivo = set(objetivo)
    cubiertos = set()
    sel = []
    rest = list(detalle)
    while rest and len(cubiertos) < len(objetivo):
        best = None
        best_v = float("inf")
        best_i = -1
        for i, prod in enumerate(rest):
            coinc = prod.get("ids_coincidentes", set())
            if not isinstance(coinc, set):
                continue
            nuevos = len(coinc - cubiertos)
            val = float("inf") if nuevos == 0 else prod["precio"] / nuevos
            if val < best_v:
                best_v, best, best_i = val, prod, i
        if best is None:
            break
        fin = best.get("ids_coincidentes", set())
        if isinstance(fin, set):
            cubiertos |= fin
        sel.append(best)
        rest.pop(best_i)
    for p in sel:
        p["score"] = 1 / (p["precio"] + 1)
        if isinstance(p.get("ids_coincidentes"), set):
            p["ids_coincidentes"] = list(p["ids_coincidentes"])
        if isinstance(p.get("ids_sobrantes"), set):
            p["ids_sobrantes"] = list(p["ids_sobrantes"])
    return sel


def _nombres_sintomas(conn, objetivo):
    if not objetivo:
        return []
    rows = conn.execute('SELECT id, nombre FROM "SINTOMAS" WHERE id = ANY(%s)',
                        (sorted(objetivo),)).fetchall()
    return [r["nombre"] for r in rows]


@bp.post("/api/medicamentos/por_sintomas_ids")
def api_meds_por_sintomas():
    data = request.get_json(force=True, silent=True) or {}
    ids = data.get("ids_sintomas_usuario", [])
    if not ids:
        return jsonify({"ok": True, "productos": [], "total": 0,
                        "mensaje": "No se proporcionaron IDs de síntomas."})
    conn = _db()
    try:
        det = _ofertas_para_sintomas(conn, ids, data.get("precio_min", ""),
                                     data.get("precio_max", ""))
        objetivo = _ids_set(ids)
        prods = _greedy_seleccion(det, objetivo)
        detect = _nombres_sintomas(conn, objetivo)
    finally:
        _close(conn)
    return jsonify({"ok": True, "productos": prods, "total": len(prods),
                    "sintomas_ingresados_ids": sorted(objetivo),
                    "sintomas_ingresados_nombres": detect})


@bp.post("/api/medicamentos/economicos")
def api_meds_economicos():
    data = request.get_json(force=True, silent=True) or {}
    ids = data.get("ids_sintomas_usuario", [])
    if not ids:
        return jsonify({"ok": True, "productos": [], "total": 0,
                        "mensaje": "No se proporcionaron IDs de síntomas."})
    conn = _db()
    try:
        det = _ofertas_para_sintomas(conn, ids, data.get("precio_min", ""),
                                     data.get("precio_max", ""))
        objetivo = _ids_set(ids)
        prods = _economica_seleccion(det, objetivo)
        detect = _nombres_sintomas(conn, objetivo)
    finally:
        _close(conn)
    return jsonify({"ok": True, "productos": prods, "total": len(prods),
                    "sintomas_ingresados_ids": sorted(objetivo),
                    "sintomas_ingresados_nombres": detect})
