"use strict";
// Shared by every view: state, mic capture, playback, API helpers, result renderers.
const $ = id => document.getElementById(id);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const sleep = ms => new Promise(r => setTimeout(r, ms));
const store = {
  get(k, d) { try { const v = localStorage.getItem("pl." + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem("pl." + k, JSON.stringify(v)); } catch {} },
};
const CAL_SENT = {
  "pt-br": "Eu moro numa cidade grande e gosto de caminhar pela manhã, antes do trabalho.",
  "cmn": "我们今天下午三点在学校门口见面，然后一起去图书馆看书。",
};
const S = {
  lang: store.get("lang", "cmn"), mode: store.get("mode", "deck"), voice: store.get("voice", "female"),
  slow: store.get("slow", false), drills: {}, idx: 0, items: [], refs: {},
  takeUrl: null, cal: store.get("cal", null), target: "a", randomTarget: store.get("random", false),
  streak: 0, busy: false, history: [], pushed: [], last: null, source: "ui",
};
const otherVoice = v => v === "female" ? "male" : "female";
const langAttr = lang => lang === "cmn" ? "zh" : "pt";

// ------------------------------------------------------------------ audio capture
const A = { ctx: null, stream: null, node: null, recording: false, chunks: [], pre: [], preLen: 0, sr: 48000,
  meter: 0, t0: 0, onBlock: null, handler: null };
const PREROLL_S = 0.25, MAX_TAKE_S = 12;
const workletSrc = `class C extends AudioWorkletProcessor{constructor(){super();this.b=new Float32Array(1024);this.n=0}
process(i){const c=i[0]&&i[0][0];if(c)for(let k=0;k<c.length;k++){this.b[this.n++]=c[k];if(this.n===this.b.length){this.port.postMessage(this.b.slice(0));this.n=0}}return true}}
registerProcessor('cap',C);`;

async function openMic() {
  if (A.ctx) return;
  A.stream = await navigator.mediaDevices.getUserMedia({ audio: {
    echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 1 } });
  A.ctx = new AudioContext();
  A.sr = A.ctx.sampleRate;
  await A.ctx.audioWorklet.addModule(URL.createObjectURL(new Blob([workletSrc], { type: "application/javascript" })));
  const src = A.ctx.createMediaStreamSource(A.stream);
  A.node = new AudioWorkletNode(A.ctx, "cap");
  const mute = A.ctx.createGain(); mute.gain.value = 0;
  src.connect(A.node); A.node.connect(mute); mute.connect(A.ctx.destination);
  A.node.port.onmessage = e => onBlock(e.data);
  await A.ctx.resume();
  const label = A.stream.getAudioTracks()[0]?.label || "";
  if (/airpods|hands-?free|headset|bluetooth/i.test(label)) status(`“${label}” looks like a Bluetooth mic (low quality). Prefer the built-in or a USB mic.`, true);
}
function onBlock(buf) {
  let pk = 0; for (let i = 0; i < buf.length; i++) { const a = Math.abs(buf[i]); if (a > pk) pk = a; }
  A.meter = Math.max(pk, A.meter * 0.85);
  const db = A.meter > 0 ? 20 * Math.log10(A.meter) : -60;
  $("meterBar").style.width = Math.max(0, Math.min(100, (db + 60) / 60 * 100)) + "%";
  $("meterBar").classList.toggle("hot", db > -1);
  if (A.recording) {
    A.chunks.push(buf);
    if ((performance.now() - A.t0) / 1000 > MAX_TAKE_S) stopRec();
  } else {
    A.pre.push(buf); A.preLen += buf.length;
    while (A.preLen - A.pre[0].length > PREROLL_S * A.sr) A.preLen -= A.pre.shift().length;
  }
  if (A.onBlock) A.onBlock(buf);
}
function setRecUi(live) {
  for (const b of document.querySelectorAll(".rec")) {
    b.classList.toggle("live", live);
    const l = b.querySelector(".lbl"); if (l) l.textContent = live ? "● Recording… release to score" : (b.dataset.idle || "● Hold to record");
  }
}
// The active view decides what a take is scored against: recHandler() -> async (blob) => result | null
async function startRec() {
  if (A.recording || S.busy) return;
  const h = recHandler();
  if (!h) { status("Nothing to record on this card."); return; }
  try { await openMic(); } catch (e) { status("Microphone unavailable: " + e.message, true); return; }
  stopPlayback();
  A.handler = h;
  A.chunks = A.pre.slice(); A.pre = []; A.preLen = 0;   // include the pre-roll so onsets aren't clipped
  A.recording = true; A.t0 = performance.now();
  setRecUi(true); status("Recording…");
}
async function stopRec() {
  if (!A.recording) return;
  A.recording = false; setRecUi(false);
  const pcm = concat(A.chunks); A.chunks = [];
  const h = A.handler; A.handler = null;
  if (pcm.length < 0.3 * A.sr) { status("Too short: hold Space while you speak.", true); return; }
  const x16 = await resample(pcm, A.sr, 16000);
  await runTake(h, encodeWav(x16, 16000));
}
async function runTake(h, blob) {
  if (S.takeUrl) URL.revokeObjectURL(S.takeUrl);
  S.takeUrl = URL.createObjectURL(blob);
  S.busy = true; status("Scoring…");
  const t0 = performance.now();
  try {
    const r = await h(blob);
    const el = $("status");   // keep a message the card set while handling the take (e.g. focus feedback)
    if (r && r.timing_ms && (!el || el.textContent === "Scoring…")) status(`Scored in ${Math.round(performance.now() - t0)} ms (model ${r.timing_ms.total} ms)`);
  } catch (e) { status("Scoring failed: " + e.message, true); }
  finally {
    S.busy = false;
    const f = S.afterScore; S.afterScore = null;   // navigation requested while this take was scoring
    if (f) f();
  }
}
function bindRec(btn) {
  if (!btn) return;
  btn.onpointerdown = e => { e.preventDefault(); btn.setPointerCapture(e.pointerId); startRec(); };
  btn.onpointerup = btn.onpointercancel = () => stopRec();
}
const recBtn = (label = "● Hold to record", key = "Space") =>
  `<button class="btn primary rec" data-idle="${esc(label)}"><span class="lbl">${esc(label)}</span><kbd>${key}</kbd></button>`;
function concat(chunks) { const n = chunks.reduce((a, c) => a + c.length, 0); const o = new Float32Array(n); let k = 0; for (const c of chunks) { o.set(c, k); k += c.length; } return o; }
async function resample(x, from, to) {
  if (from === to) return x;
  const oc = new OfflineAudioContext(1, Math.ceil(x.length * to / from), to);
  const b = oc.createBuffer(1, x.length, from); b.copyToChannel(x, 0);
  const s = oc.createBufferSource(); s.buffer = b; s.connect(oc.destination); s.start();
  return (await oc.startRendering()).getChannelData(0);
}
function encodeWav(x, sr) {
  const buf = new ArrayBuffer(44 + x.length * 2), v = new DataView(buf);
  const w = (o, s) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
  w(0, "RIFF"); v.setUint32(4, 36 + x.length * 2, true); w(8, "WAVE"); w(12, "fmt "); v.setUint32(16, 16, true);
  v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, sr, true); v.setUint32(28, sr * 2, true);
  v.setUint16(32, 2, true); v.setUint16(34, 16, true); w(36, "data"); v.setUint32(40, x.length * 2, true);
  for (let i = 0; i < x.length; i++) { const s = Math.max(-1, Math.min(1, x[i])); v.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true); }
  return new Blob([buf], { type: "audio/wav" });
}

// ------------------------------------------------------------------ playback
// play() resolves true when the clip ends, false when interrupted (so sequences can abort).
let player = null, playerDone = null;
function stopPlayback() { if (player) { player.pause(); player = null; } if (playerDone) { const d = playerDone; playerDone = null; d(false); } }
function play(url) {
  return new Promise(res => {
    stopPlayback(); if (!url) return res(false);
    const p = new Audio(url); player = p; playerDone = res;
    const fin = ok => { if (player === p) { player = null; playerDone = null; } res(ok); };
    p.onended = () => fin(true); p.onerror = () => fin(false);
    p.play().catch(() => { fin(false); status("Audio was blocked by the browser: press R (or click ▶) to play.", false); });
  });
}
async function playText(text, o = {}) { const r = await ensureRef(text, o); return r ? play(r.audio_url) : false; }
async function playMine() { if (S.takeUrl) return play(S.takeUrl); status("No take yet: hold Space and speak."); return false; }
async function playSeq(items, gap = 350) {      // [{text, voice?, slow?}]
  for (const it of items) {
    if (!(await playText(it.text, it))) return false;
    await sleep(gap);
  }
  return true;
}

// ------------------------------------------------------------------ data
async function api(path, opts) {
  const r = await fetch(path, opts);
  if (!r.ok) {
    let m = r.statusText;
    try { const j = await r.json(); m = typeof j.detail === "string" ? j.detail : (j.detail?.message || JSON.stringify(j.detail)); } catch {}
    throw new Error(m);
  }
  return r.json();
}
const postJSON = (path, body) => api(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
async function ensureRef(text, o = {}) {
  const lang = o.lang || S.lang, voice = o.voice || S.voice, slow = o.slow ?? S.slow;
  const key = `${lang}|${voice}|${slow}|${text}`;
  if (S.refs[key]) return S.refs[key];
  try {
    const r = await postJSON("/api/tts", { lang, text, voice, slow, ui: 1 });
    S.refs[key] = r; return r;
  } catch (e) { status("Reference audio unavailable (offline?): " + e.message, true); return null; }
}
function takeForm(blob, fields) {
  const fd = new FormData();
  fd.append("audio", blob, "take.wav"); fd.append("source", S.source); fd.append("voice", S.voice); fd.append("slow", S.slow ? "1" : "0");
  if (S.cal) { fd.append("baseline_hz", S.cal.baseline_hz); fd.append("pitch_span_st", S.cal.pitch_span_st); }
  for (const [k, v] of Object.entries(fields)) if (v !== undefined && v !== null) fd.append(k, v);
  return fd;
}
const scoreShadow = (blob, lang, text, extra = {}) => api("/api/score", { method: "POST", body: takeForm(blob, { lang, text, ...extra }) });
const scorePair = (blob, lang, a, b, intended, extra = {}) =>
  api("/api/score-pair", { method: "POST", body: takeForm(blob, { lang, text_a: a, text_b: b, intended, ...extra }) });

// ------------------------------------------------------------------ rendering helpers
function status(msg, err) { const el = $("status"); if (!el) return; el.textContent = msg || ""; el.classList.toggle("error", !!err); }
function setKeys(html) { $("keys").innerHTML = html; }
const K = k => `<kbd>${k}</kbd>`;
// Ruby pinyin over each hanzi (surface = post-sandhi form). Given the original text, punctuation
// and spaces are kept in place; units only cover syllables.
const HANZI = /[㐀-鿿豈-﫿]/;
function rubyText(units, text) {
  const r = u => `<ruby>${esc(u.text)}<rt>${esc(u.surface || u.pinyin || "")}</rt></ruby>`;
  if (!text) return units.map(r).join("");
  let k = 0, out = "";
  for (const ch of text) {
    if (HANZI.test(ch) && k < units.length && units[k].text === ch) out += r(units[k++]);
    else out += esc(ch);
  }
  return k === units.length ? out : units.map(r).join("");
}
// Target-language text with ruby pinyin (cmn) and optional IPA / sandhi lines.
function annText(text, ann, o = {}) {
  const body = ann && ann.units && ann.units.length ? rubyText(ann.units, text) : esc(text);
  let h = `<span lang="${langAttr(o.lang || S.lang)}">${body}</span>`;
  if (o.ipa && ann && ann.ipa) h += `<div class="ipa">/${esc(ann.ipa)}/</div>`;
  if (o.sandhi) h += sandhiLine(ann);
  return h;
}
function sandhiLine(ann) {
  const sd = ((ann && ann.units) || []).filter(u => u.sandhi).map(u => `${u.text}: ${u.sandhi}`);
  return sd.length ? `<div class="sandhi">Tone sandhi · ${esc(sd.join(" · "))}</div>` : "";
}
function addHistory(label) {
  const el = document.createElement("span"); el.className = "h"; el.textContent = label;
  $("history").prepend(el); while ($("history").children.length > 12) $("history").lastChild.remove();
}
const fmt = (v, d = 2) => v === null || v === undefined ? "–" : (+v).toFixed(d);
const scoreClass = (s, pass) => s >= pass ? "ok" : s >= pass - 20 ? "warn" : "err";
// Tone grading per syllable: "match", "close" (accepted, but the contour leans to another tone:
// shaky) or "miss". nativeOff: the native reference was off on this syllable too (model blind spot).
const gradedTones = r => r.lang !== "cmn" ? [] : r.units.filter(u => u.tone_eval && u.tone_eval.status === "ok" && !u.tones_ok.includes(5));
const nativeOff = u => u.ref_tone !== null && u.ref_tone !== undefined && !u.tones_ok.includes(u.ref_tone);
const sandhiLow = u => u.citation_tone === 3 && u.tone === 2 && [3, 4].includes(u.tone_eval.detected_tone);
// Compact take digest for deck telemetry (what the coach reads back).
function takeDigest(r) {
  const flagged = r.phones.filter(p => p.flag !== "ok").sort((a, b) => a.gop - b.gop).slice(0, 6).map(p => {
    const u = r.units.find(x => x.i === p.unit);
    return `${u ? u.text + ": " : ""}${p.phone}→${p.best_alt} (${p.flag})`;
  });
  const g = gradedTones(r), exp = u => `T${u.tones_ok.join("/")}`;
  const tone_misses = g.filter(u => u.tone_eval.grade === "miss").map(u => sandhiLow(u)
    ? `${u.text} stayed low (3-3 sandhi: rise it)` : `${u.text} ${exp(u)}→T${u.tone_eval.detected_tone}${nativeOff(u) ? " (native too)" : ""}`);
  const tone_shaky = g.filter(u => u.tone_eval.grade === "close" && !nativeOff(u)).map(u => `${u.text} ${exp(u)}≈T${u.tone_eval.detected_tone}`);
  const d = { score: r.overall_score, flagged, tone_misses };
  if (tone_shaky.length) d.tone_shaky = tone_shaky;
  if (r.focus) { d.focus_ok = r.focus.ok; if (r.focus.problems.length) d.focus_problems = r.focus.problems; }
  return d;
}

function renderShadow(r) {
  const el = $("result"); el.classList.remove("hidden");
  const tone = r.lang === "cmn";
  const units = r.units.map(u => {
    const ph = (u.phones || []).map(i => r.phones[i]).map(p =>
      `<span class="p ${p.flag}" data-i="${p.i}" title="GOP ${p.gop}">${esc(p.flag === "ok" ? p.phone : `${p.phone}→${p.best_alt}`)}</span>`).join("");
    let tb = "";
    if (tone && u.tone_eval) {
      const te = u.tone_eval, exp = u.tones_ok.join("/");
      if (te.status !== "ok") tb = `<div class="tonebadge close">T${exp} · (too short)</div>`;
      else if (u.tones_ok.includes(5)) tb = `<div class="tonebadge match">T${exp} · neutral ok</div>`;
      else tb = `<div class="tonebadge ${te.grade}">T${exp} expected · T${te.detected_tone} heard</div>`;
    }
    return `<div class="unit ${u.status || "ok"}"><div class="ut">${esc(u.text)}</div>${u.pinyin ? `<div class="py">${esc(u.pinyin)}</div>` : ""}
      <div class="ph">${ph}</div>${tb}</div>`;
  }).join("");
  el.innerHTML = `<div class="scorebar"><div><div class="big">${r.overall_score}</div><div class="kv">overall</div></div>
      <div class="kv">segmental <b>${r.segmental_score}</b></div>
      ${tone ? `<div class="kv">tones <b>${r.tone_accuracy === null || r.tone_accuracy === undefined ? "–" : Math.round(100 * r.tone_accuracy) + "%"}</b></div>` : ""}
      <div class="kv">phone error rate <b>${fmt(r.per)}</b></div><div class="kv">mean GOP <b>${fmt(r.mean_gop)}</b></div>
      <div class="kv">pitch baseline <b>${r.pitch.baseline_hz ? Math.round(r.pitch.baseline_hz) + " Hz" : "–"}</b> (${esc(r.pitch.baseline_source)})</div></div>
    <div class="units">${units}</div>
    <div class="detail hidden" id="detail"></div>
    ${pitchSvg(r.units, tone)}
    <div class="legend"><span><i class="ref"></i>reference</span><span><i></i>you</span><span>semitones relative to your baseline</span></div>
    <div class="heard">expected <span>/${esc(r.expected_ipa)}/</span><br>heard&nbsp;&nbsp;&nbsp; <span>[${esc(r.recognized)}]</span></div>`;
  for (const p of el.querySelectorAll(".p")) p.onclick = () => showPhone(r, +p.dataset.i, p);
  const worst = r.phones.filter(p => p.flag !== "ok").sort((a, b) => a.gop - b.gop)[0];
  if (worst) showPhone(r, worst.i, el.querySelector(`.p[data-i="${worst.i}"]`));
}
function showPhone(r, i, node) {
  const p = r.phones[i]; const d = $("detail"); if (!d) return;
  for (const x of document.querySelectorAll(".p.sel")) x.classList.remove("sel");
  node && node.classList.add("sel");
  d.classList.remove("hidden");
  const unit = r.units.find(u => u.i === p.unit);
  d.innerHTML = `<b>${esc(unit ? unit.text : "")}</b> · expected <code>[${esc(p.phone)}]</code>, strongest competitor <code>[${esc(p.best_alt)}]</code>,
    GOP <b>${p.gop}</b> (${p.flag}) · recognizer heard <code>[${esc(p.heard)}]</code>${p.variant ? ` · accepted variant <code>[${esc(p.variant)}]</code>` : ""}
    ${p.hint ? `<div style="margin-top:6px">${esc(p.hint)}</div>` : ""}`;
}
function pitchSvg(units, tone) {
  const n = units.length; if (!n) return "";
  const W = 960, H = 170, pad = 22, bw = (W - 2) / n, lo = -10, hi = 10;
  const y = v => pad + (hi - Math.max(lo, Math.min(hi, v))) / (hi - lo) * (H - 2 * pad);
  const path = (c, x0) => c && c.length ? c.map((v, k) => `${k ? "L" : "M"}${(x0 + 8 + k / (c.length - 1) * (bw - 16)).toFixed(1)},${y(v).toFixed(1)}`).join("") : "";
  let g = `<line x1="0" x2="${W}" y1="${y(0)}" y2="${y(0)}" stroke="var(--line)" stroke-dasharray="2 3"/>`;
  units.forEach((u, k) => {
    const x0 = 1 + k * bw;
    const col = u.status === "err" ? "var(--err)" : u.status === "warn" ? "var(--warn)" : "var(--you)";
    g += `<rect x="${x0 + 2}" y="4" width="${bw - 4}" height="${H - 8}" rx="8" fill="none" stroke="var(--line)"/>`;
    if (u.ref_curve) g += `<path d="${path(u.ref_curve, x0)}" fill="none" stroke="var(--ref)" stroke-width="2" stroke-dasharray="5 4"/>`;
    if (u.curve) g += `<path d="${path(u.curve, x0)}" fill="none" stroke="${col}" stroke-width="2.5" stroke-linecap="round"/>`;
    else g += `<text x="${x0 + bw / 2}" y="${H / 2}" text-anchor="middle">unvoiced</text>`;
    g += `<text x="${x0 + bw / 2}" y="${H - 8}" text-anchor="middle">${esc(u.text)}</text>`;
    if (tone && u.tone_eval && u.tone_eval.status === "ok" && !u.tones_ok.includes(5))
      g += `<text x="${x0 + bw / 2}" y="16" text-anchor="middle">T${u.tones_ok.join("/")}·${u.tone_eval.detected_tone}</text>`;
  });
  g += `<text x="4" y="${y(hi - 1)}">+${hi}</text><text x="4" y="${y(lo + 1)}">${lo}</text>`;
  return `<svg class="pitch" viewBox="0 0 ${W} ${H}" role="img" aria-label="pitch contours">${g}</svg>`;
}
function renderPairResult(r, aText, bText, extraKv = "") {
  const el = $("result"); el.classList.remove("hidden");
  const pB = r.intended === "a" ? 1 - r.conf : r.conf;     // 0 = clearly A, 1 = clearly B
  const label = { pass: "Clear contrast", ambiguous: "Ambiguous", confused: "Confused" }[r.verdict];
  const msg = { pass: `The machine clearly heard “${r.heard_text}”.`, ambiguous: `Leaned toward “${r.intended_text}”, but too close to call without context.`,
    confused: `The machine heard “${r.heard_text}” instead of “${r.intended_text}”.` }[r.verdict];
  const tones = (r.tones || []).map(t => t.posterior ? `${esc(t.syllable)}: ` + Object.entries(t.posterior).map(([k, v]) => `T${k} ${Math.round(100 * v)}%`).join(" · ") : "").join("<br>");
  el.innerHTML = `<div class="verdict ${r.verdict}">${label}</div><div>${esc(msg)}</div>
    <div class="tug"><div class="mid"></div><div class="knob" id="knob" style="left:50%"></div></div>
    <div class="tuglab"><span>A · ${esc(aText)}</span><span>${esc(bText)} · B</span></div>
    <div class="scorebar" style="margin-top:12px">
      <div class="kv">margin <b>${fmt(r.margin)}</b> (pass ≥ ${r.pass_margin})</div>
      <div class="kv">segmental <b>${fmt(r.components.seg_margin)}</b></div>
      ${r.lang === "cmn" ? `<div class="kv">tone <b>${fmt(r.components.tone_margin)}</b> × ${r.w_tone}</div>` : ""}
      ${extraKv}</div>
    ${tones ? `<div class="heard">${tones}</div>` : ""}
    <div class="heard">heard <span>[${esc(r.recognized)}]</span> · A /${esc(r.candidates.a.ipa)}/ · B /${esc(r.candidates.b.ipa)}/</div>`;
  requestAnimationFrame(() => { const k = $("knob"); if (k) k.style.left = `${6 + 88 * pB}%`; });
}
function pairWord(k, w, ann, target, lang) {
  return `<div class="word${target === k ? " target" : ""}" data-k="${k}">
    <span class="tag">${k.toUpperCase()}${target === k ? " · say this" : ""}</span>
    <button class="play" data-k="${k}" title="play ${k.toUpperCase()}">▶</button>
    <div class="w" lang="${langAttr(lang)}">${ann && ann.units ? rubyText(ann.units, w.text) : esc(w.text)}</div>
    <div class="gloss">${esc(w.gloss || "")}</div>${ann && ann.ipa ? `<div class="ipa">/${esc(ann.ipa)}/</div>` : ""}</div>`;
}

function renderTop() {
  for (const [seg, val] of [["langSeg", S.lang], ["modeSeg", S.mode], ["voiceSeg", S.voice], ["speedSeg", S.slow ? "1" : "0"]])
    for (const b of $(seg).children) b.classList.toggle("on", b.dataset.v === val);
  $("calInfo").textContent = S.cal ? `baseline ${Math.round(S.cal.baseline_hz)} Hz · span ${S.cal.pitch_span_st.toFixed(1)} st` : "uncalibrated";
}

// ------------------------------------------------------------------ calibration
function calibrate() {
  $("calSent").textContent = CAL_SENT[S.lang]; $("calStatus").textContent = ""; $("calProg").style.width = "0";
  $("calDlg").showModal();
}
$("calStart").onclick = async () => {
  try { await openMic(); } catch (e) { $("calStatus").textContent = "Microphone unavailable: " + e.message; return; }
  const chunks = []; const t0 = performance.now(); const DUR = 5000;
  $("calStart").disabled = true; $("calStatus").textContent = "Reading… speak now";
  await new Promise(res => {
    A.onBlock = b => { chunks.push(b); const f = (performance.now() - t0) / DUR; $("calProg").style.width = Math.min(100, f * 100) + "%"; if (f >= 1) res(); };
  });
  A.onBlock = null; $("calStart").disabled = false;
  const x16 = await resample(concat(chunks), A.sr, 16000);
  const fd = new FormData(); fd.append("audio", encodeWav(x16, 16000), "cal.wav");
  try {
    const r = await api("/api/calibrate", { method: "POST", body: fd });
    S.cal = { baseline_hz: r.baseline_hz, pitch_span_st: r.pitch_span_st }; store.set("cal", S.cal); renderTop();
    $("calStatus").textContent = `Baseline ${Math.round(r.baseline_hz)} Hz, comfortable span ${r.pitch_span_st} st (p10 ${Math.round(r.p10_hz)} – p90 ${Math.round(r.p90_hz)} Hz).`;
  } catch (e) { $("calStatus").textContent = "Calibration failed: " + e.message; }
};
$("calClose").onclick = () => $("calDlg").close();
$("calBtn").onclick = calibrate;
