/* Display the saved service region and allow the user to choose another. */
(() => {
  const ids=['openBinding','bindingDialog','closeBinding','bindingRegion','bindingStatus','regionCn','regionGlobal','regionCnCard','regionGlobalCard','regionMessage','bindingRegionChip','startupWake','liveVoiceSwitch','liveVoiceLabel','liveVoiceState','liveMotionSwitch','liveMotionLabel','liveMotionState','liveMotionHint','regionLive','regionLiveCard','liveCardHint','liveCardDetail'];
  const el=Object.fromEntries(ids.map(id=>[id,document.getElementById(id)]));
  if(Object.values(el).some(value=>!value))return;
  const t=(key,values)=>window.DuckI18n.t(key,values);
  let snapshot=null,config=null,failed=false,request=null,generation=0,timer=null;
  let selected=null,saving=false,message='';
  let liveSaveFailed=false;
  let hasOpenedBinding=false,cameraAvailable=false;
  const changed=value=>!!config&&(value==='live'?snapshot?.provider!=='openai-live':
    ['cn','global'].includes(value)&&(snapshot?.provider==='openai-live'||config.custom_endpoint||config.cloud_region!==value));
  function render(){
    const live=snapshot?.provider==='openai-live';
    el.bindingDialog.dataset.live=String(live);
    el.liveMotionHint.hidden=!live;
    const zh=window.DuckI18n.language==='zh';
    const settings=snapshot?.live;
    const intro=document.getElementById('bindingIntro');
    if(intro)intro.textContent=zh?'选择语音服务。切换时将结束当前对话。':'Choose a voice service. Switching ends the current conversation.';
    el.bindingDialog.dataset.voice=String(typeof snapshot?.enabled==='boolean');
    el.liveCardHint.textContent=live?(settings?.wake_phrase?(zh?'唤醒词 · ':'Wake word · ')+settings.wake_phrase:(zh?'手动':'Manual')):(zh?'多语言语音':'Multilingual voice');
    el.liveCardDetail.textContent=live?'GPT-Live 1.2 · '+(settings?.language||'').toUpperCase():(zh?'使用已保存的密钥':'Uses the key saved on Duck');
    el.regionLive.checked=live;
    el.regionLive.disabled=saving||!config||failed;
    el.regionLiveCard.dataset.selected=String(live);
    el.regionLiveCard.dataset.current=String(live);
    el.liveVoiceLabel.textContent=zh?'语音交互':'Voice interaction';
    const off=snapshot?.enabled===false&&snapshot.state==='disabled'&&!snapshot.cloud_connected;
    const pending=saving||(!off&&snapshot?.enabled===false)||snapshot?.enabled===true&&snapshot.state==='disabled';
    const unknown=failed||typeof snapshot?.enabled!=='boolean';
    const offLabel=zh?'关闭':'Off';
    el.liveVoiceState.textContent=unknown?'—':pending?(zh?'更新中…':'Updating…'):off?offLabel:(zh?'开启':'On');
    el.liveVoiceSwitch.disabled=unknown||pending;
    el.liveVoiceSwitch.setAttribute('aria-checked',String(!off));
    el.liveVoiceSwitch.setAttribute('aria-busy',String(pending));
    if(live){
      el.bindingRegion.textContent='GPT-Live';
      el.bindingStatus.textContent=unknown?'—':off?offLabel:snapshot.cloud_connected?(zh?'已连接':'Connected'):snapshot.audio_ready?(zh?'就绪':'Ready'):(zh?'等待音频':'Waiting for audio');
      el.bindingStatus.dataset.state=!off&&!unknown&&snapshot.audio_ready?'online':'pending';
      for(const [input,card] of [[el.regionCn,el.regionCnCard],[el.regionGlobal,el.regionGlobalCard]]){
        input.checked=false;input.disabled=saving||!config||failed;
        card.dataset.selected='false';card.dataset.current='false';
      }
      const language=(settings?.active_language||settings?.language)?.toUpperCase()||'—';
      const wake=settings?.wake_phrase||(zh?'手动':'Manual');
      const armed=settings?.motion_enabled===true;
      el.liveMotionLabel.textContent=zh?'语音动作':'Voice movement';
      el.liveMotionSwitch.disabled=unknown||pending||off||(!armed&&snapshot.state!=='idle');
      el.liveMotionState.textContent=unknown?'—':armed?(zh?'开启':'On'):offLabel;
      el.liveMotionSwitch.setAttribute('aria-checked',String(armed));
      const example=language==='PL'||language==='AUTO'?'Możesz wstać?':'Please stand up';
      el.liveMotionHint.textContent=armed?
        (zh?'保持周围空旷。不必说名字。说 “'+example+'”。关闭语音不会卸力。':'Keep the floor clear. No name needed. Try “'+example+'” Turning voice off leaves balance active.'):
        (zh?'在待机时开启。附近的人可发出动作指令。':'Enable while idle on a clear, level floor. Anyone nearby can trigger movement. Resets when voice turns off.');
      el.bindingRegionChip.textContent=unknown?'—':off?offLabel:language;
      el.openBinding.title='GPT-Live · '+el.bindingRegionChip.textContent;
      el.openBinding.setAttribute('aria-label',el.openBinding.title);

      el.regionMessage.textContent=saving&&message==='bindingApplying'?t('bindingApplying'):unknown?t('bindingUnavailable'):
        (liveSaveFailed||message==='bindingSwitchFailed')?(zh?'无法确认更改。请检查当前状态并重试。':'Change unconfirmed. Check the switch and try again.'):
        [off?(zh?'语音已关闭':'Voice and wake listening are off'):wake,snapshot.cloud_connected?
          (zh?'正在向 OpenAI 发送音频':'Streaming to OpenAI'):(zh?'未发送音频':'No audio upload'),
          off?null:settings?.last_error].filter(Boolean).join(' · ');
      return;
    }
    el.bindingRegion.textContent=!config?t('bindingRegionUnknown'):config.custom_endpoint?t('bindingCustom'):config.cloud_region==='cn'?t('bindingCn'):config.cloud_region==='global'?t('bindingGlobal'):t('bindingNotConfigured');
    el.bindingRegionChip.textContent=t(!config?'bindingChipNone':config.custom_endpoint?'bindingChipCustom':config.cloud_region==='cn'?'bindingChipCn':config.cloud_region==='global'?'bindingChipGlobal':'bindingChipNone');
    el.openBinding.setAttribute('aria-label',t('bindingEntryCurrent',{region:el.bindingRegion.textContent}));
    el.openBinding.title=t('bindingEntryCurrent',{region:el.bindingRegion.textContent});
    const setup=snapshot?.onboarding||{},actual=snapshot?.session_cloud_region??setup.cloud_region;
    const matches=!!config&&(config.custom_endpoint||actual===config.cloud_region);
    const bound=setup.cloud_region===config?.cloud_region?(setup.bound===undefined?snapshot?.bound:setup.bound):null;
    let state='pending',key='bindingChecking';
    if(failed){state='unavailable';key='bindingUnavailable';}
    else if(setup.state==='awaiting_network'){key='bindingWaitingNetwork';}
    else if(config?.configured&&snapshot?.cloud_connected===true&&matches){state='online';key='bindingOnline';}
    else if(bound===true){state='bound';key=setup.cached?'bindingCached':'bindingBound';}
    else if(bound===false){state='unbound';key='bindingUnbound';}
    else if(!config?.configured&&setup.cloud_error){key='bindingRetrying';}
    el.bindingStatus.textContent=t(key);el.bindingStatus.dataset.state=state;
    for(const [value,input,card] of [['cn',el.regionCn,el.regionCnCard],['global',el.regionGlobal,el.regionGlobalCard]]){
      input.checked=selected===value;input.disabled=saving||!config;
      card.dataset.selected=String(selected===value);card.dataset.current=String(config?.cloud_region===value&&!config.custom_endpoint);
    }
    el.regionMessage.textContent=t(message||(!config?'bindingChecking':!config.configured||config.custom_endpoint?'bindingSelect':'bindingSame'));
    if(liveSaveFailed)el.regionMessage.textContent=zh?'无法确认更改。':'Change unconfirmed. Check the current setting.';
    if(off){el.bindingStatus.textContent=offLabel;el.bindingStatus.dataset.state='pending';}
    const phrase=config?.wake_phrase;
    el.startupWake.textContent=phrase?t('startupWakeSelected',{phrase}):t('startupWake');
  }
  async function jsonResponse(response){
    if(!response.ok)throw Error('Region service unavailable');
    const value=await response.json();
    if(!value||typeof value!=='object'||Array.isArray(value))throw Error('Invalid region status');
    return value;
  }
  async function refresh(){
    if(!el.bindingDialog.open||saving)return;
    request?.abort();const current=++generation,controller=new AbortController();request=controller;
    const timeout=setTimeout(()=>controller.abort(),6000);
    try{
      const [voice,region]=await Promise.all(['/api/voice/status','/api/voice/region'].map(path=>fetch(path,{cache:'no-store',signal:controller.signal}).then(jsonResponse)));
      if(current!==generation||!el.bindingDialog.open)return;
      snapshot=voice;config=region;failed=false;
      selected=config.custom_endpoint?null:config.cloud_region;
      if(message==='bindingApplied'&&snapshot.cloud_connected===true&&snapshot.session_cloud_region===config.cloud_region)message='';
      render();
    }catch(error){
      if(current===generation&&el.bindingDialog.open){if(snapshot?.provider!=='openai-live')snapshot=null;failed=true;render();}
    }finally{clearTimeout(timeout);if(current===generation)request=null;}
  }
  async function toggleLive(motion=false){
    const button=motion?el.liveMotionSwitch:el.liveVoiceSwitch;
    if((motion&&snapshot?.provider!=='openai-live')||saving||button.disabled)return;
    const enabled=motion?!snapshot.live.motion_enabled:!snapshot.enabled;
    if(motion&&enabled&&window.DuckRemoteNotice?.allow()===false)return;
    const path=motion?'/api/voice/live/motion':'/api/voice/live/enabled';
    request?.abort();++generation;saving=true;liveSaveFailed=false;render();
    const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),6000);
    try{
      const saved=await jsonResponse(await fetch(path,{
        method:'POST',headers:{'Content-Type':'application/json','X-Device-Test':'1'},
        body:JSON.stringify({enabled}),signal:controller.signal
      }));
      if(saved.enabled!==enabled)throw Error('Voice setting not saved');
      if(motion)snapshot.live.motion_enabled=enabled;
      else snapshot={...snapshot,enabled};
    }catch(error){liveSaveFailed=true;}
    finally{
      clearTimeout(timeout);saving=false;render();
      if(el.bindingDialog.open)await refresh();else await headerRegion();
    }
  }
  el.liveVoiceSwitch.addEventListener('click',()=>toggleLive());
  el.liveMotionSwitch.addEventListener('click',()=>toggleLive(true));
  async function select(value){
    if(saving||failed||!changed(value)){render();return;}
    const provider=value==='live'||snapshot?.provider==='openai-live';
    liveSaveFailed=false;selected=value;request?.abort();++generation;saving=true;message='bindingApplying';render();
    const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),10000);
    try{
      config=await jsonResponse(await fetch(provider?'/api/voice/provider':'/api/voice/region',{method:'POST',headers:{'Content-Type':'application/json','X-Device-Test':'1'},body:JSON.stringify(provider?{provider:value}:{cloud_region:value}),signal:controller.signal}));
      if(provider){
        for(let n=0;n<18;n++){
          await new Promise(resolve=>setTimeout(resolve,440));
          const voice=await fetch('/api/voice/status',{cache:'no-store',signal:controller.signal}).then(jsonResponse).catch(()=>null);
          if(voice?.provider===(value==='live'?'openai-live':'xgo')){snapshot=voice;break;}
        }
        if(snapshot?.provider!==(value==='live'?'openai-live':'xgo'))throw Error('Provider still starting');
      }else snapshot=null;
      selected=config.cloud_region;failed=false;liveSaveFailed=false;message=config.changed?'bindingApplied':'bindingSame';
    }catch(error){selected=config.custom_endpoint?null:config.cloud_region;message='bindingSwitchFailed';}
    finally{clearTimeout(timeout);saving=false;render();refresh();}
  }
  for(const [input,value] of [[el.regionCn,'cn'],[el.regionGlobal,'global'],[el.regionLive,'live']])input.addEventListener('change',()=>select(value));
  function openBinding(){
    if(!el.bindingDialog.open){if(!saving){message='';liveSaveFailed=false;}el.bindingDialog.showModal();}
    hasOpenedBinding=true;
    render();refresh();if(!timer)timer=setInterval(refresh,3000);
  }
  el.openBinding.addEventListener('click',openBinding);
  el.closeBinding.addEventListener('click',()=>el.bindingDialog.close());
  el.bindingDialog.addEventListener('close',()=>{++generation;request?.abort();request=null;clearInterval(timer);timer=null;});
  async function headerRegion(){
    if(el.bindingDialog.open||saving)return;
    const current=++generation;
    try{
      const [value,voice]=await Promise.all(['/api/voice/region','/api/voice/status'].map(
        path=>fetch(path,{cache:'no-store'}).then(jsonResponse)));
      if(current!==generation||saving)return;
      snapshot=voice;config=value;failed=false;selected=config.custom_endpoint?null:config.cloud_region;
      if(voice.provider!=='openai-live'&&!hasOpenedBinding&&!document.hidden&&cameraAvailable&&config.configured===false)openBinding();
      else render();
    }catch(error){if(current===generation)render();}
  }
  function updateCameraAvailability(available){
    if(cameraAvailable===available)return;
    cameraAvailable=available;
    if(cameraAvailable&&!hasOpenedBinding&&!document.hidden)void headerRegion();
  }
  window.DuckBinding={updateCameraAvailability};
  window.addEventListener('duck-languagechange',render);
  window.addEventListener('focus',()=>el.bindingDialog.open?refresh():headerRegion());
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)(el.bindingDialog.open?refresh:headerRegion)();});
  headerRegion();
})();
