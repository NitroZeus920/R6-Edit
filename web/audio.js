"use strict";
(() => {
  let recordings=[], infoRequest=0;
  for (const input of document.querySelectorAll('#audio input[data-a], #audio input[data-volume], #duckVoice, #duckShots')) {
    const key='audio_'+(input.dataset.a||input.dataset.volume||input.id)+(input.type==='range'?'_volume':'');
    if(input.type==='range')input.value=store.get(key,1); else input.checked=store.get(key,input.checked);
    const update=()=>{
      store.set(key,input.type==='range'?+input.value:input.checked);
      if(input.type==='range')input.parentElement.querySelector('output').textContent=Math.round(+input.value*100)+'%';
    };
    input.addEventListener('input',update);update();
  }
  async function available() {
    const serial=++infoRequest;
    const source=recordings.find(r=>r.id===$('audioSource').value); if(!source)return;
    $('audioStart').max=Math.max(0,source.duration-.5);
    $('audioStart').value=Math.max(0,Math.round((source.highlight-4)*10)/10);
    $('audioAvailable').textContent='Checking actual audio streams…';
    try{
      const info=await api('/api/audio/info',{clip_id:source.id});if(serial!==infoRequest)return;
      $('audioAvailable').textContent=info.tracks.map(t=>`${t.title||'Unnamed'} → ${t.role} (audio ${t.audio_index}, stream ${t.stream_index})`).join(' · ')+' '+info.warnings.join(' ');
    }catch(e){if(serial===infoRequest)$('audioAvailable').textContent=e.message;}
  }
  $('audioPreviewPanel').addEventListener('toggle',async()=>{
    if(!$('audioPreviewPanel').open||recordings.length)return;
    try{
      recordings=await api('/api/audio/sources');
      for(const source of recordings)$('audioSource').append(el('option',{value:source.id},source.name));
      await available();
    }catch(e){$('audioAvailable').textContent=e.message;}
  });
  $('audioSource').onchange=available;
  async function preview(montage){
    const button=$(montage?'audioMontageBtn':'audioPreviewBtn');button.disabled=true;
    $('audioPreviewStatus').textContent='Rendering local audio…';
    try{
      const body={...options('final'),clip_id:$('audioSource').value,start:+$('audioStart').value,
                  seconds:8,speed:$('audioSpeed').value,solo:$('audioSolo').value};
      const result=await api(montage?'/api/audio/montage':'/api/audio/preview',body);
      $('audioPlayer').src='/media/'+encodeURIComponent(result.file);$('audioPlayer').classList.remove('hidden');
      const routing=result.audio.routing||[];
      const phrases=routing.flatMap(r=>Object.values(r.routing.voices||{}).flat());
      $('audioPreviewStatus').textContent=`Ready · ${result.audio.lufs} LUFS · ${result.audio.true_peak_db} dBTP · ${phrases.filter(p=>p.status==='placed').length} natural-speed phrases (${phrases.filter(p=>p.status==='placed'&&p.l_cut_s>0).length} as L-cuts) · ${phrases.filter(p=>p.status.startsWith('omitted')).length} omitted for clean boundaries. `+(result.availability?.warnings||[]).join(' ');
    }catch(e){$('audioPreviewStatus').textContent='Preview failed: '+e.message;}finally{button.disabled=false;}
  }
  $('audioPreviewBtn').onclick=()=>preview(false);$('audioMontageBtn').onclick=()=>preview(true);
})();
