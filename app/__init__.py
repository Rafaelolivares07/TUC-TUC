import json
import os
from flask import Flask, redirect, request
from .config import Config
from .db import init_db



def _resolver_static_cloud(path, static_dir, mapa):
    """URL Cloudinary para uploads/ ausentes en local, o None."""
    if not path.startswith('uploads/'):
        return None
    nombre = path[len('uploads/'):]
    if not nombre or '/' in nombre or chr(92) in nombre or nombre in ('.', '..'):
        return None
    if os.path.isfile(os.path.join(static_dir, path)):
        return None
    ent = mapa.get(nombre)
    if isinstance(ent, dict):
        ent = ent.get('url')
    return ent or None


def create_app():
    static_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'static'))
    for lower_dir, upper_dir in [('js', 'JS'), ('css', 'CSS')]:
        l_path = os.path.join(static_dir, lower_dir)
        u_path = os.path.join(static_dir, upper_dir)
        if not os.path.exists(l_path) and os.path.exists(u_path):
            try:
                os.symlink(upper_dir, l_path)
            except Exception:
                pass

    app = Flask(
        __name__,
        template_folder='../templates',
        static_folder='../static',
    )
    app.config.from_object(Config)

    init_db(app)

    from .blueprints.core import bp as core_bp
    from .blueprints.auth import bp as auth_bp
    from .blueprints.restaurantes import bp as restaurantes_bp
    from .blueprints.tiendas import bp as tiendas_bp
    from .blueprints.marketplace import bp as marketplace_bp
    from .blueprints.domotica import bp as domotica_bp
    from .blueprints.crm import bp as crm_bp
    from .blueprints.admin_agent_bp import bp as admin_agent_bp
    from .blueprints.vendedor import bp as vendedor_bp
    from .blueprints.inventarios import bp as inventarios_bp
    from .blueprints.compras import bp as compras_bp
    from .blueprints.contabilidad import bp as contabilidad_bp, ejecutar_programaciones_job
    from .blueprints.tracking import bp as tracking_bp
    from .blueprints.watch import bp as watch_bp
    from .blueprints.pautas import bp as pautas_bp
    from .blueprints.agenda import bp as agenda_bp
    from .blueprints.chat import bp as chat_bp
    from .blueprints.negocios import bp as negocios_bp, init_config_negocio
    from .blueprints.backup import bp as backup_bp
    from .blueprints.rockola import bp as rockola_bp
    from .blueprints.reportes_bp import bp as reportes_bp
    from .blueprints.facturacion_mensual import bp as facturacion_mensual_bp
    from .blueprints.farmacia import bp as farmacia_bp
    from .blueprints.pastillero import bp as pastillero_bp
    from .blueprints.clinico import bp as clinico_bp
    from .blueprints.vial import bp as vial_bp
    from .blueprints.nomina import bp as nomina_bp

    app.register_blueprint(core_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(restaurantes_bp)
    app.register_blueprint(tiendas_bp)
    app.register_blueprint(marketplace_bp)
    app.register_blueprint(domotica_bp)
    app.register_blueprint(crm_bp)
    app.register_blueprint(admin_agent_bp)
    app.register_blueprint(vendedor_bp)
    app.register_blueprint(inventarios_bp)
    app.register_blueprint(compras_bp)
    app.register_blueprint(contabilidad_bp)
    app.register_blueprint(tracking_bp)
    app.register_blueprint(watch_bp)
    app.register_blueprint(pautas_bp)
    app.register_blueprint(agenda_bp)
    app.register_blueprint(chat_bp)
    app.register_blueprint(negocios_bp)
    app.register_blueprint(backup_bp)
    app.register_blueprint(rockola_bp)
    app.register_blueprint(reportes_bp)
    app.register_blueprint(facturacion_mensual_bp)
    app.register_blueprint(farmacia_bp)
    app.register_blueprint(pastillero_bp)
    app.register_blueprint(clinico_bp)
    app.register_blueprint(vial_bp)
    app.register_blueprint(nomina_bp)

    # Crear tabla config_negocio al arrancar (fuera de request handlers)
    try:
        from .db import get_db_connection
        from .dominios_negocio import asegurar_tabla_dominios_negocio
        _conn = get_db_connection()
        init_config_negocio(_conn)
        asegurar_tabla_dominios_negocio(_conn)
        _conn.close()
    except Exception as _e:
        print(f'[negocios] init: {_e}')

    # Sembrar catalogo unico de pantallas (omni + menu + otorgar)
    try:
        from .db import get_db_connection as _gdb_cat
        from .blueprints.core import _asegurar_pantallas_catalogo
        _conn_cat = _gdb_cat()
        try:
            _asegurar_pantallas_catalogo(_conn_cat)
        finally:
            _conn_cat.close()
    except Exception as _e:
        print(f'[pantallas] init: {_e}')
    # Precalentar DDL global en el worker lider (propuesta A 13/11)
    try:
        from .asegurar import precalentar_ddl
        precalentar_ddl()
    except Exception as _e:
        print(f'[precalentar] init: {_e}', flush=True)

    # Inicializar APScheduler para tareas en segundo plano (amortizaciones, domÃƒÂ³tica, crm)
    try:
        from .scheduler import init_scheduler
        init_scheduler(app)
    except Exception as _e:
        print(f'[scheduler] init error: {_e}')


    @app.before_request
    def _reconocer_dispositivo_global():
        from flask import session
        if session.get('usuario_id'):
            return
        dev = request.cookies.get('tuctuc_device', '')
        if len(dev) < 8:
            return
        try:
            from .db import get_db_connection
            conn = get_db_connection()
            row = conn.execute("""
                SELECT d.tercero_id, t.nombre
                FROM terceros_dispositivos d JOIN terceros t ON t.id = d.tercero_id
                WHERE d.dispositivo_id = %s AND d.last_seen >= NOW() - INTERVAL '90 days'
                LIMIT 1
            """, (dev,)).fetchone()
            if row:
                conn.execute("UPDATE terceros_dispositivos SET last_seen = NOW() WHERE dispositivo_id = %s", (dev,))
                conn.commit()
                session['usuario_id'] = row['tercero_id']
                session['chat_tercero_id'] = row['tercero_id']
                session['nombre'] = row['nombre'] or ''
                if not session.get('rol'):
                    session['rol'] = 'Vendedor'
                session['dispositivo_id'] = dev
                session.permanent = True
            conn.close()
        except Exception:
            try: conn.close()
            except: pass

    @app.before_request
    def _cliente_subdominio():
        host_limpio = (request.host or '').split(':')[0].strip().lower().rstrip('.')
        if host_limpio == 'rockola.tuc-tuc.co':
            from .blueprints.rockola import entrada, sync, cliente_sala, reproductor_sala, control_sala, pwa_manifest, pwa_sw

            if (request.path.startswith('/api/') or request.path.startswith('/static/') or
                    request.path.startswith('/chat') or request.path.startswith('/login') or
                    request.path.startswith('/admin/login') or request.path == '/sw.js'):
                return
            if request.path in ('/manifest.json', '/rockola/pwa/manifest.json', '/pwa/manifest.json'):
                return pwa_manifest()
            if request.path in ('/sw.js', '/rockola/pwa/sw.js', '/pwa/sw.js'):
                return pwa_sw()
            partes = [p for p in request.path.strip('/').split('/') if p]
            if not partes:
                return entrada()

            RUTAS_FIJAS_ROCKOLA = {
                'verificar-telefono', 'identificar', 'actualizar-perfil', 'salas',
                'pwa', 'compartir', 'catalogo', 'admin', 'chat', 'chat2',
                'buscar-terceros', 'registro-rapido', 'c', 'peticiones', 'api',
                'listas', 'apodo', 'yt-duracion', 'yt-resolver', 'cliente', 'reproductor'
            }

            if partes[0] == 'c' and len(partes) >= 2:
                from .blueprints.rockola import (
                    escuchar_cancion_compartida, audio_cancion_compartida,
                    peticion_cancion_compartida, estado_peticion_compartida,
                    sugerencias_canciones_compartidas
                )
                if len(partes) >= 3:
                    if partes[2] == 'audio':
                        return audio_cancion_compartida(partes[1])
                    if partes[2] == 'pedir':
                        return peticion_cancion_compartida(partes[1])
                    if partes[2] == 'estado-peticion':
                        return estado_peticion_compartida(partes[1])
                    if partes[2] == 'sugerencias':
                        return sugerencias_canciones_compartidas(partes[1])
                return escuchar_cancion_compartida(partes[1])
            if partes[0] == 'buscar-terceros':
                from .blueprints.rockola import buscar_terceros_rockola
                return buscar_terceros_rockola()
            if partes[0] == 'registro-rapido':
                from .blueprints.rockola import registro_rapido_rockola
                return registro_rapido_rockola()
            if partes[0] == 'peticiones' and len(partes) >= 2:
                from .blueprints.rockola import listar_peticiones_dj
                return listar_peticiones_dj(partes[1])

            if partes[0] == 'rockola':
                if len(partes) == 1:
                    return entrada()
                if len(partes) >= 2 and partes[1] in RUTAS_FIJAS_ROCKOLA:
                    return
                if len(partes) == 2:
                    return cliente_sala(partes[1])
                return

            if partes[0] in ('emisora', 'sync') and len(partes) >= 2:
                return sync(partes[1])
            if partes[0] == 'cliente' and len(partes) >= 2:
                return cliente_sala(partes[1])
            if partes[0] == 'reproductor' and len(partes) >= 2:
                return reproductor_sala(partes[1])
            if partes[0] == 'control' and len(partes) >= 2:
                return control_sala(partes[1])
            if partes[0] in RUTAS_FIJAS_ROCKOLA:
                return

            return entrada()

        if host_limpio == 'desk.tuc-tuc.co':
            from flask import abort, redirect, render_template, session
            if (request.path.startswith('/api/') or request.path.startswith('/static/') or
                    request.path.startswith('/chat') or request.path.startswith('/login') or
                    request.path.startswith('/entrar') or request.path.startswith('/admin/login') or
                    request.path == '/sw.js'):
                return
            if request.path == '/inicio':
                return redirect('/portal')
            if request.path in ('/', '/portal'):
                if 'usuario_id' not in session and 'rol' not in session:
                    return redirect('/entrar')
                if session.get('rol') == 'ClienteVFP':
                    abort(403)
                from flask import make_response
                from .blueprints.core import _pantallas_de_sesion, _url_pantalla, _agrupar_por_modulo
                from .db import get_db_connection
                _conn = get_db_connection()
                try:
                    _pants, _slug, _nid = _pantallas_de_sesion(_conn, session)
                finally:
                    try:
                        _conn.close()
                    except Exception:
                        pass
                for _d in _pants:
                    _d['resolved_url'] = _url_pantalla(_d, _nid, _slug)
                _secs = _agrupar_por_modulo(_pants)
                resp = make_response(render_template('portal.html', nombre=session.get('nombre', ''),
                                                     pantallas_autorizadas=_pants,
                                                     menu_secciones=_secs))
                resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
                resp.headers['Pragma'] = 'no-cache'
                resp.headers['Expires'] = '0'
                return resp
            return

        if host_limpio == 'equipo.tuc-tuc.co':
            from flask import redirect
            if request.path == '/manifest.json':
                from .blueprints.vial import equipo_pwa_manifest
                return equipo_pwa_manifest()
            if request.path == '/sw.js':
                from .blueprints.vial import equipo_pwa_sw
                return equipo_pwa_sw()
            if request.path == '/':
                return redirect('/r/pos')
            return

        from .dominios_negocio import resolver_negocio_por_host

        negocio_host = resolver_negocio_por_host(request.host)
        if not negocio_host:
            return
        slug = negocio_host['slug']
        tipo_negocio = negocio_host.get('tipo_negocio')
        from .blueprints.restaurantes import (
            restaurante_publico, restaurante_mesero, restaurante_cocina,
            mi_restaurante, restaurante_cliente, cobrar_mesa_page
        )
        from .blueprints.tiendas import tienda_publica, mi_tienda, tienda_caja, solar_proyecto_publico_desde_slugs
        from .db import get_db_connection

        # Detectar tipo de negocio una sola vez
        try:
            conn = get_db_connection()
            if tipo_negocio:
                es_tienda = tipo_negocio == 'tienda'
            else:
                es_tienda = conn.execute(
                    "SELECT 1 FROM tiendas WHERE slug = %s LIMIT 1", (slug,)
                ).fetchone()
            conn.close()
        except Exception:
            es_tienda = None

        # No interceptar llamadas API ni estÃƒÂ¡ticos ni chat Ã¢â‚¬â€ dejar que Flask las enrute normal
        if (request.path.startswith('/api/') or request.path.startswith('/static/') or
                request.path.startswith('/chat') or request.path.startswith('/pagar/') or
                request.path.startswith('/proyecto/') or request.path.startswith('/solar/proyecto/') or
                request.path.startswith('/kardex') or request.path.startswith('/entradas') or
                request.path.startswith('/auditor-documentos') or
                request.path.startswith('/produccion') or request.path.startswith('/ventas-costos') or request.path.startswith('/ventas-clientes') or
                request.path.startswith('/catalogo-productos') or request.path.startswith('/entrar') or
                request.path.startswith('/login') or request.path.startswith('/logout') or
                request.path.startswith('/admin/') or
                request.path.startswith('/admin/login')):
            return

        if es_tienda:
            _MAP_TIENDA = {
                '/admin': mi_tienda,
                '/caja':  tienda_caja,
            }
            fn = _MAP_TIENDA.get(request.path)
            if fn:
                return fn(slug)
            partes = [p for p in request.path.strip('/').split('/') if p]
            if len(partes) >= 2:
                respuesta_proyecto = solar_proyecto_publico_desde_slugs(slug, partes[0], '/'.join(partes[1:]))
                if respuesta_proyecto is not None:
                    return respuesta_proyecto
            return tienda_publica(slug)
        else:
            _MAP_REST = {
                '/mesero': restaurante_mesero,
                '/cocina': restaurante_cocina,
                '/admin':  mi_restaurante,
            }
            fn = _MAP_REST.get(request.path)
            if fn:
                return fn(slug)
            if request.path.startswith('/mesa/'):
                mesa_nombre = request.path[len('/mesa/'):]
                if mesa_nombre:
                    return restaurante_cliente(slug, mesa_nombre)
            if request.path.startswith('/cobrar-mesa/'):
                mesa_id = request.path[len('/cobrar-mesa/'):]
                if mesa_id:
                    return cobrar_mesa_page(slug, mesa_id)
            return restaurante_publico(slug)

    @app.route('/sw.js')
    def serv_root_sw():
        from flask import send_from_directory
        resp = send_from_directory(os.path.join(app.root_path, '..', 'static'), 'sw.js', mimetype='application/javascript')
        resp.headers['Service-Worker-Allowed'] = '/'
        resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
        return resp

    @app.after_request
    def add_no_cache_headers(response):
        if request.path in ('/sw.js', '/static/sw.js'):
            response.headers['Service-Worker-Allowed'] = '/'
        if not request.path.startswith('/static/'):
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        return response

    @app.context_processor
    def inject_global_vars():
        return dict(
            APP_VERSION="v2.4.2"
        )

    # Static uploads -> Cloudinary cuando el local ya no existe (fase 2 disco)
    _orig_static = app.view_functions.get('static')
    try:
        with open(os.path.join(os.path.dirname(__file__), 'uploads_cloud_map.json'), encoding='utf-8') as _f:
            _mapa_cloud = json.load(_f)
    except Exception:
        _mapa_cloud = {}
    if _orig_static is not None and _mapa_cloud:
        def _static_con_cloud(filename):
            _url = _resolver_static_cloud(filename, static_dir, _mapa_cloud)
            if _url:
                _r = redirect(_url, 301)
                _r.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
                return _r
            return _orig_static(filename=filename)
        app.view_functions['static'] = _static_con_cloud

    return app
