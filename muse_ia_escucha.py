# -*- coding: utf-8 -*-
"""Escucha directa Merlin -> motor (t13+t6, slice4).

El motor NO vigila por intervalos: mantiene una escucha abierta y el servidor
responde al instante cuando cae mensaje de usuario. Cada mensaje se entrega al
motor por la misma via del wake (inbox + timbre), igual que Telegram.

Uso:
  python muse_ia_escucha.py --motor muse [--espera 45] [--para muse2]
  python muse_ia_escucha.py --motor muse --probar   (una ronda, solo muestra)
Solo stdlib. Segunda instancia no arranca (lock).
"""
import argparse
import json
import os
import sys
import tempfile
import time
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE_DIR)

LOCK = os.path.join(tempfile.gettempdir(), "muse_ia_escucha.lock")
LOG = os.path.join(tempfile.gettempdir(), "muse_ia_escucha.log")


def log(msg):
    ln = time.strftime("%H:%M:%S") + " " + msg
    print(ln, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(ln + "\n")
    except OSError:
        pass


def desde_path(motor):
    return os.path.join(tempfile.gettempdir(), f"muse_ia_desde_{motor}.txt")


def cargar_desde(motor):
    try:
        return int(open(desde_path(motor), encoding="utf-8").read().strip() or 0)
    except (OSError, ValueError):
        return 0


def guardar_desde(motor, v):
    try:
        open(desde_path(motor), "w", encoding="utf-8").write(str(v))
    except OSError:
        pass


def escuchar(op, base, motor, desde, espera):
    url = base + "/api/chat/ia/escuchar?proveedor=%s&desde_id=%d&espera=%d" % (motor, desde, espera)
    req = urllib.request.Request(url, method="GET")
    r = op.open(req, timeout=espera + 20)
    return json.loads(r.read().decode("utf-8", "replace"))


def formato_carta(m):
    """[Merlin] usuario (negocio): mensaje. Sin negocio, forma corta."""
    usuario = m.get("usuario_nombre") or "?"
    negocio = m.get("negocio_nombre") or ""
    base = "[Merlin] %s" % usuario
    if negocio:
        base += " (%s)" % negocio
    return "%s: %s" % (base, m.get("mensaje") or "")


def lock_vivo():
    """True si el lock apunta a un pid vivo. Pid muerto/archivo roto = rancio."""
    try:
        pid = int(open(LOCK, encoding="utf-8").read().strip())
    except (OSError, ValueError):
        return False
    try:
        import muse_wake
        return pid in muse_wake._snapshot()
    except Exception:
        return True


def entregar(motor, mensajes, para):
    import muse_wake as wake
    n = 0
    for m in mensajes:
        texto = formato_carta(m)
        try:
            if wake.notify(texto, m.get("conv_token"), m.get("id"), "merlin-chat", para):
                n += 1
        except Exception as e:
            log("wake fallo %s" % type(e).__name__)
    return n


def run(motor, espera, para, una_vez, probar, para_fijo=False):
    if not probar:
        if lock_vivo():
            log("otra escucha viva, salgo")
            return 2
        if os.path.exists(LOCK):
            log("lock rancio (pid muerto), lo tomo")
    if not probar:
        open(LOCK, "w").write(str(os.getpid()))
    from muse_prod import sesion
    op, base = sesion()
    log("escucha %s (espera %ds)%s" % (motor, espera, " PROBAR" if probar else ""))
    try:
        while True:
            if not para_fijo and not probar:
                try:
                    import muse_bus
                    para = muse_bus.receptor_telegram() or para
                except Exception:
                    pass
            desde = cargar_desde(motor)
            try:
                d = escuchar(op, base, motor, desde, espera)
            except urllib.request.HTTPError as e:
                if e.code == 401:
                    op, base = sesion()
                    continue
                log("http %s, reintento 10s" % e.code)
                time.sleep(10)
                continue
            except Exception as e:
                log("red %s, reintento 10s" % type(e).__name__)
                time.sleep(10)
                continue
            msgs = d.get("mensajes") or []
            if msgs:
                guardar_desde(motor, d.get("hasta_id", desde))
            if probar:
                print(json.dumps(d, ensure_ascii=False, indent=1)[:4000])
                return 0
            for m in msgs:
                log("llega id=%s de=%s" % (m.get("id"), m.get("usuario_nombre")))
            if msgs and para:
                entregar(motor, msgs, para)
            elif msgs:
                log("sin --para: inbox queda, sin timbre")
            if una_vez:
                return 0
    finally:
        if not probar:
            try:
                os.unlink(LOCK)
            except OSError:
                pass


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--motor", default="muse")
    ap.add_argument("--espera", type=int, default=45)
    ap.add_argument("--para", default="")
    ap.add_argument("--una-vez", action="store_true")
    ap.add_argument("--probar", action="store_true")
    a = ap.parse_args(argv)
    fijo = bool(a.para)
    if not fijo and not a.probar:
        try:
            import muse_bus
            a.para = muse_bus.receptor_telegram() or ""
        except Exception:
            a.para = ""
    return run(a.motor, max(5, min(50, a.espera)), a.para, a.una_vez, a.probar, fijo)


if __name__ == "__main__":
    sys.exit(main())
