"use strict";
// Wiring: theme, ⚙ settings, calibration, keyboard, live events from the server, boot.
function recHandler() { return Deck.recHandler(); }

// ------------------------------------------------------------------ theme (default light, persisted)
function applyTheme() {
  document.documentElement.dataset.theme = S.theme;
  $("themeBtn").textContent = S.theme === "dark" ? "☀" : "☾";
  $("themeBtn").setAttribute("aria-label", S.theme === "dark" ? "Switch to light" : "Switch to dark");
  $("themeBtn").title = $("themeBtn").getAttribute("aria-label");
}
$("themeBtn").onclick = () => { S.theme = S.theme === "dark" ? "light" : "dark"; store.set("paperTheme", S.theme); applyTheme(); trace("setting", { key: "theme", value: S.theme }); };

// ------------------------------------------------------------------ settings popover
function renderSettings() {
  for (const [seg, val] of [["langSeg", S.lang], ["voiceSeg", S.voice], ["speedSeg", String(S.speed)]])
    for (const b of $(seg).children) b.classList.toggle("on", b.dataset.v === val);
  renderSpeed();
  $("devToggle").checked = !!S.dev;
  $("calInfo").textContent = S.cal ? `Calibrated${S.dev ? ` · baseline ${Math.round(S.cal.baseline_hz)} Hz, span ${(+S.cal.pitch_span_st).toFixed(1)} st` : ". Redo it if you switch mics."}`
    : "Not calibrated yet: tones are judged from your recent takes until you do.";
}
function setOpt(k, v) {
  if (A.recording) return;
  S[k] = v; store.set(k, v); renderSettings();
  trace("setting", { key: k, value: v });
  if (k === "dev") document.body.classList.toggle("dev", !!v);
  if (k === "lang") {
    Home.ready = null;
    Lex.refresh();
    if (Deck.deck && Deck.deck.lang !== v) Deck.home(); else if (App.mode !== "stage") { Deck.renderHead(); Home.render(); Trail.render(); }
  }
}
$("langSeg").onclick = e => e.target.dataset.v && setOpt("lang", e.target.dataset.v);
$("voiceSeg").onclick = e => e.target.dataset.v && setOpt("voice", e.target.dataset.v);
$("speedSeg").onclick = e => e.target.dataset.v && setSpeed(+e.target.dataset.v, "settings");

// ------------------------------------------------------------------ global playback speed (header pill, ⚙, S key)
function renderSpeed() {
  const b = $("speedBtn");
  b.textContent = speedLabel(S.speed);
  b.classList.toggle("btn-speed-slow", S.speed < 1);
  b.classList.toggle("btn-speed-fast", S.speed > 1);
  b.title = `Playback speed ${speedLabel(S.speed)} for every audio button (click or press S: 1× → 1.2× → 0.75×)`;
  const n = $("lpSpeedNote");   // listen_pick with slow_allowed: false stays at 1x under a 0.75x setting
  if (n && Deck.cs) n.classList.toggle("hidden", !lpForcedNormal(Deck.cs.card));
}
function setSpeed(v, via) {
  if (!SPEEDS.includes(v) || v === S.speed) return;
  const from = S.speed;
  S.speed = v; store.set("speed", v);
  trace("speed_change", { from, to: v, via });
  renderSettings();
}
const cycleSpeed = via => setSpeed(SPEEDS[(SPEEDS.indexOf(S.speed) + 1) % SPEEDS.length], via);
$("speedBtn").onclick = () => cycleSpeed("header");
$("devToggle").onchange = e => setOpt("dev", e.target.checked);
function togglePop(on = $("setPop").classList.contains("hidden")) {
  $("setPop").classList.toggle("hidden", !on); $("setBtn").setAttribute("aria-expanded", String(on));
}
$("setBtn").onclick = e => { e.stopPropagation(); togglePop(); };
document.addEventListener("click", e => { if (!$("setPop").classList.contains("hidden") && !e.target.closest(".pop-wrap")) togglePop(false); });
// 语 brand: the Stage goes back to the desk (the round stays resumable); the Trail goes home too.
$("homeBtn").onclick = () => {
  if (App.mode === "trail") { Home.show(); return; }
  if (App.mode !== "stage") return;
  if (A.recording) {
    if (!confirm("Stop this take and go back to your desk?")) return;
    A.recording = false; A.chunks = []; A.handler = null; setRecUi(false); trace("rec_abort", { via: "home" });
  }
  Deck.home();
};

// ------------------------------------------------------------------ calibration
$("calBtn").onclick = () => {
  togglePop(false);
  $("calSent").textContent = CAL_SENT[S.lang]; $("calStatus").textContent = ""; $("calProg").style.width = "0";
  $("calDlg").showModal();
};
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
    S.cal = { baseline_hz: r.baseline_hz, pitch_span_st: r.pitch_span_st }; store.set("cal", S.cal); renderSettings();
    $("calStatus").textContent = "Done: tones are now judged against your own pitch range." +
      (S.dev ? ` Baseline ${Math.round(r.baseline_hz)} Hz, span ${r.pitch_span_st} st.` : "");
  } catch (e) { $("calStatus").textContent = "Calibration failed: " + e.message; }
};
$("calClose").onclick = () => $("calDlg").close();

// ------------------------------------------------------------------ keyboard
// While a text field has focus no hotkey fires (Space, letters and digits type normally); Escape
// hands the keyboard back to the card.
const isTyping = () => { const a = document.activeElement; return !!a && (/^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName) || a.isContentEditable); };
document.addEventListener("keydown", e => {
  if ($("calDlg").open) return;
  if (e.key === "Escape") {
    trace("action", { via: "key", key: "Escape" });
    if (isTyping()) { document.activeElement.blur(); e.preventDefault(); return; }
    if (!$("setPop").classList.contains("hidden")) { togglePop(false); e.preventDefault(); return; }
    if (Lex.isOpen) { Lex.toggle(false); e.preventDefault(); return; }
    if (App.mode === "trail") { Home.show(); e.preventDefault(); return; }
    if (Deck.onEscape()) { e.preventDefault(); return; }
  }
  if (isTyping() || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.code === "Space") { e.preventDefault(); if (!e.repeat && !Lex.isOpen) startRec(); return; }
  if (e.repeat) return;
  const key = e.key === "Enter" || e.key.startsWith("Arrow") || e.key === "Backspace" ? e.key : e.key.toLowerCase();
  if (e.key === "/") { e.preventDefault(); trace("action", { via: "key", key }); $("tInput").focus(); return; }
  if (key === "s") { e.preventDefault(); if (App.mode === "stage") cycleSpeed("key"); return; }
  if (e.key.toLowerCase() === "l" && !(Deck.cs && Deck.cs.card.type === "input_choice")) { trace("action", { via: "key", key }); Lex.toggle(); e.preventDefault(); return; }
  if (Lex.isOpen) return;
  if (App.mode !== "stage") { if (Home.onKey(e)) { e.preventDefault(); trace("action", { via: "key", key }); } return; }
  if (Deck.onKey(e)) { e.preventDefault(); trace("action", { via: "key", key }); }
});
document.addEventListener("keyup", e => {
  if (e.code === "Space" && !isTyping() && !$("calDlg").open) { e.preventDefault(); stopRec(); }
});
window.addEventListener("blur", () => stopRec());

// ------------------------------------------------------------------ live events
async function whenIdle() { while (A.recording || S.busy) await sleep(200); }
function listen() {
  const es = new EventSource("/api/events");
  let connected = false;
  es.addEventListener("hello", async () => {
    if (connected) { await Deck.load(); Deck.renderHead(); await Lex.refresh(); Home.render(); }   // reconnected (server restart): resync
    connected = true;
  });
  es.addEventListener("drill", async ev => {          // v1 push_shadowing_drill / push_minimal_pair
    const d = Deck.addDrill(JSON.parse(ev.data));
    await whenIdle();
    Deck.open(d.id, false);
  });
  // push_deck_and_wait (or a self-practice round). On the Stage it replaces the round at once; on the
  // desk / Trail it opens only if the learner asked for it, else it waits there for "Sit down".
  es.addEventListener("deck", async ev => {
    const { deck } = JSON.parse(ev.data);
    if (Deck.deck && Deck.deck.id === deck.id && App.mode === "stage") return;   // already opened (local round)
    Deck.addPushed(deck);
    await whenIdle();
    if (App.mode === "stage") { Lex.toggle(false); Deck.open(deck.id, false); }
    else Home.arrived(deck);
  });
  es.addEventListener("deck_completed", ev => {      // reported to the Tutor (chip, Continue, or the summary timeout)
    const { deck_id } = JSON.parse(ev.data);
    Deck.progress[deck_id] = { ...(Deck.progress[deck_id] || { current: 0, results: {} }), completed: true };
    if (Deck.deck && Deck.deck.id === deck_id) { Deck.renderHead(); Summary.renderCoach(); }
  });
  es.addEventListener("coach_message", ev => Coach.add(JSON.parse(ev.data)));
  es.addEventListener("coach_state", ev => Coach.setState(JSON.parse(ev.data)));
  es.addEventListener("calibration", ev => { const c = JSON.parse(ev.data); S.cal = { baseline_hz: c.baseline_hz, pitch_span_st: c.pitch_span_st }; store.set("cal", S.cal); renderSettings(); });
  // Dev mode: reload when a web/ file changes, but never mid-take (recording or scoring) and
  // never over a half-typed Tutor message; it reloads as soon as that's over.
  let reloadPending = null;
  es.addEventListener("reload", async ev => {
    if (!S.dev) return;
    const files = JSON.parse(ev.data).files;
    trace("reload_signal", { files });
    if (reloadPending) return;
    reloadPending = files;
    while (A.recording || S.busy || $("tInput").value.trim() || $("calDlg").open) await sleep(300);
    trace("reload", { files: reloadPending }); traceFlush(true);
    location.reload();
  });
  let lexT = null;
  es.addEventListener("lexicon", ev => {
    const d = JSON.parse(ev.data);
    if (d.lang !== S.lang) return;
    if (Lex.data) { Lex.data.stats = d.stats; Lex.renderCount(); }
    clearTimeout(lexT); lexT = setTimeout(() => Lex.refresh(), 400);
  });
}

// Debug / test hook: score native TTS of the current target as if it were your take (no mic).
// Takes are tagged source="debug" so they never count toward the learner's stats or Lexicon.
window.plDebugTake = async text => {
  const h = recHandler(); if (!h) return "nothing to record on this card";
  text = text || Deck.debugText();
  if (!text) return "no target text";
  const r = await ensureRef(text, { lang: Deck.lang() });
  const blob = await (await fetch(r.audio_url)).blob();
  S.source = "debug";
  try { await runTake(h, blob); } finally { S.source = "ui"; }
  return "ok";
};

applyTheme();
renderSettings();
document.body.classList.toggle("dev", !!S.dev);
trace("boot", { ua: navigator.userAgent.slice(0, 120), w: innerWidth, h: innerHeight });
Coach.render();
(async () => {
  await Deck.load();
  await Lex.refresh();
  Deck.enter();
  listen();
  fetch("/api/health").then(r => r.json()).then(h => { if (h.calibration && !S.cal) { S.cal = h.calibration; renderSettings(); } }).catch(() => {});
})();
