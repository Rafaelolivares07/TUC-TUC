"""Agente local switches Tuya LAN (Fase 2, 2026-12-28).

Vive en el PC (misma wifi que los switches VTA): cada ciclo pide
ordenes al servidor, las ejecuta por LAN con tinytuya y reporta estados.
Corre por acceso en Startup (TucTuc-Agente.lnk). Log: %TEMP%/agente_switches.log.
Uso: pythonw agente_switches.py [--base URL] [--token T] [--ciclo 15]
     --probar (dry-run: config+ordenes, sin ejecutar) / --una-vez (1 ciclo)
"""
import argparse
import json
import msvcrt
import os
import sys
import tempfile
import time
import urllib.request

import tinytuya

BASE = 'https://admin.tuc-tuc.co'
LOG = os.path.join(tempfile.gettempdir(), 'agente_switches.log')
LOCK = os.path.join(tempfile.gettempdir(), 'agente_switches.lock')
VERSIONES = ('3.3', '3.4', '3.5', '3.1')
_ver_ok = {}


def log(msg):
    try:
        if os.path.exists(LOG) and os.path.getsize(LOG) > 200 * 1024:
            os.remove(LOG)
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(time.strftime('[%H:%M:%S] ') + msg + '\n')
    except OSError:
        pass
    print(msg, flush=True)


def _get(base, token, ruta, timeout=15):
    with urllib.request.urlopen(f'{base}{ruta}?token={token}', timeout=timeout) as r:
        return json.load(r)


def _post(base, token, ruta, data, timeout=15):
    req = urllib.request.Request(
        f'{base}{ruta}?token={token}',
        data=json.dumps(data).encode('utf-8'),
        headers={'Content-Type': 'application/json'}, method='POST')
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _dps_on(st):
    dps = (st or {}).get('dps', {})
    return bool(dps.get('1', dps.get(1, False)))


def operar(dev_id, key, ip, accion):
    """Ejecuta on/off por LAN probando versiones; retorna True/False/None."""
    if not ip:
        log(f'sin ip dev={dev_id} (orden se pierde, configure ip y reintente)')
        return None
    orden = [v for v in ([_ver_ok.get(dev_id)] if _ver_ok.get(dev_id) else []) + [v for v in VERSIONES if v != _ver_ok.get(dev_id)]]
    err = None
    for ver in orden:
        try:
            d = tinytuya.Device(dev_id, address=ip, local_key=key)
            d.set_version(float(ver))
            if accion == 'on':
                d.turn_on()
            else:
                d.turn_off()
            st = d.status()
            _ver_ok[dev_id] = ver
            return _dps_on(st)
        except Exception as e:  # noqa: BLE001 - reintenta otra version
            err = e
    log(f'fallo LAN dev={dev_id}: {err}')
    return None


def leer_estado(dev_id, key, ip):
    if not ip:
        return None
    orden = [v for v in ([_ver_ok.get(dev_id)] if _ver_ok.get(dev_id) else []) + [v for v in VERSIONES if v != _ver_ok.get(dev_id)]]
    for ver in orden:
        try:
            d = tinytuya.Device(dev_id, address=ip, local_key=key)
            d.set_version(float(ver))
            st = d.status()
            _ver_ok[dev_id] = ver
            return _dps_on(st)
        except Exception:  # noqa: BLE001 - reintenta otra version
            continue
    return None


def ciclo(base, token, ejecutar=True):
    cfg = _get(base, token, '/api/domotica/agente/config')
    switches = cfg.get('switches', [])
    od = _get(base, token, '/api/domotica/agente/ordenes')
    ordenes = od.get('ordenes', [])
    estados = {}
    for o in ordenes:
        if ejecutar:
            r = operar(o['device_id'], o['local_key'], o['ip'], o['accion'])
            if r is not None:
                estados[str(o['sid'])] = 1 if r else 0
    if estados:
        _post(base, token, '/api/domotica/agente/estados', {'estados': estados})
    return len(switches), len(ordenes), len(estados)


def refresco_total(base, token):
    """Lee estado real de todos (caza toggles manuales en VTA+) y lo sube."""
    cfg = _get(base, token, '/api/domotica/agente/config')
    estados = {}
    for s in cfg.get('switches', []):
        r = leer_estado(s['device_id'], s['local_key'], s['ip'])
        if r is not None:
            estados[str(s['sid'])] = 1 if r else 0
    if estados:
        _post(base, token, '/api/domotica/agente/estados', {'estados': estados})
    return len(estados)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default=BASE)
    ap.add_argument('--token', default='tuctuc-hb-2026')
    ap.add_argument('--ciclo', type=int, default=15)
    ap.add_argument('--probar', action='store_true')
    ap.add_argument('--una-vez', action='store_true')
    a = ap.parse_args()
    if a.probar:
        cfg = _get(a.base, a.token, '/api/domotica/agente/config')
        od = _get(a.base, a.token, '/api/domotica/agente/ordenes')
        print(f"PROBAR: switches={len(cfg.get('switches', []))} ordenes={len(od.get('ordenes', []))}")
        return 0
    try:
        lock = open(LOCK, 'w')
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        print('ya corre otra instancia', flush=True)
        return 0
    log(f'inicio agente ciclo={a.ciclo}s')
    n = 0
    while True:
        try:
            ns, no, ne = ciclo(a.base, a.token, ejecutar=True)
            n += 1
            if n % 20 == 0:
                nr = refresco_total(a.base, a.token)
                log(f'ciclo n={n} sw={ns} ord={no} rep={ne} refresh={nr}')
            elif no or ne:
                log(f'ciclo n={n} sw={ns} ord={no} rep={ne}')
        except Exception as e:  # noqa: BLE001 - el agente no muere
            log(f'ciclo error: {e}')
        if a.una_vez:
            return 0
        time.sleep(a.ciclo)


if __name__ == '__main__':
    sys.exit(main())
