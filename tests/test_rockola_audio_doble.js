const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const src = fs.readFileSync(require('node:path').join(__dirname,'../templates/rockola_reproductor.html'),'utf8');
const ctx = vm.createContext({
  window: {location:{origin:'https://example.test'},_pendingYtVideoId:'abc'}, document:{getElementById:()=>({})},
  ytPlayer1:null, ytPlayer2:null, ytPlayer1Ready:false, ytPlayer2Ready:false,
  activeYtIndex:1, esYouTubeActual:true, transitioning:false, volumenActual:80,
  detenerYtProgresoTimer(){}, actualizarVisibilidadYtWraps(){},
  YT:{PlayerState:{PLAYING:1}, Player:function(id,opts){
    this.events=opts.events;
    this.setVolume=v=>this.volume=v;
    this.stopVideo=()=>this.playing=false;
    this.playVideo=()=>this.playing=true;
    this.loadVideoById=v=>this.video=v;
  }}
});
for(const name of ['crearYtPlayerInstancia','descartarYtTardio','onYtPlayerStateChange','detenerVideoYouTube','iniciarCrossfade']){
  const pos=src.indexOf('function '+name+'(');
  assert.ok(pos>=0);
  vm.runInContext((name==='iniciarCrossfade'?'async ':'')+src.slice(pos,src.indexOf('\n}',pos)+2),ctx);
}
ctx.crearYtPlayerInstancia(1,'abc');
const yt=ctx.ytPlayer1;
ctx.detenerVideoYouTube();
ctx.esYouTubeActual=false;
assert.equal(ctx.window._pendingYtVideoId,null);
yt.playing=true;
yt.events.onReady({target:yt});
assert.equal(yt.playing,false);
yt.playing=true;
yt.events.onStateChange({target:yt,data:1});
assert.equal(yt.playing,false);
assert.equal(yt.volume,0);
ctx.esYouTubeActual=true;
ctx.window._pendingYtVideoId='xyz';
yt.events.onReady({target:yt});
assert.equal(yt.playing,true);
assert.equal(yt.video,'xyz');
ctx.transitioning=true;
ctx.crearYtPlayerInstancia(2,'next');
const next=ctx.ytPlayer2;
next.playing=true;
next.events.onReady({target:next});
next.events.onStateChange({target:next,data:1});
assert.equal(next.playing,true);
assert.equal(next.volume,0);
Object.assign(ctx,{transitioning:false,saltandoCancion:false,cancionActual:'a',currentCola:[{id:'b'},{id:'a'}]});
ctx.iniciarCrossfade(3).then(()=>assert.equal(ctx.transitioning,false));
