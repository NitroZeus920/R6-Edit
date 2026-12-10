"use strict";
const $ = (id) => document.getElementById(id);
const EFFECT_LABELS = {
  speed_ramp: "Velocity / speed ramps", shake: "Impact shake", zoom: "Zoom punches", flash: "Flash",
  motion_blur: "Motion blur", freeze: "Freeze frames", transitions: "Smooth transitions",
  color_grade: "Colour grade", beat_sync: "Beat-synced cuts", overlays: "Kill badges & title",
  letterbox: "Letterbox", grain: "Film grain", rotation: "Camera roll", chromatic: "Colour split",
  bloom: "Highlight bloom", beat_pulse: "Beat pulses",
};
const STREAK = { 1: "Kill", 2: "Double", 3: "3K", 4: "4K", 5: "ACE" };
let state = null, preset = null, orientation = "horizontal", currentJob = null, pollTimer = null;
let musicRequest = 0;
const store = {
  get(k, d) { try { const v = localStorage.getItem("r6m_" + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem("r6m_" + k, JSON.stringify(v)); } catch { /* private mode */ } },
};

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json", "X-R6M": "1" }, body: JSON.stringify(body),
  };
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok || data.error) {
    const err = new Error(data.error || res.statusText);
    err.status = res.status;
    throw err;
  }
  return data;
}

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v; else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v);
  }
  for (const k of kids) e.append(k);
  return e;
}

async function init() {
  state = await api("/api/state");
  const bad = state.doctor.filter((c) => !c.ok && c.required);
  const soft = state.doctor.filter((c) => !c.ok && !c.required);
  if (bad.length || soft.length) {
    $("doctor").classList.remove("hidden");
    $("doctor").textContent = (bad.length ? "Missing: " + bad.map((c) => c.name).join(", ") + ". Run install.bat. " : "") +
      soft.map((c) => `${c.name}: ${c.detail}`).join(" · ");
  }
  fillMusic(store.get("music", ""));
  buildPresetGrid();
  for (const id of ["duration", "resolution", "fps", "min_kills", "vertical_mode"]) {
    const saved = store.get(id, null);
    if (saved !== null) $(id).value = saved;
    $(id).addEventListener("change", () => { store.set(id, $(id).value); updateNotes(); if (id === 'duration') analyzeMusic(); });
  }
  $("duration").addEventListener("input", updateNotes);
  setOrientation(store.get("orientation", "horizontal"));
  setEditingMode(store.get("editing_mode", "smart"));
  for (const b of $("editingMode").querySelectorAll("button")) b.onclick = () => setEditingMode(b.dataset.v);
  const seqInputs = { seqMaxSpeed: 4, seqMaxGap: 120, seqCuts: true, seqPrioritize: true, seqPreserve: true };
  for (const [id, d] of Object.entries(seqInputs)) {
    const input = $(id);
    if (input.type === "range") input.value = store.get(id, d); else input.checked = store.get(id, d);
    const show = () => {
      store.set(id, input.type === "range" ? +input.value : input.checked);
      $("seqSpeedValue").textContent = (+$("seqMaxSpeed").value).toFixed(1) + "×";
      $("seqGapValue").textContent = $("seqMaxGap").value + " s";
    };
    input.addEventListener("input", show); show();
  }
  for (const b of $("orientation").querySelectorAll("button")) b.onclick = () => setOrientation(b.dataset.v);
  updateNotes();
  loadLibrary(false);
  loadOutputs();
  $('seed').value = store.get('seed', 0);
  $('intensity').value = store.get('intensity', 1);
  $('intensityValue').textContent = Math.round(+$('intensity').value * 100) + '%';
  // Recommendations must use restored controls, not the HTML defaults.
  if ($('music').value) analyzeMusic();
}

function buildPresetGrid() {
  $("presets").innerHTML = "";
  $('legacyPresets').innerHTML = '';
  const presetIds = Object.keys(state.presets);
  for (const id of presetIds) {
    const p = state.presets[id];
    $(p.featured || p.custom ? 'presets' : 'legacyPresets').append(el("button", { type: 'button', class: "preset" + (p.custom ? " custom" : ""), "data-id": id,
      onclick: () => selectPreset(id) }, el("b", {}, p.name + (p.custom ? " ★" : "")), el("span", {}, p.description)));
  }
  selectPreset(presetIds.includes(store.get("preset")) ? store.get("preset") : presetIds[0]);
}

// Called by the Effect Lab after saving a custom preset.
window.reloadPresets = async function () {
  state = await api("/api/state");
  buildPresetGrid();
  return state.presets;
};

function showTab(name) {
  store.set("tab", name);
  $("montageView").classList.toggle("hidden", name !== "montage");
  $("labView").classList.toggle("hidden", name !== "lab");
  for (const b of document.querySelectorAll("#tabs button")) b.classList.toggle("on", b.dataset.tab === name);
  if (name === "lab" && window.labOpen) window.labOpen();
}
for (const b of document.querySelectorAll("#tabs button")) b.onclick = () => showTab(b.dataset.tab);

function fillMusic(selected) {
  const sel = $("music");
  sel.length = 1;
  const files = [...state.music];
  if (selected && !files.includes(selected)) files.unshift(selected);
  for (const f of files) sel.append(el("option", { value: f }, f.split(/[\\/]/).pop()));
  sel.value = selected || "";
  if (sel.value) analyzeMusic();
}

async function analyzeMusic() {
  const generation = ++musicRequest;
  const path = $("music").value;
  store.set("music", path);
  const info = $("musicInfo");
  const cv = $("energy");
  cv.getContext("2d").clearRect(0, 0, cv.width, cv.height);
  if (!path) { info.textContent = "Choose a song."; return; }
  info.textContent = "Analysing beats…";
  try {
    const a = await api("/api/music/analyze", { path, duration: +$('duration').value, preset });
    if (generation !== musicRequest) return;
    info.innerHTML = `<b>${a.bpm.toFixed(1)} BPM</b> · ${a.beats} beats · ${fmt(a.duration)} · ` +
      (a.drops.length ? `drop${a.drops.length > 1 ? "s" : ""} at ${a.drops.map((d) => fmt(d.time)).join(", ")}` : "no clear drop");
    if (a.warnings && a.warnings.length) info.append(' · ' + a.warnings.join(' '));
    const section = $('musicSection'), selected = section.value;
    section.innerHTML = '';
    section.append(el('option', {value:''}, 'Automatically choose the best section'));
    for (const w of a.windows || []) section.append(el('option', {value:String(w.start)}, `${fmt(w.start)}–${fmt(w.end)} · ${w.reason}`));
    if ([...section.options].some(o => o.value === selected)) section.value = selected;
    drawEnergy(a);
  } catch (e) { if (generation === musicRequest) info.textContent = "Could not analyse: " + e.message; }
}

function drawEnergy(a) {
  const cv = $("energy");
  cv.width = cv.clientWidth * devicePixelRatio; cv.height = 48 * devicePixelRatio;
  const ctx = cv.getContext("2d"), w = cv.width, h = cv.height, c = a.energy_curve;
  ctx.fillStyle = "#3ba7ff55";
  ctx.beginPath(); ctx.moveTo(0, h);
  c.forEach((v, i) => ctx.lineTo(i / (c.length - 1) * w, h - v * h * 0.95));
  ctx.lineTo(w, h); ctx.fill();
  ctx.fillStyle = "#ff3b5c";
  for (const d of a.drops) ctx.fillRect(d.time / a.duration * w - devicePixelRatio, 0, 2 * devicePixelRatio, h);
}

function selectPreset(id) {
  preset = id; store.set("preset", id);
  if (!state.presets[id].featured && !state.presets[id].custom) $('legacyPresets').parentElement.open = true;
  for (const p of document.querySelectorAll(".preset")) {
    p.classList.toggle("on", p.dataset.id === id);
    p.setAttribute('aria-pressed', String(p.dataset.id === id));
  }
  const fx = $("effects"); fx.innerHTML = "";
  const saved = store.get("fx_" + id, {});
  for (const k of state.effects) {
    const on = k in saved ? saved[k] : state.presets[id].effects[k];
    const box = el("input", { type: "checkbox", "data-fx": k });
    box.checked = on;
    box.onchange = () => { const s = store.get("fx_" + id, {}); s[k] = box.checked; store.set("fx_" + id, s); };
    fx.append(el("label", {}, box, EFFECT_LABELS[k] || k));
  }
  if ($('music').value) analyzeMusic();
}

let editing = "smart";

function setEditingMode(v) {
  editing = v === "dynamic" ? "dynamic" : "smart";
  store.set("editing_mode", editing);
  v = editing;
  for (const b of $("editingMode").querySelectorAll("button")) b.classList.toggle("on", b.dataset.v === v);
  $("sequenceSettings").classList.toggle("hidden", v !== "smart");
  $("editingHint").textContent = v === "smart"
    ? "Multikill rounds stay whole and in order from one recording: kills at natural speed, waiting sped up."
    : "Every kill is a separate highlight; clips switch quickly on the beat (the previous editor).";
}

function setOrientation(v) {
  orientation = v; store.set("orientation", v);
  for (const b of $("orientation").querySelectorAll("button")) b.classList.toggle("on", b.dataset.v === v);
  $("vmodeWrap").classList.toggle("hidden", v !== "vertical");
}

function updateNotes() {
  $("durVal").textContent = $("duration").value + " s";
  const notes = [];
  if ($("fps").value === "60") notes.push("Your clips are 30 fps: at 60 fps gameplay motion stays 30 fps (each frame shown twice); only zooms, shake and transitions get smoother.");
  if ($("resolution").value === "1440p") notes.push("1440p is upscaled from 1080p clips: no extra detail.");
  $("fpsNote").textContent = notes.join(" ");
}

async function loadLibrary(force) {
  $("lib").textContent = force ? "Syncing Medal…" : "Reading Medal library…";
  try {
    const lib = await api(force ? "/api/sync" : "/api/library", force ? {} : undefined);
    const s = lib.stats;
    $("lib").innerHTML = `<b>${s.kills}</b> kills · <b>${s.headshots}</b> headshots · <b>${s.aces}</b> ace · ` +
      `<b>${s.four_k}</b> 4K · <b>${s.three_k}</b> 3K · ${s.first_date} → ${s.last_date}`;
    chipList("operators", s.operators); chipList("maps", s.maps);
  } catch (e) { $("lib").textContent = "Medal: " + e.message; }
}

function chipList(id, counts) {
  const box = $(id); box.innerHTML = "";
  box.append(el("span", { class: "muted small" }, id === "operators" ? "Operators (none = all): " : "Maps (none = all): "));
  for (const [name, n] of Object.entries(counts)) {
    box.append(el("label", {}, el("input", { type: "checkbox", value: name }), `${name} (${n})`));
  }
}

function options(mode) {
  const checked = (id) => [...$(id).querySelectorAll("input:checked")].map((i) => i.value);
  const effects = {};
  for (const b of $("effects").querySelectorAll("input")) effects[b.dataset.fx] = b.checked;
  const audio = {};
  for (const b of $("audio").querySelectorAll("input[data-a]")) audio[b.dataset.a] = b.checked;
  const audio_volumes = {};
  for (const b of $('audio').querySelectorAll('input[data-volume]')) audio_volumes[b.dataset.volume] = +b.value;
  return {
    music_path: $("music").value, preset, duration: +$("duration").value, orientation,
    resolution: $("resolution").value, fps: +$("fps").value, min_kills: +$("min_kills").value,
    date_from: $("date_from").value || null, date_to: $("date_to").value || null,
    operators: checked("operators"), maps: checked("maps"), effects, audio, audio_volumes, mode,
    editing_mode: editing,
    sequence: { max_speed: +$("seqMaxSpeed").value, max_gap_s: +$("seqMaxGap").value,
                allow_internal_cuts: $("seqCuts").checked, prioritize_multikills: $("seqPrioritize").checked,
                preserve_full_sequences: $("seqPreserve").checked },
    duck_voice: $('duckVoice').checked, duck_gunshots: $('duckShots').checked,
    avoid_used: $("avoid_used").checked, title: $("title").value.trim(), vertical_mode: $("vertical_mode").value,
    seed: +$('seed').value, intensity: +$('intensity').value,
    music_start: $('musicSection').value === '' ? null : +$('musicSection').value,
  };
}

async function showPlan() {
  if (!$("music").value) return alert("Choose a song first.");
  const view = $("planView");
  view.classList.remove("hidden"); view.textContent = "Planning…";
  try {
    const p = await api("/api/plan", options("final"));
    const rows = p.shots.map((s) => el("tr", {},
      el("td", {}, fmt(s.start)), el("td", {}, fmt(s.impact)),
      el("td", { class: "streak" + s.streak }, (STREAK[s.streak] || s.streak) +
        (s.sequence && s.sequence.parts > 1 ? ` (part ${s.sequence.part + 1}/${s.sequence.parts})` : "")),
      el("td", {}, String(s.headshots)), el("td", {}, s.operator || "?"), el("td", {}, s.map || "?"),
      el("td", {}, s.date), el("td", {}, s.transition)));
    view.innerHTML = "";
    view.append(el("div", { class: "small muted" },
      `${p.shots.length} shots · ${p.duration.toFixed(1)} s · music ${fmt(p.music.start)}–${fmt(p.music.end)} · ` +
      `${p.kills_available} kills matched the filters · ${p.fps} fps · seed ${p.structure?.seed ?? 0}` + (p.warnings.length ? " · ⚠ " + p.warnings.join(" ") : "")));
    const sequence = el('div', {class:'sequence', 'aria-label':'Automatic clip sequence'});
    for (const [i,s] of p.shots.entries()) sequence.append(el('div', {class:'sequence-card'},
      el('b', {}, `${i+1} · ${STREAK[s.streak] || s.streak}` + (s.kills > 1 ? ` · ${s.kills} kills` : '') +
        (s.sequence && s.sequence.parts > 1 ? ` · part ${s.sequence.part + 1}/${s.sequence.parts}` : '')),
      el('span', {}, s.operator || 'Highlight'),
      el('span', {}, `${fmt(s.start)}–${fmt(s.end)}`)));
    view.append(sequence);
    view.append(el("table", { class: "plan" },
      el("tr", {}, ...["Cut", "Kill on beat", "Streak", "HS", "Operator", "Map", "Date", "In"].map((h) => el("th", {}, h))),
      ...rows));
  } catch (e) { view.textContent = "Plan failed: " + e.message; }
}

async function startRender(mode) {
  if (!$("music").value) return alert("Choose a song first.");
  if (currentJob) return alert("A render is already running.");
  setBusy(true);
  $("job").classList.remove("hidden");
  $("jobStage").textContent = "Queued"; $("jobLog").textContent = ""; $("barFill").style.width = "0";
  try {
    const { job_id } = await api("/api/render", options(mode));
    currentJob = job_id;
    poll();
  } catch (e) { $("jobStage").textContent = "Could not start: " + e.message; setBusy(false); }
}

async function poll() {
  clearTimeout(pollTimer);
  if (!currentJob) return;
  let j;
  try { j = await api("/api/jobs/" + currentJob); } catch (e) {
    if (e.status === 404) {
      // The app was restarted: this render no longer exists. Free the buttons instead of waiting forever.
      currentJob = null; setBusy(false);
      $("jobStage").textContent = "The app was restarted, so this render stopped. Start it again.";
      return;
    }
    pollTimer = setTimeout(poll, 1500); return;   // temporary network hiccup: keep trying
  }
  $("jobPct").textContent = Math.round(j.percent) + "%";
  $("barFill").style.width = j.percent + "%";
  $("jobStage").textContent = ({ queued: "Queued", running: j.message || j.stage, done: "Done", error: "Failed",
    cancelled: "Cancelled" })[j.status] || j.status;
  const log = $("jobLog");
  log.textContent = j.log.join("\n");
  log.scrollTop = log.scrollHeight;
  if (["done", "error", "cancelled"].includes(j.status)) {
    currentJob = null; setBusy(false);
    if (j.status === "error") $("jobStage").textContent = "Failed: " + j.error;
    if (j.status === "done") { play(j.result); loadOutputs(); }
    return;
  }
  pollTimer = setTimeout(poll, 1000);
}

function play(result) {
  const v = $("player");
  const file = (result.file || result.output.split(/[\\/]/).pop());
  v.src = "/media/" + encodeURIComponent(file);
  v.classList.remove("hidden");
  const val = result.validation || {};
  const info = val.info || {};
  $("resultInfo").innerHTML = `${file} · ${info.width}×${info.height} @ ${info.fps} fps · ${info.duration}s · ` +
    `${info.size_mb} MB · ${info.lufs ?? "?"} LUFS · peak ${info.true_peak_db ?? "?"} dBTP · ` +
    `encoder ${result.encoder} · rendered in ${result.render_seconds}s ` +
    (val.ok ? `<span class="badge">valid</span>` : `<span class="badge bad">${(val.problems || []).join("; ")}</span>`);
}

async function loadOutputs() {
  const list = await api("/api/outputs").catch(() => []);
  const box = $("outputs"); box.innerHTML = "";
  if (!list.length) box.append(el("div", { class: "muted small" }, "No montages yet."));
  for (const o of list) {
    const preview = o.options && o.options.mode === "preview";
    box.append(el("div", { class: "out", onclick: () => play(o) },
      el("div", { class: "meta" },
        el("div", {}, `${o.preset_name} · ${o.duration.toFixed(0)}s · ${o.size[0]}×${o.size[1]} @ ${o.fps}`),
        el("div", { class: "muted small" }, `${o.created.replace("_", " ")} · ${(o.music.path || "").split(/[\\/]/).pop()} · ${o.shots.length} shots`)),
      el("span", { class: "badge" + (preview ? " prev" : (o.validation.ok ? "" : " bad")) },
        preview ? "preview" : (o.validation.ok ? "final" : "check"))));
  }
}

function setBusy(b) { for (const id of ["previewBtn", "finalBtn"]) $(id).disabled = b; }
function fmt(t) { const m = Math.floor(t / 60), s = (t % 60).toFixed(1).padStart(4, "0"); return `${m}:${s}`; }

$("music").onchange = analyzeMusic;
$("browseBtn").onclick = async () => {
  const r = await api("/api/music/browse", {}).catch((e) => ({ error: e.message }));
  if (r.path) fillMusic(r.path);
};
$("musicFolderBtn").onclick = () => api("/api/open-music", {});
$("syncBtn").onclick = () => loadLibrary(true);
$("planBtn").onclick = showPlan;
$("previewBtn").onclick = () => startRender("preview");
$("finalBtn").onclick = () => startRender("final");
$('intensity').oninput = () => {
  $('intensityValue').textContent = Math.round(+$('intensity').value * 100) + '%';
  store.set('intensity', +$('intensity').value);
};
$('seed').onchange = () => store.set('seed', +$('seed').value);
$('variationBtn').onclick = () => {
  $('seed').value = (Math.max(0, +$('seed').value || 0) + 1) % 2147483648;
  store.set('seed', +$('seed').value);
  showPlan();
};
$("cancelBtn").onclick = () => currentJob && api(`/api/jobs/${currentJob}/cancel`, {});
$("openOutBtn").onclick = () => api("/api/open-output", {});
$("clearCacheBtn").onclick = async () => { const r = await api("/api/cache/clear", {}); alert(`Freed ${r.freed_mb} MB of cache.`); };
$("clearHistBtn").onclick = async () => { if (confirm("Forget which clips were used in past montages?")) await api("/api/history/clear", {}); };
init().then(() => showTab(store.get("tab", "montage")))
  .catch((e) => { $("lib").textContent = "Startup failed: " + e.message; });
