"""Grafo vial de Cali + tarifador de entregas (trazos portados de V1 TukTuk).

Tablas: intersecciones_cali (nodos), conexiones_via (aristas aprendidas),
peajes (opcional: vacia = sin peajes). segmentos_via era legacy en V1: no se porta.
Ruta: grafo A* -> Waze -> OSRM; cada fallback aprendido se guarda.
Tarifa: modo carro con parametros de parametros_sistema (transporte_*).
"""
import heapq
import math
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import secrets
import urllib.parse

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
                if row["valor_numerico"] is not None:
                    return row["valor_numerico"]
                if row["valor_texto"] is not None:
                    return str(row["valor_texto"])  # legado
                return defecto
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
                    o_lat=None, o_lon=None, d_lat=None, d_lon=None, fecha_programada=None,
                    modo=None):
    """Tarifa modo carro (transporte/acompanamiento) o mercancia (express/reparto).
    Con coordenadas calcula la ruta si falta distancia.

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
    if tipo_servicio == "mercancia":
        modo = (modo or "express").strip().lower()
        if modo not in ("express", "reparto"):
            raise ValueError("modo inválido (express|reparto)")
        if distancia_km is None:
            distancia_km = parametro_transporte(conn, "mercancia_km_promedio", 8)
            fuente_distancia = "promedio"
        base = parametro_transporte(conn, "mercancia_base_" + modo,
                                    3500 if modo == "express" else 2000)
        ingreso = parametro_transporte(conn, "mercancia_ingreso_hora", 20000)
        v_pico = parametro_transporte(conn, "transporte_velocidad_pico", 10)
        v_valle = parametro_transporte(conn, "transporte_velocidad_valle", 17)
        cargue_min = parametro_transporte(conn, "mercancia_tiempo_cargue", 4)
        redondeo = parametro_transporte(conn, "transporte_redondeo_tarifa", 500)
        comision = parametro_transporte(conn, "transporte_comision_plataforma", 10)
        fecha_eval = None
        if fecha_programada:
            try:
                fecha_eval = datetime.fromisoformat(fecha_programada)
            except ValueError:
                fecha_eval = None
        pico = es_hora_pico(conn, fecha_eval)
        velocidad = v_pico if pico else v_valle
        tarifa_km = ingreso / velocidad
        recorrido = round(distancia_km * tarifa_km / redondeo) * redondeo
        cargue = round((cargue_min / 60) * ingreso / redondeo) * redondeo
        total = base + recorrido + cargue + total_peajes
        return {
            "tarifa": int(total),
            "desglose": {
                "modo": modo,
                "base": int(base),
                "recorrido": int(recorrido),
                "cargue": int(cargue),
                "tarifa_km": round(tarifa_km),
                "hora_pico": pico,
                "comision_pct": float(comision),
                "peajes": peajes,
                "total_peajes": int(total_peajes),
                "distancia_km": round(distancia_km, 2),
                "distancia_fuente": fuente_distancia,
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


# ---------------------------------------------------------------------------
# Colaboradores y solicitudes de transporte (port V1 admin_parametros 2026-12-07).
# V1 JAMAS se toca: solo lectura como contrato (monolito + crear_tablas_*).
# Deriva prod (sonda 07-dic, tablas existen VACIAS): activo y ultima_actividad
# son TEXT en real, no boolean/timestamp: se lee/escribe texto.
# solicitudes_transporte trae solo columnas base: aqui se agregan 13 extra.
# ---------------------------------------------------------------------------

CLAVE_TRANSPORTE = "vial.transporte"

ESTADOS_ACTIVOS_VIAJE = ("pendiente", "aceptada", "recogiendo", "en_curso")
TIPOS_SERVICIO = ("transporte", "acompanamiento", "mercancia")

_COLS_EXTRA_SESIONES = (
    ("ultima_lat", "numeric"), ("ultima_lon", "numeric"),
)

_COLS_EXTRA_COLABORADOR = (
    ("token_acceso", "text"),
)

_DEFAULTS_TRANSPORTE = (
    ("colaboradores_entrega", "activo", "'true'"),
    ("colaboradores_entrega", "fecha_creacion", "NOW()"),
    ("sesiones_colaboradores", "estado", "'activo'"),
    ("sesiones_colaboradores", "ultima_actividad", "''"),
    ("sesiones_colaboradores", "login_timestamp", "NOW()"),
)

_COLS_EXTRA_SOLICITUD = (
    ("origen_lat", "numeric"), ("origen_lon", "numeric"),
    ("destino_lat", "numeric"), ("destino_lon", "numeric"),
    ("fecha_programada", "timestamp"), ("hora_programada", "text"),
    ("horas_programadas", "integer"),
    ("conductor_placa", "text"), ("conductor_color", "text"),
    ("conductor_marca", "text"), ("conductor_modelo", "text"),
    ("conductor_lat", "numeric"), ("conductor_lon", "numeric"),
    ("motivo_cancelacion", "text"),
)

_COLS_EXTRA_CASCADA = (
    ("pedido_id", "integer"), ("cascada_excluidos", "text"),
)


def _crear_tablas_transporte():
    with get_db_connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (CLAVE_TRANSPORTE,))
        conn.execute("""
            CREATE TABLE IF NOT EXISTS colaboradores_entrega (
                id serial PRIMARY KEY,
                tercero_id integer NOT NULL REFERENCES terceros(id) ON DELETE CASCADE,
                activo text NOT NULL DEFAULT 'true',
                fecha_creacion timestamp DEFAULT NOW(),
                token_acceso text,
                UNIQUE(tercero_id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS sesiones_colaboradores (
                id serial PRIMARY KEY,
                colaborador_id integer NOT NULL REFERENCES colaboradores_entrega(id) ON DELETE CASCADE,
                login_timestamp timestamp DEFAULT NOW(),
                logout_timestamp timestamp,
                ultima_actividad text NOT NULL DEFAULT '',
                estado text NOT NULL DEFAULT 'activo',
                ultima_lat numeric, ultima_lon numeric
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS solicitudes_transporte (
                id serial PRIMARY KEY,
                tercero_id integer NOT NULL REFERENCES terceros(id) ON DELETE CASCADE,
                tipo_servicio varchar(20) NOT NULL,
                origen_direccion_id integer REFERENCES terceros_direcciones(id) ON DELETE SET NULL,
                destino_direccion_id integer REFERENCES terceros_direcciones(id) ON DELETE SET NULL,
                origen_texto text,
                destino_texto text,
                origen_lat numeric, origen_lon numeric,
                destino_lat numeric, destino_lon numeric,
                horas_acompanamiento integer,
                distancia_km numeric(10, 2),
                tiempo_estimado_minutos integer,
                precio numeric(10, 2),
                estado varchar(20) DEFAULT 'pendiente',
                fecha_solicitud timestamp DEFAULT CURRENT_TIMESTAMP,
                fecha_servicio timestamp,
                fecha_programada timestamp,
                hora_programada text,
                horas_programadas integer,
                notas text,
                conductor_id integer REFERENCES colaboradores_entrega(id) ON DELETE SET NULL,
                conductor_placa text, conductor_color text,
                conductor_marca text, conductor_modelo text,
                conductor_lat numeric, conductor_lon numeric,
                fecha_asignacion timestamp,
                fecha_completado timestamp,
                fecha_creacion timestamp DEFAULT CURRENT_TIMESTAMP,
                fecha_actualizacion timestamp DEFAULT CURRENT_TIMESTAMP,
                pedido_id integer,
                cascada_excluidos text DEFAULT '',
                CONSTRAINT ck_solicitudes_estado CHECK (estado IN
                    ('pendiente', 'aceptada', 'recogiendo', 'en_curso',
                     'completada', 'cancelada', 'cancelada_conductor'))
            )
        """)
        for col, tipo in _COLS_EXTRA_SOLICITUD:
            conn.execute("ALTER TABLE solicitudes_transporte ADD COLUMN IF NOT EXISTS %s %s" % (col, tipo))
        for col, tipo in _COLS_EXTRA_CASCADA:
            conn.execute("ALTER TABLE solicitudes_transporte ADD COLUMN IF NOT EXISTS %s %s" % (col, tipo))
        for col, tipo in _COLS_EXTRA_SESIONES:
            conn.execute("ALTER TABLE sesiones_colaboradores ADD COLUMN IF NOT EXISTS %s %s" % (col, tipo))
        for col, tipo in _COLS_EXTRA_COLABORADOR:
            conn.execute("ALTER TABLE colaboradores_entrega ADD COLUMN IF NOT EXISTS %s %s" % (col, tipo))
        for tabla, col, default in _DEFAULTS_TRANSPORTE:
            conn.execute("ALTER TABLE %s ALTER COLUMN %s SET DEFAULT %s" % (tabla, col, default))
        conn.execute("CREATE INDEX IF NOT EXISTS idx_colaboradores_activos ON colaboradores_entrega(activo) WHERE activo = 'true'")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sesiones_activas ON sesiones_colaboradores(estado, logout_timestamp, ultima_actividad) WHERE estado = 'activo' AND logout_timestamp IS NULL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_solicitudes_tercero ON solicitudes_transporte(tercero_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_solicitudes_estado ON solicitudes_transporte(estado)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_solicitudes_fecha ON solicitudes_transporte(fecha_solicitud DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_solicitudes_conductor ON solicitudes_transporte(conductor_id)")
        _migrar_estados_solicitud(conn)
        _migrar_tipo_solicitud(conn)
        _asegurar_secuencias_transporte(conn)
        conn.commit()


def _migrar_tipo_solicitud(conn):
    """Suelta el CHECK legacy de tipo (prod viejo: solo transporte|acompanamiento).
    Idempotente."""
    conn.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'solicitudes_transporte'::regclass AND conname = 'solicitudes_transporte_tipo_servicio_check'
                       AND pg_get_constraintdef(oid) NOT LIKE '%%mercancia%%') THEN
                ALTER TABLE solicitudes_transporte DROP CONSTRAINT solicitudes_transporte_tipo_servicio_check;
            END IF;
        END $$;
    """)


def _migrar_estados_solicitud(conn):
    """Amplia el CHECK de estado (prod-legacy solo trae 5: sin recogiendo ni
    cancelada_conductor). Idempotente; no toca nada si hay filas fuera del set."""
    conn.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'solicitudes_transporte'::regclass AND conname = 'solicitudes_transporte_estado_check') THEN
                ALTER TABLE solicitudes_transporte DROP CONSTRAINT solicitudes_transporte_estado_check;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'solicitudes_transporte'::regclass AND conname = 'ck_solicitudes_estado'
                       AND pg_get_constraintdef(oid) NOT LIKE '%%cancelada_conductor%%') THEN
                ALTER TABLE solicitudes_transporte DROP CONSTRAINT ck_solicitudes_estado;
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'solicitudes_transporte'::regclass AND conname = 'ck_solicitudes_estado')
               AND NOT EXISTS (SELECT 1 FROM solicitudes_transporte WHERE estado NOT IN
                   ('pendiente', 'aceptada', 'recogiendo', 'en_curso',
                    'completada', 'cancelada', 'cancelada_conductor')) THEN
                ALTER TABLE solicitudes_transporte ADD CONSTRAINT ck_solicitudes_estado CHECK (estado IN
                    ('pendiente', 'aceptada', 'recogiendo', 'en_curso',
                     'completada', 'cancelada', 'cancelada_conductor'));
            END IF;
        END $$
    """)


def _asegurar_secuencias_transporte(conn):
    """Prod creo las 3 tablas con id integer SIN default de secuencia (sonda
    07-dic: INSERT sin id = NotNullViolation). Se ata secuencia + UNIQUE.
    Idempotente; en BD fresca (serial) es no-op."""
    for tabla in ("colaboradores_entrega", "sesiones_colaboradores", "solicitudes_transporte"):
        seq = tabla + "_id_seq"
        conn.execute("CREATE SEQUENCE IF NOT EXISTS %s" % seq)
        conn.execute("ALTER TABLE %s ALTER COLUMN id SET DEFAULT nextval('%s')" % (tabla, seq))
        conn.execute("SELECT setval('%s', (SELECT COALESCE(MAX(id), 1) FROM %s))" % (seq, tabla))
    conn.execute("""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_colaboradores_tercero') THEN
                ALTER TABLE colaboradores_entrega ADD CONSTRAINT uq_colaboradores_tercero UNIQUE (tercero_id);
            END IF;
        END $$
    """)


def asegurar_transporte():
    asegurar_una_vez(CLAVE_TRANSPORTE, _crear_tablas_transporte)


def _texto_bool(v):
    return str(v).strip().lower() in ("true", "1", "t", "si", "sí", "on")


def _sello_ahora():
    return datetime.now(BOGOTA).strftime("%Y-%m-%d %H:%M:%S")


def _iso(dt):
    return dt.isoformat() if dt is not None else None


def listar_colaboradores(conn):
    filas = conn.execute("""
        SELECT c.id, c.tercero_id, c.activo, c.fecha_creacion, t.nombre, t.telefono
        FROM colaboradores_entrega c
        INNER JOIN terceros t ON c.tercero_id = t.id
        ORDER BY c.id DESC
    """).fetchall()
    return [{"id": r["id"], "tercero_id": r["tercero_id"], "activo": _texto_bool(r["activo"]),
             "fecha_creacion": _iso(r["fecha_creacion"]), "nombre": r["nombre"],
             "telefono": r["telefono"]} for r in filas]


def agregar_colaborador(conn, tercero_id, telefono=None):
    """Agrega colaborador; si el tercero no tiene celular es obligatorio darlo
    (doctrina Rafa: colaborador sin celular no existe). No duplica telefonos."""
    if not tercero_id:
        raise ValueError("tercero_id requerido")
    t = conn.execute("SELECT id, telefono FROM terceros WHERE id = %s", (tercero_id,)).fetchone()
    if not t:
        raise LookupError("Tercero no encontrado")
    if not (t["telefono"] or "").strip():
        tel = "".join(ch for ch in (telefono or "") if ch.isdigit())
        if len(tel) == 12 and tel.startswith("57"):
            tel = tel[2:]
        if len(tel) != 10 or not tel.startswith("3"):
            raise ValueError("Celular colombiano de 10 dígitos requerido")
        dup = conn.execute("""SELECT id FROM terceros
                              WHERE regexp_replace(COALESCE(telefono,''),'[^0-9]','','g') IN (%s, %s)
                                AND id <> %s LIMIT 1""", (tel, "57" + tel, tercero_id)).fetchone()
        if dup:
            raise ValueError("telefono_en_uso")
        conn.execute("UPDATE terceros SET telefono = %s WHERE id = %s", (tel, tercero_id))
    try:
        conn.execute("INSERT INTO colaboradores_entrega (tercero_id, activo) VALUES (%s, 'true')",
                     (tercero_id,))
    except Exception as e:
        conn.rollback()
        if getattr(e, "pgcode", "") == "23505":
            raise ValueError("ya_existe")
        raise
    conn.commit()
    return True


def crear_y_agregar_colaborador(conn, nombre, telefono):
    """Crea tercero+colaborador; si el celular ya existe lo RECONOCE (doctrina:
    telefono = id universal, jamas duplicar). Retorna (tercero_id, reconocido)."""
    nombre = (nombre or "").strip()
    telefono = (telefono or "").strip()
    if not nombre or not telefono:
        raise ValueError("Nombre y teléfono requeridos")
    digitos = "".join(ch for ch in telefono if ch.isdigit())
    ex = conn.execute("""SELECT id FROM terceros WHERE telefono IN (%s, %s, %s)
                         ORDER BY id LIMIT 1""",
                      (telefono, digitos, "57" + digitos)).fetchone()
    if ex:
        tid = ex["id"]
        try:
            conn.execute("INSERT INTO colaboradores_entrega (tercero_id, activo) VALUES (%s, 'true')", (tid,))
        except Exception as e:
            conn.rollback()
            if getattr(e, "pgcode", "") == "23505":
                raise ValueError("ya_existe")
            raise
        conn.commit()
        return (tid, True)
    t = conn.execute("INSERT INTO terceros (nombre, telefono, tipo_tercero) VALUES (%s, %s, 'persona') RETURNING id",
                     (nombre, telefono)).fetchone()
    conn.execute("INSERT INTO colaboradores_entrega (tercero_id, activo) VALUES (%s, 'true')", (t["id"],))
    conn.commit()
    return (t["id"], False)


def toggle_colaborador(conn, cid, activo):
    if activo is None:
        raise ValueError("activo requerido")
    if isinstance(activo, str):
        val = "true" if _texto_bool(activo) else "false"
    else:
        val = "true" if activo else "false"
    cur = conn.execute("UPDATE colaboradores_entrega SET activo = %s WHERE id = %s", (val, cid))
    conn.commit()
    return cur.rowcount


def eliminar_colaborador(conn, cid):
    cur = conn.execute("DELETE FROM colaboradores_entrega WHERE id = %s", (cid,))
    conn.commit()
    return cur.rowcount


def buscar_terceros(conn, q):
    q = (q or "").strip()
    if not q:
        raise ValueError("Parámetro q requerido")
    esc = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    like = "%%%s%%" % esc
    filas = conn.execute("""
        SELECT id, nombre, telefono FROM terceros
        WHERE nombre ILIKE %s ESCAPE '\\' OR COALESCE(telefono, '') ILIKE %s ESCAPE '\\'
        LIMIT 10
    """, (like, like)).fetchall()
    return [{"id": r["id"], "nombre": r["nombre"], "telefono": r["telefono"]} for r in filas]


def _colaborador_activo(conn, tercero_id):
    return conn.execute("SELECT id FROM colaboradores_entrega WHERE tercero_id = %s AND activo = 'true'",
                        (tercero_id,)).fetchone()


def _validar_coord(valor, limite, nombre):
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        raise ValueError("%s inválida" % nombre)
    if abs(numero) > limite:
        raise ValueError("%s fuera de rango" % nombre)
    return numero


def heartbeat_colaborador(conn, tercero_id, lat=None, lon=None):
    if (lat is None) != (lon is None):
        raise ValueError("lat y lon van juntos")
    if lat is not None:
        lat = _validar_coord(lat, 90, "lat")
        lon = _validar_coord(lon, 180, "lon")
    col = _colaborador_activo(conn, tercero_id)
    if not col:
        return False
    sello = _sello_ahora()
    if lat is None:
        cur = conn.execute("UPDATE sesiones_colaboradores SET ultima_actividad = %s WHERE colaborador_id = %s AND estado = 'activo' AND logout_timestamp IS NULL",
                           (sello, col["id"]))
    else:
        cur = conn.execute("UPDATE sesiones_colaboradores SET ultima_actividad = %s, ultima_lat = %s, ultima_lon = %s WHERE colaborador_id = %s AND estado = 'activo' AND logout_timestamp IS NULL",
                           (sello, lat, lon, col["id"]))
    if cur.rowcount == 0:
        # Doctrina 10-12 (orden Rafa): sin conexion abierta no se registra;
        # posicion no conecta, solo Conectarme abre sesion.
        return "desconectado"
    conn.commit()
    return True


def iniciar_sesion_colaborador(conn, tercero_id):
    col = _colaborador_activo(conn, tercero_id)
    if not col:
        return False
    conn.execute("UPDATE sesiones_colaboradores SET logout_timestamp = NOW(), estado = 'inactivo' WHERE colaborador_id = %s AND logout_timestamp IS NULL",
                 (col["id"],))
    conn.execute("INSERT INTO sesiones_colaboradores (colaborador_id, ultima_actividad, estado) VALUES (%s, %s, 'activo')",
                 (col["id"], _sello_ahora()))
    conn.commit()
    return True


def cerrar_sesion_colaborador(conn, tercero_id):
    col = conn.execute("SELECT id FROM colaboradores_entrega WHERE tercero_id = %s", (tercero_id,)).fetchone()
    if col:
        conn.execute("UPDATE sesiones_colaboradores SET logout_timestamp = NOW(), estado = 'inactivo' WHERE colaborador_id = %s AND logout_timestamp IS NULL",
                     (col["id"],))
        conn.commit()
    return True


VENTANA_ACTIVOS_MIN = 15


def contar_colaboradores_activos(conn):
    corte = (datetime.now(BOGOTA) - timedelta(minutes=VENTANA_ACTIVOS_MIN)).strftime("%Y-%m-%d %H:%M:%S")
    row = conn.execute("SELECT COUNT(*) AS total FROM sesiones_colaboradores WHERE estado = 'activo' AND logout_timestamp IS NULL AND ultima_actividad > %s",
                       (corte,)).fetchone()
    return int(row["total"])


def listar_activos_detalle(conn):
    """Activos con posicion y disposicion para el motor de oferta: libre =
    sin viaje en curso asignado (conductor_id + estado activo de viaje)."""
    corte = (datetime.now(BOGOTA) - timedelta(minutes=VENTANA_ACTIVOS_MIN)).strftime("%Y-%m-%d %H:%M:%S")
    filas = conn.execute("""
        SELECT s.colaborador_id, c.tercero_id, t.nombre, t.telefono,
               s.ultima_actividad, s.ultima_lat, s.ultima_lon,
               (SELECT v.id FROM solicitudes_transporte v
                 WHERE v.conductor_id = c.id
                   AND v.estado IN ('pendiente', 'aceptada', 'recogiendo', 'en_curso')
                 LIMIT 1) AS viaje_id
        FROM sesiones_colaboradores s
        INNER JOIN colaboradores_entrega c ON c.id = s.colaborador_id
        INNER JOIN terceros t ON t.id = c.tercero_id
        WHERE s.estado = 'activo' AND s.logout_timestamp IS NULL
          AND s.ultima_actividad > %s AND c.activo = 'true'
        ORDER BY s.ultima_actividad DESC
    """, (corte,)).fetchall()
    return [{"colaborador_id": r["colaborador_id"], "tercero_id": r["tercero_id"],
             "nombre": r["nombre"], "telefono": r["telefono"],
             "ultima_actividad": r["ultima_actividad"],
             "lat": float(r["ultima_lat"]) if r["ultima_lat"] is not None else None,
             "lon": float(r["ultima_lon"]) if r["ultima_lon"] is not None else None,
             "libre": r["viaje_id"] is None,
             "solicitud_id": r["viaje_id"]} for r in filas]


ESTADOS_SOLICITUD_MAPA = ('pendiente', 'aceptada', 'recogiendo', 'en_curso')


def listar_solicitudes_mapa(conn):
    """Solicitudes no finales con coordenadas para el mapa operativo."""
    filas = conn.execute("""
        SELECT s.id, s.estado, s.origen_texto, s.destino_texto,
               s.origen_lat, s.origen_lon, s.destino_lat, s.destino_lon,
               tc.nombre AS cliente, td.nombre AS conductor
        FROM solicitudes_transporte s
        LEFT JOIN terceros tc ON tc.id = s.tercero_id
        LEFT JOIN colaboradores_entrega ce ON ce.id = s.conductor_id
        LEFT JOIN terceros td ON td.id = ce.tercero_id
        WHERE s.estado = ANY(%s)
          AND s.origen_lat IS NOT NULL AND s.origen_lon IS NOT NULL
          AND s.destino_lat IS NOT NULL AND s.destino_lon IS NOT NULL
        ORDER BY s.id
    """, (list(ESTADOS_SOLICITUD_MAPA),)).fetchall()
    return [{"id": r["id"], "estado": r["estado"],
             "origen": r["origen_texto"], "destino": r["destino_texto"],
             "origen_lat": float(r["origen_lat"]), "origen_lon": float(r["origen_lon"]),
             "destino_lat": float(r["destino_lat"]), "destino_lon": float(r["destino_lon"]),
             "cliente": r["cliente"], "conductor": r["conductor"]} for r in filas]


def validar_solapamiento_pasajero(conn, tercero_id, fecha_programada_str, tiempo_estimado_minutos):
    """Port V1 verbatim: inmediato exige cero viajes activos; programado exige
    cero solapes (margen 5 min). Retorna (puede, mensaje_error|None)."""
    viaje_activo = conn.execute("""
        SELECT id, estado, origen_texto, destino_texto, fecha_programada
        FROM solicitudes_transporte
        WHERE tercero_id = %s
          AND estado IN ('pendiente', 'aceptada', 'recogiendo', 'en_curso')
          AND (fecha_programada IS NULL OR fecha_programada <= NOW() + INTERVAL '15 minutes')
        LIMIT 1
    """, (tercero_id,)).fetchone()
    if not fecha_programada_str:
        if viaje_activo:
            return (False, "Ya tienes un viaje activo en curso. Complétalo antes de solicitar otro.")
        return (True, None)
    try:
        fecha_programada = datetime.fromisoformat(str(fecha_programada_str).replace("Z", "+00:00"))
        if fecha_programada.tzinfo:
            fecha_programada = fecha_programada.replace(tzinfo=None)
    except Exception:
        fecha_programada = datetime.strptime(str(fecha_programada_str), "%Y-%m-%d %H:%M:%S")
    tiempo_nuevo = tiempo_estimado_minutos or 30
    hora_fin_nuevo = fecha_programada + timedelta(minutes=tiempo_nuevo)
    prog = conn.execute("""
        SELECT id, fecha_programada, tiempo_estimado_minutos, origen_texto, destino_texto
        FROM solicitudes_transporte
        WHERE tercero_id = %s AND estado IN ('pendiente', 'aceptada')
          AND fecha_programada IS NOT NULL AND fecha_programada > NOW()
    """, (tercero_id,)).fetchall()
    for v in prog:
        ini = v["fecha_programada"]
        fin = ini + timedelta(minutes=(v["tiempo_estimado_minutos"] or 30))
        if not (hora_fin_nuevo + timedelta(minutes=5) <= ini or
                fecha_programada >= fin + timedelta(minutes=5)):
            return (False, "Ya tienes un viaje programado a las %s (%s). Los viajes no pueden solaparse."
                    % (ini.strftime("%H:%M"), v["destino_texto"]))
    return (True, None)


def crear_solicitud_servicio(conn, tercero_id, data):
    tipo = (data.get("tipo_servicio") or "").strip()
    if tipo not in TIPOS_SERVICIO:
        raise ValueError("tipo_servicio inválido (transporte|acompanamiento|mercancia)")
    puede, msg = validar_solapamiento_pasajero(conn, tercero_id, data.get("fecha_programada"),
                                               data.get("tiempo_estimado_minutos"))
    if not puede:
        raise ValueError(msg)
    row = conn.execute("""
        INSERT INTO solicitudes_transporte (
            tercero_id, tipo_servicio, origen_texto, destino_texto,
            origen_lat, origen_lon, destino_lat, destino_lon,
            distancia_km, tiempo_estimado_minutos, precio,
            horas_acompanamiento, notas, estado, fecha_solicitud, fecha_servicio,
            fecha_programada, hora_programada, horas_programadas
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pendiente', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, %s, %s, %s)
        RETURNING id
    """, (tercero_id, tipo, data.get("origen_texto"), data.get("destino_texto"),
          data.get("origen_lat"), data.get("origen_lon"), data.get("destino_lat"), data.get("destino_lon"),
          data.get("distancia_km"), data.get("tiempo_estimado_minutos"), data.get("precio"),
          data.get("horas_acompanamiento"), data.get("notas"),
          data.get("fecha_programada"), data.get("hora_programada"), data.get("horas_programadas"))).fetchone()
    conn.commit()
    return row["id"]


def avisar_solicitud_telegram(conn, solicitud_id, nombre, telefono, data):
    """Best-effort al chat configurado. Nunca levanta: False si no pudo."""
    try:
        cfg = conn.execute('SELECT telegram_token, telegram_chat_id, notificaciones_activas FROM "CONFIGURACION_SISTEMA" WHERE id = 1').fetchone()
        if not cfg or not cfg["telegram_token"] or not cfg["telegram_chat_id"]:
            return False
        if "notificaciones_activas" in cfg and not cfg["notificaciones_activas"]:
            return False
        tipo = data.get("tipo_servicio")
        precio = data.get("precio")
        tarifa = ("$%s" % format(float(precio), ",.0f")) if precio not in (None, "") else "por confirmar"
        lineas = ["SOLICITUD DE SERVICIO #%s" % solicitud_id,
                  "Cliente: %s" % nombre, "Tel: %s" % telefono,
                  "Tipo: %s" % (tipo or "").upper()]
        if tipo == "transporte":
            lineas += ["Origen: %s" % data.get("origen_texto"),
                       "Destino: %s" % data.get("destino_texto"),
                       "Distancia: %s km" % data.get("distancia_km"),
                       "Tiempo: %s min" % data.get("tiempo_estimado_minutos"),
                       "Tarifa: %s" % tarifa,
                       "Waze cliente: https://waze.com/ul?ll=%s,%s&navigate=yes" % (data.get("origen_lat"), data.get("origen_lon")),
                       "Waze destino: https://waze.com/ul?ll=%s,%s&navigate=yes" % (data.get("destino_lat"), data.get("destino_lon"))]
        elif tipo == "acompanamiento":
            lineas += ["Horas: %s" % data.get("horas_acompanamiento"), "Tarifa: %s" % tarifa]
        if data.get("notas"):
            lineas.append("Notas: %s" % data.get("notas"))
        r = requests.post("https://api.telegram.org/bot%s/sendMessage" % cfg["telegram_token"],
                          json={"chat_id": str(cfg["telegram_chat_id"]), "text": "\n".join(lineas)},
                          timeout=20)
        return r.status_code == 200
    except Exception as e:
        print("[vial] telegram solicitud: %s" % e)
        try:
            conn.rollback()
        except Exception:
            pass
        return False


def asegurar_token_colaborador(conn, cid):
    """Token de acceso personal (link /r/repartidor/<token>). Idempotente.
    Retorna el token o None si no existe el colaborador."""
    row = conn.execute("SELECT token_acceso FROM colaboradores_entrega WHERE id = %s", (cid,)).fetchone()
    if not row:
        return None
    if row["token_acceso"]:
        return row["token_acceso"]
    token = secrets.token_urlsafe(18)
    conn.execute("UPDATE colaboradores_entrega SET token_acceso = %s WHERE id = %s", (token, cid))
    conn.commit()
    return token


def _telefono_wa_e164(telefono):
    """Normaliza a E164 colombiano para wa.me; None si no sirve."""
    dig = "".join(ch for ch in (telefono or "") if ch.isdigit())
    if len(dig) == 10:
        return "57" + dig
    if len(dig) == 12 and dig.startswith("57"):
        return dig
    return None


URL_EQUIPO = "https://equipo.tuc-tuc.co/"


def link_acceso_colaborador(token):
    return "%sr/repartidor/%s" % (URL_EQUIPO, token)


def mensaje_link_colaborador(nombre, link):
    return ("Hola %s, este es tu acceso de colaborador TucTuc:\n%s\n\n"
            "Ábrelo en tu celular, conéctate y bienvenido al equipo!" % (nombre, link))


def url_whatsapp_link(nombre, telefono, link):
    """wa.me DIRECTO al chat del contacto (con telefono, sin picker)."""
    e164 = _telefono_wa_e164(telefono)
    if not e164:
        return None
    return "https://wa.me/%s?text=%s" % (e164, urllib.parse.quote(mensaje_link_colaborador(nombre, link)))


def enviar_link_telegram(conn, tercero_id, nombre, link):
    """Envia el link por el bot al chat del tercero.
    True enviado, False fallo bot, None sin Telegram vinculado."""
    try:
        cfg = conn.execute('SELECT telegram_token FROM "CONFIGURACION_SISTEMA" WHERE id = 1').fetchone()
        terc = conn.execute("SELECT telegram_chat_id FROM terceros WHERE id = %s", (tercero_id,)).fetchone()
        if not cfg or not cfg["telegram_token"] or not terc or not terc["telegram_chat_id"]:
            return None
        r = requests.post("https://api.telegram.org/bot%s/sendMessage" % cfg["telegram_token"],
                          json={"chat_id": str(terc["telegram_chat_id"]),
                                "text": mensaje_link_colaborador(nombre, link)},
                          timeout=20)
        return r.status_code == 200
    except Exception as e:
        print("[vial] telegram link: %s" % e)
        try:
            conn.rollback()
        except Exception:
            pass
        return False


def colaborador_por_token(conn, token):
    """Fila para acceso por link; solo colaboradores activos."""
    if not token:
        return None
    return conn.execute("""
        SELECT c.id, c.tercero_id, t.nombre, t.telefono
        FROM colaboradores_entrega c
        INNER JOIN terceros t ON t.id = c.tercero_id
        WHERE c.token_acceso = %s AND c.activo = 'true'
    """, (token,)).fetchone()


def datos_sesion_colaborador(conn, tercero_id):
    """Estado propio para /r/pos: identidad + conexión + disposición."""
    col = conn.execute("""
        SELECT c.id, t.nombre, t.telefono, c.activo
        FROM colaboradores_entrega c
        INNER JOIN terceros t ON t.id = c.tercero_id
        WHERE c.tercero_id = %s
    """, (tercero_id,)).fetchone()
    if not col:
        t = conn.execute("SELECT nombre, telefono FROM terceros WHERE id = %s", (tercero_id,)).fetchone()
        return {"es_colaborador": False, "nombre": t["nombre"] if t else None,
                "telefono": t["telefono"] if t else None}
    datos = {"es_colaborador": _texto_bool(col["activo"]), "nombre": col["nombre"],
             "telefono": col["telefono"], "colaborador_id": col["id"]}
    if not datos["es_colaborador"]:
        return datos
    ses = conn.execute("""
        SELECT ultima_actividad, ultima_lat, ultima_lon
        FROM sesiones_colaboradores
        WHERE colaborador_id = %s AND estado = 'activo' AND logout_timestamp IS NULL
    """, (col["id"],)).fetchone()
    datos["sesion_abierta"] = ses is not None
    if ses:
        datos["ultima_actividad"] = ses["ultima_actividad"]
        datos["lat"] = float(ses["ultima_lat"]) if ses["ultima_lat"] is not None else None
        datos["lon"] = float(ses["ultima_lon"]) if ses["ultima_lon"] is not None else None
    viaje = conn.execute("""
        SELECT id FROM solicitudes_transporte WHERE conductor_id = %s
          AND estado IN ('pendiente', 'aceptada', 'recogiendo', 'en_curso') LIMIT 1
    """, (col["id"],)).fetchone()
    datos["libre"] = viaje is None
    datos["solicitud_id"] = viaje["id"] if viaje else None
    return datos


def _ingreso_colaborador(conn, tipo, precio):
    """Neto colaborador: mercancia descuenta comision viva; resto intacto."""
    if precio is None:
        return None
    try:
        p = float(precio)
    except (TypeError, ValueError):
        return None
    if (tipo or "") != "mercancia":
        return p
    try:
        com = float(parametro_transporte(conn, "transporte_comision_plataforma", 10))
    except (TypeError, ValueError):
        com = 10
    return int(round(p * (1 - com / 100)))


def _t_total_min(conn, t1_km, t2_km):
    """Minutos aprox ruta total a velocidad viva + cargue (t1 ausente suma 0)."""
    try:
        t1 = float(t1_km) if t1_km is not None else 0
        t2 = float(t2_km) if t2_km is not None else 0
        if t1 + t2 <= 0:
            return None
        pico = es_hora_pico(conn, None)
        vel = float(parametro_transporte(conn, "transporte_velocidad_pico" if pico else "transporte_velocidad_valle", 10 if pico else 17))
        cargue = float(parametro_transporte(conn, "mercancia_tiempo_cargue", 4))
        return int(round((t1 + t2) / vel * 60 + cargue))
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        return None


def _t1_km_colaborador(conn, col_id, o_lat, o_lon):
    """Km yo->recoger para la propuesta (None sin posicion)."""
    try:
        s = conn.execute("SELECT ultima_lat, ultima_lon FROM sesiones_colaboradores "
                         "WHERE colaborador_id = %s AND estado = 'activo' "
                         "ORDER BY ultima_actividad DESC NULLS LAST LIMIT 1", (col_id,)).fetchone()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        return None
    if not s or s["ultima_lat"] is None or s["ultima_lon"] is None:
        return None
    try:
        km = _km_colaborador(conn, {"lat": float(s["ultima_lat"]), "lon": float(s["ultima_lon"])},
                             float(o_lat) if o_lat is not None else None,
                             float(o_lon) if o_lon is not None else None)
    except (TypeError, ValueError):
        return None
    return round(km, 1) if km is not None else None


def mi_viaje_activo(conn, tercero_id):
    """Viaje activo del colaborador para /r/pos (destino), o None."""
    col = conn.execute("SELECT id FROM colaboradores_entrega WHERE tercero_id = %s",
                       (tercero_id,)).fetchone()
    if not col:
        return None
    v = conn.execute("""
        SELECT v.id, v.estado, v.origen_texto, v.destino_texto,
               v.origen_lat, v.origen_lon, v.destino_lat, v.destino_lon,
               v.distancia_km, v.precio, v.notas, v.tipo_servicio,
               t.nombre AS cliente, t.telefono AS cliente_tel
        FROM solicitudes_transporte v
        INNER JOIN terceros t ON t.id = v.tercero_id
        WHERE v.conductor_id = %s AND v.estado IN ('aceptada', 'recogiendo', 'en_curso')
        ORDER BY v.fecha_asignacion DESC NULLS LAST, v.id DESC LIMIT 1
    """, (col["id"],)).fetchone()
    if not v:
        return None

    def _f(x):
        return float(x) if x is not None else None

    t1 = _t1_km_colaborador(conn, col["id"], v["origen_lat"], v["origen_lon"])
    return {"id": v["id"], "estado": v["estado"], "tipo_servicio": v["tipo_servicio"],
            "origen_texto": v["origen_texto"],
            "destino_texto": v["destino_texto"], "origen_lat": _f(v["origen_lat"]),
            "origen_lon": _f(v["origen_lon"]), "destino_lat": _f(v["destino_lat"]),
            "destino_lon": _f(v["destino_lon"]), "distancia_km": _f(v["distancia_km"]),
            "precio": _f(v["precio"]),
            "ingreso": _ingreso_colaborador(conn, v["tipo_servicio"], v["precio"]),
            "notas": v["notas"], "t1_km": t1,
            "t_total_min": _t_total_min(conn, t1, v["distancia_km"]),
            "cliente": v["cliente"], "cliente_tel": v["cliente_tel"]}


_AVANCE_VIAJE = {"aceptada": "recogiendo", "recogiendo": "en_curso", "en_curso": "completada"}


def avanzar_mi_viaje(conn, tercero_id):
    """Sube un paso el viaje activo. (True, nuevo) o (False, 'sin_viaje')."""
    col = conn.execute("SELECT id FROM colaboradores_entrega WHERE tercero_id = %s",
                       (tercero_id,)).fetchone()
    if not col:
        return False, "sin_viaje"
    v = conn.execute("""
        SELECT id, estado FROM solicitudes_transporte WHERE conductor_id = %s
          AND estado IN ('aceptada', 'recogiendo', 'en_curso')
        ORDER BY fecha_asignacion DESC NULLS LAST, id DESC LIMIT 1
    """, (col["id"],)).fetchone()
    if not v:
        return False, "sin_viaje"
    nuevo = _AVANCE_VIAJE.get(v["estado"])
    if not nuevo:
        return False, "sin_viaje"
    extra = ", fecha_completado = CURRENT_TIMESTAMP" if nuevo == "completada" else ""
    conn.execute("UPDATE solicitudes_transporte SET estado = %s, fecha_actualizacion = CURRENT_TIMESTAMP"
                 + extra + " WHERE id = %s", (nuevo, v["id"]))
    conn.commit()
    return True, nuevo


def mi_oferta(conn, tercero_id):
    """Oferta abierta para el colaborador (pendiente asignada), o None."""
    col = conn.execute("SELECT id FROM colaboradores_entrega WHERE tercero_id = %s",
                       (tercero_id,)).fetchone()
    if not col:
        return None
    v = conn.execute("""
        SELECT v.id, v.estado, v.origen_texto, v.destino_texto,
               v.origen_lat, v.origen_lon, v.destino_lat, v.destino_lon,
               v.distancia_km, v.precio, v.notas, v.tipo_servicio,
               t.nombre AS cliente, t.telefono AS cliente_tel
        FROM solicitudes_transporte v
        INNER JOIN terceros t ON t.id = v.tercero_id
        WHERE v.conductor_id = %s AND v.estado = 'pendiente'
        ORDER BY v.id DESC LIMIT 1
    """, (col["id"],)).fetchone()
    if not v:
        return None

    def _f(x):
        return float(x) if x is not None else None

    t1 = _t1_km_colaborador(conn, col["id"], v["origen_lat"], v["origen_lon"])
    return {"id": v["id"], "estado": v["estado"], "tipo_servicio": v["tipo_servicio"],
            "origen_texto": v["origen_texto"],
            "destino_texto": v["destino_texto"], "origen_lat": _f(v["origen_lat"]),
            "origen_lon": _f(v["origen_lon"]), "destino_lat": _f(v["destino_lat"]),
            "destino_lon": _f(v["destino_lon"]), "distancia_km": _f(v["distancia_km"]),
            "precio": _f(v["precio"]),
            "ingreso": _ingreso_colaborador(conn, v["tipo_servicio"], v["precio"]),
            "notas": v["notas"], "t1_km": t1,
            "t_total_min": _t_total_min(conn, t1, v["distancia_km"]),
            "cliente": v["cliente"], "cliente_tel": v["cliente_tel"]}


def responder_oferta(conn, tercero_id, acepta):
    """Acepta (aceptada) o rechaza (vuelve a la bolsa) la oferta abierta."""
    col = conn.execute("SELECT id FROM colaboradores_entrega WHERE tercero_id = %s",
                       (tercero_id,)).fetchone()
    if not col:
        return False, "sin_oferta"
    v = conn.execute("""
        SELECT id FROM solicitudes_transporte WHERE conductor_id = %s AND estado = 'pendiente'
        ORDER BY id DESC LIMIT 1
    """, (col["id"],)).fetchone()
    if not v:
        return False, "sin_oferta"
    if acepta:
        conn.execute("UPDATE solicitudes_transporte SET estado = 'aceptada', "
                     "fecha_asignacion = CURRENT_TIMESTAMP, fecha_actualizacion = CURRENT_TIMESTAMP "
                     "WHERE id = %s", (v["id"],))
    else:
        conn.execute("UPDATE solicitudes_transporte SET conductor_id = NULL, "
                     "fecha_actualizacion = CURRENT_TIMESTAMP WHERE id = %s", (v["id"],))
    conn.commit()
    return True, {"resultado": ("aceptada" if acepta else "rechazada"), "solicitud_id": v["id"]}


def ofertar_solicitud(conn, sid, cid):
    """Oferta la solicitud de la bolsa a un colaborador. Idempotente.
    (True, detalle) o (False, codigo). Codigos: sin_solicitud, no_ofertable,
    sin_colaborador, colaborador_inactivo, con_oferta_abierta."""
    v = conn.execute("""
        SELECT v.id, v.estado, v.conductor_id, v.tipo_servicio,
               v.origen_texto, v.destino_texto, v.precio, v.horas_acompanamiento,
               t.nombre AS cliente
        FROM solicitudes_transporte v
        INNER JOIN terceros t ON t.id = v.tercero_id
        WHERE v.id = %s
    """, (sid,)).fetchone()
    if not v:
        return False, "sin_solicitud"
    if v["estado"] != "pendiente":
        return False, "no_ofertable"
    col = conn.execute("SELECT id, tercero_id, activo FROM colaboradores_entrega WHERE id = %s",
                       (cid,)).fetchone()
    if not col:
        return False, "sin_colaborador"
    if (col["activo"] or "") != "true":
        return False, "colaborador_inactivo"
    if v["conductor_id"] == cid:
        return True, _detalle_oferta(conn, v, cid, col["tercero_id"], ya_ofertada=True)
    abierta = conn.execute("SELECT id FROM solicitudes_transporte WHERE conductor_id = %s "
                           "AND estado = 'pendiente' AND id <> %s",
                           (cid, sid)).fetchone()
    if abierta:
        return False, "con_oferta_abierta"
    reasignada = v["conductor_id"] is not None
    conn.execute("UPDATE solicitudes_transporte SET conductor_id = %s, "
                 "fecha_actualizacion = CURRENT_TIMESTAMP WHERE id = %s", (cid, sid))
    conn.commit()
    return True, _detalle_oferta(conn, v, cid, col["tercero_id"], reasignada=reasignada)


def _detalle_oferta(conn, v, cid, tercero_conductor, ya_ofertada=False, reasignada=False):
    def _f(x):
        return float(x) if x is not None else None
    return {"solicitud_id": v["id"], "colaborador_id": cid, "tercero_id": tercero_conductor,
            "tipo_servicio": v["tipo_servicio"], "origen_texto": v["origen_texto"],
            "destino_texto": v["destino_texto"], "precio": _f(v["precio"]),
            "ingreso": _ingreso_colaborador(conn, v["tipo_servicio"], v["precio"]),
            "horas_acompanamiento": _f(v["horas_acompanamiento"]),
            "cliente": v["cliente"], "ya_ofertada": ya_ofertada, "reasignada": reasignada}


CASCADA_TIMEOUT_SEG = 15


def texto_push_oferta(det):
    if (det.get("tipo_servicio") or "") == "acompanamiento":
        base = "Acompañamiento %s h" % (det.get("horas_acompanamiento") or "?")
    else:
        origen = det.get("origen_texto") or "origen"
        if origen.startswith("Recoger: "):
            origen = origen[len("Recoger: "):]
        base = "Recoger en %s" % origen
        if det.get("destino_texto"):
            base += " -> %s" % det["destino_texto"]
    monto = det.get("ingreso", det.get("precio"))
    if monto is not None:
        base += " ($%s)" % format(monto, ",.0f")
    return base


MODOS_DOMICILIO_DEFAULT = ["domicilio", "recoger"]


def quien_resuelve(conn, tercero_id):
    """Doctrina 2 switches, todo leido en vivo: sw1 domicilio en modalidades
    = acepta entregar; sw2 domicilio_propio = resuelto por su cuenta; sw2 OFF
    => Tuc-Tuc. Sin fila: default ambos + nosotros.
    Retorna dict(resuelve, tarifa, modo_fuera, zona)."""
    mods = list(MODOS_DOMICILIO_DEFAULT)
    propio = False
    tarifa = 0.0
    modo_fuera = "por_confirmar"
    zona = []
    if tercero_id:
        try:
            row = conn.execute("SELECT modalidades, domicilio_propio, domicilio_tarifa, "
                               "domicilio_modo_fuera, domicilio_zona FROM config_negocio "
                               "WHERE tercero_id = %s", (tercero_id,)).fetchone()
        except Exception:
            row = None
            try:
                conn.rollback()
            except Exception:
                pass
        if row:
            m = row["modalidades"]
            if isinstance(m, str):
                try:
                    import json as _js
                    m = _js.loads(m)
                except ValueError:
                    m = []
            mods = m or list(MODOS_DOMICILIO_DEFAULT)
            propio = bool(row["domicilio_propio"])
            try:
                tarifa = float(row["domicilio_tarifa"] or 0)
            except (TypeError, ValueError):
                tarifa = 0.0
            modo_fuera = row["domicilio_modo_fuera"] or "por_confirmar"
            zona = row["domicilio_zona"] or []
    if "domicilio" not in mods:
        return {"resuelve": "no_ofrece", "tarifa": 0.0, "modo_fuera": modo_fuera, "zona": zona}
    if propio:
        return {"resuelve": "negocio", "tarifa": tarifa, "modo_fuera": modo_fuera, "zona": zona}
    return {"resuelve": "tuctuc", "tarifa": 0.0, "modo_fuera": modo_fuera, "zona": zona}


def _coords_negocio(conn, tercero_id):
    """Centroide zona domicilio; sede; (None, None)."""
    try:
        row = conn.execute("SELECT domicilio_zona FROM config_negocio WHERE tercero_id = %s",
                           (tercero_id,)).fetchone()
        zona = (row["domicilio_zona"] or []) if row else []
        pts = []
        for q in zona:
            try:
                pts.append((float(q["lat"]), float(q["lon"])))
            except (TypeError, ValueError, KeyError):
                pass
        if pts:
            return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
    try:
        lat = parametro_transporte(conn, SEDE_LAT, None)
        lon = parametro_transporte(conn, SEDE_LON, None)
        if lat is not None and lon is not None:
            return (float(lat), float(lon))
    except Exception:
        pass
    return (None, None)


def crear_solicitud_pedido(conn, pedido_id):
    """Solicitud mercancia desde pedido domicilio. Idempotente por pedido.
    Solo cuando resuelve Tuc-Tuc (doctrina 2 switches).
    (True, sid) / (False, codigo: sin_pedido, no_domicilio, ya_creada,
    domicilio_propio, no_ofrece)."""
    p = conn.execute("""
        SELECT p.id, p.cliente_id, p.tipo_entrega, p.domicilio_modo, p.direccion_cliente,
               p.cliente_lat, p.cliente_lon, p.negocio_id,
               t.nombre AS tienda_nombre, r.nombre AS rest_nombre
        FROM pedidos p
        LEFT JOIN tiendas t ON t.id = p.tienda_id
        LEFT JOIN restaurantes r ON r.id = p.restaurante_id
        WHERE p.id = %s
    """, (pedido_id,)).fetchone()
    if not p:
        return False, "sin_pedido"
    if (p["tipo_entrega"] or "") != "domicilio":
        return False, "no_domicilio"
    ya = conn.execute("SELECT id FROM solicitudes_transporte WHERE pedido_id = %s",
                      (pedido_id,)).fetchone()
    if ya:
        return False, "ya_creada"
    resuelve = quien_resuelve(conn, p["negocio_id"])["resuelve"]
    if resuelve == "negocio":
        return False, "domicilio_propio"
    if resuelve == "no_ofrece":
        return False, "no_ofrece"
    negocio = p["tienda_nombre"] or p["rest_nombre"] or "Negocio"
    o_lat, o_lon = _coords_negocio(conn, p["negocio_id"])
    try:
        d_lat = float(p["cliente_lat"]) if p["cliente_lat"] is not None else None
        d_lon = float(p["cliente_lon"]) if p["cliente_lon"] is not None else None
    except (TypeError, ValueError):
        d_lat, d_lon = None, None
    km = None
    if o_lat is not None and o_lon is not None and d_lat is not None and d_lon is not None:
        try:
            ruta = ruta_con_fallback(conn, o_lat, o_lon, d_lat, d_lon)
        except Exception:
            ruta = None
        if ruta:
            km = ruta["distancia_metros"] / 1000
    modo = p["domicilio_modo"] or "express"
    if modo not in ("express", "reparto"):
        modo = "express"
    calc = calcular_tarifa(conn, "mercancia", distancia_km=km, modo=modo)
    ins = conn.execute("""
        INSERT INTO solicitudes_transporte
            (tercero_id, tipo_servicio, origen_texto, destino_texto, origen_lat, origen_lon,
             destino_lat, destino_lon, distancia_km, precio, estado, pedido_id, notas)
        VALUES (%s, 'mercancia', %s, %s, %s, %s, %s, %s, %s, %s, 'pendiente', %s, %s)
        RETURNING id
    """, (p["cliente_id"], "Recoger: " + negocio, p["direccion_cliente"] or "Domicilio",
          o_lat, o_lon, d_lat, d_lon, calc["desglose"]["distancia_km"], calc["tarifa"],
          pedido_id, "Pedido #%s (%s)" % (pedido_id, modo))).fetchone()
    conn.commit()
    return True, ins["id"]


def _km_colaborador(conn, col, o_lat, o_lon):
    try:
        if col["lat"] is None or col["lon"] is None or o_lat is None or o_lon is None:
            return None
        ruta = ruta_con_fallback(conn, col["lat"], col["lon"], float(o_lat), float(o_lon))
        if ruta:
            return ruta["distancia_metros"] / 1000
        return haversine_metros(col["lat"], col["lon"], float(o_lat), float(o_lon)) / 1000 * 1.3
    except Exception:
        return None


def orden_cascada(conn, sid):
    """Libres por km ruta al pickup, sin los ya intentados."""
    v = conn.execute("SELECT origen_lat, origen_lon, cascada_excluidos "
                     "FROM solicitudes_transporte WHERE id = %s", (sid,)).fetchone()
    if not v:
        return []
    excl = set(x for x in (v["cascada_excluidos"] or "").split(",") if x)
    cands = [c for c in listar_activos_detalle(conn)
             if c["libre"] and str(c["colaborador_id"]) not in excl]
    for c in cands:
        c["km"] = _km_colaborador(conn, c, v["origen_lat"], v["origen_lon"])
    cands.sort(key=lambda c: (c["km"] is None, c["km"] or 0))
    return cands


def _marcar_intentado(conn, sid, cid):
    row = conn.execute("SELECT cascada_excluidos FROM solicitudes_transporte WHERE id = %s",
                       (sid,)).fetchone()
    actual = (row["cascada_excluidos"] or "") if row else ""
    ids = [x for x in actual.split(",") if x]
    if str(cid) not in ids:
        ids.append(str(cid))
    conn.execute("UPDATE solicitudes_transporte SET cascada_excluidos = %s WHERE id = %s",
                 (",".join(ids), sid))
    conn.commit()


def ofertar_siguiente_cascada(conn, sid):
    """Oferta al siguiente libre no intentado. (True, det)/(False, codigo)."""
    v = conn.execute("SELECT estado FROM solicitudes_transporte WHERE id = %s", (sid,)).fetchone()
    if not v:
        return False, "sin_solicitud"
    if v["estado"] != "pendiente":
        return False, "no_pendiente"
    cands = orden_cascada(conn, sid)
    if not cands:
        return False, "sin_candidatos"
    ok, det = ofertar_solicitud(conn, sid, cands[0]["colaborador_id"])
    if ok:
        _marcar_intentado(conn, sid, cands[0]["colaborador_id"])
    return ok, det


def disparar_cascada(conn, sid):
    """Primer paso: exige bolsa (conductor NULL)."""
    v = conn.execute("SELECT estado, conductor_id FROM solicitudes_transporte WHERE id = %s",
                     (sid,)).fetchone()
    if not v:
        return False, "sin_solicitud"
    if v["estado"] != "pendiente" or v["conductor_id"] is not None:
        return False, "no_bolsa"
    return ofertar_siguiente_cascada(conn, sid)


def avanzar_cascada(conn, sid, conductor_esperado):
    """Paso del timer: si sigue abierta para el esperado, pasa al siguiente."""
    v = conn.execute("SELECT estado, conductor_id FROM solicitudes_transporte WHERE id = %s",
                     (sid,)).fetchone()
    if not v:
        return False, "sin_solicitud"
    if v["estado"] != "pendiente" or v["conductor_id"] != conductor_esperado:
        return False, "tomada"
    return ofertar_siguiente_cascada(conn, sid)


def continuar_cascada_tras_rechazo(conn, sid):
    """Tras rechazo: solo cascada mercancia sigue al siguiente."""
    v = conn.execute("SELECT tipo_servicio, estado, conductor_id FROM solicitudes_transporte "
                     "WHERE id = %s", (sid,)).fetchone()
    if not v or v["tipo_servicio"] != "mercancia":
        return False, "no_cascada"
    if v["estado"] != "pendiente" or v["conductor_id"] is not None:
        return False, "tomada"
    return ofertar_siguiente_cascada(conn, sid)


def avisar_bolsa_telegram(conn, sid):
    """Aviso admin: bolsa sin tomar. Best-effort, nunca levanta."""
    try:
        v = conn.execute("""
            SELECT v.id, v.precio, v.origen_texto, v.destino_texto, v.pedido_id,
                   t.nombre AS cliente
            FROM solicitudes_transporte v
            INNER JOIN terceros t ON t.id = v.tercero_id
            WHERE v.id = %s
        """, (sid,)).fetchone()
        if not v:
            return False
        cfg = conn.execute('SELECT telegram_token, telegram_chat_id, notificaciones_activas FROM "CONFIGURACION_SISTEMA" WHERE id = 1').fetchone()
        if not cfg or not cfg["telegram_token"] or not cfg["telegram_chat_id"]:
            return False
        if "notificaciones_activas" in cfg and not cfg["notificaciones_activas"]:
            return False
        precio = ("$%s" % format(float(v["precio"]), ",.0f")) if v["precio"] is not None else "por confirmar"
        texto = "\n".join([
            "BOLSA SIN TOMAR #%s (pedido #%s)" % (v["id"], v["pedido_id"] or "?"),
            "Cliente: %s" % v["cliente"],
            "%s -> %s" % (v["origen_texto"], v["destino_texto"]),
            "Tarifa: %s" % precio,
            "Asignar manual en Operativo."])
        r = requests.post("https://api.telegram.org/bot%s/sendMessage" % cfg["telegram_token"],
                          json={"chat_id": str(cfg["telegram_chat_id"]), "text": texto},
                          timeout=20)
        return r.status_code == 200
    except Exception as e:
        print("[vial] telegram bolsa: %s" % e)
        try:
            conn.rollback()
        except Exception:
            pass
        return False


MOTIVOS_CANCELACION = ("No puedo hacerlo", "Problema con el vehículo",
                       "No aparece el cliente", "Otro...")


def cancelar_mi_viaje(conn, tercero_id, motivo, detalle=""):
    """Cancela el viaje aceptado (antes de recoger). (True, x) o (False, codigo)."""
    col = conn.execute("SELECT id FROM colaboradores_entrega WHERE tercero_id = %s",
                       (tercero_id,)).fetchone()
    if not col:
        return False, "sin_viaje"
    v = conn.execute("""
        SELECT id, estado FROM solicitudes_transporte WHERE conductor_id = %s
          AND estado IN ('aceptada', 'recogiendo', 'en_curso')
        ORDER BY fecha_asignacion DESC NULLS LAST, id DESC LIMIT 1
    """, (col["id"],)).fetchone()
    if not v:
        return False, "sin_viaje"
    if v["estado"] != "aceptada":
        return False, "no_cancelable"
    motivo = (motivo or "").strip()
    if motivo not in MOTIVOS_CANCELACION:
        return False, "motivo_invalido"
    if motivo == "Otro...":
        detalle = (detalle or "").strip()
        if not detalle:
            return False, "detalle_requerido"
        motivo = "OTRO: " + detalle
    conn.execute("UPDATE solicitudes_transporte SET estado = 'cancelada_conductor', "
                 "motivo_cancelacion = %s, fecha_actualizacion = CURRENT_TIMESTAMP "
                 "WHERE id = %s", (motivo, v["id"]))
    conn.commit()
    return True, "cancelado"
