"use strict";
// Keep lab helpers private: app.js also defines names such as startRender.
(() => {
// Effect Lab: tune effects on one kill, see the timing curves live, render before/after previews with
// the real engine and save the result as a custom preset. Uses $, el, api, store and state from app.js.

const L = { ready: false, schema: null, shots: [], cur: null, curves: null, req: 0, timer: null, job: null,
  poll: null, rate: 1 };
const STREAK_NAME = { 1: "Kill", 2: "Double", 3: "3K", 4: "4K", 5: "ACE" };
const SERIES = [
  { key: "speed", label: "Speed", color: "#3ba7ff", unit: "×", norm: (v) => v / 2.5 },
  { key: "zoom", label: "Zoom", color: "#ff3b5c", unit: "×", norm: (v) => (v - 1) / 0.3 },
  { key: "shake", label: "Shake", color: "#ffb020", unit: "px", norm: (v) => v / 30 },
  { key: "rotation", label: "Roll", color: "#c77dff", unit: "°", norm: (v) => Math.abs(v) / 6 },
  { key: "exposure", label: "Flash", color: "#ffffff", unit: "stops", norm: (v) => v / 3 },
  { key: "bloom", label: "Bloom", color: "#ffd6a5", unit: "", norm: (v) => v / 1.5 },
  { key: "chroma", label: "Colour split", color: "#2ee6c5", unit: "px", norm: (v) => v / 20 },
  { key: "desat", label: "Desaturate", color: "#8b93a6", unit: "", norm: (v) => v },
];

const CURVE_NAME = { exp: "Natural decay", expo_out: "Ease out expo", cubic_out: "Ease out cubic",
  quad_out: "Ease out quad", back_out: "Ease out back", sine: "Ease in-out sine", cubic: "Ease in-out cubic",
  quint: "Ease in-out quint", expo: "Ease in-out expo", linear: "Linear", spring: "Spring",
  auto: "Auto (varies per kill)" };
const curveName = (o) => CURVE_NAME[o] || o.replace(/_/g, " ");

const getPath = (o, p) => p.reduce((a, k) => (a == null ? undefined : a[k]), o);
function setPath(o, p, v) {
  let a = o;
  for (const k of p.slice(0, -1)) a = a[k] ?? (a[k] = {});
  a[p[p.length - 1]] = v;
}
// Settings saved by an older version miss newer controls: fill the gaps from the preset.
function fillGaps(cur, base) {
  for (const [k, v] of Object.entries(base)) {
    if (cur[k] === undefined) cur[k] = clone(v);
    else if (v && typeof v === "object" && !Array.isArray(v)) fillGaps(cur[k], v);
  }
  return cur;
}
const clone = (o) => JSON.parse(JSON.stringify(o));

window.labOpen = async function () {
  if (L.ready) return;
  L.ready = true;
  try {
    L.schema = await api("/api/lab/schema");
    fillBase();
    buildLegend();
    buildQuick();
    await loadBase(store.get("lab_base", $("labBase").value));
  } catch (e) {
    L.ready = false;
    $("labHits").textContent = "Effect Lab could not start: " + e.message;
  }
};

function fillBase() {
  const sel = $("labBase");
  sel.innerHTML = "";
  for (const [id, p] of Object.entries(state.presets)) sel.append(el("option", { value: id }, p.name + (p.custom ? " ★" : "")));
}

async function loadBase(id) {
  if (!state.presets[id]) id = Object.keys(state.presets)[0];
  $("labBase").value = id;
  store.set("lab_base", id);
  const gen = (L.baseGen = (L.baseGen || 0) + 1);
  const p = await api("/api/lab/preset/" + encodeURIComponent(id));
  if (gen !== L.baseGen) return;          // a newer preset was chosen meanwhile
  L.base = { speed: p.speed, effects: p.effects };
  L.cur = fillGaps(store.get("lab_cur_" + id, null) || {}, L.base);
  if (p.custom) { $("labName").value = p.name; $("labDesc").value = p.description; }
  buildCards();
  await loadShots();
}

async function loadShots() {
  const sel = $("labShot");
  const keep = store.get("lab_shot", "");
  const r = await api("/api/lab/shots?preset=" + encodeURIComponent($("labBase").value));
  L.shots = r.shots;
  sel.innerHTML = "";
  if (!L.shots.length) { sel.append(el("option", { value: "" }, "No clips with kills found — sync Medal first")); return; }
  for (const s of L.shots) {
    const hs = s.headshots ? ` · ${s.headshots} HS` : "";
    sel.append(el("option", { value: s.shot_id },
      `${STREAK_NAME[Math.min(s.streak, 5)]}${s.kill_times.length > 1 ? ` (${s.kill_times.length} kills)` : ""} · ` +
      `${s.operator || "?"} · ${s.map || "?"} · ${s.date || ""}${hs}${s.approximate ? " · approx. time" : ""}`));
  }
  sel.value = L.shots.some((s) => s.shot_id === keep) ? keep : L.shots[0].shot_id;
  fillKills();
  refresh();
}

function fillKills() {
  const s = L.shots.find((x) => x.shot_id === $("labShot").value);
  const sel = $("labKill");
  sel.innerHTML = "";
  const n = s ? s.kill_times.length : 1;
  $("labKillWrap").classList.toggle("hidden", n < 2);
  sel.append(el("option", { value: "" }, `Last kill (${n} kills in the shot)`));
  for (let j = 0; j < n - 1; j++) {
    const m = s.kills_meta[j] || {};
    sel.append(el("option", { value: String(j) }, `Kill ${j + 1}${m.headshot ? " (headshot)" : ""}`));
  }
}

// ----------------------------------------------------------------------------- controls

function fmtVal(c, v) {
  if (typeof v !== "number") return "";
  const d = c.step >= 1 ? 0 : c.step >= 0.1 ? 1 : c.step >= 0.01 ? 2 : 3;
  return v.toFixed(d);
}

function control(c) {
  const v = getPath(L.cur, c.path);
  if (c.kind === "check") {
    const box = el("input", { type: "checkbox" });
    box.checked = !!v;
    box.onchange = () => changed(c.path, box.checked);
    return el("label", { class: "ctl check" }, box, c.label);
  }
  if (c.kind === "select") {
    const sel = el("select", {});
    for (const o of c.options) sel.append(el("option", { value: o }, curveName(o)));
    sel.value = v ?? c.options[0];
    sel.onchange = () => changed(c.path, sel.value);
    const wrap = el("label", { class: "ctl" }, el("span", { class: "name" }, c.label), sel);
    if (c.hint) wrap.append(el("span", { class: "hint" }, c.hint));
    return wrap;
  }
  const num = typeof v === "number" ? v : c.min;
  const range = el("input", { type: "range", min: c.min, max: c.max, step: c.step });
  range.value = num;
  const out = el("output", {}, fmtVal(c, num));
  range.oninput = () => { out.textContent = fmtVal(c, +range.value); changed(c.path, +range.value); };
  const wrap = el("label", { class: "ctl" }, el("span", { class: "name" }, c.label), range, out);
  if (c.hint) wrap.append(el("span", { class: "hint" }, c.hint));
  return wrap;
}

function buildCards() {
  const box = $("labCards");
  const open = new Set([...box.querySelectorAll("details[open]")].map((d) => d.dataset.id));
  box.innerHTML = "";
  for (const card of L.schema.controls) {
    const on = card.toggle ? !!getPath(L.cur, card.toggle) : true;
    const d = el("details", { class: "card " + (on ? "on" : "off"), "data-id": card.id });
    if (open.has(card.id)) d.open = true;
    const sum = el("summary", {});
    if (card.toggle) {
      const sw = el("input", { type: "checkbox", class: "switch", title: "On / off" });
      sw.checked = on;
      sw.onclick = (e) => e.stopPropagation();
      sw.onchange = () => {
        if (card.id === "speed_ramp") setPath(L.cur, ["speed", "enabled"], sw.checked);
        changed(card.toggle, sw.checked);
        d.classList.toggle("on", sw.checked); d.classList.toggle("off", !sw.checked);
        sum.querySelector(".state").textContent = sw.checked ? "on" : "off";
      };
      sum.append(sw);
    }
    sum.append(el("b", {}, card.label), el("span", { class: "state" }, card.toggle ? (on ? "on" : "off") : ""));
    const body = el("div", { class: "body" }, el("p", { class: "about" }, card.about));
    for (const c of card.params) body.append(control(c));
    d.append(sum, body);
    box.append(d);
  }
  syncQuick();
}

// ----------------------------------------------------------------------------- quick editor (one effect)

const quick = () => L.schema.quick.find((q) => q.id === $("qEffect").value) || L.schema.quick[0];

function buildQuick() {
  const sel = $("qEffect");
  sel.innerHTML = "";
  for (const q of L.schema.quick) sel.append(el("option", { value: q.id }, q.label));
  sel.value = store.get("lab_quick", "shake");
  if (!L.schema.quick.some((q) => q.id === sel.value)) sel.value = L.schema.quick[0].id;
}

function syncQuick() {
  if (!L.cur || !L.schema) return;
  const q = quick(), [path, lo, hi] = q.strength[0];
  const pct = Math.round(100 * ((getPath(L.cur, path) ?? lo) - lo) / (hi - lo));
  $("qStrength").value = pct;
  $("qStrengthVal").textContent = pct + "%";
  $("qOn").checked = !!getPath(L.cur, q.toggle);
  $("qDurWrap").classList.toggle("hidden", !q.duration);
  if (q.duration) {
    const ms = Math.round((getPath(L.cur, q.duration.paths[0]) ?? 0) * 1000);
    $("qDur").min = q.duration.min; $("qDur").max = q.duration.max;
    $("qDur").value = ms;
    $("qDurVal").textContent = ms + " ms";
  }
  $("qCurveWrap").classList.toggle("hidden", !q.curve);
  if (q.curve) {
    const sel = $("qCurve");
    sel.innerHTML = "";
    for (const o of q.options) sel.append(el("option", { value: o }, curveName(o)));
    sel.value = getPath(L.cur, q.curve[0]) ?? q.options[0];
  }
  drawQuick();
}

function quickChanged() {
  store.set("lab_cur_" + $("labBase").value, L.cur);
  buildCards();
  refresh();
}

function setStrength(pct) {
  const q = quick(), [path, lo, hi] = q.strength[0];
  const round = (v) => +v.toFixed(4);
  const old = getPath(L.cur, path) ?? lo, now = lo + (hi - lo) * pct / 100;
  setPath(L.cur, path, round(now));
  for (const [p, lo2, hi2] of q.strength.slice(1)) {        // keep the kick and the wobble in proportion
    const v = old > lo ? (getPath(L.cur, p) ?? 0) * (now / old) : lo2 + (hi2 - lo2) * pct / 100;
    setPath(L.cur, p, round(Math.min(hi2, v)));
  }
}

function quickSeries(c, key) {
  if (key === "shake") return c.shake_x.map((x, i) => Math.hypot(x, c.shake_y[i]));
  if (key === "zoom") return c.zoom.map((v) => v - 1);
  if (key === "slow") return c.speed.map((v) => 1 - v);
  if (key === "rotation") return c.rotation.map(Math.abs);
  return c[key] || [];
}

function drawQuick() {
  const cv = $("qGraph"), dpr = devicePixelRatio || 1;
  cv.width = cv.clientWidth * dpr; cv.height = 200 * dpr;
  const ctx = cv.getContext("2d"), W = cv.width, H = cv.height;
  ctx.clearRect(0, 0, W, H);
  if (!L.curves || !L.schema) return;
  const q = quick(), c = L.curves.fine, kill = L.curves.curves.impact_t;
  const total = L.curves.frames / L.curves.fps;
  const beats = q.id === "beat_pulse";                     // beats are spread over the whole shot
  const t0 = beats ? 0 : Math.max(0, kill - 0.4);
  const t1 = beats ? total : Math.min(total, kill + Math.max(0.8, q.duration ? 1.5 * $("qDur").value / 1000 + 0.2 : 0.8));
  const padL = 40 * dpr, padR = 12 * dpr, padT = 22 * dpr, padB = 24 * dpr;
  const x = (t) => padL + (t - t0) / (t1 - t0) * (W - padL - padR);
  const y = (v) => H - padB - Math.max(0, v) * (H - padT - padB);
  ctx.font = `${11 * dpr}px Segoe UI`;
  const vals = q.series ? quickSeries(c, q.series).map((v) => Math.max(0, v) / q.full) : [];
  const shown = vals.filter((_, i) => c.t[i] >= t0 && c.t[i] <= t1);
  const peak = Math.max(0, ...shown);
  const top = Math.max(0.1, Math.ceil(peak * 11) / 10);     // the axis follows the curve, in 10 % steps
  ctx.strokeStyle = "#252b38"; ctx.fillStyle = "#8b93a6"; ctx.lineWidth = dpr;
  for (let i = 0; i <= 4; i++) {
    const yy = y(i / 4);
    ctx.beginPath(); ctx.moveTo(padL, yy); ctx.lineTo(W - padR, yy); ctx.stroke();
    ctx.fillText(Math.round(top * 25 * i) + "%", 4 * dpr, yy + 4 * dpr);
  }
  const step = t1 - t0 > 2 ? 0.5 : 0.2;
  for (let k = Math.ceil((t0 - kill) / step); kill + k * step <= t1; k++) {
    const ms = Math.round(k * step * 1000);
    ctx.fillText((ms > 0 ? "+" : "") + ms + " ms", Math.min(x(kill + k * step) - 14 * dpr, W - 52 * dpr), H - 7 * dpr);
  }
  if (vals.length) {
    ctx.save();
    ctx.beginPath(); ctx.rect(padL, 0, W - padL - padR, H); ctx.clip();
    ctx.beginPath();
    vals.forEach((v, i) => ctx.lineTo(x(c.t[i]), y(v / top)));
    ctx.strokeStyle = "#3ba7ff"; ctx.lineWidth = 2.5 * dpr; ctx.lineJoin = "round"; ctx.stroke();
    ctx.lineTo(x(c.t[vals.length - 1]), y(0)); ctx.lineTo(x(c.t[0]), y(0)); ctx.closePath();
    ctx.fillStyle = "#3ba7ff26"; ctx.fill();
    ctx.restore();
  }
  ctx.strokeStyle = ctx.fillStyle = "#ff3b5c"; ctx.lineWidth = 1.5 * dpr;
  ctx.setLineDash([6 * dpr, 5 * dpr]);
  ctx.beginPath(); ctx.moveTo(x(kill), padT - 6 * dpr); ctx.lineTo(x(kill), H - padB); ctx.stroke();
  ctx.setLineDash([]);
  ctx.fillText("Kill", x(kill) + 5 * dpr, padT);
  const hit = (L.curves.curves.hits || []).slice(-1)[0];
  const perKill = ["shake", "zoom", "flash", "rotation", "bloom", "chromatic"].includes(q.id);
  const on = !!getPath(L.cur, q.toggle);
  $("qNote").textContent = !on ? "This effect is off."
    : !q.series ? "Motion blur follows the movement in the picture, so it has no curve of its own."
      : perKill && hit && !(q.id in hit.fired)
        ? `This kill (strength ${hit.intensity.toFixed(2)}) does not trigger the effect. Lower "Only on kills stronger than" in its card, or raise the music energy.`
        : "Computed by the render engine for the selected kill: kill strength scales the curve, so it can end up above or below the slider.";
}

async function copyQuick() {
  const q = quick(), out = { effects: { [q.id]: L.cur.effects[q.id] } };
  if (q.id === "speed_ramp") out.speed = L.cur.speed;
  const text = JSON.stringify(out, null, 2);
  let ok = true;
  try { await navigator.clipboard.writeText(text); } catch {
    const ta = el("textarea", {});
    ta.value = text;
    document.body.append(ta); ta.select();
    ok = document.execCommand("copy");
    ta.remove();
  }
  $("qCopyMsg").textContent = ok ? `${q.label} settings copied (preset JSON).` : "The browser blocked copying.";
}

function changed(path, value) {
  setPath(L.cur, path, value);
  store.set("lab_cur_" + $("labBase").value, L.cur);
  syncQuick();
  refresh();
}

// ----------------------------------------------------------------------------- curves

function request(extra = {}, solo = false) {
  const kill = $("labKill").value;
  let { speed, effects } = L.cur;
  if (solo) {                     // quick editor: render one effect, everything else off
    const id = quick().id;
    effects = clone(effects); speed = clone(speed);
    for (const q of L.schema.quick) if (q.id !== id && effects[q.id]) effects[q.id].enabled = false;
    speed.enabled = id === "speed_ramp";
  }
  return {
    shot_id: $("labShot").value, kill_index: kill === "" ? null : +kill, base: $("labBase").value,
    overrides: { speed, effects }, energy: +$("labEnergy").value,
    drop: $("labDrop").checked, bpm: parseFloat($("labBpm").value) || 0, game_audio: $("labAudio").checked,
    quality: $("labQuality").value, ...extra,
  };
}

function refresh() {
  clearTimeout(L.timer);
  L.timer = setTimeout(async () => {
    if (!$("labShot").value) return;
    const n = ++L.req;
    try {
      const r = await api("/api/lab/curves", request());
      if (n !== L.req) return;
      L.curves = r;
      drawGraph();
      drawQuick();
      describeHits(r);
    } catch (e) {
      if (n === L.req) $("labHits").textContent = "Cannot plan this kill: " + e.message;
    }
  }, 180);
}

function describeHits(r) {
  const hits = r.curves.hits || [];
  if (!hits.length) { $("labHits").textContent = "No kills in this window."; return; }
  $("labHits").innerHTML = hits.map((h) => {
    const fired = Object.keys(h.fired || {});
    return `<b>${STREAK_NAME[Math.min(h.streak, 5)]}</b> at ${h.t.toFixed(2)} s · strength ${h.intensity.toFixed(2)} · ` +
      (fired.length ? "fires " + fired.join(", ") : "<span class='muted'>too weak for any effect</span>");
  }).join("<br>");
}

function buildLegend() {
  const off = store.get("lab_legend_off", ["desat", "bloom"]);
  const box = $("labLegend");
  for (const s of SERIES) {
    const box1 = el("input", { type: "checkbox" });
    box1.checked = !off.includes(s.key);
    box1.onchange = () => {
      const o = new Set(store.get("lab_legend_off", ["desat", "bloom"]));
      box1.checked ? o.delete(s.key) : o.add(s.key);
      store.set("lab_legend_off", [...o]);
      drawGraph();
    };
    const sw = el("i", {});
    sw.style.background = s.color;
    box.append(el("label", {}, box1, sw, s.label));
  }
}

function seriesValues(c, key) {
  if (key === "shake") return c.shake_x.map((x, i) => Math.hypot(x, c.shake_y[i]));
  return c[key] || [];
}

function drawGraph(hoverX = null) {
  const cv = $("labGraph");
  const dpr = devicePixelRatio || 1;
  cv.width = cv.clientWidth * dpr; cv.height = 220 * dpr;
  const ctx = cv.getContext("2d"), W = cv.width, H = cv.height;
  ctx.clearRect(0, 0, W, H);
  if (!L.curves) return;
  const c = L.curves.curves, T = c.t, dur = (L.curves.frames) / L.curves.fps;
  const padL = 8 * dpr, padR = 8 * dpr, padT = 22 * dpr, padB = 18 * dpr;
  const x = (t) => padL + (t / dur) * (W - padL - padR);
  const y = (v) => H - padB - Math.max(0, Math.min(1.05, v)) * (H - padT - padB);
  // Pieces: slow-mo and freezes shaded.
  for (const p of L.curves.pieces) {
    if (p.kind === "freeze" || p.kind === "slow") {
      ctx.fillStyle = p.kind === "freeze" ? "#ff3b5c22" : "#3ba7ff14";
      ctx.fillRect(x(p.out_start), padT, x(p.out_end) - x(p.out_start), H - padT - padB);
    }
  }
  // Grid + time axis.
  ctx.strokeStyle = "#252b38"; ctx.lineWidth = dpr; ctx.fillStyle = "#6b7386"; ctx.font = `${10 * dpr}px Segoe UI`;
  for (let t = 0; t <= dur; t += 0.5) {
    ctx.beginPath(); ctx.moveTo(x(t), padT); ctx.lineTo(x(t), H - padB); ctx.stroke();
    ctx.fillText(t.toFixed(1) + "s", x(t) + 2 * dpr, H - 5 * dpr);
  }
  // Kills.
  for (const ev of L.curves.events) {
    ctx.strokeStyle = ev.anchor ? "#ff3b5c" : "#ff3b5c88"; ctx.lineWidth = 2 * dpr;
    ctx.beginPath(); ctx.moveTo(x(ev.t), padT - 8 * dpr); ctx.lineTo(x(ev.t), H - padB); ctx.stroke();
  }
  const off = store.get("lab_legend_off", ["desat", "bloom"]);
  for (const s of SERIES) {
    if (off.includes(s.key)) continue;
    const vals = seriesValues(c, s.key);
    if (!vals.length) continue;
    ctx.strokeStyle = s.color; ctx.lineWidth = 1.6 * dpr; ctx.beginPath();
    vals.forEach((v, i) => (i ? ctx.lineTo(x(T[i]), y(s.norm(v))) : ctx.moveTo(x(T[i]), y(s.norm(v)))));
    ctx.stroke();
  }
  if (hoverX !== null) {
    const t = Math.max(0, Math.min(dur, ((hoverX * dpr - padL) / (W - padL - padR)) * dur));
    const i = Math.min(T.length - 1, Math.round(t * L.curves.fps));
    ctx.strokeStyle = "#e8ebf2aa"; ctx.lineWidth = dpr;
    ctx.beginPath(); ctx.moveTo(x(T[i]), padT); ctx.lineTo(x(T[i]), H - padB); ctx.stroke();
    const parts = [`${T[i].toFixed(2)} s (frame ${i})`, `source ${c.source_t[i].toFixed(2)} s`];
    for (const s of SERIES) {
      if (off.includes(s.key)) continue;
      const v = seriesValues(c, s.key)[i];
      if (v !== undefined) parts.push(`${s.label} ${v.toFixed(s.key === "zoom" ? 3 : 2)}${s.unit}`);
    }
    ctx.fillStyle = "#e8ebf2"; ctx.font = `${11 * dpr}px Segoe UI`;
    ctx.fillText(parts.join("  ·  "), padL, 14 * dpr);
  } else {
    ctx.fillStyle = "#8b93a6"; ctx.font = `${11 * dpr}px Segoe UI`;
    ctx.fillText("Red line = kill · blue band = slow motion · red band = freeze · hover for values", padL, 14 * dpr);
  }
}

// ----------------------------------------------------------------------------- preview render + compare

async function startRender() {
  if (!$("labShot").value) return;
  $("labRender").disabled = true;
  $("labJob").classList.remove("hidden");
  $("labStage").textContent = "Starting";
  try {
    const r = await api("/api/lab/render", request({ compare: true }, $("qSolo").checked));
    L.job = r.job_id;
    clearInterval(L.poll);
    L.poll = setInterval(pollJob, 500);
  } catch (e) {
    $("labStage").textContent = "Failed: " + e.message;
    $("labRender").disabled = false;
  }
}

async function pollJob() {
  let j;
  try { j = await api("/api/lab/jobs/" + L.job); } catch (e) {
    if (e.status === 404) {        // the app was restarted: this preview no longer exists
      clearInterval(L.poll); L.job = null; $("labRender").disabled = false;
      $("labStage").textContent = "The app was restarted, so this preview stopped. Render it again.";
    }
    return;
  }
  $("labStage").textContent = j.status === "error" ? "Failed: " + j.error : j.message;
  $("labPct").textContent = Math.round(j.percent) + "%";
  $("labBar").style.width = j.percent + "%";
  if (["done", "error", "cancelled"].includes(j.status)) {
    clearInterval(L.poll);
    $("labRender").disabled = false;
    if (j.status === "done") {
      $("labStage").textContent = `Ready in ${j.result.seconds} s (same renderer as final montages)`;
      showCompare(j.result);
    }
  }
}

function showCompare(res) {
  const a = $("labAfter"), b = $("labBefore");
  a.src = "/lab-media/" + res.after;
  b.src = "/lab-media/" + (res.before || res.after);
  $("labCompare").classList.remove("hidden");
  a.playbackRate = b.playbackRate = L.rate;
  a.load(); b.load();
}

function setMode(m) {
  store.set("lab_mode", m);
  $("labStage2").className = "cmp " + m;
  for (const btn of $("labMode").querySelectorAll("button")) btn.classList.toggle("on", btn.dataset.m === m);
  applyWipe();
}

function applyWipe() {
  const wrap = $("labAfterWrap");
  wrap.style.clipPath = $("labStage2").classList.contains("wipe") ? `inset(0 0 0 ${$("labWipe").value}%)` : "";
}

function syncBefore() {
  const a = $("labAfter"), b = $("labBefore");
  if (Math.abs(b.currentTime - a.currentTime) > 0.04) b.currentTime = a.currentTime;
}

function wireCompare() {
  const a = $("labAfter"), b = $("labBefore");
  $("labPlay").onclick = () => {
    if (a.paused) { syncBefore(); a.play(); b.play(); $("labPlay").textContent = "❚❚ Pause"; }
    else { a.pause(); b.pause(); syncBefore(); $("labPlay").textContent = "▶ Play"; }
  };
  a.onended = () => { b.pause(); $("labPlay").textContent = "▶ Play"; };
  a.ontimeupdate = () => {
    if (a.duration) $("labSeek").value = (a.currentTime / a.duration) * 1000;
    $("labTime").textContent = a.currentTime.toFixed(2) + " s";
    if (!a.paused) syncBefore();
  };
  $("labSeek").oninput = () => {
    if (!a.duration) return;
    a.currentTime = b.currentTime = ($("labSeek").value / 1000) * a.duration;
  };
  $("labStep").onclick = () => {
    a.pause(); b.pause(); $("labPlay").textContent = "▶ Play";
    a.currentTime = Math.min(a.duration || 0, a.currentTime + 1 / 30);
    b.currentTime = a.currentTime;
  };
  $("labSlow").onclick = () => {
    L.rate = L.rate === 1 ? 0.5 : L.rate === 0.5 ? 0.25 : 1;
    a.playbackRate = b.playbackRate = L.rate;
    $("labSlow").textContent = L.rate + "×";
  };
  $("labWipe").oninput = applyWipe;
  for (const btn of $("labMode").querySelectorAll("button")) btn.onclick = () => setMode(btn.dataset.m);
  setMode(store.get("lab_mode", "wipe"));
}

// ----------------------------------------------------------------------------- saving

async function savePreset(overwrite = false) {
  const name = $("labName").value.trim();
  if (!name) { $("labSaveMsg").textContent = "Give the preset a name first."; return; }
  const body = { name, description: $("labDesc").value.trim(), base: $("labBase").value,
    overrides: { speed: L.cur.speed, effects: L.cur.effects }, overwrite };
  try {
    const r = await fetch("/api/lab/presets", { method: "POST",
      headers: { "Content-Type": "application/json", "X-R6M": "1" }, body: JSON.stringify(body) });
    const data = await r.json();
    if (r.status === 409 && data.exists) {
      if (confirm(`A custom preset called "${name}" already exists. Replace it?`)) return savePreset(true);
      return;
    }
    if (!r.ok || data.error) throw new Error(data.error || r.statusText);
    await window.reloadPresets();
    fillBase();
    store.set("lab_cur_" + data.id, null);
    await loadBase(data.id);               // Reset now returns to the saved preset
    $("labSaveMsg").textContent = `Saved as "${name}". It is now in the montage preset list (marked ★).`;
  } catch (e) {
    $("labSaveMsg").textContent = "Could not save: " + e.message;
  }
}

// ----------------------------------------------------------------------------- wiring

$("labBase").onchange = () => loadBase($("labBase").value);
$("labReset").onclick = () => {
  store.set("lab_cur_" + $("labBase").value, null);
  L.cur = clone(L.base);
  buildCards();
  refresh();
};
$("labShot").onchange = () => { store.set("lab_shot", $("labShot").value); fillKills(); refresh(); };
$("labKill").onchange = refresh;
$("labEnergy").oninput = () => { $("labEnergyVal").textContent = (+$("labEnergy").value).toFixed(2); refresh(); };
$("labDrop").onchange = refresh;
$("labBpm").onchange = refresh;
$("labRender").onclick = startRender;
$("labCancel").onclick = () => L.job && api(`/api/lab/jobs/${L.job}/cancel`, {});
$("labSave").onclick = () => savePreset(false);
$("labGraph").onmousemove = (e) => drawGraph(e.offsetX);
$("labGraph").onmouseleave = () => drawGraph();
$("qEffect").onchange = () => { store.set("lab_quick", $("qEffect").value); $("qCopyMsg").textContent = ""; syncQuick(); };
$("qStrength").oninput = () => { setStrength(+$("qStrength").value); quickChanged(); };
$("qDur").oninput = () => { for (const p of quick().duration.paths) setPath(L.cur, p, $("qDur").value / 1000); quickChanged(); };
$("qCurve").onchange = () => { for (const p of quick().curve) setPath(L.cur, p, $("qCurve").value); quickChanged(); };
$("qOn").onchange = () => {
  if (quick().id === "speed_ramp") setPath(L.cur, ["speed", "enabled"], $("qOn").checked);
  setPath(L.cur, quick().toggle, $("qOn").checked);
  quickChanged();
};
$("qCopy").onclick = copyQuick;
window.addEventListener("resize", () => { drawGraph(); drawQuick(); });
wireCompare();
})();
