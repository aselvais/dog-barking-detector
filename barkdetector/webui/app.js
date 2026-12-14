"use strict";
/* Bark monitor dashboard. No libraries: plain DOM + SVG. */

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const NS = "http://www.w3.org/2000/svg";
const LIVE_WINDOW_S = 600;
const PAGE = 50;
const NON_DOG = { not_a_dog: "Not a dog", mixed: "Mixed / several dogs" };

const state = {
  info: null, dogIndex: {}, points: [], status: {}, lastTick: 0, es: null,
  logOffset: 0, logTotal: 0, metric: "episodes", report: null, renderQueued: false,
};

// ------------------------------------------------------------------ helpers
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const num = (v, d = 0) => (v == null || isNaN(v) ? "–" : Number(v).toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d }));
const pad = (n) => String(n).padStart(2, "0");
const isoDate = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
function parseLocal(s) { // 'YYYY-MM-DD HH:MM:SS' (local time of the detector)
  const [d, t = "00:00:00"] = s.split(" ");
  const [y, m, dd] = d.split("-").map(Number);
  const [h, mi, se] = t.split(":").map(Number);
  return new Date(y, m - 1, dd, h, mi, se || 0);
}
function fmtDur(s) {
  s = Math.round(s);
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60), r = s % 60;
  return r ? `${m} min ${r} s` : `${m} min`;
}
function timeAgo(dt) {
  const s = (Date.now() - dt.getTime()) / 1000;
  if (s < 45) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min ago`;
  const d = Math.round(s / 86400);
  return d === 1 ? "yesterday" : `${d} days ago`;
}
const fmtDay = (iso) => parseLocal(iso).toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
const fmtWhen = (s) => {
  const d = parseLocal(s);
  const today = isoDate(new Date()) === s.slice(0, 10);
  return (today ? "Today" : d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" })) + " " + s.slice(11, 19);
};

async function get(path) {
  const r = await fetch(path, { cache: "no-store" });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText);
  return r.json();
}
async function post(path, body) {
  const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json", "X-Bark": "1" }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}

// ------------------------------------------------------------------ dogs & colours
function dogIds() { return state.info.dogs.map((d) => d.id); }
function seriesKeys(present = []) { // dogs in config order, then unknown, then anything else seen
  const keys = [...dogIds(), "unknown"];
  for (const k of present) if (!keys.includes(k) && !(k in NON_DOG)) keys.push(k);
  return keys;
}
function dogColor(id) {
  const i = state.dogIndex[id];
  return i !== undefined && i < 4 ? `var(--dog-${i + 1})` : "var(--unknown)";
}
function dogName(id) {
  const d = state.info.dogs.find((x) => x.id === id);
  return d ? d.name : id === "unknown" ? "Unknown dog" : NON_DOG[id] || id;
}
const swatch = (id) => `<span class="swatch" style="background:${dogColor(id)}"></span>`;
function dogCell(r) {
  const conf = r.label ? `<span class="tag" title="You labelled this clip">labelled</span>`
    : r.dog in NON_DOG || r.dog === "unknown" ? "" : `<span class="tag" title="Identification confidence">${Math.round(r.dog_confidence * 100)}%</span>`;
  const sw = r.dog in NON_DOG ? `<span class="swatch" style="border:1px solid var(--axis)"></span>` : swatch(r.dog);
  return `<span class="dogname">${sw}${esc(dogName(r.dog))} ${conf}</span>`;
}

// ------------------------------------------------------------------ audio
const player = $("#player");
let playingBtn = null;
const PLAY = `<svg viewBox="0 0 12 12"><path d="M2 1l9 5-9 5z"/></svg>`;
const STOP = `<svg viewBox="0 0 12 12"><rect x="2" y="2" width="8" height="8" rx="1"/></svg>`;
function playButton(clip) {
  return clip ? `<button class="play" data-clip="${esc(clip)}" title="Play the recording" aria-label="Play">${PLAY}</button>` : `<span class="muted" title="No clip saved">–</span>`;
}
document.addEventListener("click", (e) => {
  const b = e.target.closest(".play");
  if (!b) return;
  const same = playingBtn === b;
  stopPlaying();
  if (same) return;
  player.src = "/clips/" + b.dataset.clip.split("/").map(encodeURIComponent).join("/");
  player.play().catch((err) => alert("Can't play this clip: " + err.message));
  playingBtn = b; b.classList.add("playing"); b.innerHTML = STOP;
});
function stopPlaying() {
  player.pause();
  if (playingBtn) { playingBtn.classList.remove("playing"); playingBtn.innerHTML = PLAY; }
  playingBtn = null;
}
player.addEventListener("ended", stopPlaying);
player.addEventListener("error", () => { if (playingBtn) { stopPlaying(); alert("The clip could not be loaded (it may have been deleted after keep_clips_days)."); } });

// ------------------------------------------------------------------ tooltip
const tip = $("#tooltip");
function showTip(evt, html) {
  tip.innerHTML = html; tip.hidden = false;
  const w = tip.offsetWidth, h = tip.offsetHeight, m = 14;
  let x = evt.clientX + m, y = evt.clientY + m;
  if (x + w > innerWidth - 8) x = evt.clientX - w - m;
  if (y + h > innerHeight - 8) y = evt.clientY - h - m;
  tip.style.left = Math.max(8, x) + "px"; tip.style.top = Math.max(8, y) + "px";
}
const hideTip = () => { tip.hidden = true; };
const ttRow = (color, label, value) => `<div class="tt-row">${color ? `<span class="swatch" style="background:${color}"></span>` : ""}${esc(label)}<b>${value}</b></div>`;

// ------------------------------------------------------------------ SVG helpers
function el(tag, attrs = {}, parent) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== undefined && v !== null) e.setAttribute(k, v);
  if (parent) parent.appendChild(e);
  return e;
}
function niceScale(v, target = 4) {
  if (!(v > 0)) return { max: 1, step: 0.25 };
  const raw = v / target, p = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 5, 10].map((m) => m * p).find((x) => x >= raw);
  return { max: Math.ceil(v / step - 1e-9) * step, step };
}
function ticks(sc) { const out = []; for (let v = 0; v <= sc.max + 1e-9; v += sc.step) out.push(+v.toFixed(6)); return out; }
function roundedTop(x, y, w, h, r) {
  r = Math.min(r, w / 2, h);
  return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
}
function emptyChart(box, height, msg) {
  box.innerHTML = "";
  const s = el("svg", { viewBox: `0 0 ${box.clientWidth || 600} ${height}`, height }, box);
  el("text", { x: "50%", y: height / 2, "text-anchor": "middle", class: "empty" }, s).textContent = msg;
}

/* Line chart over time (live level / score). One series, so no legend entry for the line itself. */
function lineChart(box, o) {
  const W = box.clientWidth || 600, H = o.height, m = { l: 40, r: 12, t: 10, b: 22 };
  const pw = W - m.l - m.r, ph = H - m.t - m.b;
  const X = (t) => m.l + ((t - o.t0) / (o.t1 - o.t0)) * pw;
  const Y = (v) => m.t + ph - ((Math.min(Math.max(v, o.yMin), o.yMax) - o.yMin) / (o.yMax - o.yMin)) * ph;
  box.innerHTML = "";
  const s = el("svg", { viewBox: `0 0 ${W} ${H}`, height: H, role: "img", "aria-label": o.label }, box);
  // barking spans
  for (const [a, b] of o.bands || []) {
    const x0 = Math.max(m.l, X(a)), x1 = Math.min(m.l + pw, X(b));
    if (x1 > x0) el("rect", { x: x0, y: m.t, width: Math.max(2, x1 - x0), height: ph, style: "fill:var(--band)" }, s);
  }
  const g = el("g", { class: "grid" }, s);
  for (const v of o.yTicks) {
    el("line", { x1: m.l, x2: m.l + pw, y1: Y(v), y2: Y(v) }, g);
    el("text", { x: m.l - 6, y: Y(v) + 4, "text-anchor": "end" }, s).textContent = o.fmtY(v);
  }
  // time ticks every 2 minutes on round clock times
  const step = 120;
  for (let t = Math.ceil(o.t0 / step) * step; t <= o.t1; t += step) {
    const d = new Date(t * 1000);
    el("text", { x: X(t), y: H - 6, "text-anchor": "middle" }, s).textContent = `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }
  el("line", { x1: m.l, x2: m.l + pw, y1: m.t + ph, y2: m.t + ph, class: "baseline" }, s);
  if (o.threshold != null) {
    el("line", { x1: m.l, x2: m.l + pw, y1: Y(o.threshold), y2: Y(o.threshold), style: "stroke:var(--threshold);stroke-width:1.5;stroke-dasharray:5 4" }, s);
  }
  // the line, broken where data is missing
  let d = "", prev = null;
  for (const p of o.data) {
    if (p.t < o.t0) continue;
    d += (prev && p.t - prev.t < 3 ? "L" : "M") + X(p.t).toFixed(1) + "," + Y(o.value(p)).toFixed(1);
    prev = p;
  }
  if (d) el("path", { d, style: "fill:none;stroke:var(--line);stroke-width:2;stroke-linejoin:round;stroke-linecap:round" }, s);
  if (!o.data.length) el("text", { x: m.l + pw / 2, y: m.t + ph / 2, "text-anchor": "middle", class: "empty" }, s).textContent = o.emptyMsg || "Waiting for audio…";

  // hover: crosshair + tooltip on the nearest point
  const hl = el("line", { y1: m.t, y2: m.t + ph, class: "hl", visibility: "hidden" }, s);
  const dot = el("circle", { r: 4, style: "fill:var(--line);stroke:var(--surface);stroke-width:2", visibility: "hidden" }, s);
  const hit = el("rect", { x: m.l, y: m.t, width: pw, height: ph, class: "hit" }, s);
  const show = (clientX, evt) => {
    const r = s.getBoundingClientRect();
    const t = o.t0 + ((clientX - r.left) * (W / r.width) - m.l) / pw * (o.t1 - o.t0);
    let best = null;
    for (const p of o.data) if (!best || Math.abs(p.t - t) < Math.abs(best.t - t)) best = p;
    if (!best || Math.abs(best.t - t) > 5) { hl.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); hideTip(); return; }
    hl.setAttribute("x1", X(best.t)); hl.setAttribute("x2", X(best.t)); hl.setAttribute("visibility", "visible");
    dot.setAttribute("cx", X(best.t)); dot.setAttribute("cy", Y(o.value(best))); dot.setAttribute("visibility", "visible");
    if (evt) showTip(evt, o.tip(best));
  };
  hit.addEventListener("mousemove", (e) => { box._hoverX = e.clientX; box._hoverEvt = e; show(e.clientX, e); });
  hit.addEventListener("mouseleave", () => { box._hoverX = null; hideTip(); hl.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); });
  if (box._hoverX != null) show(box._hoverX, box._hoverEvt); // keep the hover through live redraws
}

/* Stacked bars (one stack per category), dogs stacked in fixed order. */
function stackedBars(box, o) {
  const W = box.clientWidth || 600, H = o.height, m = { l: 40, r: 8, t: 10, b: 24 };
  const pw = W - m.l - m.r, ph = H - m.t - m.b, n = o.cats.length;
  const totals = o.cats.map((_, i) => o.keys.reduce((a, k) => a + (o.value(i, k) || 0), 0));
  const sc = niceScale(Math.max(...totals, 0)), max = sc.max;
  if (!totals.some((v) => v > 0)) return emptyChart(box, H, o.emptyMsg || "No barking in this period");
  const Y = (v) => m.t + ph - (v / max) * ph;
  const band = pw / n, bw = Math.max(2, Math.min(band - 2, Math.max(band * 0.62, 3), 36));
  box.innerHTML = "";
  const s = el("svg", { viewBox: `0 0 ${W} ${H}`, height: H, role: "img", "aria-label": o.label }, box);
  for (const i of o.shade || []) el("rect", { x: m.l + i * band, y: m.t, width: band, height: ph, style: "fill:var(--surface-2)" }, s);
  const g = el("g", { class: "grid" }, s);
  for (const v of ticks(sc)) {
    el("line", { x1: m.l, x2: m.l + pw, y1: Y(v), y2: Y(v) }, g);
    el("text", { x: m.l - 6, y: Y(v) + 4, "text-anchor": "end" }, s).textContent = o.fmt(v);
  }
  const every = Math.max(1, Math.ceil(n * (o.labelWidth || 44) / pw));
  o.cats.forEach((c, i) => {
    const lbl = o.xLabel(i);
    if (lbl && i % every === 0) el("text", { x: m.l + i * band + band / 2, y: H - 6, "text-anchor": "middle" }, s).textContent = lbl;
  });
  const GAP = 2;
  o.cats.forEach((c, i) => {
    const x = m.l + i * band + (band - bw) / 2;
    let acc = 0;
    const segs = o.keys.map((k) => [k, o.value(i, k) || 0]).filter(([, v]) => v > 0);
    segs.forEach(([k, v], j) => {
      const y0 = Y(acc), y1 = Y(acc + v);
      let h = y0 - y1 - (j > 0 ? GAP : 0);
      h = Math.max(h, 1);
      const top = y0 - (j > 0 ? GAP : 0) - h;
      if (j === segs.length - 1) el("path", { d: roundedTop(x, top, bw, h, 4), style: `fill:${o.color(k)}` }, s);
      else el("rect", { x, y: top, width: bw, height: h, style: `fill:${o.color(k)}` }, s);
      acc += v;
    });
  });
  el("line", { x1: m.l, x2: m.l + pw, y1: m.t + ph, y2: m.t + ph, class: "baseline" }, s);
  // per-category hover target (full height, wider than the bar)
  const hl = el("rect", { y: m.t, height: ph, width: band, style: "fill:var(--ink);opacity:.05", visibility: "hidden" }, s);
  o.cats.forEach((c, i) => {
    const r = el("rect", { x: m.l + i * band, y: m.t, width: band, height: ph, class: "hit" }, s);
    r.addEventListener("mousemove", (e) => {
      hl.setAttribute("x", m.l + i * band); hl.setAttribute("visibility", "visible");
      const rows = o.keys.filter((k) => o.value(i, k)).map((k) => ttRow(o.color(k), o.name(k), o.fmt(o.value(i, k)))).join("");
      showTip(e, `<div class="tt-title">${esc(o.tipTitle(i))}</div>${rows || `<div class="muted">No barking</div>`}${o.keys.length > 1 && rows ? ttRow("", "Total", o.fmt(totals[i])) : ""}`);
    });
    r.addEventListener("mouseleave", () => { hideTip(); hl.setAttribute("visibility", "hidden"); });
  });
}

/* Weekday x hour heatmap, one sequential hue. */
function heatmap(box, o) {
  const W = box.clientWidth || 500, cols = 24, rows = 7;
  const m = { l: 36, r: 4, t: 4, b: 20 };
  const cw = (W - m.l - m.r) / cols, ch = Math.min(26, Math.max(14, cw));
  const H = m.t + rows * ch + m.b;
  let max = 0;
  for (let r = 0; r < rows; r++) for (let c = 0; c < cols; c++) max = Math.max(max, o.value(r, c));
  if (!max) return emptyChart(box, 160, "No barking in this period");
  box.innerHTML = "";
  const s = el("svg", { viewBox: `0 0 ${W} ${H}`, height: H, role: "img", "aria-label": o.label }, box);
  const step = (v) => (v <= 0 ? 0 : Math.min(7, 1 + Math.floor((v / max) * 6.999)));
  for (let r = 0; r < rows; r++) {
    el("text", { x: m.l - 6, y: m.t + r * ch + ch / 2 + 4, "text-anchor": "end" }, s).textContent = o.rows[r];
    for (let c = 0; c < cols; c++) {
      const v = o.value(r, c);
      const cell = el("rect", { x: m.l + c * cw + 1, y: m.t + r * ch + 1, width: cw - 2, height: ch - 2, rx: 2,
        style: `fill:var(--seq-${step(v)})` }, s);
      cell.addEventListener("mousemove", (e) => showTip(e, `<div class="tt-title">${o.rowsLong[r]} ${pad(c)}:00–${pad(c)}:59</div>${ttRow("", o.metricName, o.fmt(v))}`));
      cell.addEventListener("mouseleave", hideTip);
    }
  }
  for (let c = 0; c < cols; c += 3) el("text", { x: m.l + c * cw + cw / 2, y: H - 5, "text-anchor": "middle" }, s).textContent = pad(c);
  return max;
}

// ------------------------------------------------------------------ tabs
function showTab(name) {
  if (!["live", "log", "reports"].includes(name)) name = state.info?.live ? "live" : "reports";
  $$(".tab").forEach((t) => (t.hidden = t.id !== "tab-" + name));
  $$(".tabs a").forEach((a) => a.classList.toggle("active", a.dataset.tab === name));
  hideTip();
  if (name === "log") { loadLog(); loadTrain(); }
  if (name === "reports") loadReport();
  if (name === "live") renderLive();
}
window.addEventListener("hashchange", () => showTab(location.hash.slice(1)));
window.addEventListener("resize", () => {
  clearTimeout(state._rz);
  state._rz = setTimeout(() => { renderLive(); if (state.report) renderReport(); }, 150);
});
const visible = (name) => !$("#tab-" + name).hidden;

// ------------------------------------------------------------------ status pill
function setPill(kind, text) {
  const p = $("#status-pill");
  p.className = "pill " + kind;
  $(".txt", p).textContent = text;
}
function updatePill() {
  if (!state.info.live) return setPill("", "Log & reports only");
  if (!state.es) return setPill("", "Connecting…");
  if (state.es.readyState === 2) return setPill("bad", "Disconnected");
  if (state.status.mic_silent) return setPill("bad", "Microphone silent");
  if (Date.now() - state.lastTick > 6000) return setPill("bad", state.lastTick ? "No audio" : "Connecting…");
  const last = state.points[state.points.length - 1];
  if (last && last.barking) return setPill("barking", "Barking now");
  setPill("ok", "Listening");
}
setInterval(() => { if (state.info) { updatePill(); updateLastAgo(); } }, 1000);

// ------------------------------------------------------------------ LIVE
async function startLive() {
  if (!state.info.live) {
    $("#live-off").hidden = false;
    $$("#tab-live .tiles, #tab-live .card").forEach((e) => (e.hidden = true));
    return;
  }
  await refreshLive();
  const es = new EventSource("/api/stream");
  state.es = es;
  es.onmessage = (m) => {
    const ev = JSON.parse(m.data);
    if (ev.type === "tick") {
      state.lastTick = Date.now();
      state.points.push(ev);
      const cut = ev.t - LIVE_WINDOW_S;
      while (state.points.length && state.points[0].t < cut) state.points.shift();
      updateNow(ev);
      queueRender();
    } else if (ev.type === "episode") {
      refreshLive(ev.row);
      if (visible("log") && state.logOffset === 0) loadLog();
    } else if (ev.type === "status") {
      state.status = ev.status;
      renderStatus();
    }
  };
  es.onerror = () => updatePill();
}

async function refreshLive(newRow) {
  const snap = await get("/api/live");
  if (!snap.live) return;
  state.status = snap.status;
  if (!state.points.length) state.points = snap.points;
  if (snap.points.length) state.lastTick = Date.now();
  state.today = snap.today; state.last = snap.last; state.recent = snap.recent;
  renderStatus(); renderToday(); updateLastAgo(); renderRecent(newRow);
  const p = state.points[state.points.length - 1];
  if (p) updateNow(p);
  queueRender();
}

function queueRender() {
  if (state.renderQueued) return;
  state.renderQueued = true;
  requestAnimationFrame(() => { state.renderQueued = false; renderLive(); });
}

function updateNow(p) {
  $("#now-level").textContent = num(p.level, 1);
  $("#now-top").textContent = p.top === "quiet" ? "Too quiet to analyse" : `Main sound: ${p.top}`;
  const tile = $("#now-state-tile");
  if (p.barking) {
    $("#now-state").textContent = "Barking";
    $("#now-state").classList.add("barking"); tile.classList.add("barking");
    const thr = state.status.score_threshold ?? state.info.score_threshold;
    $("#now-state-sub").textContent = `for ${fmtDur(p.t - p.episode_start)} · ${p.score >= thr ? `dog score ${num(p.score, 2)}` : "pause between barks"}`;
  } else {
    $("#now-state").textContent = "Quiet";
    $("#now-state").classList.remove("barking"); tile.classList.remove("barking");
    $("#now-state-sub").textContent = "No barking right now";
  }
}

function renderStatus() {
  const st = state.status;
  $("#mic-alert").hidden = !st.mic_silent;
  const parts = [st.source && `Input: ${st.source}`, st.samplerate && `${st.samplerate} Hz`, st.channels && `${st.channels} ch`,
    st.method && `detector: ${st.method === "yamnet" ? "YAMNet" : st.method}`,
    `dog model: ${st.model ? "trained" : "not trained yet (Log tab)"}`,
    st.overflows ? `${st.overflows} audio overflows` : null,
    st.started && `running since ${new Date(st.started * 1000).toLocaleString()}`];
  $("#live-foot").textContent = parts.filter(Boolean).join(" · ");
  updatePill();
}

function renderToday() {
  const rows = state.today || [];
  const byDog = Object.fromEntries(rows.map((r) => [r.dog, r]));
  const keys = seriesKeys(rows.map((r) => r.dog)).filter((k) => byDog[k] || dogIds().includes(k));
  const html = keys.map((k) => {
    const r = byDog[k];
    return `<div class="row">${swatch(k)}${esc(dogName(k))}<b>${r ? `${r.episodes} event${r.episodes > 1 ? "s" : ""} · ${fmtDur(r.seconds)}` : "–"}</b></div>`;
  }).join("");
  $("#today-dogs").innerHTML = html || `<span class="muted">No barking today</span>`;
}

function updateLastAgo() {
  if (!state.info?.live) return;
  const l = state.last;
  if (!l) { $("#last-ago").textContent = "None yet"; $("#last-sub").textContent = " "; return; }
  $("#last-ago").textContent = timeAgo(parseLocal(l.start_time));
  $("#last-sub").innerHTML = `${swatch(l.dog)} ${esc(dogName(l.dog))} · ${num(l.peak_dba, 1)} dB(A) · ${l.barks} bark${l.barks > 1 ? "s" : ""}`;
}

function renderRecent(newRow) {
  const rows = state.recent || [];
  const t = $("#recent-table");
  t.innerHTML = `<thead><tr><th>When</th><th>Dog</th><th class="num">Duration</th><th class="num">Barks</th><th class="num">Peak dB(A)</th><th></th></tr></thead><tbody>${
    rows.length ? rows.map((r) => `<tr class="${newRow && newRow.start_time === r.start_time ? "new" : ""}"><td>${fmtWhen(r.start_time)}</td><td>${dogCell(r)}</td>
      <td class="num">${fmtDur(r.duration_s)}</td><td class="num">${r.barks}</td><td class="num">${num(r.peak_dba, 1)}</td><td>${playButton(r.clip)}</td></tr>`).join("")
      : `<tr class="empty-row"><td colspan="6">No barking logged yet.</td></tr>`}</tbody>`;
}

function barkSpans(points) {
  const spans = [];
  let a = null, prev = null;
  for (const p of points) {
    if (p.barking && a === null) a = p.episode_start ?? p.t;
    if (!p.barking && a !== null) { spans.push([a, prev.t]); a = null; }
    prev = p;
  }
  if (a !== null && prev) spans.push([a, prev.t]);
  return spans;
}

function renderLive() {
  if (!state.info?.live || !visible("live")) return;
  const now = state.points.length ? state.points[state.points.length - 1].t : Date.now() / 1000;
  const t0 = now - LIVE_WINDOW_S, pts = state.points, bands = barkSpans(pts);
  const lv = pts.map((p) => p.level);
  const yMax = Math.max(90, Math.ceil(Math.max(...lv, 0) / 10) * 10), yMin = Math.min(20, Math.floor(Math.min(...lv, 100) / 10) * 10);
  const step = (yMax - yMin) > 60 ? 20 : 10;
  const yt = []; for (let v = Math.ceil(yMin / step) * step; v <= yMax; v += step) yt.push(v);
  const tipFor = (p) => `<div class="tt-title">${new Date(p.t * 1000).toLocaleTimeString()}</div>${ttRow("var(--line)", "Level", num(p.level, 1) + " dB(A)")}${ttRow("", "Dog score", num(p.score, 2))}${ttRow("", "Main sound", esc(p.top))}${p.barking ? `<div class="tt-row"><span class="swatch" style="background:var(--band);border:1px solid var(--dog-2)"></span>Barking episode</div>` : ""}`;
  lineChart($("#level-chart"), { data: pts, t0, t1: now, yMin, yMax, yTicks: yt, value: (p) => p.level, threshold: state.status.min_level_db ?? state.info.min_level_db,
    bands, height: 200, fmtY: (v) => v, tip: tipFor, label: "Sound level over the last 10 minutes" });
  lineChart($("#score-chart"), { data: pts, t0, t1: now, yMin: 0, yMax: 1, yTicks: [0, 0.25, 0.5, 0.75, 1], value: (p) => p.score,
    threshold: state.status.score_threshold ?? state.info.score_threshold, bands, height: 130, fmtY: (v) => v.toFixed(2), tip: tipFor,
    label: "Dog score over the last 10 minutes" });
}

function liveLegends() {
  $("#level-legend").innerHTML = `<span><span class="ln"></span>Level, dB(A)</span><span><span class="dash"></span>Analysed above ${num(state.info.min_level_db)} dB(A)</span><span><span class="band"></span>Barking episode</span>`;
  $("#score-legend").innerHTML = `<span><span class="ln"></span>Dog score</span><span><span class="dash"></span>Counts as a bark above ${num(state.info.score_threshold, 2)}</span><span><span class="band"></span>Barking episode</span>`;
}

// ------------------------------------------------------------------ LOG
const logForm = $("#log-filters");
function logParams(extra = {}) {
  const p = new URLSearchParams();
  for (const [k, v] of new FormData(logForm)) if (v) p.set(k, v);
  for (const [k, v] of Object.entries(extra)) p.set(k, v);
  return p;
}
function initLog() {
  const opts = [["", "All events"], ["dogs", "All dogs (not false alarms)"], ...state.info.dogs.map((d) => [d.id, d.name]),
    ["unknown", "Unknown dog"], ["not_a_dog", "Not a dog"], ["mixed", "Mixed / several dogs"]];
  $("#log-dog").innerHTML = opts.map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join("");
  logForm.addEventListener("change", () => { state.logOffset = 0; loadLog(); });
  logForm.addEventListener("submit", (e) => e.preventDefault());
  $("#log-reset").onclick = () => { logForm.reset(); state.logOffset = 0; loadLog(); };
  $("#log-prev").onclick = () => { state.logOffset = Math.max(0, state.logOffset - PAGE); loadLog(); };
  $("#log-next").onclick = () => { state.logOffset += PAGE; loadLog(); };
  $("#train-btn").onclick = startTraining;
}
function labelSelect(r) {
  if (!r.clip) return `<span class="muted">–</span>`;
  const opts = [["", "—"], ...state.info.dogs.map((d) => [d.id, d.name]), ["not_a_dog", "Not a dog"], ["mixed", "Mixed / several"]];
  return `<select class="label-select" data-clip="${esc(r.clip)}" aria-label="Label">${opts.map(([v, t]) => `<option value="${esc(v)}"${(r.label || "") === v ? " selected" : ""}>${esc(t)}</option>`).join("")}</select>`;
}
async function loadLog() {
  const p = logParams({ limit: PAGE, offset: state.logOffset });
  $("#log-export").href = "/api/export.csv?" + logParams().toString();
  let data;
  try { data = await get("/api/episodes?" + p); } catch (e) { $("#log-count").textContent = "Error: " + e.message; return; }
  state.logTotal = data.total;
  $("#log-count").textContent = `${num(data.total)} event${data.total === 1 ? "" : "s"}`;
  const from = data.total ? data.offset + 1 : 0, to = data.offset + data.rows.length;
  $("#log-page").textContent = data.total ? `${from}–${to} of ${num(data.total)}` : "";
  $("#log-prev").disabled = data.offset === 0;
  $("#log-next").disabled = to >= data.total;
  $("#log-table").innerHTML = `<thead><tr><th>When</th><th>Dog</th><th class="num">Duration</th><th class="num">Barks</th>
    <th class="num" title="Loudest moment (125 ms)">Peak dB(A)</th><th class="num" title="Average level">Avg dB(A)</th><th></th><th>Clip</th><th>Label</th></tr></thead><tbody>${
    data.rows.length ? data.rows.map((r) => `<tr><td>${fmtWhen(r.start_time)}</td><td class="dogtd">${dogCell(r)}</td>
      <td class="num">${fmtDur(r.duration_s)}</td><td class="num">${r.barks}</td><td class="num">${num(r.peak_dba, 1)}</td><td class="num">${num(r.leq_dba, 1)}</td>
      <td>${r.night ? `<span class="tag">night</span>` : ""}</td><td>${playButton(r.clip)}</td><td>${labelSelect(r)}</td></tr>`).join("")
      : `<tr class="empty-row"><td colspan="9">No events match these filters.</td></tr>`}</tbody>`;
}
document.addEventListener("change", async (e) => {
  const s = e.target.closest(".label-select");
  if (!s) return;
  e.stopPropagation();
  s.disabled = true;
  try {
    await post("/api/label", { clip: s.dataset.clip, label: s.value });
    const tr = s.closest("tr");
    if (s.value) $(".dogtd", tr).innerHTML = dogCell({ dog: s.value, label: s.value, dog_confidence: 1 });
    else $(".dogtd", tr).querySelector(".tag")?.remove();
    loadTrain();
  } catch (err) { alert("Could not save the label: " + err.message); }
  s.disabled = false;
}, true);

async function loadTrain() {
  const st = await get("/api/train");
  const keys = [...dogIds(), "not_a_dog", "mixed"];
  $("#label-counts").innerHTML = "Labelled clips: " + keys.map((k) => `<span>${k in NON_DOG ? "" : swatch(k)}${esc(dogName(k))} <b>${st.labels[k] || 0}</b></span>`).join("");
  $("#train-btn").disabled = st.running;
  $("#train-btn").textContent = st.running ? "Training…" : "Train dog model";
  if (st.output || st.running) { $("#train-out").hidden = false; $("#train-out").textContent = st.running ? "Training… (this takes a few seconds per 100 clips)" : st.output; }
  if (st.running) setTimeout(loadTrain, 1000);
  else if (state._wasTraining) { state._wasTraining = false; loadLog(); state.info = await get("/api/info"); }
}
async function startTraining() {
  try { await post("/api/train", {}); state._wasTraining = true; loadTrain(); } catch (e) { alert(e.message); }
}

// ------------------------------------------------------------------ REPORTS
function initReports() {
  $$("#rep-range button").forEach((b) => (b.onclick = () => setRange(+b.dataset.days)));
  $$("#rep-metric button").forEach((b) => (b.onclick = () => { state.metric = b.dataset.metric; markSeg(); if (state.report) renderReport(); }));
  $("#rep-from").onchange = $("#rep-to").onchange = () => { state.rangeDays = null; markSeg(); loadReport(); };
  setRange(30, false);
}
function setRange(days, load = true) {
  state.rangeDays = days;
  const to = new Date(), from = new Date();
  from.setDate(to.getDate() - (days - 1));
  $("#rep-to").value = isoDate(to);
  $("#rep-from").value = days >= 3650 ? "" : isoDate(from);
  markSeg();
  if (load) loadReport();
}
function markSeg() {
  $$("#rep-range button").forEach((b) => b.classList.toggle("on", +b.dataset.days === state.rangeDays));
  $$("#rep-metric button").forEach((b) => b.classList.toggle("on", b.dataset.metric === state.metric));
}
async function loadReport() {
  const from = $("#rep-from").value || "all", to = $("#rep-to").value || isoDate(new Date());
  $("#rep-export").href = `/api/export.csv?dog=dogs&${from === "all" ? "" : "from=" + from + "&"}to=${to}`;
  try { state.report = await get(`/api/report?from=${from}&to=${to}`); } catch (e) { $("#rep-tiles").textContent = "Error: " + e.message; return; }
  if (from === "all") $("#rep-from").value = state.report.from;
  renderReport();
}

const METRIC = {
  episodes: { name: "Events", unit: "events", fmt: (v) => num(v) },
  barks: { name: "Barks", unit: "barks", fmt: (v) => num(v) },
  minutes: { name: "Minutes of barking", unit: "min", fmt: (v) => (v < 10 ? num(v, 1) : num(v)) },
};

function renderReport() {
  const R = state.report, M = METRIC[state.metric], key = state.metric;
  const present = [...new Set(R.totals.map((t) => t.dog))];
  const keys = seriesKeys(present).filter((k) => present.includes(k) || dogIds().includes(k));
  const legend = keys.map((k) => `<span>${swatch(k)}${esc(dogName(k))}</span>`).join("");
  const [ns, ne] = state.info.night;
  $("#rep-title").textContent = `Dog barking report · ${fmtDay(R.from)} – ${fmtDay(R.to)} (${R.days} day${R.days > 1 ? "s" : ""})`;
  $("#rep-foot").textContent = `${R.from} to ${R.to}. Night = ${ns}–${ne}. Events you labelled "Not a dog" or "Mixed" are left out. Generated ${new Date().toLocaleString()}.`;

  // ---- tiles per dog
  const tot = Object.fromEntries(R.totals.map((t) => [t.dog, t]));
  $("#rep-tiles").innerHTML = keys.map((k) => {
    const t = tot[k] || {};
    const v = t[key] || 0;
    return `<div class="tile"><div class="tile-label">${swatch(k)}${esc(dogName(k))}</div>
      <div class="tile-value">${M.fmt(v)}<span class="unit">${M.unit}</span></div>
      <dl><dt>Events</dt><dd>${num(t.episodes || 0)}</dd><dt>Barks</dt><dd>${num(t.barks || 0)}</dd>
      <dt>Time barking</dt><dd>${fmtDur((t.minutes || 0) * 60)}</dd>
      <dt>At night</dt><dd>${num(t.night_episodes || 0)} events · ${fmtDur((t.night_minutes || 0) * 60)}</dd>
      <dt>Loudest</dt><dd>${t.max_peak ? num(t.max_peak, 1) + " dB(A)" : "–"}</dd>
      <dt>Days with barking</dt><dd>${num(t.days_with_barking || 0)} of ${R.days}</dd>
      <dt>Average per day</dt><dd>${num(v / R.days, 1)} ${M.unit}</dd></dl></div>`;
  }).join("") || `<div class="notice">No barking logged in this period.</div>`;

  // ---- per day (or per week for long periods)
  const byWeek = R.days > 92;
  const cats = [];
  const idx = {};
  for (let d = parseLocal(R.from); isoDate(d) <= R.to; d.setDate(d.getDate() + 1)) {
    let c = isoDate(d);
    if (byWeek) { const w = new Date(d); w.setDate(w.getDate() - ((w.getDay() + 6) % 7)); c = isoDate(w); }
    if (!(c in idx)) { idx[c] = cats.length; cats.push(c); }
  }
  const daily = cats.map(() => ({}));
  for (const r of R.daily) {
    let c = r.date;
    if (byWeek) { const w = parseLocal(c); w.setDate(w.getDate() - ((w.getDay() + 6) % 7)); c = isoDate(w); }
    const i = idx[c]; if (i === undefined) continue;
    daily[i][r.dog] = (daily[i][r.dog] || 0) + r[key];
  }
  $("#daily-title").textContent = `${M.name} per ${byWeek ? "week" : "day"}`;
  $("#daily-legend").innerHTML = legend;
  stackedBars($("#daily-chart"), { cats, keys, value: (i, k) => daily[i][k], color: dogColor, name: dogName, fmt: M.fmt, height: 230,
    labelWidth: 52, label: `${M.name} per day`,
    xLabel: (i) => { const d = parseLocal(cats[i]); return R.days <= 14 ? d.toLocaleDateString(undefined, { weekday: "short", day: "numeric" }) : `${d.getDate()}/${d.getMonth() + 1}`; },
    tipTitle: (i) => byWeek ? `Week of ${fmtDay(cats[i])}` : fmtDay(cats[i]) });
  $("#daily-table").innerHTML = `<thead><tr><th>${byWeek ? "Week of" : "Day"}</th>${keys.map((k) => `<th class="num">${esc(dogName(k))}</th>`).join("")}<th class="num">Total</th></tr></thead><tbody>${
    cats.map((c, i) => `<tr><td>${fmtDay(c)}</td>${keys.map((k) => `<td class="num">${M.fmt(daily[i][k] || 0)}</td>`).join("")}<td class="num">${M.fmt(keys.reduce((a, k) => a + (daily[i][k] || 0), 0))}</td></tr>`).join("")}</tbody>`;

  // ---- hour of day
  const hourly = Array.from({ length: 24 }, () => ({}));
  for (const r of R.hourly) hourly[r.hour][r.dog] = r[key];
  const nh = (s) => +s.split(":")[0];
  const night = [];
  for (let h = 0; h < 24; h++) { const a = nh(ns), b = nh(ne); if (a > b ? h >= a || h < b : h >= a && h < b) night.push(h); }
  $("#hourly-title").textContent = `${M.name} by time of day`;
  $("#hourly-legend").innerHTML = legend + `<span><span class="swatch" style="background:var(--surface-2);border:1px solid var(--axis)"></span>Night</span>`;
  stackedBars($("#hourly-chart"), { cats: [...Array(24).keys()], keys, value: (i, k) => hourly[i][k], color: dogColor, name: dogName, fmt: M.fmt,
    height: 220, shade: night, labelWidth: 30, label: `${M.name} by hour of day`, xLabel: (i) => (i % 3 === 0 ? pad(i) : null),
    tipTitle: (i) => `${pad(i)}:00–${pad(i)}:59${night.includes(i) ? " (night)" : ""}` });
  $("#hourly-table").innerHTML = `<thead><tr><th>Hour</th>${keys.map((k) => `<th class="num">${esc(dogName(k))}</th>`).join("")}</tr></thead><tbody>${
    hourly.map((h, i) => `<tr><td>${pad(i)}:00</td>${keys.map((k) => `<td class="num">${M.fmt(h[k] || 0)}</td>`).join("")}</tr>`).join("")}</tbody>`;

  // ---- weekday x hour (all dogs)
  const heat = Array.from({ length: 7 }, () => Array(24).fill(0));
  for (const r of R.heatmap) heat[(r.wd + 6) % 7][r.hour] += r[key]; // SQLite: 0 = Sunday -> Monday first
  const wdShort = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  const wdLong = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
  $("#heat-title").textContent = `${M.name} by weekday and hour · all dogs`;
  const max = heatmap($("#heat-chart"), { rows: wdShort, rowsLong: wdLong, value: (r, c) => heat[r][c], fmt: M.fmt, metricName: M.name,
    label: `${M.name} by weekday and hour` });
  $("#heat-legend").innerHTML = max ? `<span>0</span>${[1, 2, 3, 4, 5, 6, 7].map((i) => `<span class="swatch" style="background:var(--seq-${i});margin:0 -4px"></span>`).join("")}<span style="margin-left:4px">${M.fmt(max)}</span>` : "";

  // ---- top lists
  const list = (rows) => `<thead><tr><th>When</th><th>Dog</th><th class="num">Peak dB(A)</th><th class="num">Duration</th><th class="num">Barks</th><th></th></tr></thead><tbody>${
    rows.length ? rows.map((r) => `<tr><td>${fmtWhen(r.start_time)}${r.night ? ` <span class="tag">night</span>` : ""}</td><td>${dogCell(r)}</td>
      <td class="num">${num(r.peak_dba, 1)}</td><td class="num">${fmtDur(r.duration_s)}</td><td class="num">${r.barks}</td><td>${playButton(r.clip)}</td></tr>`).join("")
      : `<tr class="empty-row"><td colspan="6">Nothing in this period.</td></tr>`}</tbody>`;
  $("#loudest-table").innerHTML = list(R.loudest);
  $("#longest-table").innerHTML = list(R.longest);
}

// ------------------------------------------------------------------ start
(async function init() {
  try { state.info = await get("/api/info"); } catch (e) { setPill("bad", "Can't reach bark"); return; }
  state.info.dogs.forEach((d, i) => (state.dogIndex[d.id] = i));
  liveLegends(); initLog(); initReports();
  showTab(location.hash.slice(1));
  startLive();
  // Without the live stream, refresh the visible lists now and then.
  setInterval(() => { if (!state.info.live && visible("log") && state.logOffset === 0) loadLog(); }, 60000);
})();
