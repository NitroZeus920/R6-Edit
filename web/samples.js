"use strict";
(() => {
  const create = (tag, text) => {const e=document.createElement(tag); if(text)e.textContent=text; return e;};
  const groups = [
    ['Clean Velocity', 'before_velocity', 'clean_velocity'],
    ['Impact Phonk', 'before_velocity', 'impact_phonk'],
    ['Dark Cinematic', 'before_cinematic', 'dark_cinematic'],
    ['Competitive Highlights', null, 'competitive_highlights'],
  ];
  function video(item, caption) {
    const wrap=create('div'); wrap.append(create('b', caption));
    const player=create('video'); player.controls=true; player.preload='metadata'; player.playsInline=true;
    player.src='/media/'+encodeURIComponent(item.file);
    wrap.append(player, create('p', `${item.duration.toFixed(1)} s · ${item.size.join('×')} · ${item.fps} fps · ${item.render_seconds} s render`));
    return wrap;
  }
  fetch('/api/outputs').then(r=>r.json()).then(items=>{
    const samples=new Map(items.filter(i=>i.sample).map(i=>[i.sample_label,i]));
    const root=document.getElementById('samples'); root.textContent='';
    for (const [title, beforeId, afterId] of groups) {
      const after=samples.get(afterId); if(!after)continue;
      const section=create('section');section.className='panel sample';section.append(create('h2',title));
      const pair=create('div');pair.className='pair';
      if(beforeId&&samples.has(beforeId))pair.append(video(samples.get(beforeId),'Előtte · 706feef ellenőrzőpont'));
      pair.append(video(after,'V3 · új stílus'));section.append(pair);
      section.append(create('p',after.sample_preset.description));
      if(after.warnings.length)section.append(create('p','Elemzési megjegyzés: '+after.warnings.join(' ')));
      root.append(section);
    }
    if(!root.children.length)root.textContent='Még nincs elkészült helyi minta.';
    fetch('/media/v3_fixed_impact_comparison.json').then(r=>r.ok?r.json():null).then(fixed=>{
      if(!fixed)return;
      const section=create('section');section.className='panel sample';
      section.append(create('h2','Kontrollált effekt-összehasonlítás'),create('p','Ugyanaz a kill, sebességgörbe, képkivágás, színelés és játékhang; csak a kamera- és fénybeállítások különböznek. Zene nélkül.'));
      const pair=create('div');pair.className='pair';
      for(const [key,label] of [['before','V2 effektbeállítás'],['after','Clean Velocity effektbeállítás']]){
        const w=create('div');w.append(create('b',label));const v=create('video');v.controls=true;v.preload='metadata';v.src='/media/'+encodeURIComponent(fixed[key].file);w.append(v);pair.append(w);
      }
      section.append(pair);root.append(section);
    }).catch(()=>{});
  }).catch(e=>{document.getElementById('samples').textContent='Nem tölthetők be a minták: '+e.message;});
})();
