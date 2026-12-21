"use strict";
// Shared by every view: state, mic capture, playback, API helpers, and the speaking-feedback
// renderers (syllable tiles, verdict, one plain-English cue, the collapsed Inspect drawer).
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
const LANG_NAME = { cmn: "Mandarin", "pt-br": "Portuguese" };
// One global playback speed for every audio button. 0.75x plays the natural slow TTS take (clear,
// artifact-free tones); 1.2x plays the normal take faster with pitch preserved. Legacy "slow": true -> 0.75.
const SPEEDS = [1, 1.2, 0.75];   // the S key / header pill cycle: 1× → 1.2× → 0.75× → 1×
const speedLabel = v => (v === 0.75 ? "0.75×" : v === 1.2 ? "1.2×" : "1×");
function initialSpeed() {
  const v = store.get("speed", null);
  if (SPEEDS.includes(v)) return v;
  const legacy = store.get("slow", false) === true ? 0.75 : 1;
  store.set("speed", legacy);
  return legacy;
}
const S = {
  lang: store.get("lang", "cmn"), voice: store.get("voice", "female"), speed: initialSpeed(),
  dev: store.get("dev", false), theme: store.get("paperTheme", "light"), refs: {}, takeUrl: null,
  cal: store.get("cal", null), busy: false, last: null, source: "ui", inspectOpen: false,
};
// ------------------------------------------------------------------ dev trace (local only)
// UI events go to the local server's in-memory ring buffer (GET /api/debug/trace, MCP debug_trace),
// batched every ~400 ms and immediately on errors, with the page's current state snapshot. Only
// actions and shortcuts are logged, never individual typed letters.
const TR = { q: [], timer: null, n: 0 };
function traceState() {
  const D = typeof Deck !== "undefined" ? Deck : null, cs = D && D.cs;
  return { view: D ? D.view : "boot", deck_id: D && D.deck ? D.deck.id : null, deck_title: D && D.deck ? D.deck.title : null,
    card_index: D && D.view === "card" ? D.idx : null, card_type: cs ? cs.card.type : null,
    n_cards: D && D.deck ? D.deck.cards.length : null, lang: S.lang, voice: S.voice, speed: S.speed, dev: S.dev, theme: S.theme,
    recording: typeof A !== "undefined" && A.recording, busy: S.busy, play_gen: typeof playGen !== "undefined" ? playGen : null,
    lexicon_open: typeof Lex !== "undefined" && Lex.isOpen, tutor_attached: typeof Coach !== "undefined" ? !!Coach.state.attached : null,
    visible: document.visibilityState };
}
function trace(kind, data = {}, urgent = false) {
  TR.q.push({ kind, t_ms: Math.round(performance.now()), ...data });
  if (TR.q.length > 400) TR.q.splice(0, TR.q.length - 400);
  if (urgent) traceFlush();
  else if (!TR.timer) TR.timer = setTimeout(traceFlush, 400);
}
function traceFlush(beacon = false) {
  clearTimeout(TR.timer); TR.timer = null;
  if (!TR.q.length) return;
  const body = JSON.stringify({ events: TR.q.splice(0), state: traceState() });
  if (beacon && navigator.sendBeacon) { navigator.sendBeacon("/api/debug/trace", new Blob([body], { type: "application/json" })); return; }
  fetch("/api/debug/trace", { method: "POST", headers: { "Content-Type": "application/json" }, body, keepalive: body.length < 60000 }).catch(() => {});
}
window.addEventListener("error", e => trace("error", { msg: String(e.message).slice(0, 300), src: `${(e.filename || "").split("/").pop()}:${e.lineno}:${e.colno}`,
  stack: e.error && e.error.stack ? String(e.error.stack).slice(0, 800) : undefined }, true));
window.addEventListener("unhandledrejection", e => trace("error", { msg: "unhandled rejection: " + String(e.reason && e.reason.message || e.reason).slice(0, 300),
  stack: e.reason && e.reason.stack ? String(e.reason.stack).slice(0, 800) : undefined }, true));
window.addEventListener("pagehide", () => { trace("page_hide"); traceFlush(true); });
// Buttons and chips: the action, not the content of text fields.
document.addEventListener("click", e => {
  const b = e.target.closest("button, [role=button], .choice-card");
  if (!b) return;
  trace("action", { via: "click", id: b.id || undefined, label: (b.getAttribute("aria-label") || b.textContent || "").replace(/\s+/g, " ").trim().slice(0, 50),
    data: b.dataset.k ?? b.dataset.q ?? b.dataset.i ?? b.dataset.open ?? undefined });
}, true);

const otherVoice = v => v === "female" ? "male" : "female";
const langAttr = lang => lang === "cmn" ? "zh" : "pt";
const HANZI = /[㐀-鿿豈-﫿]/;
const hasHanzi = t => HANZI.test(String(t || ""));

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
  if (/airpods|hands-?free|headset|bluetooth/i.test(label)) status(`“${label}” looks like a Bluetooth mic (low quality). The built-in or a USB mic grades far better.`, true);
}
let waveTick = 0;
function onBlock(buf) {
  let pk = 0; for (let i = 0; i < buf.length; i++) { const a = Math.abs(buf[i]); if (a > pk) pk = a; }
  A.meter = Math.max(pk, A.meter * 0.85);
  if (A.recording) {
    A.chunks.push(buf);
    if (++waveTick % 2 === 0) drawWave();
    if ((performance.now() - A.t0) / 1000 > MAX_TAKE_S) stopRec();
  } else {
    A.pre.push(buf); A.preLen += buf.length;
    while (A.preLen - A.pre[0].length > PREROLL_S * A.sr) A.preLen -= A.pre.shift().length;
  }
  if (A.onBlock) A.onBlock(buf);
}
// Live mic level in the recording strip's wave bars (shifts left like a tiny scope).
const waveHist = [0.2, 0.4, 0.6, 0.3, 0.5, 0.25];
function drawWave() {
  const db = A.meter > 0 ? 20 * Math.log10(A.meter) : -60;
  waveHist.push(Math.max(0.15, Math.min(1, (db + 55) / 50))); waveHist.shift();
  for (const w of document.querySelectorAll(".wave-bars")) [...w.children].forEach((s, k) => { s.style.height = Math.round(4 + 14 * waveHist[k]) + "px"; });
}
function setRecUi(live) {
  document.body.classList.toggle("is-recording", live);
  for (const s of document.querySelectorAll(".rec-strip")) s.classList.toggle("hidden", !live);
  for (const b of document.querySelectorAll(".rec")) b.classList.toggle("pressed", live);
}
// The active card decides what a take is scored against: recHandler() -> async (blob) => result | null
async function startRec() {
  if (A.recording || S.busy) return;
  const h = recHandler();
  if (!h) return;
  try { await openMic(); } catch (e) { status("Microphone unavailable: " + e.message, true); return; }
  stopPlayback();
  A.handler = h;
  A.chunks = A.pre.slice(); A.pre = []; A.preLen = 0;   // include the pre-roll so onsets aren't clipped
  A.recording = true; A.t0 = performance.now();
  trace("rec_start", { via: A.pointer ? "pointer" : "key" });
  setRecUi(true); status("");
}
async function stopRec() {
  if (!A.recording) return;
  A.recording = false; setRecUi(false);
  const pcm = concat(A.chunks); A.chunks = [];
  const h = A.handler; A.handler = null;
  trace("rec_stop", { dur_ms: Math.round(performance.now() - A.t0), too_short: pcm.length < 0.3 * A.sr });
  if (pcm.length < 0.3 * A.sr) { status("Too short: hold Space the whole time you speak.", true); return; }
  const x16 = await resample(pcm, A.sr, 16000);
  await runTake(h, encodeWav(x16, 16000));
}
async function runTake(h, blob) {
  if (S.takeUrl) URL.revokeObjectURL(S.takeUrl);
  S.takeUrl = URL.createObjectURL(blob);
  S.busy = true; status("Listening back…");
  const t0 = performance.now();
  try {
    const r = await h(blob);
    trace("take", { source: S.source, wall_ms: Math.round(performance.now() - t0), score: r && r.overall_score, verdict: r && r.verdict, focus_ok: r && r.focus ? r.focus.ok : undefined, model_ms: r && r.timing_ms ? r.timing_ms.total : undefined });
    const el = $("status");   // keep a message the card set while handling the take
    if (el && el.textContent === "Listening back…") status(r ? devLatency(r, performance.now() - t0) : "");
  } catch (e) { status("Scoring failed: " + e.message, true); trace("error", { msg: "scoring failed: " + e.message }, true); }
  finally {
    S.busy = false;
    const f = S.afterScore; S.afterScore = null;   // navigation requested while this take was scoring
    if (f) f();
  }
}
// Latency is developer telemetry: only ever shown with Dev mode on (⚙).
function devLatency(r, wallMs) { return S.dev && r && r.timing_ms ? `Scored in ${Math.round(wallMs)} ms (model ${r.timing_ms.total} ms)` : ""; }
function bindRec(btn) {
  if (!btn) return;
  btn.onpointerdown = e => { e.preventDefault(); A.pointer = true; startRec(); };
  btn.onpointerup = btn.onpointercancel = () => { A.pointer = false; stopRec(); };
}
// Safety net: a release anywhere ends a pointer-started take (the button may re-render under the pointer).
window.addEventListener("pointerup", () => { if (A.pointer) { A.pointer = false; stopRec(); } });
const holdBtn = (verb = "to speak", key = "Space") =>
  `<button class="btn btn-primary btn-grow rec" type="button">Hold <span class="kbd">${key}</span> ${esc(verb)}</button>`;
const recStrip = () => `<div class="rec-strip hidden"><span>● Listening… release Space when done</span>
  <span class="wave-bars"><span></span><span></span><span></span><span></span><span></span><span></span></span></div>`;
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
// Every user-initiated playback (one line, or a sequence like "play all" / "model → you") takes a new
// generation; a sequence passes its generation as `seq` and stops as soon as anything newer starts,
// so an older sequence waking from a pause can never hijack the audio a later click asked for.
let playGen = 0;
const newPlay = () => ++playGen;
const playLive = g => g === playGen;
function haltAudio() { if (player) { player.pause(); player = null; } if (playerDone) { const d = playerDone; playerDone = null; d(false); } }
function stopPlayback() { playGen++; haltAudio(); }
let playId = 0;
function play(url, label = "", rate = 1) {
  return new Promise(res => {
    haltAudio(); if (!url) return res(false);
    const id = ++playId, gen = playGen, t0 = performance.now();
    trace("play_start", { play_id: id, gen, label: String(label).slice(0, 60), rate });
    const p = new Audio(url); player = p;
    if (rate !== 1) { p.preservesPitch = true; p.webkitPreservesPitch = true; p.defaultPlaybackRate = rate; p.playbackRate = rate; }
    let done = false;
    const fin = (ok, how) => {
      if (done) return; done = true;
      if (player === p) { player = null; playerDone = null; }
      trace("play_end", { play_id: id, gen, how, ms: Math.round(performance.now() - t0) });
      res(ok);
    };
    playerDone = () => fin(false, "interrupted");
    p.onended = () => fin(true, "ended"); p.onerror = () => fin(false, "error");
    p.play().catch(() => { fin(false, "blocked"); status("The browser blocked audio: press R (or ▶) to play.", false); });
  });
}
// o.speed overrides the global speed for one play (e.g. a card that must be heard at 1x).
const speedPlan = (o = {}) => { const v = o.speed ?? S.speed; return { slow: v < 1, rate: v > 1 ? v : 1 }; };
async function playText(text, o = {}) {
  const g = o.seq ?? newPlay(), sp = speedPlan(o), r = await ensureRef(text, { ...o, slow: sp.slow });
  if (r && !playLive(g)) trace("play_skip", { gen: g, current_gen: playGen, label: text.slice(0, 60) });
  return r && playLive(g) ? play(r.audio_url, text, sp.rate) : false;
}
async function playMine(seq) {
  const g = seq ?? newPlay();
  if (S.takeUrl) return playLive(g) ? play(S.takeUrl, "your take") : false;
  status("No take yet: hold Space and speak."); return false;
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
  const lang = o.lang || S.lang, voice = o.voice || S.voice, slow = o.slow ?? speedPlan(o).slow;
  const key = `${lang}|${voice}|${slow}|${text}`;
  if (S.refs[key]) return S.refs[key];
  try {
    const r = await postJSON("/api/tts", { lang, text, voice, slow, speed: S.speed, ui: 1 });
    S.refs[key] = r; return r;
  } catch (e) { status("Reference audio unavailable (offline?): " + e.message, true); return null; }
}
function takeForm(blob, fields) {
  const fd = new FormData();
  fd.append("audio", blob, "take.wav"); fd.append("source", S.source); fd.append("voice", S.voice); fd.append("slow", S.speed < 1 ? "1" : "0");
  if (S.cal) { fd.append("baseline_hz", S.cal.baseline_hz); fd.append("pitch_span_st", S.cal.pitch_span_st); }
  for (const [k, v] of Object.entries(fields)) if (v !== undefined && v !== null) fd.append(k, v);
  return fd;
}
const scoreShadow = (blob, lang, text, extra = {}) => api("/api/score", { method: "POST", body: takeForm(blob, { lang, text, ...extra }) });
const scorePair = (blob, lang, a, b, intended, extra = {}) =>
  api("/api/score-pair", { method: "POST", body: takeForm(blob, { lang, text_a: a, text_b: b, intended, ...extra }) });

// ------------------------------------------------------------------ small render helpers
function status(msg, err) { const el = $("status"); if (!el) return; el.textContent = msg || ""; el.classList.toggle("error", !!err); }
function setKeys(html) { const el = $("keys"); if (el) el.innerHTML = html; }
const K = k => `<span class="kbd">${esc(k)}</span>`;
// Tutor-written prose: escaped plain text with **bold** / *italic* only (never raw HTML).
const inlineMd = t => esc(t).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>").replace(/\*(.+?)\*/g, "<em>$1</em>");
const surfaceOf = u => u ? (u.surface || u.pinyin || "") : "";
// Pinyin line for a Mandarin annotation (post-sandhi, as spoken). "" for pt-br / no reading.
const readingOf = ann => ann && ann.units && ann.units.length ? ann.units.map(surfaceOf).join(" ") : "";
// A target-language phrase: CJK font for hanzi, UI font for Latin scripts.
const phraseCls = text => hasHanzi(text) ? "cjk" : "latin";

// Tile layout of a spoken line: [{kind: "unit", i, text, py} | {kind: "punct", text}]. Mandarin is one
// tile per syllable (reading above), Portuguese one tile per word (no reading row at all).
function tileLayout(text, ann, lang) {
  const units = (ann && ann.units) || [], words = (ann && ann.words) || [];
  const out = [];
  if (lang === "cmn" && units.length) {
    let k = 0;
    for (const ch of text) {
      if (HANZI.test(ch) && k < units.length && units[k].text === ch) { out.push({ kind: "unit", i: k, text: ch, py: surfaceOf(units[k]) }); k++; }
      else if (ch.trim()) out.push({ kind: "punct", text: ch });
    }
    if (k === units.length) return out;
    return units.map((u, i) => ({ kind: "unit", i, text: u.text, py: surfaceOf(u) }));
  }
  const toks = text.split(/\s+/).filter(Boolean);
  if (words.length && toks.length === words.length) return toks.map((t, i) => ({ kind: "unit", i: words[i].i, text: t }));
  if (words.length) return words.map(w => ({ kind: "unit", i: w.i, text: w.text }));
  return toks.map((t, i) => ({ kind: "unit", i, text: t }));
}
// states: {i: "ok" | "adjust"} (absent = not graded yet). focusSet: unit indices of the card's focus.
// spans: [{start, end, text, gloss}] word-level glosses (from glossary + Spine + Lexicon).
function tilesHtml(layout, lang, states, focusSet, spans) {
  const dense = layout.filter(t => t.kind === "unit").length > (lang === "cmn" ? 8 : 6);
  const spanByUnit = new Map();
  (spans || []).forEach((sp, idx) => { for (let k = sp.start; k <= sp.end; k++) spanByUnit.set(k, { idx, ...sp }); });
  return `<div class="syllable-row${dense ? " dense" : ""}${lang === "cmn" ? "" : " words"}" lang="${langAttr(lang)}">` + layout.map(t => {
    if (t.kind === "punct") return `<span class="syl-punct">${esc(t.text)}</span>`;
    const st = states ? (states[t.i] || "ok") : "idle";
    const f = focusSet && focusSet.has(t.i) ? " focus" : "";
    const sp = spanByUnit.get(t.i);
    const say = sp ? sp.text : t.text;
    const attrs = ` data-say="${esc(say)}"${sp ? ` data-span="${sp.idx}" data-gloss="${esc(sp.gloss)}"` : ""}`;
    return `<div class="syl-tile ${st === "adjust" ? "adjust" : st === "idle" ? "idle" : ""}${f}"${attrs}>${lang === "cmn" && t.py ? `<span class="syl-py">${esc(t.py)}</span>` : ""}<span class="syl-hz">${esc(t.text)}</span><span class="syl-bar"></span></div>`;
  }).join("") + `</div>`;
}
let _wordTip = null;
function hideWordTip() { if (_wordTip) _wordTip.classList.add("hidden"); }
function bindWordTiles(root, lang) {
  if (!root) return;
  if (!_wordTip) { _wordTip = document.createElement("div"); _wordTip.className = "word-tip hidden"; document.body.appendChild(_wordTip); }
  const tiles = [...root.querySelectorAll(".syl-tile[data-say]")];
  const groupOf = el => el.dataset.span !== undefined ? tiles.filter(x => x.dataset.span === el.dataset.span) : [el];
  const isBlurred = el => !!el.closest(".target.blurred");
  const clearHi = () => { for (const x of tiles) x.classList.remove("word-hi"); hideWordTip(); };
  for (const el of tiles) {
    el.onmouseenter = () => {
      if (isBlurred(el)) return;
      const g = groupOf(el);
      for (const x of g) x.classList.add("word-hi");
      const gloss = el.dataset.gloss, say = el.dataset.say;
      if (!gloss) return;
      const r0 = g[0].getBoundingClientRect(), r1 = g[g.length - 1].getBoundingClientRect();
      _wordTip.innerHTML = `<span class="wt-w">${esc(say)}</span><span class="wt-g">${esc(gloss)}</span><span class="wt-h">Click to hear</span>`;
      _wordTip.style.left = `${(r0.left + r1.right) / 2}px`;
      _wordTip.style.top = `${Math.min(r0.top, r1.top)}px`;
      _wordTip.classList.remove("hidden");
    };
    el.onmouseleave = clearHi;
    el.onclick = () => {
      if (isBlurred(el) || A.recording) return;
      const say = el.dataset.say;
      if (say) playText(say, { lang });
    };
  }
}

// ------------------------------------------------------------------ take analysis (CLAUDE.md §6 guardrails)
const gradedTone = u => u && u.tone_eval && u.tone_eval.status === "ok" && u.tones_ok && !u.tones_ok.includes(5);
const nativeOff = u => u.ref_tone !== null && u.ref_tone !== undefined && !u.tones_ok.includes(u.ref_tone);
const sandhiLow = u => u.citation_tone === 3 && u.tone === 2 && [3, 4].includes(u.tone_eval.detected_tone);
// T4 with a voiced/zero initial right after a T3 (我要, 你要, 我也) is often heard as T2 even on native audio.
const knownFalseT4 = (u, prev) => prev && prev.citation_tone === 3 && u.tones_ok.includes(4) && u.tone_eval.detected_tone === 2
  && /^[ywmnlraeo]/i.test(u.pinyin || "");
function toneMiss(u, prev) {
  return gradedTone(u) && u.tone_eval.grade === "miss" && !nativeOff(u) && !knownFalseT4(u, prev);
}
// One take -> per-unit verdicts + the single most useful cue. Only error-level phones (GOP <= -2.5)
// and coachable tone misses turn a tile marigold; "close" tones and warnings stay green.
function analyzeTake(r, card, unitIdx) {
  const byI = new Map(r.units.map(u => [u.i, u]));
  const states = {}, problems = [];
  const focus = card && card.focus, fr = r.focus;
  for (const u of r.units) {
    const prev = byI.get(u.i - 1);
    const errs = (u.phones || []).map(k => r.phones[k]).filter(p => p.flag === "err").sort((a, b) => a.gop - b.gop);
    const tm = r.lang === "cmn" && toneMiss(u, prev);
    if (errs.length || tm) {
      states[u.i] = "adjust";
      if (tm) problems.push({ kind: sandhiLow(u) ? "sandhi" : "tone", u, prev, weight: 10 - (u.tone_eval.p_ok || 0) });
      if (errs.length) problems.push({ kind: "phone", u, p: errs[0], weight: -errs[0].gop });
    } else states[u.i] = "ok";
  }
  // syllables the aligner never found count as "adjust" too
  if (unitIdx) for (const i of unitIdx) if (!(i in states)) states[i] = "adjust";
  const focusFail = !!(focus && focus.gate && fr && fr.ok === false);
  if (focusFail) for (const i of focus.units || []) states[i] = "adjust";
  const total = unitIdx ? unitIdx.length : r.units.length;
  const solid = Object.values(states).filter(s => s === "ok").length;
  problems.sort((a, b) => (a.kind === "phone") - (b.kind === "phone") || b.weight - a.weight);
  if (focusFail) {   // the card's focus sound outranks everything else
    const fi = new Set(focus.units || []);
    problems.sort((a, b) => fi.has(b.u.i) - fi.has(a.u.i));
  }
  return { states, solid, total, problems, focusFail };
}
const TONE_CUE = {
  1: s => `hold ${s} high and level, like a sustained note`,
  2: s => `give ${s} a little upward lift, like asking <strong>“huh?”</strong>`,
  3: s => `let ${s} drop low and stay low: inside a phrase Tone 3 is a low tone, not a dip-and-rise`,
  4: s => `drop ${s} sharply from high to low, like a firm <strong>“No!”</strong>`,
};
const PHONE_CUE = {
  nasal_lost: s => `drop your soft palate so air hums through your nose for the whole vowel in ${s}; don't close it into a hard “n”`,
  tap_english_r: s => `flick the tongue tip once for the r in ${s}, like the “tt” in American “butter”`,
  strong_r: s => `the r in ${s} is a breathy “h” from the back of the mouth, as in “rato”`,
  open_closed_vowel: s => `the stressed vowel in ${s} needs a different jaw height: copy the model's mouth shape`,
  lh_palatal: s => `for “lh” in ${s}, press the middle of your tongue flat on the roof of your mouth, like “million”`,
  nh_palatal: s => `for “nh” in ${s}, put the body of your tongue on the palate, as in “canyon”`,
  palatalize: s => `before an “i”, t and d soften to “tch” / “dj” in ${s}`,
  aspiration_extra: s => `keep ${s} soft: no puff of air on the release`,
  aspiration_missing: s => `add a strong puff of air on ${s} (a tissue in front of your mouth should move)`,
  place_retroflex: s => `lips relaxed and unrounded; curl just the tip of your tongue up behind the ridge for ${s}`,
  place_palatal: s => `tongue tip down behind your bottom teeth, smile slightly so the middle of the tongue rises for ${s}`,
  place_dental: s => `tongue tip flat against the back of your upper teeth for ${s}`,
  place_english: s => `don't round your lips into an English “sh” on ${s}`,
  front_rounded: s => `for “ü” in ${s}, say “ee” and round your lips tightly without moving your tongue`,
  nasal_coda: s => `watch the ending of ${s}: “-n” touches the ridge behind the teeth, “-ng” stays at the back`,
  apical_vowel: s => `the vowel in ${s} is a buzzing sound: keep your tongue where the consonant was`,
  uo_glide: s => `round your lips into a quick “w” before the “o” in ${s}`,
  ao_offglide: s => `finish ${s} by rounding your lips toward “u” at the end`,
};
const hl = (u, lang) => `<span class="coach-hl">${esc(u.text)}${lang === "cmn" && u._py ? " " + esc(u._py) : ""}</span>`;
// -> {glyph, ok, html}: one plain-English, physical cue. Never IPA, GOP or percentages.
function coachNote(a, r, passes, ann) {
  const lang = r.lang;
  const py = u => { const au = ann && ann.units && ann.units[u.i]; return au ? surfaceOf(au) : (u.pinyin || ""); };
  const top = a.problems[0];
  if (!top) {
    if (passes) return { glyph: "✓", ok: true, html: a.total > 1 ? "Every sound landed. Nice and clean: on to the next one." : "Clean! On to the next one." };
    return { glyph: "↻", ok: false, html: "Close: every sound is in range, it just needs to be a little crisper. Play <strong>Model → You</strong>, then match the rhythm." };
  }
  const u = { ...top.u, _py: py(top.u) };
  const lead = a.solid >= a.total - 1 ? "Really clear flow! " : a.solid >= a.total / 2 ? "Getting there. " : "";
  let cue;
  if (top.kind === "sandhi") cue = `${hl(u, lang)} rises here: before another Tone 3, the first one turns into a rising tone (say it like <strong>${esc(u._py || "")}</strong>), then the next stays low`;
  else if (top.kind === "tone") cue = (TONE_CUE[u.tone] || TONE_CUE[u.tones_ok[0]] || (s => `match the model's pitch on ${s}`))(hl(u, lang));
  else cue = (PHONE_CUE[top.p.hint_key] || (s => `listen to the model on ${s} and copy it: tap <strong>Model → You</strong> to compare`))(hl(u, lang));
  const glyph = top.kind === "phone" ? "!" : ({ 1: "→", 2: "↗", 3: "↘", 4: "↓" }[u.tone] || "~");
  return { glyph, ok: false, html: lead + cue.charAt(0).toUpperCase() + cue.slice(1) + "." };
}
const noteHtml = n => `<div class="coach-note"><span class="coach-glyph${n.ok ? " ok-g" : ""}">${esc(n.glyph)}</span><div>${n.html}</div></div>`;

// ------------------------------------------------------------------ Inspect acoustics (collapsed by default)
function inspectHtml(inner) {
  return `<div class="inspect-drawer"><button class="inspect-toggle" type="button" data-inspect>Inspect acoustics ${S.inspectOpen ? "▴" : "▾"}</button>
    <div class="inspect-panel${S.inspectOpen ? " open" : ""}">${inner}</div></div>`;
}
function bindInspect(root) {
  for (const b of root.querySelectorAll("[data-inspect]")) b.onclick = () => {
    const p = b.nextElementSibling; S.inspectOpen = p.classList.toggle("open");
    b.textContent = `Inspect acoustics ${S.inspectOpen ? "▴" : "▾"}`;
  };
}
function speakInspect(r, a, ann) {
  const tone = r.lang === "cmn";
  const py = u => { const au = ann && ann.units && ann.units[u.i]; return au ? surfaceOf(au) : (u.pinyin || u.text); };
  const label = u => {
    if (a.states[u.i] !== "adjust") return "ok";
    if (tone && gradedTone(u) && u.tone_eval.grade === "miss") return sandhiLow(u) ? "stayed low" : `T${u.tones_ok.join("/")}→T${u.tone_eval.detected_tone}`;
    return "sound";
  };
  const focusU = a.problems[0] && a.problems[0].u;
  let h = "";
  if (tone) {
    h += `<div class="pitch-legend"><span>Pitch contour${focusU ? ` (syllable <strong>${esc(focusU.text)} ${esc(py(focusU))}</strong>)` : ""}</span>
      <span>— Ref &nbsp; <strong style="color:var(--accent)">— You</strong></span></div>${pitchSvg(r.units, a.states)}`;
  }
  h += `<div class="syl-labels">${r.units.map(u => `<span class="${a.states[u.i] === "adjust" ? "bad" : ""}">${esc(tone ? py(u) : u.text)} (${esc(label(u))})</span>`).join("")}</div>`;
  const rows = r.units.map(u => {
    const ph = (u.phones || []).map(k => r.phones[k]).map(p => `<span class="ph ${p.flag}" title="${esc(p.hint || "")}">${esc(p.phone)}${p.flag !== "ok" ? `→${esc(p.best_alt)}` : ""} <i>${(+p.gop).toFixed(1)}</i></span>`).join("");
    const te = tone && gradedTone(u) ? ` · tone ${u.tone_eval.grade} (heard T${u.tone_eval.detected_tone}${nativeOff(u) ? ", native also off" : ""})` : "";
    return `<div class="ph-row"><span class="ph-unit">${esc(u.text)}</span><span class="ph-list">${ph}${esc(te)}</span></div>`;
  }).join("");
  const hints = [...new Set(r.phones.filter(p => p.flag === "err" && p.hint).map(p => p.hint))].slice(0, 2);
  h += `<div class="ph-table">${rows}</div>
    <div class="insp-kv">overall <b>${r.overall_score}</b> · sounds <b>${r.segmental_score}</b>${tone && r.tone_accuracy != null ? ` · tones <b>${Math.round(100 * r.tone_accuracy)}%</b>` : ""} · GOP <b>${r.mean_gop == null ? "–" : (+r.mean_gop).toFixed(2)}</b></div>
    <div class="insp-ipa">expected /${esc(r.expected_ipa)}/<br>heard&nbsp;&nbsp;&nbsp;&nbsp;[${esc(r.recognized)}]</div>
    ${hints.map(t => `<div class="insp-hint">${esc(t)}</div>`).join("")}
    ${S.dev && r.timing_ms ? `<div class="insp-kv">latency: model <b>${r.timing_ms.total} ms</b>, server <b>${r.timing_ms.server_total ?? "–"} ms</b></div>` : ""}`;
  return inspectHtml(h);
}
function pitchSvg(units, states) {
  const n = units.length; if (!n) return "";
  const W = 420, H = 68, bw = W / n, lo = -10, hi = 10;
  const y = v => 8 + (hi - Math.max(lo, Math.min(hi, v))) / (hi - lo) * (H - 16);
  const path = (c, x0) => c && c.length > 1 ? c.map((v, k) => `${k ? "L" : "M"}${(x0 + 6 + k / (c.length - 1) * (bw - 12)).toFixed(1)} ${y(v).toFixed(1)}`).join(" ") : "";
  let g = `<line x1="0" y1="18" x2="${W}" y2="18" stroke="var(--border-soft)" stroke-dasharray="3 4"/><line x1="0" y1="50" x2="${W}" y2="50" stroke="var(--border-soft)" stroke-dasharray="3 4"/>`;
  units.forEach((u, k) => {
    const x0 = k * bw;
    if (states[u.i] === "adjust") g += `<rect x="${(x0 + 2).toFixed(1)}" y="3" width="${(bw - 4).toFixed(1)}" height="${H - 6}" rx="6" fill="var(--warn-fg)" opacity="0.16" stroke="var(--warn-fg)" stroke-width="1.5"/>`;
    if (u.ref_curve) g += `<path d="${path(u.ref_curve, x0)}" fill="none" stroke="var(--muted)" stroke-width="2.5" stroke-linecap="round" opacity="0.65"/>`;
    if (u.curve) g += `<path d="${path(u.curve, x0)}" fill="none" stroke="var(--accent)" stroke-width="3" stroke-linecap="round"/>`;
  });
  return `<svg class="pitch" viewBox="0 0 ${W} ${H}" role="img" aria-label="pitch contours, reference vs you">${g}</svg>`;
}
