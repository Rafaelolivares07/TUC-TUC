"""Regression: INICIAR_MUSE.bat -> FIRSTMSG bootstrap -> menu en chat + voz propia.

Sin framework: asserts planos + exit code, solo stdlib. Uso:
  python tests/test_iniciar_muse.py [ruta_bat]
Sin args prueba el launcher del repo.
2026-11-18: el arranque ya NO pide tema previo (murio el menu previo
ELEGIR_TEMA + el saludo falso de Helena en autoarranque). Muse carga
todo el contexto base y pide el tema en el chat al estar 100% listo.
2026-12-28 (orden Rafa): doctrina muda REVOCADA, era mala interpretacion.
Muse habla siempre por voz; regla: nunca decir lista sin menu pintado.
El vigilante menu-voz ya no se lanza (script queda en disco sin uso).
Falla autentico: FIRSTMSG con 'NO uses la voz' o sin 'menu ya este pintado'.
2026-12-28 (orden Rafa): modo dual AUTO/MANUAL. Boot (iniciar_merlin.ps1)
llama al bat con AUTO: pestaña MUSE GLOBAL, FIRSTMSG global sin menu ni
numero. Doble clic (.lnk sin args): FIRSTMSG manual con menu en chat.
"""
import re
import sys
from pathlib import Path

BAT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / 'INICIAR_MUSE.bat'
raw = BAT.read_bytes()
text = raw.decode('utf-8')

fails = []


def check(name, cond, extra=''):
    print(('PASS ' if cond else 'FAIL ') + name + (f' [{extra}]' if extra and not cond else ''))
    if not cond:
        fails.append(name)


# 1) pasos [1/8]-[8/8] presentes y en orden
marks = [f'[{i}/8]' for i in range(1, 9)]
pos = [text.find(m) for m in marks]
check('pasos [1/8]-[8/8] presentes y en orden', all(p >= 0 for p in pos) and pos == sorted(pos))

# 2) [5/8] muestra tema anterior, sin menu previo (2026-11-18)
check('tema: no invoca selector', 'ELEGIR_TEMA' not in text and 'SELECTOR' not in text)
check('tema: muestra anterior como referencia', 'Anterior: !TEMA_ANT!' in text and 'tema_activo.txt' in text)
check('tema: avisa menu en chat al estar listo', 'en el chat al estar listo' in text)
check('tema: sin menu previo (una sola guarda IsInputRedirected, la del PAT)',
      text.count('IsInputRedirected') == 1)

# 3) [6/8] deriva ETIQUETA via muse_cuota --etiqueta, fallback tuctuc (82918cf mato WriteAllText)
drv = [ln for ln in text.splitlines() if 'muse_cuota.py" --etiqueta' in ln]
check('etiqueta: linea --etiqueta unica', len(drv) == 1)
if drv:
    d = drv[0]
    check('etiqueta: guarda en ETIQUETA',
          'set "ETIQUETA=%%e"' in d)
    check('etiqueta: fallback tuctuc', 'if not defined ETIQUETA set "ETIQUETA=tuctuc"' in text)

# 4) [8/8] abre wt con titulo fijo anti-override; fallos quedan visibles
check('launch: wt --title ETIQUETA --suppressApplicationTitle',
      'wt --title "!ETIQUETA!" --suppressApplicationTitle' in text)
check('launch: pestana solo corre muse', re.search(r'cmd /k !MUSECMD!', text) is not None)
check('launch: sale 0 tras wt ok', 'exit /b 0' in text)
check('launch: fallos visibles con etiqueta', ':wt_fallo' in text and ':sin_wt' in text and 'title !ETIQUETA!' in text)
check('launch: prompt inicial auto-arranque',
      'set "FIRSTMSG=' in text and '!MUSECMD! --yolo "!FIRSTMSG!"' in text)
fm = [ln for ln in text.splitlines() if ln.startswith('set "FIRSTMSG=')]
check('launch: FIRSTMSG bootstrap unico', len(fm) == 1)
if fm:
    check('launch: FIRSTMSG carga base en silencio y menu en chat',
          'silencio' in fm[0] and 'menu de tema' in fm[0])
    check('launch: FIRSTMSG espera numero o trabaja con anterior',
          'espera el numero' in fm[0] and 'tema anterior' in fm[0])

# 5) EOL CRLF puro (cmd lo exige)
check('EOL CRLF puro', raw.replace(b'\r\n', b'').count(b'\n') == 0 and raw.replace(b'\r\n', b'').count(b'\r') == 0)

# 6) regla cmd: cero parentesis en texto de echo dentro de bloques (...).
# Un ')' literal ahi aborta el parseo ("No se esperaba") y cierra la ventana.
def paren_fails():
    out = []
    for i, ln in enumerate(text.splitlines(), 1):
        if re.match(r'\s*rem\b', ln, re.I):
            continue
        for m in re.finditer(r'\(echo\b', ln, re.I):
            depth, q, k = 0, False, m.start()
            while k < len(ln):
                c = ln[k]
                if c == '"':
                    q = not q
                elif not q and c == '(':
                    depth += 1
                elif not q and c == ')':
                    depth -= 1
                    if depth == 0:
                        break
                k += 1
            inner = re.sub(r'"[^"]*"', '', ln[m.start() + 1:k])
            if '(' in inner or ')' in inner:
                out.append((i, ln.strip()))
                break
    return out


pf = paren_fails()
check('bloques: echos sin parentesis', not pf, '; '.join(f'L{i}' for i, _ in pf))

# 7) cuota Muse en [8/8] concatenada al titulo (no en [7/8])
p78 = text.find('[7/8]')
p88 = text.find('[8/8]')
pcuota = text.find('muse_cuota.py')
check('cuota: invocada en [6/8] (etiqueta) y [8/8] (tag)', text.count('muse_cuota.py') == 2 and text.find('[6/8]') < pcuota < p78 and text.find('muse_cuota.py', p78) > p88)
check('cuota: tag no contamina titulo (corto MUSE+hora)', 'CUOTATAG' not in text)
_cuota = (BAT.parent / 'muse_cuota.py').read_text(encoding='utf-8')
check('cuota: tag = % libre semanal local (API miente)',
      '_tag_libre(cs, techo)' in _cuota and "'%d%%'" in _cuota)
check('cuota: uso local desde session.jsonl', '_uso_local' in _cuota and 'session.jsonl' in _cuota)
check('cuota: tabla visible en arranque', '"%V2%\\muse_cuota.py" 2>nul' in text)
check('cuota: titulo final visible', 'echo   Titulo: !ETIQUETA!' in text)
check('wake: titulo guardado para wake', 'muse_tab_title.txt' in text)

# 8) voz lista en [7/8] (chequeo + scripts en repo)
pvoz = text.find('import edge_tts')
check('voz: chequea edge-tts en [7/8]', p78 >= 0 and p78 < pvoz < p88)
check('voz: scripts en repo',
      (BAT.parent / 'muse_voz' / 'habla_edge.py').exists() and (BAT.parent / 'muse_voz' / 'reproducir.ps1').exists())

# 9) selector: herramienta manual sin voz (2026-11-18, arranque ya no lo invoca)
_ps1 = BAT.parent.parent / 'docs' / '_conversacion' / 'ELEGIR_TEMA.ps1'
if _ps1.exists():
    _b = _ps1.read_bytes().lstrip(b'\xef\xbb\xbf')
    check('selector: ASCII puro', all(c < 128 for c in _b))
else:
    check('selector: ASCII puro', False)
if _ps1.exists():
    _t = _ps1.read_text(encoding='utf-8-sig')
    check('selector: cero voz (sin habla_edge/reproducir/frases)',
          'habla_edge' not in _t and 'reproducir' not in _t and '$frases' not in _t and 'Get-Random' not in _t)
    check('tema: prompt espera sin tope hasta elegir', 'AddSeconds(120)' not in _t and 'while ($true)' in _t and 'Enter = salir sin cambios' in _t)
    check('tema: sin consola no bloquea', 'IsInputRedirected' in _t)
    check('tema: -Choice directo + guarda puntero', 'param([int]$Choice' in _t and 'Set-Content $pointer' in _t)
check('log: marcadores [N/8] a muse_arranque.log', text.count('>>"%LOG%"') >= 8 and 'WT_EXIT=' in text and 'FIN_OK' in text)

# 10) autoarranque: llama al bat en modo AUTO (2026-12-28; antes abria el .lnk)
_merlin = BAT.parent.parent.parent / 'iniciar_merlin.ps1'
if _merlin.exists():
    _m = _merlin.read_text(encoding='utf-8-sig')
    check('autoarranque: sin sintesis SAPI',
          'System.Speech' not in _m and 'Speak(' not in _m and 'SelectVoice' not in _m
          and 'SpeechSynthesizer' not in _m)
    _vivas = [ln for ln in _m.splitlines()
              if 'DAEMON' in ln and 'Start-Process' in ln and not ln.lstrip().startswith('#')]
    check('autoarranque: daemon sin linea viva', not _vivas, '; '.join(_vivas))
    check('autoarranque: llama bat en modo AUTO',
          'INICIAR_MUSE.bat' in _m and '"AUTO"' in _m and 'INICIAR MUSE.lnk' not in _m)
else:
    check('autoarranque: sin sintesis SAPI', False)
    check('autoarranque: daemon sin linea viva', False)
    check('autoarranque: llama bat en modo AUTO', False)

# 11) voz propia: Muse habla sola al quedar lista (2026-12-28, orden Rafa)
# Revoca doctrina muda 2026-11-18 (mala interpretacion): FIRSTMSG ordenaba
# silencio + mark y un vigilante hablaba por ella. Nuevo contrato: FIRSTMSG
# ordena hablar por voz y prohibe decir lista sin menu pintado; el bat ya
# no lanza vigilante (muse_menu_voz.py queda en disco sin uso).
check('voz: FIRSTMSG ordena hablar por voz',
      fm and 'por voz' in fm[0])
check('voz: FIRSTMSG prohibe lista sin menu pintado',
      fm and 'menu ya este pintado' in fm[0])
check('voz: FIRSTMSG sin mark ni prohibicion vieja',
      fm and 'muse_menu_listo.mark' not in fm[0] and 'NO uses la voz' not in fm[0])
check('voz: bat toca marca de boot', 'muse_boot.mark' in text)
check('vigilante: bat ya no lanza watcher',
      'muse_menu_voz.py' not in text)

# 12) titulo corto y verdad: MUSE + hora (2026-11-20, orden Rafa)
# Falla autentico 1: doble arranque 16:08/16:09 titulo "90% coordinacion" en ambas.
# Falla autentico 2 (mismo dia): titulo largo "MUSE 90% COORDINACION 20/11 16:09" no cabe en la pestana
# y miente (cuota + tema previo, no lo actual). Solo la hora es verdad al arrancar.
check('titulo: corto MUSE + hora', 'set "ETIQUETA=MUSE !HHMM!"' in text)
check('titulo: hora HH:MM con cero (sin espacio)', 'set "HHMM=%time:~0,5%"' in text and 'set "HHMM=!HHMM: =0!"' in text)
check('titulo: sin cuota ni tema previo', 'CUOTATAG' not in text and '.upper()' not in text)
check('titulo: compone antes de mostrar Titulo', 0 <= text.find('!HHMM!') < text.find('echo   Titulo: !ETIQUETA!'))

# 13) sin dictador: autoarranque no lanza muse_dictador (2026-11-22, orden Rafa)
# Falla autentica: dictador propio Alt+V (traga-tecla, doble-pito) resulto un
# desastre; se retira y el autoarranque vuelve a tunel + escuchador solamente.
_auto = (BAT.parent / 'muse_telegram_autostart.bat').read_bytes()
check('autoarranque: sin dictador', b'dictador' not in _auto.lower())
check('autoarranque: tunel + escuchador intactos',
      b'muse-tg-listener' in _auto and b'5435' in _auto)

# 14) modo dual AUTO/MANUAL (2026-12-28, orden Rafa)
# Boot = bat AUTO (pestaña MUSE GLOBAL, FIRSTMSG global sin menu ni numero).
# Doble clic = bat sin args (FIRSTMSG manual con menu en chat).
fa = [ln for ln in text.splitlines() if 'set "FIRSTMSG=' in ln and 'AUTO' in ln]
check('dual: FIRSTMSG global unica', len(fa) == 1)
if fa:
    check('dual: global anuncia modo global', 'modo global' in fa[0])
    check('dual: global sin menu ni numero', 'ni pintas menu' in fa[0] and 'espera el numero' not in fa[0])
    check('dual: global registra tablero global', 'tablero como global' in fa[0])
    check('dual: global actualiza puntero', 'tema_activo.txt' in fa[0])
    check('dual: global sin mark ni prohibicion vieja',
          'muse_menu_listo.mark' not in fa[0] and 'NO uses la voz' not in fa[0])
check('dual: titulo MUSE GLOBAL en modo AUTO', 'set "ETIQUETA=MUSE GLOBAL"' in text)
check('dual: modo via arg %1', '"%~1"=="AUTO"' in text)
check('dual: modo queda en log', 'MODO=%~1' in text)

# 15) wt parte pestanas por ';' aunque vaya entre comillas (microsoft/terminal#13264).
# Falla autentica 2027-01-02 (reporte Rafa): ';' en FIRSTMSG manual abria una
# segunda pestana que intentaba ejecutar ' al estar...' -> error 2147942402
# (0x80070002). El mensaje inicial NUNCA lleva punto y coma.
fm_all = [ln for ln in text.splitlines() if 'set "FIRSTMSG=' in ln]
check('wt: dos FIRSTMSG (manual + AUTO)', len(fm_all) == 2)
check('wt: FIRSTMSG sin punto y coma',
      all(';' not in ln.split('set "FIRSTMSG=', 1)[1] for ln in fm_all))
wt = [ln for ln in text.splitlines() if ln.startswith('wt --title')]
check('wt: linea wt unica', len(wt) == 1)
if len(wt) == 1 and len(fm_all) == 2:
    for _ln in fm_all:
        _tag = 'AUTO' if 'AUTO' in _ln else 'manual'
        _val = _ln.split('set "FIRSTMSG=', 1)[1]
        _cmd = wt[0].replace('!FIRSTMSG!', _val).replace('!ETIQUETA!', 'MUSE 09:19')
        _cmd = _cmd.replace('%CD%', 'C:\\x').replace('!MUSECMD!', 'muse')
        check(f'wt: comando expandido sin punto y coma ({_tag})', ';' not in _cmd)

# 16) canales se levantan solos + negocio en avisos IA (2027-01-02, orden Rafa)
# Falla autentica: escucha IA muerta + amarre/receptor en tag muerto -> avisos
# del chat no llegaban. Autostart levanta escucha (sin --para fijo: sigue al
# receptor vivo); lock rancio se roba; carta trae negocio.
_auto_t = _auto.decode('utf-8', 'replace')
check('auto: autostart levanta escucha IA',
      'muse-ia-escucha' in _auto_t and 'muse_ia_escucha.py" --motor muse' in _auto_t)
check('auto: escucha sin --para fijo (sigue receptor vivo)',
      '--para' not in _auto_t)
_esc = (BAT.parent / 'muse_ia_escucha.py').read_text(encoding='utf-8')
check('auto: carta trae negocio', 'def formato_carta' in _esc and 'negocio_nombre' in _esc)
check('auto: para dinamico por ronda',
      'para_fijo' in _esc and 'receptor_telegram() or para' in _esc)
check('auto: lock rancio se roba', 'def lock_vivo' in _esc and '_snapshot' in _esc)
_crm = (BAT.parent / 'app' / 'blueprints' / 'crm.py').read_text(encoding='utf-8')
check('negocio: columna en schema (create+alter)',
      'negocio_id INTEGER' in _crm and 'ADD COLUMN IF NOT EXISTS negocio_id' in _crm)
check('negocio: iniciar guarda contexto',
      '_negocio_contexto(data)' in _crm and 'SET negocio_id' in _crm)
check('negocio: escuchar+pendientes devuelven negocio',
      _crm.count('n.nombre AS negocio_nombre') == 2)

# 17) negocio = hilo manda + acceso unico (2027-01-02, precision Rafa)
# La variable/sesion NO vale (puede mirar otro negocio). Acceso = union
# explicita (vendedor/tienda/admin/nomina); un solo negocio => ese; multi => NULL.
check('acceso: existe resolver', 'def _negocio_acceso_unico' in _crm)
_rs = _crm.split('def _negocio_acceso_unico')[1].split('\ndef _origenes_motor')[0] if 'def _negocio_acceso_unico' in _crm else ''
check('acceso: resolver con 4 fuentes',
      all(s in _rs for s in ('vendedor_negocios', 'tienda_vendedores', 'admin_id', 'nomina_empleados')))
check('acceso: admin-tipo ve todos', "tipo_tercero'] or '').strip().lower() == 'admin'" in _rs)
check('acceso: regla un solo negocio', 'len(uniq) == 1' in _rs)
check('acceso: endpoints resuelven por mensaje',
      _crm.count("_negocio_acceso_unico(conn, d.get('remitente_id')") == 2)
check('acceso: remitente en SELECTs',
      _crm.count('m.remitente_id AS remitente_id') == 2)
_cx = _crm.split('def _negocio_contexto')[1].split('def _negocio_acceso_unico')[0] if 'def _negocio_contexto' in _crm and 'def _negocio_acceso_unico' in _crm else ''
check('acceso: sesion no vale como fuente', _cx != '' and 'session' not in _cx)

print('RESULTADO:', 'PASS' if not fails else f'FAIL ({len(fails)})')
sys.exit(1 if fails else 0)
