'use strict';
const $ = id => document.getElementById(id);
let phrase = 'Hej Kropka', kind = 'yes', state, busy = false, poll, lastScore, player;
const pct = x => Math.round(100*x)+'%';
const threshold = () => Number($('threshold').value)/100;
const training = () => state?.job?.percent >= 0 && state.job.percent < 100;
const changed = () => $('phrase').value.trim().replace(/\s+/g,' ') !== phrase;

async function api(name, data={}, body=null) {
  const response = await fetch('/'+name,{method:'POST',headers:{
    'X-Trainer':'local', 'X-Input':encodeURIComponent(JSON.stringify({phrase,...data}))
  },body});
  if(!response.ok) throw Error((await response.json()).error);
  if(name==='play'||name==='export') return response.blob();
  return response.json();
}
function notice(msg='') {
  $('notice').hidden = !msg;
  $('notice').textContent = msg;
  if(msg) $('notice').scrollIntoView({block:'nearest'});
}
function controls(){
  const locked = busy || !state || training();
  $('phrase').disabled = busy || training();
  $('open').disabled = locked;
  $('projectHint').textContent = changed() ? 'Kliknij „Otwórz projekt”, aby utworzyć lub wybrać hasło.' : 'Każde hasło ma własny zestaw nagrań i model.';
  for (const id of ['record','import','yes','no','train','count','synth','test','testFile','export','threshold']){
    $(id).disabled= locked || changed() || (id==='synth'&&!state?.voice) ||
      (['test','testFile','export','threshold'].includes(id)&&!state?.profile);
  }
  document.querySelectorAll('.sample button').forEach(b=>b.disabled=locked||changed());
}
async function task(fn) {
  if(busy) return;
  notice();
  busy=true;
  controls();
  try { await fn(); }
  catch(e) {notice(e.message || 'Nie udało się wykonać operacji.');}
  finally {busy=false;controls();}
}
function metrics(){
  const checks=state?.profile?.validation || [];
  const t=threshold();
  $('value').textContent=pct(t);
  $('marker').style.left=pct(t);
  for(const [key,positive] of [['hits',true],['false',false]]){
    const rows=checks.filter(c=>c.positive===positive);
    $(key).textContent=rows.length ? rows.filter(c=>c.score>=t).length+' / '+rows.length : '—';
  }
  $('score').style.width=pct(lastScore||0);
  $('scoreLabel').textContent=lastScore===undefined?'Wynik próby':(lastScore>=t?'Wykryto hasło':'Brak wybudzenia')+' · '+pct(lastScore);
}
function render(reset=false){
  const p=state.profile, job=state.job;
  clearTimeout(poll);
  $('projects').replaceChildren(...state.projects.map(x=>new Option(x,x)));
  if(reset){
    $('phrase').value=phrase;
    $('threshold').value=Math.round((p?.threshold??.85)*100);
    $('synth').checked=state.voice&&(p?.synthetic??true);
    lastScore=undefined;
  }
  for(const key of ['yes','no']) $(key).setAttribute('aria-pressed',key===kind);
  $('nYes').textContent=state.files.yes.length;
  $('nNo').textContent=state.files.no.length;
  $('tip').textContent=kind==='yes'?'Powiedz „'+phrase+'” raz. Nagraj kilka wersji z różnych odległości.':'Nagraj podobne słowa, rozmowę lub szum. Pomiń całe hasło.';
  $('samples').replaceChildren();
  state.files[kind].forEach((file,i)=>{
    const row=document.createElement('div'), label=document.createElement('span');
    row.className='sample';
    label.textContent=(kind==='yes'?'Hasło':'Inny dźwięk')+' · '+String(i+1).padStart(2,'0');
    row.append(label);
    for(const [action,title] of [['play','Odtwórz'],['remove','Usuń']]){
      const b=document.createElement('button');
      b.textContent=title;
      b.onclick=()=>task(async()=>{
        if(action==='play'){
          stopPlayer();
          player=new Audio(URL.createObjectURL(await api('play',{file})));
          player.onended=stopPlayer;
          await player.play();
        } else if(confirm('Usunąć to nagranie z Maca?')){
          stopPlayer();
          state=await api('remove',{file});
          render();
        }
      });
      row.append(b);
    }
    $('samples').prepend(row);
  });
  $('synthLabel').textContent=state.voice?'Dodaj syntetyczny głos Zosia':'Brak polskiego głosu Zosia. Użyj własnych próbek.';
  $('tag').textContent=training()?'Trening w toku':!p?'Brak modelu':state.changed?'Próbki zmienione':p.synthetic&&!p.validation.some(x=>x.source==='mic')&&!state.files.yes.length?'Model próbny':'Model gotowy';
  $('modelPhrase').textContent=phrase;
  $('modelInfo').textContent=state.changed?'Wyniki i eksport dotyczą poprzedniego treningu. Wytrenuj model ponownie.':p?
    p.variants.toLocaleString('pl-PL')+' wariantów · ONNX · '+(p.synthetic?'z syntezą mowy':'własne próbki'):
    'Dodaj własne nagrania albo zacznij od syntezy mowy. Po treningu zobaczysz tu wyniki.';
  if(p){
    const n=p.validation.filter(x=>x.source==='mic').length;
    $('validation').textContent='Próba poza treningiem · '+n+' własnych nagrań i '+(p.validation.length-n)+' syntetycznych. '+(n?'Sprawdź też nowe nagrania.':'Sprawdź działanie na swoim głosie.');
  }else $('validation').textContent='Wyniki zmienią się po przesunięciu progu.';
  $('job').hidden=!training();
  if(training()){
    $('progress').value=job.percent;
    $('jobLabel').textContent=job.message+' · '+job.percent+'%';
    poll=setTimeout(async()=>{
      try{state=await api('state');render(!training());}
      catch(e){notice(e.message);}
    },900);
  }else if(job.percent===-1&&job.phrase===phrase) notice(job.message);
  metrics();
  controls();
}
function stopPlayer(){
  if(player){player.pause();URL.revokeObjectURL(player.src);player=null;}
}
function draw(data){
  const c=$('wave'), ctx=c.getContext('2d');
  ctx.clearRect(0,0,c.width,c.height);
  for(let i=0;i<96;i++){
    let amplitude=0;
    if(data){
      const from=Math.floor(i*data.length/96), to=Math.floor((i+1)*data.length/96);
      for(let j=from;j<to;j++) amplitude=Math.max(amplitude,Math.abs(data[j]));
    }
    const h=data?Math.min(120,6+amplitude*240):5;
    ctx.fillStyle=data?'#fdd075':'#7baf9c';
    ctx.beginPath();ctx.roundRect(i*10+2,64-h/2,5,h,3);ctx.fill();
  }
}
async function capture(seconds){
  stopPlayer();
  $('micState').textContent='Czekam na mikrofon…';
  let stream, ctx, id;
  try {
    stream=await navigator.mediaDevices.getUserMedia({audio:true});
    ctx=new AudioContext();
    await ctx.resume();
    const src=ctx.createMediaStreamSource(stream), analyser=ctx.createAnalyser();
    src.connect(analyser);
    const meter=new Float32Array(analyser.fftSize);
    const recorder=new MediaRecorder(stream);
    const parts=[];
    const ended=new Promise((resolve,reject)=>{
      recorder.ondataavailable=e=>parts.push(e.data);
      recorder.onstop=resolve;
      recorder.onerror=()=>reject(Error('Błąd mikrofonu.'));
    });
    recorder.start();
    $('micState').textContent='Nagrywam · mów teraz';
    const activeButton=seconds===4?$('test'):$('record');
    const end=performance.now()+seconds*1000;
    id=setInterval(()=>{
      analyser.getFloatTimeDomainData(meter);
      draw(meter);
      activeButton.textContent='Nagrywam · '+Math.ceil(Math.max(0,(end-performance.now())/1000))+' s';
      $('clock').textContent=Math.max(0,(end-performance.now())/1000).toFixed(1)+' s';
    },45);
    setTimeout(()=>{if(recorder.state==='recording')recorder.stop();},seconds*1000);
    await ended;
    return new Blob(parts,{type:recorder.mimeType});
  } catch(e){
    if(e.name==='NotAllowedError')throw Error('Zezwól tej stronie na mikrofon lub dodaj plik dźwiękowy.');
    throw e;
  } finally{
    clearInterval(id);
    $('test').textContent='Testuj głosem · 4 s';
    $('record').innerHTML='<span class="dot"></span> Nagraj próbkę';
    stream?.getTracks().forEach(t=>t.stop());
    if(ctx) await ctx.close();
    $('micState').textContent='Mikrofon wyłączony';
    $('clock').textContent='16 kHz · mono';
  }
}
async function audio(blob,test){
  if(blob.size>16000000)throw Error('Wybierz plik do 16 MB.');
  const decoder=new OfflineAudioContext(1,16000,16000);
  let sound;
  try{sound=await decoder.decodeAudioData(await blob.arrayBuffer());}
  catch{throw Error('Nie udało się odczytać dźwięku. Użyj WAV lub MP3.');}
  if(sound.duration>5.01)throw Error('Wybierz nagranie o długości do 5 sekund.');
  const pcm=new Float32Array(Math.min(80000,sound.length));
  for(let k=0;k<sound.numberOfChannels;k++){
    const ch=sound.getChannelData(k);
    for(let i=0;i<pcm.length;i++)pcm[i]+=ch[i]/sound.numberOfChannels;
  }
  draw(pcm);
  const data=Int16Array.from(pcm,x=>Math.round(Math.min(1,Math.max(-1,x))*32767));
  if(test){
    $('scoreLabel').textContent='Sprawdzam nagranie…';
    lastScore=undefined;
    try{lastScore=(await api('test',{},data)).score;}
    finally{metrics();}
  }else{
    state=await api('record',{kind},data);
    render();
  }
}
$('projectForm').onsubmit=e=>{
  e.preventDefault();
  task(async()=>{
    stopPlayer();
    state=await api('state',{phrase:$('phrase').value});
    phrase=state.phrase;kind='yes';draw();render(true);
  });
};
$('phrase').oninput=controls;
$('threshold').oninput=metrics;
for(const key of ['yes','no']) $(key).onclick=()=>{kind=key;draw();render();};
$('record').onclick=()=>task(async()=>audio(await capture(3),false));
$('test').onclick=()=>task(async()=>audio(await capture(4),true));
for(const [button,input] of [['import','files'],['testFile','testAudio']]){
  $(button).onclick=()=>$(input).click();
  $(input).onchange=()=>task(async()=>{
    const files=[...$(input).files];
    $(input).value='';
    for(const file of files)await audio(file,input==='testAudio');
  });
}
$('train').onclick=()=>task(async()=>{
  if(state.profile&&!confirm('Zastąpić bieżący model w tym projekcie po udanym treningu?'))return;
  state=await api('train',{synthetic:$('synth').checked,count:Number($('count').value)});
  render();
});
$('export').onclick=()=>task(async()=>{
  const link=document.createElement('a');
  link.href=URL.createObjectURL(await api('export',{threshold:threshold()}));
  link.download=phrase.replaceAll(' ','-').toLowerCase()+'.zip';
  link.click();
  setTimeout(()=>URL.revokeObjectURL(link.href),10000);
});
draw();
task(async()=>{state=await api('state');render(true);});
