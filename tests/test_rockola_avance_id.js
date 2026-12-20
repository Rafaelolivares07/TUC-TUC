// Regression: el reloj de la pista anterior no se atribuye a una solicitud nueva.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const text = fs.readFileSync(path.join(__dirname, '../templates/rockola_reproductor.html'), 'utf8');
function extract(name) {
  const i = text.indexOf('function ' + name + '(');
  assert(i >= 0);
  return text.slice(i, text.indexOf('\n}\n', i) + 2);
}
const sent = [];
const ctx = vm.createContext({
  SALA: 'silver', cancionActual: 'youtube', esYouTubeActual: true,
  currentCola: [{id: 'youtube', youtube_url: 'https://example.test/abc'}],
  ultimaSeleccionBuscador: {queueId: 'youtube', id: 'url', nombre: 'Inocente', tipo: 'youtube'},
  player: { duration: 445, currentTime: 276, dataset: {rockolaItemId: 'anterior'} },
  maxTiempoActual: 276, ultimoIdVisto: 'anterior',
  extractYouTubeId: () => 'abc',
  getYtPlayerActivo: () => ({ getVideoData: () => ({video_id: 'abc'}), getDuration: () => 190, getCurrentTime: () => 12 }),
  fetch: (url, opts) => {sent.push(JSON.parse(opts.body)); return Promise.resolve({});},
});
vm.runInContext(extract('reportarValidacion'), ctx);
ctx.reportarValidacion('skip', 'anterior');
assert.equal(sent.length, 0);
ctx.reportarValidacion('skip', 'youtube');
assert.equal(sent.length, 1);
assert.equal(sent[0].sonados_seg, 12);
assert.equal(sent[0].duracion_seg, 190);
ctx.ultimaSeleccionBuscador = {queueId:'youtube',id:'url',tipo:'youtube'};
ctx.esYouTubeActual = false;
ctx.reportarValidacion('skip', 'youtube');
assert.equal(sent[1].sonados_seg, 0);
assert.equal(sent[1].duracion_seg, 0);
assert.equal(sent[1].sonando_id, 'youtube');
console.log('OK: selección exacta y reloj de audio independiente');

async function comprobarSaltos() {
  const requests = [];
  let resolveFetch;
  const context = vm.createContext({
    SALA:'silver', ADMIN_KEY:'test', navigator:{onLine:true}, cancionActual:'youtube',
    currentCola:[{id:'youtube'}, {id:'pedro-navaja'}],
    saltandoCancion:false, revisionCola:0, reproduciendo:true, playPendiente:false,
    esYouTubeActual:false, modoRepetirCancion:false, fallosPlay:0,
    player:{dataset:{rockolaItemId:'youtube'},pause(){},removeAttribute(){}},
    vizAnimFrame:null, estadoEl:{}, reportarValidacion(){}, cancelarCrossfadeActivo(){},
    actualizarPlayPauseBtn(){}, setVinylSpinning(){}, dibujarIdle(){},
    verificarCola(){}, console,
    fetch:(url,opts)=>{requests.push(JSON.parse(opts.body));return new Promise(resolve=>{resolveFetch=resolve;});},
  });
  vm.runInContext('async ' + extract('saltarActual'), context);
  const first = context.saltarActual('youtube');
  await context.saltarActual('youtube');
  await context.saltarActual('pedro-navaja');
  assert.equal(requests.length,1);
  resolveFetch({ok:true,json:async()=>({ok:true,avanzado:false})});
  await first;
  assert.equal(context.cancionActual,'youtube');
  assert.equal(context.reproduciendo,true);
  context.cancionActual='pedro-navaja';
  await context.saltarActual('youtube');
  assert.equal(requests.length,1);
  const next = context.saltarActual('pedro-navaja');
  resolveFetch({ok:true,json:async()=>({ok:true,avanzado:true})});
  await next;
  assert.equal(context.cancionActual,null);
  assert.equal(requests.length,2);
  console.log('OK: cliente ignora salto duplicado, atraso y rechazo del servidor');
}
comprobarSaltos().catch(err=>{console.error(err);process.exitCode=1;});
