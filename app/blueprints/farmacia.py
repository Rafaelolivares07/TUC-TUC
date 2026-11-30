"""Buscador clinico de la drogueria: sintoma/diagnostico -> medicamentos -> ofertas. Publico, stdlib+flask."""
import os
import re
from decimal import Decimal

from flask import Blueprint, abort, jsonify, render_template, request, session

bp = Blueprint("farmacia", __name__)
NEGOCIO_DROGUERIA = 178
UPLOADS = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "static", "uploads"))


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

# --- Mesa de precios V1 (F6): motor fiel + APIs + pagina ---

DDL_MESA = [
    "ALTER TABLE productos ADD COLUMN IF NOT EXISTS fabricante_id INTEGER",
    "CREATE INDEX IF NOT EXISTS idx_productos_fabricante ON productos(fabricante_id)",
    """UPDATE productos p SET fabricante_id = m.id FROM (
        SELECT DISTINCT ON (lower(f.nombre)) f.id, lower(f.nombre) AS n FROM "FABRICANTES" f
    ) m WHERE p.fabricante_id IS NULL AND p.medicamento_id IS NOT NULL
      AND m.n = lower(substring(p.nombre from '\\(([^()]*)\\)\\s*$'))""",
    "DO $$ BEGIN IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='precios_competencia' AND column_name='inactivo_hasta' AND data_type='text') THEN ALTER TABLE precios_competencia ALTER COLUMN inactivo_hasta TYPE TIMESTAMP USING NULLIF(inactivo_hasta,'')::timestamp; END IF; END $$",
]


def _asegurar_tablas(conn):
    for sql in DDL_MESA:
        try:
            conn.execute(sql)
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass


def _es_admin():
    return session.get("rol") == "Administrador"


CFG_PRECIOS_CAMPOS = ["descuento_competencia", "recargo_escaso", "redondeo_superior",
                      "ganancia_min_escaso", "ganancia_max_escaso", "base_escaso",
                      "usar_precio", "permitir_publicar_sin_cotizaciones",
                      "recargo_1_cotizacion", "pedido_min_domicilio_gratis",
                      "umbral_brecha_2cot_baja", "umbral_brecha_2cot_alta",
                      "costo_operario_domicilio", "precio_domicilio"]


def _num(v):
    return float(v) if isinstance(v, Decimal) else v


def _precio_politica(cots, cfg):
    """Port fiel de calcular_precio_segun_politica V1. cots asc; -> int|None."""
    import math
    pres = sorted(float(c) for c in (cots or []))
    if not pres:
        return None
    cfg = cfg or {}
    r1 = float(cfg.get("recargo_1_cotizacion", 11))
    re_ = float(cfg.get("recargo_escaso", 8))
    gmin = float(cfg.get("ganancia_min_escaso", 1500))
    gmax = float(cfg.get("ganancia_max_escaso", 50000))
    desc = float(cfg.get("descuento_competencia", 200))
    pdom = float(cfg.get("precio_domicilio", 5000))
    cop = float(cfg.get("costo_operario_domicilio", 3333))
    pmin = float(cfg.get("pedido_min_domicilio_gratis", 50000))
    red = float(cfg.get("redondeo_superior", 0))
    if len(pres) == 1:
        base = pres[0]
        nuevo = base + max(base * r1 / 100, gmin)
        nuevo = min(nuevo, base + gmax)
    elif len(pres) == 2:
        base = pres[1]
        nuevo = base + max(base * re_ / 100, gmin)
        nuevo = min(nuevo, base + gmax)
    else:
        c2, c3 = pres[1], pres[2]
        brecha = c3 - c2
        if brecha < desc:
            base = c2
            nuevo = c2 + brecha / 2
        else:
            pcalc = c3 - desc
            ing = pdom if pcalc < pmin else 0
            dif = pcalc - c2 + ing - cop
            nuevo = pcalc if dif > gmin else pcalc + (gmin - dif)
            base = c3
        nuevo = min(nuevo, base + gmax)
    if red > 0:
        nuevo = math.ceil(nuevo / red) * red
    return round(nuevo)


def _config_precios(conn):
    f = conn.execute('SELECT * FROM "CONFIGURACION_PRECIOS" LIMIT 1').fetchone()
    return dict(f.items()) if f and hasattr(f, "items") else (dict(f) if f else {})


def _url_imagen(valor):
    v = (valor or "").strip()
    if not v:
        return ""
    if v.startswith(("data:image", "http://", "https://", "/")):
        return v
    from urllib.parse import quote
    return "/static/uploads/" + quote(v)


def _parse_data_url(data_url):
    """data:image/<ext>;base64,<b64> -> (ext, bytes) o (None, None)."""
    import base64
    if not data_url or not data_url.startswith("data:image/"):
        return None, None
    try:
        head, b64 = data_url.split(",", 1)
        mime = head.split(";")[0].split("/")[1].lower()
    except (ValueError, IndexError):
        return None, None
    if mime == "jpeg":
        mime = "jpg"
    if mime not in ("jpg", "png", "webp", "gif"):
        return None, None
    try:
        raw = base64.b64decode(b64, validate=True)
    except Exception:
        return None, None
    if not raw or len(raw) > 8 * 1024 * 1024:
        return None, None
    return mime, raw


def _reactivar_vencidas(conn):
    """V1 data: reactiva cotizaciones cuya pausa ya expiro."""
    conn.execute("""UPDATE precios_competencia SET inactivo_hasta = NULL, activo = TRUE
                    WHERE inactivo_hasta IS NOT NULL AND inactivo_hasta < NOW()""")
    conn.commit()


def _cots_oferta(conn, med, fab):
    """Todas las cotizaciones con detalle (V1 listar): activas primero, vigentes marcan."""
    out = []
    for r in conn.execute(
            """SELECT pc.id AS cot_id, pc.precio, pc.competidor_id, t.nombre AS competidor,
                      pc.fecha_actualizacion AS fecha, COALESCE(pc.url, pc.fuente_url) AS url,
                      pc.activo, pc.inactivo_hasta, pc.observaciones
               FROM precios_competencia pc LEFT JOIN terceros t ON t.id = pc.competidor_id
               WHERE pc.medicamento_id = %s AND pc.fabricante_id = %s
               ORDER BY COALESCE(pc.activo, TRUE) DESC, pc.precio ASC""",
            (med, fab)).fetchall():
        f = r["fecha"]
        vto = r["inactivo_hasta"]
        vigente = (r["activo"] if r["activo"] is not None else True) and vto is None
        out.append({"id": r["cot_id"], "precio": float(r["precio"]),
                    "competidor_id": r["competidor_id"],
                    "competidor": r["competidor"] or "s/n",
                    "fecha": f.strftime("%d/%m/%y") if hasattr(f, "strftime") else (f or ""),
                    "url": r["url"], "vigente": bool(vigente),
                    "inactivo": vto.strftime("%d/%m/%y") if hasattr(vto, "strftime") else (vto or ""),
                    "observaciones": r["observaciones"] or ""})
    return out


def _guardar_cotizacion(conn, med, fab, comp, precio, url, obs=None):
    """Upsert cotizacion V2 (id sin secuencia: max+1). -> (id, accion)."""
    f = conn.execute(
        """SELECT id FROM precios_competencia WHERE medicamento_id = %s
           AND fabricante_id IS NOT DISTINCT FROM %s AND competidor_id = %s""",
        (med, fab, comp)).fetchone()
    if f:
        conn.execute(
            """UPDATE precios_competencia SET precio = %s, url = %s, observaciones = %s,
               fecha_actualizacion = NOW(), activo = TRUE WHERE id = %s""",
            (precio, url or None, obs or None, f["id"]))
        return f["id"], "actualizada"
    nid = conn.execute(
        "SELECT COALESCE(MAX(id), 0) + 1 AS nid FROM precios_competencia").fetchone()["nid"]
    conn.execute(
        """INSERT INTO precios_competencia (id, medicamento_id, competidor_id, precio,
           fecha_actualizacion, fabricante_id, url, observaciones, activo)
           VALUES (%s, %s, %s, %s, NOW(), %s, %s, %s, TRUE)""",
        (nid, med, comp, precio, fab, url or None, obs or None))
    return nid, "creada"


def _gestionar_cotizacion(conn, cid, accion, dias=7):
    """V1 gestionar: temporal (pausa N dias) / reactivar / eliminar."""
    if accion == "temporal":
        try:
            dias = max(1, min(int(dias or 7), 365))
        except (TypeError, ValueError):
            dias = 7
        conn.execute("UPDATE precios_competencia SET inactivo_hasta = NOW() + (%s * INTERVAL '1 day')"
                     " WHERE id = %s", (dias, cid))
    elif accion == "reactivar":
        conn.execute("UPDATE precios_competencia SET inactivo_hasta = NULL, activo = TRUE WHERE id = %s",
                     (cid,))
    elif accion == "eliminar":
        conn.execute("DELETE FROM precios_competencia WHERE id = %s", (cid,))
    else:
        return False
    return True


@bp.get("/api/farmacia/precio-sugerido")
def api_precio_sugerido():
    """V1 calcular-precio-producto: solo {precio_calculado}, abierto."""
    from ..db import get_db_connection
    try:
        med = int(request.args.get("medicamento_id", 0))
        fab = int(request.args.get("fabricante_id", 0))
    except (TypeError, ValueError):
        return jsonify({"precio_calculado": None, "error": "parametros invalidos"}), 400
    if not med or not fab:
        return jsonify({"precio_calculado": None, "error": "parametros faltantes"}), 400
    conn = get_db_connection()
    try:
        _reactivar_vencidas(conn)
        cots = _cots_oferta(conn, med, fab)
        precio = _precio_politica([c["precio"] for c in cots if c["vigente"]], _config_precios(conn))
        return jsonify({"precio_calculado": precio})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.get("/api/farmacia/mesa-data")
def api_mesa_data():
    from ..db import get_db_connection
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    conn = get_db_connection()
    try:
        _reactivar_vencidas(conn)
        cfg = _config_precios(conn)
        ofertas = conn.execute(
            """SELECT p.id AS producto_id, p.nombre, p.precio AS actual,
                      p.medicamento_id, p.fabricante_id, f.nombre AS fab, p.imagen
               FROM productos p LEFT JOIN "FABRICANTES" f ON f.id = p.fabricante_id
               WHERE p.negocio_id = 178 AND COALESCE(p.precio, 0) > 0
                 AND p.medicamento_id IS NOT NULL ORDER BY p.id""").fetchall()
        out = []
        for o in ofertas:
            cots = _cots_oferta(conn, o["medicamento_id"], o["fabricante_id"]) if o["fabricante_id"] else []
            vig = [c["precio"] for c in cots if c["vigente"]]
            sug = _precio_politica(vig, cfg) if vig else None
            out.append({"producto_id": o["producto_id"], "nombre": o["nombre"],
                        "actual": float(o["actual"] or 0), "sugerido": sug,
                        "num_cot": len(cots), "cotizaciones": cots, "fab": o["fab"],
                        "medicamento_id": o["medicamento_id"],
                        "imagen": _url_imagen(o["imagen"])})
        out.sort(key=lambda d: (d["sugerido"] is None, -abs((d["sugerido"] or 0) - d["actual"])))
        return jsonify({"ok": True, "ofertas": out,
                        "config": {k: _num(v) for k, v in cfg.items()}})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.post("/api/farmacia/aplicar-precio")
def api_aplicar_precio():
    from ..db import get_db_connection
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    data = request.get_json() or {}
    try:
        pid = int(data.get("producto_id", 0))
        precio = float(data.get("precio", 0))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "parametros invalidos"}), 400
    if not pid or precio <= 0:
        return jsonify({"ok": False, "error": "parametros invalidos"}), 400
    conn = get_db_connection()
    try:
        f = conn.execute(
            "SELECT id FROM productos WHERE id = %s AND negocio_id = 178", (pid,)).fetchone()
        if not f:
            return jsonify({"ok": False, "error": "producto no es de drogueria"}), 400
        conn.execute("UPDATE productos SET precio = %s WHERE id = %s", (precio, pid))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.get("/api/farmacia/config-precios")
def api_config_precios_ver():
    from ..db import get_db_connection
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    conn = get_db_connection()
    try:
        cfg = _config_precios(conn)
        return jsonify({"ok": True, "config": {k: _num(v) for k, v in cfg.items()}})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.post("/api/farmacia/config-precios")
def api_config_precios_guardar():
    from ..db import get_db_connection
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    data = request.get_json() or {}
    campo, valor = data.get("campo"), data.get("valor")
    if campo not in CFG_PRECIOS_CAMPOS:
        return jsonify({"ok": False, "error": "campo no valido"}), 400
    conn = get_db_connection()
    try:
        conn.execute('UPDATE "CONFIGURACION_PRECIOS" SET %s %%s' % campo, (valor,))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.get("/api/farmacia/competidores")
def api_competidores():
    from ..db import get_db_connection
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    conn = get_db_connection()
    try:
        rows = conn.execute(
            """SELECT DISTINCT t.id, t.nombre FROM precios_competencia pc
               JOIN terceros t ON t.id = pc.competidor_id ORDER BY t.nombre""").fetchall()
        return jsonify({"ok": True, "competidores": [dict(r) for r in rows]})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.post("/api/farmacia/cotizacion")
def api_cotizacion_guardar():
    from ..db import get_db_connection
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    data = request.get_json() or {}
    try:
        pid = int(data.get("producto_id", 0))
        comp = int(data.get("competidor_id", 0))
        precio = float(data.get("precio", 0))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "parametros invalidos"}), 400
    url = (data.get("url") or "").strip() or None
    obs = (data.get("observaciones") or "").strip() or None
    if not pid or not comp or precio <= 0:
        return jsonify({"ok": False, "error": "parametros invalidos"}), 400
    conn = get_db_connection()
    try:
        p = conn.execute(
            "SELECT medicamento_id, fabricante_id FROM productos WHERE id = %s AND negocio_id = 178",
            (pid,)).fetchone()
        if not p or not p["medicamento_id"]:
            return jsonify({"ok": False, "error": "producto sin medicamento"}), 400
        t = conn.execute("SELECT id FROM terceros WHERE id = %s", (comp,)).fetchone()
        if not t:
            return jsonify({"ok": False, "error": "competidor no existe"}), 400
        cid, accion = _guardar_cotizacion(conn, p["medicamento_id"], p["fabricante_id"],
                                          comp, precio, url, obs)
        conn.commit()
        return jsonify({"ok": True, "id": cid, "accion": accion})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.post("/api/farmacia/cotizacion/eliminar")
def api_cotizacion_eliminar():
    from ..db import get_db_connection
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    data = request.get_json() or {}
    try:
        cid = int(data.get("id", 0))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "parametros invalidos"}), 400
    if not cid:
        return jsonify({"ok": False, "error": "parametros invalidos"}), 400
    conn = get_db_connection()
    try:
        conn.execute("DELETE FROM precios_competencia WHERE id = %s", (cid,))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.post("/api/farmacia/cotizacion/gestionar")
def api_cotizacion_gestionar():
    from ..db import get_db_connection
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    data = request.get_json() or {}
    try:
        cid = int(data.get("id", 0))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "parametros invalidos"}), 400
    accion = (data.get("accion") or "").strip()
    if not cid or accion not in ("temporal", "reactivar", "eliminar"):
        return jsonify({"ok": False, "error": "accion invalida"}), 400
    conn = get_db_connection()
    try:
        _gestionar_cotizacion(conn, cid, accion, data.get("dias", 7))
        conn.commit()
        return jsonify({"ok": True})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.post("/api/farmacia/imagen-producto")
def api_imagen_producto():
    """Port V1 guardar: pega imagen del portapapeles al producto (archivo, no base64)."""
    from ..db import get_db_connection
    if not _es_admin():
        return jsonify({"ok": False, "error": "solo administradores"}), 403
    data = request.get_json() or {}
    try:
        pid = int(data.get("producto_id", 0))
    except (TypeError, ValueError):
        return jsonify({"ok": False, "error": "parametros invalidos"}), 400
    ext, raw = _parse_data_url(data.get("imagen_base64") or "")
    if not pid or not raw:
        return jsonify({"ok": False, "error": "parametros invalidos"}), 400
    conn = get_db_connection()
    try:
        p = conn.execute("SELECT nombre FROM productos WHERE id = %s AND negocio_id = 178",
                         (pid,)).fetchone()
        if not p:
            return jsonify({"ok": False, "error": "producto no es de drogueria"}), 400
        seguro = re.sub(r'[\\/:"*?<>|]+', "_", p["nombre"]).strip()
        fname = "%s.%s" % (seguro, ext)
        try:
            os.makedirs(UPLOADS, exist_ok=True)
            with open(os.path.join(UPLOADS, fname), "wb") as f:
                f.write(raw)
        except Exception as e:
            return jsonify({"ok": False, "error": "No se pudo guardar: %s" % e}), 500
        conn.execute("UPDATE productos SET imagen = %s WHERE id = %s", (fname, pid))
        conn.commit()
        return jsonify({"ok": True, "imagen": fname, "imagen_url": _url_imagen(fname)})
    finally:
        try:
            conn.close()
        except Exception:
            pass


@bp.get("/admin/precios-dinamicos")
def mesa_precios_page():
    if not _es_admin():
        abort(403)
    return render_template("mesa_precios.html")