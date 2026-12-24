// node tests/test_rockola_arranque.js [plantilla anterior para comparar]
// Reloj virtual y reproductores falsos. No requiere red ni reproduce audio.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname,'../templates/rockola_reproductor.html'),'utf8');
function extraer(src,nombre) {
  const ini = src.indexOf('function '+nombre+'(');
  assert.ok(ini>=0,nombre);
  return src.slice(ini,src.indexOf('\n}',ini)+2);
}

function simular(src,pedido,demora,activar=700) {
  let t=0, instancias=0, comienzo=null, cargas=0;
  const eventos=[];
  function programar(ms,fn){eventos.push({ms,fn});}
  const ctx=vm.createContext({
    document:{getElementById:()=>({})}, console, window:{location:{origin:'https://example.test'}},
    ytPlayer1:null,ytPlayer2:null,ytPlayer1Ready:false,ytPlayer2Ready:false,activeYtIndex:1,
    estadoEl:{},esYouTubeActual:false,transitioning:false,volumenActual:60,actualizarVisibilidadYtWraps(){},
    YT:{Player:function(id,opts){
      instancias++;
      this.destroy=()=>{this.muerto=true;};
      this.setVolume=this.stopVideo=this.playVideo=()=>{};
      this.loadVideoById=()=>{
        cargas++;
        programar(t+200,()=>{if(!this.muerto) comienzo=t;});
      };
      programar(t+demora,()=>{if(!this.muerto)opts.events.onReady({target:this});});
    }}
  });
  ctx.window.YT=ctx.YT;
  for(const n of ['getYtPlayerActivo','isYtActivoReady','crearAmbosYtPlayers','crearYtPlayerInstancia','descartarYtTardio','reproducirVideoYouTube'])
    vm.runInContext(extraer(src,n),ctx);
  programar(0,()=>ctx.crearAmbosYtPlayers());
  programar(activar,()=>ctx.crearAmbosYtPlayers());
  programar(pedido,()=>{ctx.esYouTubeActual=true;ctx.reproducirVideoYouTube('demo',{});});
  while(eventos.length) {
    eventos.sort((a,b)=>a.ms-b.ms);
    const e=eventos.shift();t=e.ms;e.fn();
  }
  return {ms:comienzo===null?null:comienzo-pedido,instancias,cargas};
}
const escenarios=[[800,1200],[1100,1200],[1400,1200],[2200,1200],[900,400],[500,800]];
function comparar(src) {
  const intentos=escenarios.map(([pedido,demora])=>simular(src,pedido,demora));
  const tiempos=intentos.map(x=>x.ms).filter(t=>t!==null).sort((a,b)=>a-b);
  const n=tiempos.length;
  console.log({intentos,exitos:n,medianaMs:(tiempos[(n-1)>>1]+tiempos[n>>1])/2});
  return intentos;
}
if(process.argv[2]) comparar(fs.readFileSync(process.argv[2],'utf8'));
const muestra=comparar(source);
assert.ok(muestra.every(x=>x.cargas===1 && x.instancias===2 && x.ms!==null));
assert.equal(muestra[2].ms,200);
assert.equal(muestra[0].ms,600);

let reloj=0,tiempo=0;
const datos={};
const ctx=vm.createContext({
  SALA:'demo',performance:{now:()=>reloj},setInterval(){return 1;},clearInterval(){},
  localStorage:{getItem:k=>datos[k],setItem:(k,v)=>datos[k]=v},
  document:{getElementById:()=>null}, extractYouTubeId:()=> 'demo',
  cancionActual:'a',saltandoCancion:false,reproduciendo:true,esYouTubeActual:true,
  YT:{PlayerState:{PLAYING:1}},getYtPlayerActivo:()=>motor,
  player:{paused:false,seeking:false,dataset:{rockolaItemId:'a'},currentTime:0}
});
const motor={getPlayerState:()=>1,getVideoData:()=>({video_id:'demo'}),getCurrentTime:()=>tiempo};
vm.runInContext(source.slice(source.indexOf('let medicionEnlace ='),source.indexOf('let fasePlay =')),ctx);
const enlace={id:'a',youtube_url:'link-simulado'};
const historial=()=>JSON.parse(datos['rk_arranque_v1:demo']||'[]');
ctx.medirArranque(enlace);
ctx.revisarArranque();
reloj=400;ctx.revisarArranque();
assert.equal(historial().length,0);
tiempo=0.5;reloj=600;ctx.revisarArranque();
ctx.revisarArranque();
assert.deepEqual(historial(),[{resultado:'ok',ms:600}]);
ctx.medirArranque(enlace);
reloj+=30000;ctx.revisarArranque();
assert.equal(historial().at(-1).resultado,'fallo');
ctx.medirArranque(enlace);ctx.cerrarArranque('bloqueo');
assert.equal(historial().at(-1).resultado,'bloqueo');
ctx.medirArranque(enlace);ctx.cancionActual='b';ctx.revisarArranque();
assert.equal(historial().at(-1).resultado,'cancelado');
ctx.cancionActual='a';ctx.esYouTubeActual=false;
ctx.medirArranque(enlace);ctx.revisarArranque();
ctx.player.currentTime=.2;reloj+=200;ctx.revisarArranque();
assert.equal(historial().at(-1).resultado,'ok');
for(let i=0;i<60;i++){ctx.medirArranque(enlace);ctx.cerrarArranque('fallo');}
assert.equal(historial().length,50);
assert.ok(!JSON.stringify(datos).includes('link-simulado'));
console.log('OK: tiempos, espera, bloqueo, cambio de pista, audio nativo y retención');

async function comprobarActivacion() {
  let motores=0;
  let resolver;
  const sala=vm.createContext({iniciarMotorSala(){
    motores++;
    return new Promise(r=>{resolver=r;});
  }});
  vm.runInContext('let activacionSala=null; async '+extraer(source,'activar'),sala);
  const primera=sala.activar(true);
  const tv=sala.activar(true,true);
  assert.equal(motores,1);
  resolver(true);
  await Promise.all([primera,tv]);
  await sala.activar(true,true);
  assert.equal(motores,1);
  console.log('OK: /info y confirmación de TV comparten una sola activación');
}
comprobarActivacion().catch(e=>{console.error(e);process.exitCode=1;});
