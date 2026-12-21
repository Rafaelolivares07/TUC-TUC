// node tests/rockola_invitados.js — prueba la cola de solicitudes sin enviar música.
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const html = fs.readFileSync(path.join(__dirname, '../templates/rockola_cliente.html'), 'utf8');
const flujo = html.slice(html.indexOf('const primeraClave'), html.indexOf('async function enviarApodo'));
const storage = new Map();
function abrir(tercero = null) {
  const dialog = {addEventListener(){}, showModal(){this.open=true;}, close(){this.open=false;}};
  const ctx = vm.createContext({
    document: {getElementById: () => dialog},
    localStorage: {getItem:k => storage.get(k), setItem:(k,v) => storage.set(k,v)},
    SALA:'demo', MI_TERCERO:tercero, msgCli(){},
  });
  vm.runInContext(flujo, ctx);
  return {ctx, dialog};
}
async function probar() {
  const {ctx, dialog} = abrir();
  let aceptadas = 0;
  const agregar = () => { aceptadas++; return {ok:true}; };
  await ctx.solicitarTurno('x','Falla', () => ({ok:false}));
  const primera = ctx.solicitarTurno('1','Primera',agregar);
  assert.equal(ctx.solicitarTurno('1','Primera',agregar), primera);
  const segunda = ctx.solicitarTurno('2','Segunda',agregar);
  await primera;
  await new Promise(setImmediate);
  assert.equal(aceptadas,1);
  assert.equal(dialog.open,true);
  ctx.cerrarApodo(false);
  assert.equal((await segunda).cancelado,true);
  const recarga = abrir();
  const reintento = recarga.ctx.solicitarTurno('2','Segunda',agregar);
  await new Promise(setImmediate);
  assert.equal(recarga.dialog.open,true);
  recarga.ctx.MI_TERCERO = 123;
  recarga.ctx.cerrarApodo(true);
  await reintento;
  assert.equal(aceptadas,2);
  const conocido = abrir(123);
  await conocido.ctx.solicitarTurno('3','Tercera',agregar);
  assert.equal(aceptadas,3);
  console.log('OK: fallo, doble toque, pedidos simultáneos, cancelación, recarga y apodo');
}
const timeout = setTimeout(() => {throw Error('Pedido sin respuesta');}, 3000);
probar().finally(() => clearTimeout(timeout)).catch(e => { console.error(e); process.exitCode = 1; });
