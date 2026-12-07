"use strict";
// Wiring: which view owns the recorder and the keyboard, mode switching, live events, boot.
function recHandler() { return S.mode === "deck" ? Deck.recHandler() : Practice.recHandler(); }

function enterMode() {
  stopPlayback();
  $("result").classList.add("hidden");
  if (S.mode === "deck") { Deck.enter(); return; }
  $("deckHead").classList.add("hidden");
  S.idx = 0;
  if (S.drills[S.lang]) { Practice.build(); Practice.renderList(); Practice.select(0); } else Practice.load();
}
function setOpt(k, v) {
  if (A.recording) return;
  S[k] = v; store.set(k, v); renderTop();
  if (k === "mode") enterMode();
  else if (k === "lang") {
    if (S.mode === "deck") { if (Deck.deck && Deck.deck.lang !== v) Deck.welcome(); }
    else { S.idx = 0; Practice.load(); }
  } else if (S.mode !== "deck") Practice.select(S.idx);   // deck cards keep their state; new voice/speed applies to the next playback
}
$("langSeg").onclick = e => e.target.dataset.v && setOpt("lang", e.target.dataset.v);
$("modeSeg").onclick = e => e.target.dataset.v && setOpt("mode", e.target.dataset.v);
$("voiceSeg").onclick = e => e.target.dataset.v && setOpt("voice", e.target.dataset.v);
$("speedSeg").onclick = e => e.target.dataset.v && setOpt("slow", e.target.dataset.v === "1");

// Keyboard guard: while a text field has focus, no hotkey fires (Space, letters and digits type
// normally); Escape hands the keyboard back to the card.
const isTyping = () => { const a = document.activeElement; return !!a && (/^(INPUT|TEXTAREA|SELECT)$/.test(a.tagName) || a.isContentEditable); };
document.addEventListener("keydown", e => {
  if ($("calDlg").open) return;
  if (e.key === "Escape") {
    if (isTyping()) { document.activeElement.blur(); e.preventDefault(); return; }
    if (S.mode === "deck" && Deck.onEscape()) { e.preventDefault(); return; }
  }
  if (isTyping() || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.code === "Space") { e.preventDefault(); if (!e.repeat) startRec(); return; }
  if (e.repeat) return;
  if (e.key === "/") { e.preventDefault(); $("cbInput").focus(); return; }
  if (S.mode === "deck" ? Deck.onKey(e) : Practice.onKey(e)) e.preventDefault();
});
document.addEventListener("keyup", e => {
  if (e.code === "Space" && !isTyping() && !$("calDlg").open) { e.preventDefault(); stopRec(); }
});
window.addEventListener("blur", () => stopRec());

async function whenIdle() { while (A.recording || S.busy) await sleep(200); }
function listen() {
  const es = new EventSource("/api/events");
  let connected = false;
  es.addEventListener("hello", async () => {
    if (connected) { await Deck.load(); Deck.renderList(); }   // reconnected (server restart): resync
    connected = true;
  });
  es.addEventListener("drill", async ev => {          // v1 push_shadowing_drill / push_minimal_pair
    const d = JSON.parse(ev.data);
    await whenIdle();
    S.pushed.push(d);
    if (S.lang !== d.lang) { S.lang = d.lang; store.set("lang", d.lang); }
    S.mode = d.mode; store.set("mode", d.mode); renderTop();
    $("deckHead").classList.add("hidden");
    const go = () => { Practice.build(); Practice.renderList(); Practice.select(0); status("New drill from your coach."); };
    if (!S.drills[S.lang]) Practice.load().then(go); else go();
  });
  es.addEventListener("deck", async ev => {          // v2 push_deck_and_wait
    const { deck } = JSON.parse(ev.data);
    Deck.addPushed(deck);
    await whenIdle();
    S.mode = "deck"; store.set("mode", "deck"); renderTop();
    Deck.open(deck.id, false);
    status("New round from your coach.");
  });
  es.addEventListener("deck_completed", ev => {      // reported to the coach (chip, Continue, or the summary timeout)
    const { deck_id } = JSON.parse(ev.data);
    Deck.progress[deck_id] = { ...(Deck.progress[deck_id] || { current: 0, results: {} }), completed: true };
    if (Deck.deck && Deck.deck.id === deck_id) { Deck.renderHead(); Summary.renderCoach(); }
    Deck.renderList();
  });
  es.addEventListener("coach_message", ev => Coach.add(JSON.parse(ev.data)));
  es.addEventListener("coach_state", ev => Coach.setState(JSON.parse(ev.data)));
  es.addEventListener("calibration", ev => { const c = JSON.parse(ev.data); S.cal = { baseline_hz: c.baseline_hz, pitch_span_st: c.pitch_span_st }; store.set("cal", S.cal); renderTop(); });
}

// Debug / test hook: score native TTS of the current target as if it were your take (no mic).
// Takes are tagged source="debug" so they never count toward the learner's session stats.
window.plDebugTake = async text => {
  const h = recHandler(); if (!h) return "nothing to record on this card";
  text = text || (S.mode === "deck" ? Deck.debugText() : Practice.refText());
  if (!text) return "no target text";
  const r = await ensureRef(text, { lang: S.mode === "deck" ? Deck.lang() : S.lang });
  const blob = await (await fetch(r.audio_url)).blob();
  S.source = "debug";
  try { await runTake(h, blob); } finally { S.source = "ui"; }
  return "ok";
};
window.plDebugSubmitRef = which => window.plDebugTake(S.mode === "deck" ? null : Practice.refText(which));

renderTop();
Coach.render();
(async () => {
  await Deck.load();
  enterMode();
  listen();
  fetch("/api/health").then(r => r.json()).then(h => { if (h.calibration && !S.cal) { S.cal = h.calibration; renderTop(); } }).catch(() => {});
})();
