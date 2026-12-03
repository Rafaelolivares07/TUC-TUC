"""Grafo vial de Cali + tarifador de entregas (trazos portados de V1 TukTuk).

Tablas: intersecciones_cali (nodos), conexiones_via (aristas aprendidas),
peajes (opcional: vacia = sin peajes). segmentos_via era legacy en V1: no se porta.
Ruta: grafo A* -> Waze -> OSRM; cada fallback aprendido se guarda.
Tarifa: modo carro con parametros de parametros_sistema (transporte_*).
"""
import heapq
import math
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

from .asegurar import asegurar_una_vez
from .db import get_db_connection

BOGOTA = ZoneInfo("America/Bogota")
CLAVE_SCHEMA = "vial.schema"


def _crear_tablas():
    with get_db_connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (CLAVE_SCHEMA,))
        conn.execute("""
            CREATE TABLE IF NOT EXISTS intersecciones_cali (
                id serial PRIMARY KEY,
                nodo_osm_id bigint,
                lat numeric NOT NULL,
                lon numeric NOT NULL,
                via_1 varchar(100) NOT NULL,
                via_2 varchar(100) NOT NULL,
                direccion_completa varchar(250),
                created_at timestamp DEFAULT CURRENT_TIMESTAMP,
                tiene_semaforo boolean DEFAULT FALSE,
                tiempo_semaforo_seg integer DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS conexiones_via (
                id serial PRIMARY KEY,
                origen_lat numeric(10, 8) NOT NULL,
                origen_lon numeric(11, 8) NOT NULL,
                destino_lat numeric(10, 8) NOT NULL,
                destino_lon numeric(11, 8) NOT NULL,
                distancia_metros integer,
                veces_transitado integer DEFAULT 1,
                fecha_creacion timestamp DEFAULT CURRENT_TIMESTAMP,
                fuente varchar(20) DEFAULT 'gps'
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS peajes (
                id serial PRIMARY KEY,
                nombre varchar(100) NOT NULL,
                lat numeric(10, 8) NOT NULL,
                lon numeric(11, 8) NOT NULL,
                tarifa integer NOT NULL DEFAULT 0,
                direccion integer DEFAULT 0,
                radio_deteccion integer DEFAULT 50,
                activo boolean DEFAULT TRUE,
                created_at timestamp DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_conexiones_origen ON conexiones_via(origen_lat, origen_lon)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_conexiones_destino ON conexiones_via(destino_lat, destino_lon)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_intersecciones_latlon ON intersecciones_cali(lat, lon)")
        try:
            sembrar_params_sede(conn)
        except Exception as e:
            print(f"[vial] sembrar sede fallo: {e}")
            conn.rollback()
        conn.commit()


def asegurar_vial():
    asegurar_una_vez(CLAVE_SCHEMA, _crear_tablas)


def haversine_metros(lat1, lon1, lat2, lon2):
    """Distancia en metros entre dos puntos (Haversine)."""
    r = 6371000
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def redondear_coordenada(lat, lon, decimales=4):
    """Normaliza coordenadas para claves de nodos (~10m tolerancia)."""
    return (round(lat, decimales), round(lon, decimales))


def bearing(lat1, lon1, lat2, lon2):
    """Bearing en grados de A a B. 0=Norte, 90=Este, 180=Sur, 270=Oeste."""
    lat1_rad = math.radians(lat1)
    lat2_rad = math.radians(lat2)
    diff_lon = math.radians(lon2 - lon1)
    x = math.sin(diff_lon) * math.cos(lat2_rad)
    y = math.cos(lat1_rad) * math.sin(lat2_rad) - math.sin(lat1_rad) * math.cos(lat2_rad) * math.cos(diff_lon)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


def cargar_subgrafo(conn, lat1, lon1, lat2, lon2, margen=0.005):
    """Subgrafo de conexiones_via en el bbox entre dos puntos.

    Dict de adyacencia con pesos por distancia y frecuencia de transito.
    """
    min_lat = min(lat1, lat2) - margen
    max_lat = max(lat1, lat2) + margen
    min_lon = min(lon1, lon2) - margen
    max_lon = max(lon1, lon2) + margen
    conexiones = conn.execute("""
        SELECT origen_lat, origen_lon, destino_lat, destino_lon, distancia_metros, veces_transitado
        FROM conexiones_via
        WHERE origen_lat BETWEEN %s AND %s
          AND origen_lon BETWEEN %s AND %s
          AND destino_lat BETWEEN %s AND %s
          AND destino_lon BETWEEN %s AND %s
    """, (min_lat, max_lat, min_lon, max_lon, min_lat, max_lat, min_lon, max_lon)).fetchall()
    grafo = {}
    for c in conexiones:
        origen = redondear_coordenada(float(c["origen_lat"]), float(c["origen_lon"]))
        destino = redondear_coordenada(float(c["destino_lat"]), float(c["destino_lon"]))
        if c["distancia_metros"]:
            dist = float(c["distancia_metros"])
        else:
            dist = haversine_metros(origen[0], origen[1], destino[0], destino[1])
        veces = c["veces_transitado"] or 1
        peso = dist / max(1, math.log(veces + 1))
        grafo.setdefault(origen, []).append((destino, peso, dist))
    return grafo


def encontrar_nodo_cercano(lat, lon, nodos, radio_max=200):
    """Nodo mas cercano dentro de radio_max metros."""
    mejor = None
    mejor_dist = radio_max
    for nodo in nodos:
        d = haversine_metros(lat, lon, nodo[0], nodo[1])
        if d < mejor_dist:
            mejor_dist = d
            mejor = nodo
    return mejor


def buscar_ruta_grafo(conn, lat_inicio, lon_inicio, lat_fin, lon_fin):
    """A* con heuristica Haversine sobre el grafo.

    Retorna dict con geometria y distancia, o None si no hay ruta.
    """
    grafo = cargar_subgrafo(conn, lat_inicio, lon_inicio, lat_fin, lon_fin)
    if not grafo:
        return None
    nodos = set(grafo.keys())
    for vecinos in grafo.values():
        for (destino, _peso, _dist) in vecinos:
            nodos.add(destino)
    inicio = encontrar_nodo_cercano(lat_inicio, lon_inicio, nodos)
    fin = encontrar_nodo_cercano(lat_fin, lon_fin, nodos)
    if not inicio or not fin or inicio == fin:
        return None
    abiertos = [(0, inicio)]
    g_score = {inicio: 0}
    came_from = {}
    visitados = set()
    while abiertos:
        _, actual = heapq.heappop(abiertos)
        if actual == fin:
            camino = [fin]
            dist_total = 0
            nodo = fin
            while nodo in came_from:
                prev, dist_seg = came_from[nodo]
                camino.append(prev)
                dist_total += dist_seg
                nodo = prev
            camino.reverse()
            return {
                "geometria": [[p[0], p[1]] for p in camino],
                "distancia_metros": round(dist_total),
            }
        if actual in visitados:
            continue
        visitados.add(actual)
        if actual not in grafo:
            continue
        for vecino, peso, dist_real in grafo[actual]:
            if vecino in visitados:
                continue
            tentative_g = g_score[actual] + peso
            if tentative_g < g_score.get(vecino, float("inf")):
                g_score[vecino] = tentative_g
                came_from[vecino] = (actual, dist_real)
                h = haversine_metros(vecino[0], vecino[1], fin[0], fin[1])
                heapq.heappush(abiertos, (tentative_g + h, vecino))
    return None


def guardar_conexiones(conn, geometria, fuente="osrm"):
    """Guarda pares consecutivos como conexiones direccionales.

    Si ya existe (tolerancia ~10m), incrementa veces_transitado.
    Retorna conexiones tocadas. No tumba al llamador si falla.
    """
    if not geometria or len(geometria) < 2:
        return 0
    tolerancia = 0.0001
    tocadas = 0
    try:
        for i in range(len(geometria) - 1):
            origen_lat, origen_lon = geometria[i]
            destino_lat, destino_lon = geometria[i + 1]
            distancia = int(haversine_metros(origen_lat, origen_lon, destino_lat, destino_lon))
            existente = conn.execute("""
                SELECT id FROM conexiones_via
                WHERE origen_lat BETWEEN %s - %s AND %s + %s
                  AND origen_lon BETWEEN %s - %s AND %s + %s
                  AND destino_lat BETWEEN %s - %s AND %s + %s
                  AND destino_lon BETWEEN %s - %s AND %s + %s
                LIMIT 1
            """, (origen_lat, tolerancia, origen_lat, tolerancia,
                  origen_lon, tolerancia, origen_lon, tolerancia,
                  destino_lat, tolerancia, destino_lat, tolerancia,
                  destino_lon, tolerancia, destino_lon, tolerancia)).fetchone()
            if existente:
                conn.execute("UPDATE conexiones_via SET veces_transitado = veces_transitado + 1 WHERE id = %s",
                             (existente["id"],))
            else:
                conn.execute("""
                    INSERT INTO conexiones_via
                    (origen_lat, origen_lon, destino_lat, destino_lon, distancia_metros,
                     veces_transitado, fecha_creacion, fuente)
                    VALUES (%s, %s, %s, %s, %s, 1, NOW(), %s)
                """, (origen_lat, origen_lon, destino_lat, destino_lon, distancia, fuente))
            tocadas += 1
        conn.commit()
    except Exception as e:
        print(f"[vial] guardar_conexiones fallo: {e}")
        try:
            conn.rollback()
        except Exception:
            pass
    return tocadas


def ruta_osrm(lat1, lon1, lat2, lon2, con_geometria=False):
    """Distancia real por calles via OSRM (gratis)."""
    try:
        overview = "full" if con_geometria else "false"
        url = (f"https://router.project-osrm.org/route/v1/driving/{lon1},{lat1};{lon2},{lat2}"
               f"?overview={overview}&geometries=geojson")
        resp = requests.get(url, timeout=5)
        if resp.status_code != 200:
            return None
        data = resp.json()
        if data.get("code") != "Ok" or not data.get("routes"):
            return None
        route = data["routes"][0]
        resultado = {
            "distancia_metros": route["distance"],
            "duracion_segundos": route.get("duration", 0),
        }
        if con_geometria and "geometry" in route:
            coords = route["geometry"].get("coordinates", [])
            resultado["geometria"] = [[c[1], c[0]] for c in coords]
        return resultado
    except Exception as e:
        print(f"[vial] OSRM fallo: {e}")
        return None


def ruta_waze(lat1, lon1, lat2, lon2):
    """Ruta via Waze Livemap (rutas de conductores reales)."""
    try:
        url = "https://routing-livemap-row.waze.com/RoutingManager/routingRequest"
        params = {
            "from": f"x:{lon1} y:{lat1}",
            "to": f"x:{lon2} y:{lat2}",
            "at": 0,
            "returnJSON": "true",
            "returnGeometries": "true",
            "returnInstructions": "false",
            "timeout": 60000,
            "nPaths": 1,
            "options": "AVOID_TRAILS:t",
        }
        headers = {"User-Agent": "Mozilla/5.0", "referer": "https://www.waze.com/live-map"}
        resp = requests.get(url, params=params, headers=headers, timeout=8)
        if resp.status_code != 200:
            return None
        data = resp.json()
        if data.get("alternatives"):
            route = data["alternatives"][0]["response"]
        elif data.get("response"):
            route = data["response"]
        else:
            return None
        results = route.get("results") or route.get("result") or []
        if not results:
            return None
        geometria = []
        distancia_total = 0
        for seg in results:
            distancia_total += seg.get("length", 0)
            path = seg.get("path")
            if path and path.get("x") is not None and path.get("y") is not None:
                geometria.append([float(path["y"]), float(path["x"])])
        if len(geometria) < 2:
            return None
        return {"distancia_metros": distancia_total, "geometria": geometria, "fuente": "waze"}
    except Exception as e:
        print(f"[vial] Waze fallo: {e}")
        return None


def ruta_con_fallback(conn, lat1, lon1, lat2, lon2):
    """Grafo interno primero, Waze, OSRM. Lo aprendido se guarda.

    Retorna dict con geometria, distancia_metros y fuente, o None.
    """
    resultado = buscar_ruta_grafo(conn, lat1, lon1, lat2, lon2)
    if resultado:
        resultado["fuente"] = "grafo"
        return resultado
    waze = ruta_waze(lat1, lon1, lat2, lon2)
    if waze and waze.get("geometria"):
        guardar_conexiones(conn, waze["geometria"], fuente="waze")
        return {
            "geometria": waze["geometria"],
            "distancia_metros": round(waze["distancia_metros"]),
            "fuente": "waze",
        }
    osrm = ruta_osrm(lat1, lon1, lat2, lon2, con_geometria=True)
    if osrm and osrm.get("geometria"):
        guardar_conexiones(conn, osrm["geometria"], fuente="osrm")
        return {
            "geometria": osrm["geometria"],
            "distancia_metros": round(osrm["distancia_metros"]),
            "fuente": "osrm",
        }
    return None


def parametro_transporte(conn, nombre, defecto):
    """Parametro transporte_* de parametros_sistema, o defecto."""
    try:
        row = conn.execute("""
            SELECT valor_numerico, valor_texto, tipo FROM parametros_sistema WHERE nombre = %s
        """, (nombre,)).fetchone()
        if row:
            if row.get("tipo") == "texto":
                return row["valor_texto"] if row["valor_texto"] is not None else defecto
            if row["valor_numerico"] is not None:
                return float(row["valor_numerico"])
        return defecto
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        return defecto


def es_hora_pico(conn, fecha_hora=None):
    """True si fecha_hora (Bogota) cae en pico. Domingo/festivo = valle."""
    ahora = fecha_hora if fecha_hora else datetime.now(BOGOTA)
    if ahora.tzinfo is None:
        ahora = ahora.replace(tzinfo=BOGOTA)
    if ahora.weekday() == 6:
        return False
    try:
        festivo = conn.execute("SELECT id FROM festivos WHERE fecha = %s",
                               (ahora.strftime("%Y-%m-%d"),)).fetchone()
        if festivo:
            return False
    except Exception:
        pass
    hora_actual = ahora.strftime("%H:%M")
    if ahora.weekday() == 5:
        rangos = [("transporte_pico_sab_am_inicio", "07:00", "transporte_pico_sab_am_fin", "09:00"),
                  ("transporte_pico_sab_pm_inicio", "12:00", "transporte_pico_sab_pm_fin", "15:30")]
    else:
        rangos = [("transporte_pico_lv_am_inicio", "07:00", "transporte_pico_lv_am_fin", "08:30"),
                  ("transporte_pico_lv_pm_inicio", "16:30", "transporte_pico_lv_pm_fin", "19:30")]
    for ini_nom, ini_def, fin_nom, fin_def in rangos:
        ini = parametro_transporte(conn, ini_nom, ini_def)
        fin = parametro_transporte(conn, fin_nom, fin_def)
        if ini <= hora_actual <= fin:
            return True
    return False


def detectar_peajes(conn, geometria):
    """Peajes activos que atraviesa la geometria (direccion +-45 grados)."""
    if not geometria or len(geometria) < 2:
        return []
    try:
        peajes = conn.execute("""
            SELECT id, nombre, lat, lon, tarifa, direccion, radio_deteccion
            FROM peajes WHERE activo = TRUE
        """).fetchall()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        return []
    if not peajes:
        return []
    detectados = []
    vistos = set()
    for i in range(len(geometria) - 1):
        lat1, lon1 = geometria[i]
        lat2, lon2 = geometria[i + 1]
        rumbo = bearing(lat1, lon1, lat2, lon2)
        for peaje in peajes:
            if peaje["id"] in vistos:
                continue
            radio = peaje["radio_deteccion"] or 50
            if haversine_metros(lat1, lon1, float(peaje["lat"]), float(peaje["lon"])) <= radio:
                diff = abs(rumbo - (peaje["direccion"] or 0))
                if diff > 180:
                    diff = 360 - diff
                if diff <= 45:
                    detectados.append({"id": peaje["id"], "nombre": peaje["nombre"],
                                       "tarifa": peaje["tarifa"]})
                    vistos.add(peaje["id"])
    return detectados


def calcular_tarifa(conn, tipo_servicio, distancia_km=None, horas=None,
                    o_lat=None, o_lon=None, d_lat=None, d_lon=None, fecha_programada=None):
    """Tarifa modo carro. Con coordenadas calcula la ruta si falta distancia.

    Retorna dict tarifa/desglose. ValueError si faltan datos o tipo invalido.
    """
    geometria = None
    peajes = []
    total_peajes = 0
    fuente_distancia = "directa"
    if o_lat is not None and o_lon is not None and d_lat is not None and d_lon is not None:
        ruta = ruta_con_fallback(conn, o_lat, o_lon, d_lat, d_lon)
        if ruta and ruta.get("geometria"):
            geometria = ruta["geometria"]
            peajes = detectar_peajes(conn, geometria)
            total_peajes = sum(int(p["tarifa"] or 0) for p in peajes)
            if distancia_km is None:
                distancia_km = ruta["distancia_metros"] / 1000.0
                fuente_distancia = ruta["fuente"]
    if tipo_servicio == "transporte":
        if distancia_km is None:
            raise ValueError("Falta distancia_km o coordenadas de origen y destino.")
        base = parametro_transporte(conn, "transporte_tarifa_base", 5000)
        ingreso = parametro_transporte(conn, "transporte_ingreso_hora_objetivo", 30000)
        v_pico = parametro_transporte(conn, "transporte_velocidad_pico", 10)
        v_valle = parametro_transporte(conn, "transporte_velocidad_valle", 17)
        espera = parametro_transporte(conn, "transporte_tiempo_espera_recogida", 8)
        redondeo = parametro_transporte(conn, "transporte_redondeo_tarifa", 500)
        fecha_eval = None
        if fecha_programada:
            try:
                fecha_eval = datetime.fromisoformat(fecha_programada)
            except ValueError:
                fecha_eval = None
        pico = es_hora_pico(conn, fecha_eval)
        velocidad = v_pico if pico else v_valle
        tarifa_km = ingreso / velocidad
        tiempo_recorrido = (distancia_km / velocidad) * 60
        recorrido = round(distancia_km * tarifa_km / redondeo) * redondeo
        total = base + recorrido + total_peajes
        return {
            "tarifa": int(total),
            "desglose": {
                "base": int(base),
                "recorrido": int(recorrido),
                "tarifa_km": round(tarifa_km),
                "hora_pico": pico,
                "tiempo_recorrido_min": round(tiempo_recorrido, 1),
                "tiempo_total_min": round(tiempo_recorrido + espera, 1),
                "peajes": peajes,
                "total_peajes": int(total_peajes),
                "distancia_km": round(distancia_km, 2),
                "distancia_fuente": fuente_distancia,
                "total": int(total),
            },
        }
    if tipo_servicio == "acompanamiento":
        tarifa_hora = parametro_transporte(conn, "acompanamiento_tarifa_hora", 30000)
        horas_minimo = parametro_transporte(conn, "acompanamiento_horas_minimo", 1)
        if not horas or horas < horas_minimo:
            horas = horas_minimo
        total = horas * tarifa_hora
        return {
            "tarifa": int(total),
            "desglose": {
                "horas": horas,
                "tarifa_hora": int(tarifa_hora),
                "horas_minimo": int(horas_minimo),
                "total": int(total),
            },
        }
    raise ValueError("Tipo de servicio invalido.")


SEDE_LAT = "tuctuc_sede_lat"
SEDE_LON = "tuctuc_sede_lon"
SEDE_DIR = "tuctuc_sede_direccion"


def sembrar_params_sede(conn):
    """Crea los params de la sede solo si faltan (no pisa valores)."""
    for nombre, tipo in ((SEDE_LAT, "numerico"), (SEDE_LON, "numerico"), (SEDE_DIR, "texto")):
        conn.execute("""
            INSERT INTO parametros_sistema (nombre, tipo)
            SELECT %s, %s WHERE NOT EXISTS (SELECT 1 FROM parametros_sistema WHERE nombre = %s)
        """, (nombre, tipo, nombre))


def geocode_direccion(direccion):
    """Direccion -> (lat, lon) via Nominatim OSM (gratis, sin clave)."""
    import re as _re
    texto = (direccion or "").strip()
    if not texto:
        return None
    try:
        resp = requests.get(
            "https://nominatim.openstreetmap.org/search",
            params={"q": texto, "format": "json", "limit": 1, "countrycodes": "co"},
            headers={"User-Agent": "TucTucV2/2.0 (tarifador entregas)"},
            timeout=10,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        if not data:
            return None
        lat, lon = float(data[0]["lat"]), float(data[0]["lon"])
        if abs(lat) > 90 or abs(lon) > 180:
            return None
        return (lat, lon)
    except Exception as e:
        print(f"[vial] geocode fallo: {e}")
        return None


def coords_desde_texto(texto):
    """Extrae (lat, lon) de un link de Maps o un par 'lat,lon'."""
    import re as _re
    t = (texto or "").strip()
    if not t:
        return None
    pats = [
        r"!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)",
        r"@(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)",
        r"[?&](?:q|ll)=(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)",
        r"^(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)$",
    ]
    for p in pats:
        m = _re.search(p, t)
        if m:
            try:
                lat, lon = float(m.group(1)), float(m.group(2))
            except ValueError:
                continue
            if abs(lat) <= 90 and abs(lon) <= 180:
                return (lat, lon)
    return None


def _jsonable(fila):
    from datetime import date, datetime as _dt
    from decimal import Decimal as _Dec
    out = {}
    for k in fila.keys():
        v = fila[k]
        if isinstance(v, _Dec):
            out[k] = float(v)
        elif isinstance(v, (_dt, date)):
            out[k] = v.isoformat()
        else:
            out[k] = v
    return out


def stats_conexiones(conn):
    row = conn.execute("""
        SELECT COUNT(*) AS total_conexiones,
               COALESCE(SUM(distancia_metros), 0) AS distancia_total_metros,
               AVG(veces_transitado) AS promedio_transitado,
               MAX(veces_transitado) AS max_transitado,
               COUNT(DISTINCT CONCAT(origen_lat, ',', origen_lon)) AS nodos_unicos
        FROM conexiones_via
    """).fetchone()
    return _jsonable(row) if row else {}


def distribucion_conexiones(conn):
    row = conn.execute("""
        SELECT COUNT(*) AS total,
               MIN(veces_transitado) AS min_vt,
               MAX(veces_transitado) AS max_vt,
               percentile_disc(0.95) WITHIN GROUP (ORDER BY veces_transitado) AS p95,
               percentile_disc(0.80) WITHIN GROUP (ORDER BY veces_transitado) AS p80,
               percentile_disc(0.60) WITHIN GROUP (ORDER BY veces_transitado) AS p60,
               percentile_disc(0.30) WITHIN GROUP (ORDER BY veces_transitado) AS p30
        FROM conexiones_via
    """).fetchone()
    d = _jsonable(row) if row else {}
    return {"total": d.get("total"), "min": d.get("min_vt"), "max": d.get("max_vt"),
            "percentiles": {"p95": d.get("p95"), "p80": d.get("p80"),
                            "p60": d.get("p60"), "p30": d.get("p30")}}


def listar_conexiones(conn, min_vt=1, max_vt=0, fuente=None, limite=0):
    sql = """SELECT id, origen_lat, origen_lon, destino_lat, destino_lon,
                    distancia_metros, veces_transitado, fuente, fecha_creacion
             FROM conexiones_via WHERE veces_transitado >= %s"""
    params = [min_vt]
    if max_vt and max_vt > 0:
        sql += " AND veces_transitado <= %s"
        params.append(max_vt)
    if fuente:
        sql += " AND (fuente = %s OR fuente IS NULL)"
        params.append(fuente)
    sql += " ORDER BY id ASC"
    if limite and limite > 0:
        sql += " LIMIT %s"
        params.append(limite)
    return [_jsonable(c) for c in conn.execute(sql, tuple(params)).fetchall()]


def eliminar_conexion(conn, cid):
    cur = conn.execute("DELETE FROM conexiones_via WHERE id = %s", (cid,))
    conn.commit()
    return cur.rowcount


def listar_peajes(conn):
    return [_jsonable(p) for p in conn.execute("""
        SELECT id, nombre, lat, lon, tarifa, direccion, radio_deteccion, activo, created_at
        FROM peajes ORDER BY nombre
    """).fetchall()]


def crear_peaje(conn, nombre, lat, lon, tarifa=0, direccion=0, radio=50):
    nombre = (nombre or "").strip()
    if not nombre or lat is None or lon is None:
        raise ValueError("Nombre y coordenadas son requeridos.")
    row = conn.execute("""
        INSERT INTO peajes (nombre, lat, lon, tarifa, direccion, radio_deteccion)
        VALUES (%s, %s, %s, %s, %s, %s)
        RETURNING id, nombre, lat, lon, tarifa, direccion, radio_deteccion, activo
    """, (nombre, lat, lon, tarifa or 0, direccion or 0, radio or 50)).fetchone()
    conn.commit()
    return _jsonable(row)


def actualizar_peaje(conn, pid, campos):
    permitidos = {"nombre", "lat", "lon", "tarifa", "direccion", "radio_deteccion", "activo"}
    sets = [f"{k} = %s" for k in campos if k in permitidos]
    if not sets:
        raise ValueError("No hay campos para actualizar.")
    vals = [campos[k] for k in campos if k in permitidos] + [pid]
    conn.execute(f"UPDATE peajes SET {', '.join(sets)} WHERE id = %s", tuple(vals))
    conn.commit()
    return True


def eliminar_peaje(conn, pid):
    cur = conn.execute("DELETE FROM peajes WHERE id = %s", (pid,))
    conn.commit()
    return cur.rowcount
