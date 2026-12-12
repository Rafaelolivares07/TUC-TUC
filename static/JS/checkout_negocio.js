/* Checkout negocio unico (CN) — mismo flujo para tienda y restaurante.
 * La pagina configura con CN.init({canal, slug, terceroId, esMarketplace,
 * registrarUrl, leerCliente, guardarCliente, toast, onConfirm}) y abre con
 * CN.abrir(subtotal, resumenHTML). Sin Jinja: node --check directo. */
var CN = (function () {
    var cfg = null;
    var st = null;

    function $(id) { return document.getElementById(id); }

    function dinero(v) { return '$' + Number(v || 0).toLocaleString('es-CO'); }

    function fresco() {
        return {entrega: 'domicilio', modo: 'express', lat: null, lon: null,
                cot: null, seq: 0, subtotal: 0, config: null};
    }

    function init(c) {
        cfg = c;
        st = fresco();
        var dr = $('cn-direccion');
        if (dr) dr.addEventListener('change', function () { pintaModoVis(); cotizar(); });
    }

    function tieneUbi() {
        var dr = ($('cn-direccion') || {}).value || '';
        return Boolean((st.lat && st.lon) || dr.trim());
    }

    function pintaModoVis() {
        var fm = $('cn-fila-modo');
        var ver = st.entrega === 'domicilio' && tieneUbi();
        if (fm) { fm.classList.toggle('hidden', !ver); fm.classList.toggle('flex', ver); }
    }

    function toastLocal(msg, esError) {
        if (cfg && typeof cfg.toast === 'function') { cfg.toast(msg, esError); return; }
        var e = $('cn-err');
        if (e) { e.textContent = msg; e.classList.remove('hidden'); }
    }

    function pintaEntrega() {
        var d = $('cn-btn-domicilio'), r = $('cn-btn-recoger');
        if (d) d.className = 'flex-1 py-2 rounded-xl border-2 text-sm font-semibold transition ' + (st.entrega === 'domicilio' ? 'border-accion bg-accion-suave txt-accion' : 'border-gray-200 text-gray-500');
        if (r) r.className = 'flex-1 py-2 rounded-xl border-2 text-sm font-semibold transition ' + (st.entrega === 'recoger' ? 'border-accion bg-accion-suave txt-accion' : 'border-gray-200 text-gray-500');
        var cd = $('cn-campo-dir'), fm = $('cn-fila-modo');
        if (cd) cd.classList.toggle('hidden', st.entrega !== 'domicilio');
        if (fm) fm.classList.toggle('hidden', st.entrega !== 'domicilio');
        pintaModoVis();
    }

    function pintaModo() {
        var bE = $('cn-btn-express'), bR = $('cn-btn-reparto');
        var tE = 'Express', tR = 'Reparto';
        if (st.cot && st.cot.resuelve === 'tuctuc' && st.cot.tuctuc) {
            tE = 'Express ' + dinero(st.cot.tuctuc.express.tarifa);
            tR = 'Reparto ' + dinero(st.cot.tuctuc.reparto.tarifa);
        }
        if (bE) { bE.textContent = tE; bE.className = 'flex-1 py-2 rounded-xl border-2 text-sm font-semibold transition ' + (st.modo === 'express' ? 'border-accion bg-accion-suave txt-accion' : 'border-gray-200 text-gray-500'); }
        if (bR) { bR.textContent = tR; bR.className = 'flex-1 py-2 rounded-xl border-2 text-sm font-semibold transition ' + (st.modo === 'reparto' ? 'border-accion bg-accion-suave txt-accion' : 'border-gray-200 text-gray-500'); }
    }

    function pintar() {
        var txt = $('cn-txt-domi');
        var valor = 0, texto = 'Domicilio por confirmar.';
        if (st.entrega !== 'domicilio') { valor = 0; texto = 'Sin domicilio.'; }
        else if (st.cot && st.cot.resuelve === 'negocio' && st.cot.negocio) {
            valor = Number(st.cot.negocio.valor || 0);
            texto = st.cot.negocio.estado === 'confirmado'
                ? 'Domicilio: ' + dinero(valor)
                : (st.cot.negocio.estado === 'fuera_cobertura'
                    ? 'Tu ubicacion esta fuera de cobertura.'
                    : 'Domicilio por confirmar.');
        } else if (st.cot && st.cot.resuelve === 'tuctuc' && st.cot.tuctuc) {
            var m = st.cot.tuctuc[st.modo] || st.cot.tuctuc.express;
            valor = Number(m.tarifa || 0);
            texto = 'Domicilio Tuc-Tuc (' + (st.modo === 'reparto' ? 'Reparto' : 'Express') + '): ' + dinero(valor);
        } else if (st.cot && st.cot.resuelve === 'no_ofrece') {
            texto = 'Este negocio no ofrece domicilio.';
        } else if (!tieneUbi()) {
            texto = 'Di donde estas: marca tu ubicacion o escribe tu direccion.';
        } else if (!st.cot) {
            texto = 'No se pudo cotizar, revisa tu conexion e intenta de nuevo.';
        }
        pintaModo();
        pintaModoVis();
        if (txt) txt.textContent = texto;
        var msub = $('cn-subtotal');
        if (msub) msub.textContent = dinero(st.subtotal);
        var dlin = $('cn-domi-line');
        if (dlin) dlin.textContent = st.entrega !== 'domicilio' ? '$0' : ((st.cot || {}).resuelve === 'no_ofrece' ? 'no disponible' : (valor > 0 ? dinero(valor) : 'por confirmar'));
        var tot = $('cn-total');
        if (tot) tot.textContent = dinero(st.subtotal + valor);
        return {valor: valor, texto: texto};
    }

    async function cotizar() {
        pintar();
        if (st.entrega !== 'domicilio' || !cfg.terceroId || !tieneUbi()) {
            st.cot = null; pintar(); return;
        }
        var seq = ++st.seq;
        try {
            var r = await fetch('/api/marketplace/cotizar-domicilio', {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({tercero_id: cfg.terceroId, lat: st.lat, lon: st.lon})
            });
            var d = await r.json();
            if (seq !== st.seq || !d.ok) return;
            st.cot = d;
            pintar();
        } catch (e) { /* conserva lo pintado */ }
    }

    async function cargarConfig() {
        if (!cfg.terceroId) return;
        try {
            var r = await fetch('/api/negocio/' + cfg.terceroId + '/config/publica');
            var d = await r.json();
            if (!d.ok) return;
            st.config = d;
            var mods = d.modalidades || ['domicilio', 'recoger'];
            var bD = $('cn-btn-domicilio'), bR = $('cn-btn-recoger');
            if (bD) bD.style.display = mods.includes('domicilio') ? '' : 'none';
            if (bR) bR.style.display = mods.includes('recoger') ? '' : 'none';
            if (mods.length === 1) { st.entrega = mods[0]; pintaEntrega(); }
        } catch (e) {}
    }

    function estado() {
        if (st.entrega !== 'domicilio') return {estado: 'no_aplica'};
        if (st.cot && st.cot.resuelve === 'tuctuc') return {estado: 'confirmado'};
        if (st.cot && st.cot.resuelve === 'no_ofrece') return {estado: 'no_ofrece'};
        if (st.cot && st.cot.resuelve === 'negocio' && st.cot.negocio) return {estado: st.cot.negocio.estado};
        return {estado: 'por_confirmar'};
    }

    function abrir(subtotal, resumenHTML) {
        st.subtotal = Number(subtotal || 0);
        var rs = $('cn-resumen');
        if (rs) { rs.innerHTML = resumenHTML || ''; rs.style.display = resumenHTML ? '' : 'none'; }
        var cli = (cfg.leerCliente && cfg.leerCliente()) || {};
        var saved = {};
        try { saved = JSON.parse(localStorage.getItem('cn_cli_' + cfg.slug) || '{}'); } catch (e) {}
        var n = $('cn-nombre'), t = $('cn-tel'), dr = $('cn-direccion');
        if (n) n.value = cli.nombre || saved.nombre || '';
        if (t) t.value = cli.telefono || saved.telefono || '';
        if (dr) dr.value = cli.direccion || saved.direccion || '';
        var nt = $('cn-notas');
        if (nt) nt.value = '';
        var er = $('cn-err');
        if (er) er.classList.add('hidden');
        st.entrega = 'domicilio'; st.modo = 'express'; st.cot = null;
        pintaEntrega();
        cargarConfig().then(cotizar);
        var m = $('cn-modal');
        if (m) m.classList.remove('hidden');
    }

    function cerrar() {
        var m = $('cn-modal');
        if (m) m.classList.add('hidden');
    }

    function entrega(t) {
        st.entrega = t;
        pintaEntrega();
        cotizar();
    }

    function modo(m) {
        st.modo = m;
        pintar();
    }

    function geo() {
        if (!navigator.geolocation) { toastLocal('GPS no disponible', true); return; }
        toastLocal('Localizando...', false);
        navigator.geolocation.getCurrentPosition(function (pos) {
            st.lat = pos.coords.latitude; st.lon = pos.coords.longitude;
            cotizar();
        }, function () { toastLocal('No se pudo obtener tu ubicacion', true); },
        {enableHighAccuracy: true, timeout: 10000});
    }

    async function enviar() {
        var nombre = ($('cn-nombre').value || '').trim();
        var telefono = ($('cn-tel').value || '').trim();
        var direccion = ($('cn-direccion').value || '').trim();
        var notas = ($('cn-notas').value || '').trim();
        if (!nombre) { toastLocal('Ingresa tu nombre', true); return; }
        var telLimpio = telefono.replace(/\D/g, '');
        if (telLimpio.length < 10) { toastLocal('Celular debe tener al menos 10 digitos', true); return; }
        if (st.entrega === 'domicilio' && !direccion && !(st.lat && st.lon)) { toastLocal('Escribe tu direccion o marca tu ubicacion', true); return; }
        var dom = estado();
        if (dom.estado === 'no_ofrece') { toastLocal('Este negocio no ofrece domicilio', true); return; }
        if (dom.estado === 'fuera_cobertura') { toastLocal('Tu ubicacion esta fuera de cobertura', true); return; }
        var btn = $('cn-btn-enviar');
        if (btn) { btn.disabled = true; btn.textContent = 'Enviando...'; }
        try {
            var r = await fetch(cfg.registrarUrl, {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({nombre: nombre, telefono: telLimpio, direccion: direccion})
            });
            var dc = await r.json();
            if (!dc.ok) { toastLocal(dc.error || 'Error registrando', true); return; }
            var datos = {nombre: nombre, telefono: telLimpio, direccion: direccion, notas: notas,
                         entrega: st.entrega, modo: st.entrega === 'domicilio' ? st.modo : null,
                         clienteId: dc.cliente_id, lat: st.lat, lon: st.lon};
            try { localStorage.setItem('cn_cli_' + cfg.slug, JSON.stringify({nombre: nombre, telefono: telLimpio, direccion: direccion})); } catch (e) {}
            if (cfg.guardarCliente) { try { cfg.guardarCliente(datos); } catch (e) {} }
            await cfg.onConfirm(datos);
        } catch (e) {
            toastLocal('Error de conexion', true);
        } finally {
            if (btn) { btn.disabled = false; btn.textContent = 'Enviar pedido'; }
        }
    }

    return {init: init, abrir: abrir, cerrar: cerrar, entrega: entrega,
            modo: modo, geo: geo, enviar: enviar, estado: estado};
})();
