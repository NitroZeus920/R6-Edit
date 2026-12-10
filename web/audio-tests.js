"use strict";
fetch('/media/audio_tests.json').then(r=>{if(!r.ok)throw Error('Még nincs elkészült helyi teszt.');return r.json();}).then(rows=>{
  const root=document.getElementById('audioTests');root.textContent='';
  const labels={game:'Csak játék',discord:'Csak Discord',mic:'Csak mikrofon',all:'Minden sáv',silent:'Minden sáv kikapcsolva',slow_discord:'Lassított játék · természetes Discord',fast_discord:'Gyorsított játék · természetes Discord',velocity:'Változó játéksebesség · külön hangkezelés',music:'Csak zene',sfx:'Csak hangeffekt'};
  for(const row of rows){
    const section=document.createElement('section');section.className='panel';
    const title=document.createElement('h2');title.textContent=labels[row.label]||row.label;
    const video=document.createElement('video');video.controls=true;video.preload='metadata';video.src='/media/'+encodeURIComponent(row.file);
    const note=document.createElement('p');note.textContent=`${row.lufs??'?'} LUFS · dekódolt csúcs: ${row.peak.toFixed(5)}`;
    section.append(title,video,note);root.append(section);
  }
}).catch(e=>{document.getElementById('audioTests').textContent=e.message;});
