// node tests/test_rockola_estado_play.js — sin red ni sonido real.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '../templates/rockola_reproductor.html'),'utf8');
const elements = {};
const el = id => elements[id] ||= {dataset:{}, setAttribute(k,v){this[k]=v;}};
let time = 100, calls = 0, skips = 0;
const ctx = vm.createContext({
  document:{getElementById:el}, Date:{now:()=>time}, console,
  clearInterval(){},setInterval(){return 1;},setTimeout(){},clearTimeout(){},
  currentCola:[{id:'a'}], cancionActual:'a', cancionActualObjeto:{id:'a'},
  player:{paused:true,dataset:{rockolaItemId:'a'},src:'local',pause(){this.paused=true;}},
  reproduciendo:false, esYouTubeActual:false, transitioning:false, saltandoCancion:false,
  audioCtx:null, nombreEl:{}, estadoEl:{}, ytWatchdogTimer:null, playPendiente:false,
  detenerVideoYouTube(){},setVinylSpinning(){},saltarActual(id){assert.equal(id,'a'); skips++;},
  intentarReproducir(){calls++;ctx.indicarPlay('cargando');}
});
vm.runInContext(source.slice(source.indexOf('let intentoPlay ='),source.indexOf('let reintentosSola =')),ctx);
const main=el('btn-play-pause-ctrl'), fsBtn=el('fs-btn-play');
async function run(){
  ctx.indicarPlay('cargando');
  assert.ok(main.disabled && fsBtn.disabled);
  time+=9000;
  ctx.indicarPlay('cargando');
  ctx.refrescarPlay();
  assert.match(el('estado-play').textContent,/21 s/);
  assert.equal(el('tv-estado-play').textContent,el('fs-estado-play').textContent);
  await ctx.togglePlayPause();
  assert.equal(calls,0);
  time+=21000;
  ctx.refrescarPlay();
  assert.equal(skips,0);
  assert.equal(main.title,'Reintentar');
  await ctx.togglePlayPause('srv');
  assert.equal(calls,0);
  await ctx.togglePlayPause();
  await ctx.togglePlayPause();
  assert.equal(calls,1);
  ctx.actualizarPlayPauseBtn(true);
  time+=35000;
  ctx.refrescarPlay();
  assert.equal(main.title,'Pausar');
  ctx.player.paused=false;
  ctx.player.readyState=1;
  ctx.eventoAudioPlay({type:'waiting',target:ctx.player});
  assert.equal(main.disabled,true);
  ctx.eventoAudioPlay({type:'playing',target:ctx.player});
  assert.equal(main.disabled,false);
  ctx.player.pause();
  ctx.player.play=()=>Promise.reject({name:'NotAllowedError'});
  await ctx.togglePlayPause();
  await new Promise(setImmediate);
  assert.equal(main.title,'Activar audio');
  assert.equal(el('tv-play-manual').hidden,false);
  ctx.currentCola.push({id:'b'});
  ctx.indicarPlay('cargando');
  time+=31000;
  ctx.refrescarPlay();
  ctx.refrescarPlay();
  assert.equal(skips,1);
  ctx.indicarPlay('cargando');
  ctx.cancionActual='b';
  time+=31000;
  ctx.refrescarPlay();
  assert.equal(skips,1);
  console.log('OK: carga, doble toque, bloqueo, recuperación, TV, última canción y avance');
}
run().catch(error=>{console.error(error);process.exitCode=1;});
