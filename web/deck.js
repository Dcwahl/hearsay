"use strict";
// Deck runner: one Card at a time on the Stage, header progress dots, the 10 Card primitives and
// the round summary. Every card type implements mount(cs, card), nextState(cs) -> "locked" |
// "soft" | "go", finalize(cs) -> {status, outcome} | null, and optionally onKey(cs, e),
// onTake(cs, blob), canRecord(cs), nextLabel(cs), unmount(cs).
const CARD_KICKER = { teach: "New chunk", listen_pick: "Which did you hear?", chunk_build: "Build the phrase",
  shadow: "Say it out loud", speak_from_cue: "Say it from memory", minimal_pair: "Minimal pair", custom_widget: "Experiment",
  input_choice: "Your answer", explain: "Quick guide", scene: "Story" };
// Visual posture per Card: study (receptive, Next ready) vs. turn-pick / turn-speak (action required).
const CARD_POSTURE = {
  teach: { cls: "study", pill: `<span class="pill study">Study</span>` },
  explain: { cls: "study", pill: `<span class="pill study">Study · Saves to Lexicon → Notes</span>` },
  listen_pick: { cls: "turn turn-pick", pill: `<span class="pill turn-pick"><span class="dot"></span>Your turn · Pick one</span>` },
  chunk_build: { cls: "turn turn-pick", pill: `<span class="pill turn-pick"><span class="dot"></span>Your turn · Build</span>` },
  input_choice: { cls: "turn turn-pick", pill: `<span class="pill turn-pick"><span class="dot"></span>Your turn</span>` },
  custom_widget: { cls: "turn turn-pick", pill: `<span class="pill turn-pick"><span class="dot"></span>Your turn</span>` },
  shadow: { cls: "turn turn-speak", pill: `<span class="pill turn-speak"><span class="dot"></span>Your turn · Speak</span>` },
  speak_from_cue: { cls: "turn turn-speak", pill: `<span class="pill turn-speak"><span class="dot"></span>Your turn · Speak</span>` },
  minimal_pair: { cls: "turn turn-speak", pill: `<span class="pill turn-speak"><span class="dot"></span>Your turn · Speak</span>` },
};
const FINAL = new Set(["passed", "struggled", "skipped"]);
const SPEAKING = new Set(["shadow", "speak_from_cue", "minimal_pair"]);

const Deck = {
  demo: [], pushed: [], local: [], progress: {}, activeId: null, loaded: false,
  deck: null, idx: 0, view: "none", cs: null, sumNote: "", _q: Promise.resolve(),

  all() { return [...this.local, ...this.pushed, ...this.demo]; },
  byId(id) { return this.all().find(d => d.id === id) || null; },
  prog(id = this.deck && this.deck.id) { return this.progress[id] || (this.progress[id] = { current: 0, results: {} }); },
  result(i) { return this.prog().results[String(i)]; },
  lang() { return this.deck ? this.deck.lang : S.lang; },

  async load() {
    for (;;) {
      try { const d = await api("/api/decks"); this.ingest(d); return d; }
      catch (e) {
        $("card").innerHTML = `<div class="card-head"><span class="kicker">Starting up</span></div>
          <p class="muted-line">Waiting for the local pronunciation engine… <span class="status">${esc(e.message)}</span></p>`;
        await sleep(1500);
      }
    }
  },
  ingest(d) {
    this.demo = d.demo || []; this.pushed = d.pushed || []; this.progress = d.progress || {};
    this.activeId = d.active_deck_id; this.loaded = true;
    if (this.deck) this.deck = this.byId(this.deck.id) || this.deck;
    Coach.load(d.coach_messages, d.coach_state);
  },
  addPushed(deck) {
    this.pushed = [deck, ...this.pushed.filter(d => d.id !== deck.id)];
    this.progress[deck.id] = { current: 0, results: {}, completed: false };
  },
  // v1 push_shadowing_drill / push_minimal_pair: shown as a one-card local round.
  addDrill(dr) {
    const p = dr.prompt || {}, ann = o => ({ ipa: o.ipa, words: o.words, units: o.units });
    const card = dr.mode === "pair"
      ? { type: "minimal_pair", word_a: p.a.text, gloss_a: p.a.gloss, ann_a: ann(p.a), word_b: p.b.text, gloss_b: p.b.gloss,
          ann_b: ann(p.b), target: p.target || "random", reps: 2, coaching_note: p.coaching_note }
      : { type: "shadow", text: p.text, gloss: p.gloss, ann: ann(p), pass_score: 78, coaching_note: p.coaching_note };
    const d = { id: dr.id, lang: dr.lang, title: "Tutor drill", style_tag: "drill", cards: [card], quick_replies: [], local: true };
    this.local = [d, ...this.local.filter(x => x.id !== d.id)].slice(0, 10);
    this.progress[d.id] = { current: 0, results: {}, completed: false };
    return d;
  },

  // ---------------------------------------------------------------- navigation
  // Boot: a reload mid-round (same tab, e.g. Dev auto-reload) comes back to the Card; otherwise the
  // learner lands on Home Base (or the Trail) and the unfinished round waits there.
  enter() {
    const m = App.saved();
    if (m === "stage" && this.activeId && this.byId(this.activeId)) this.open(this.activeId, true);
    else if (m === "trail") { this.view = "home"; this.renderHead(); Trail.show(); }
    else this.home();
  },
  // Leave the Stage for Home Base. The round keeps its progress (Resume round on the desk).
  home(closure) {
    if (A.recording || this.deferWhileScoring(() => this.home(closure))) return;
    stopPlayback(); this.unmount();
    this.deck = null; this.cs = null; this.view = "home";
    this.renderHead();
    Home.show(closure);
  },
  open(id, resume) {
    const d = this.byId(id); if (!d || A.recording) return;
    this.deck = d; this.activeId = id; this.sumNote = "";
    if (S.lang !== d.lang) { S.lang = d.lang; store.set("lang", d.lang); renderSettings(); Lex.refresh(); }
    Home.snapshot(d);
    App.set("stage");
    const p = this.prog(id), n = d.cards.length, i = resume ? (p.current || 0) : 0;
    if (resume && (p.completed || i >= n)) this.showSummary();
    else this.show(Math.min(i, n - 1));
  },
  // A take still being scored belongs to the card it was recorded on: navigation waits for it.
  deferWhileScoring(fn) {
    if (!S.busy) return false;
    S.afterScore = fn; status("Still listening back… moving on in a moment.");
    return true;
  },
  show(i) {
    if (A.recording || !this.deck || this.deferWhileScoring(() => this.show(i))) return;
    stopPlayback();
    this.unmount();
    this.idx = i; this.view = "card";
    this.prog().current = i;   // Resume round (Home Base) picks up on this Card
    if (S.takeUrl) { URL.revokeObjectURL(S.takeUrl); S.takeUrl = null; }
    const c = this.deck.cards[i];
    const prev = this.result(i);
    this.cs = { card: c, i, review: !!(prev && FINAL.has(prev.status)), takes: [] };
    trace("card_open", { deck_id: this.deck.id, i, type: c.type, review: this.cs.review });
    CARDS[c.type].mount(this.cs, c);
    this.renderHead();
    this.event("view");
    window.scrollTo({ top: 0, behavior: "smooth" });
  },
  unmount() {
    const cs = this.cs; if (!cs) return;
    hideWordTip();
    trace("card_close", { deck_id: this.deck && this.deck.id, i: cs.i, type: cs.card.type, takes: cs.takes.length });
    if (CARDS[cs.card.type].unmount) CARDS[cs.card.type].unmount(cs);
    this.cs = null;
  },
  go(i) { if (i >= this.deck.cards.length) this.showSummary(); else this.show(i); },
  state() { const cs = this.cs; return !cs ? "locked" : cs.review ? "go" : CARDS[cs.card.type].nextState(cs); },
  next() {
    if (this.deferWhileScoring(() => this.next())) return;
    const cs = this.cs; if (!cs || A.recording || this.state() === "locked") return;
    if (!cs.review) { const f = CARDS[cs.card.type].finalize(cs); if (f) this.complete(f.status, f.outcome); }
    this.go(this.idx + 1);
  },
  skip() {
    if (this.deferWhileScoring(() => this.skip())) return;
    const cs = this.cs; if (!cs || A.recording) return;
    if (!cs.review) { const f = CARDS[cs.card.type].finalize(cs); this.complete("skipped", { ...(f ? f.outcome : {}), skipped: true }); }
    this.go(this.idx + 1);
  },

  // ---------------------------------------------------------------- telemetry
  complete(status, outcome, cs = this.cs) {
    if (!cs) return;
    this.mirror(status, outcome, cs.i); this.event("complete", { status, outcome }, cs.i);
  },
  attempt(outcome, cs = this.cs) {
    if (!cs || cs.review) return;
    this.mirror(null, outcome, cs.i); this.event("attempt", { outcome }, cs.i);
  },
  mirror(status, outcome, i) {
    const k = String(i), res = this.prog().results, prev = res[k];
    res[k] = { type: this.deck.cards[i].type, status: status || (prev && FINAL.has(prev.status) ? prev.status : "in_progress"), outcome };
    this.renderHead();
  },
  // Card events go out strictly in order (a "complete" for the card just left can never land after
  // the "view" of the next one). Local (v1 drill) rounds aren't known to the server.
  event(event, extra = {}, i = this.idx) {
    if (!this.deck || this.deck.local) return;
    const body = { deck_id: this.deck.id, event, ...extra };
    if (event !== "summary" && event !== "reset") { body.card_index = i; body.card_type = this.deck.cards[i] && this.deck.cards[i].type; }
    this._q = this._q.then(() => postJSON("/api/deck/card-event", body)).catch(() => {});
  },

  // ---------------------------------------------------------------- chrome
  // o: {kicker, pill, body, actions, speaking, after, next: {label, grow, primary, hideLocked}}
  paint(cs, o) {
    const c = cs.card, nx = o.next || {}, post = CARD_POSTURE[c.type];
    cs.nextOpts = nx;
    $("card").className = `card card-${c.type}${post ? " " + post.cls : ""}`;
    $("card").innerHTML = `${devTag(c.type, cs.i)}<div class="card-head"><span class="kicker">${esc(o.kicker || CARD_KICKER[c.type])}</span><span id="cardPill">${o.pill ?? (post ? post.pill : posPill(cs))}</span></div>
      ${o.body}
      ${o.speaking ? recStrip() : ""}
      <div class="action-row" id="actions">${o.actions || ""}<button class="btn ${nx.primary ? "btn-primary" : "btn-cobalt"}${nx.grow ? " btn-grow" : ""}" id="nextBtn" type="button">Next →</button></div>
      <div class="card-foot"><span class="status" id="status"></span><button class="link-btn" id="skipBtn" type="button">Skip card</button></div>
      <div id="afterSlot">${o.after || ""}</div>`;
    $("skipBtn").onclick = () => this.skip();
    $("nextBtn").onclick = () => this.next();
    for (const b of $("card").querySelectorAll(".rec")) bindRec(b);
    bindInspect($("card"));
    this.updateNext();
  },
  updateNext() {
    const b = $("nextBtn"); if (!b || !this.cs) return;
    const cs = this.cs, nx = cs.nextOpts || {}, T = CARDS[cs.card.type];
    const st = this.state(), last = this.idx === this.deck.cards.length - 1;
    b.disabled = st === "locked";
    b.classList.toggle("hidden", !!nx.hideLocked && st === "locked");
    const custom = T.nextLabel ? T.nextLabel(cs) : nx.label;
    b.textContent = st === "soft" ? "Continue anyway →" : custom || (last ? "Finish round →" : "Next →");
    b.classList.toggle("btn-cobalt", st !== "soft" && !nx.primary);
    $("skipBtn").classList.toggle("hidden", st === "go" || cs.review);
  },
  renderHead() {
    const t = $("stageTitle"), dots = $("dots");
    if (!this.deck) { t.textContent = LANG_NAME[S.lang]; t.title = ""; dots.innerHTML = ""; return; }
    const d = this.deck;
    t.textContent = `${LANG_NAME[d.lang]} · ${d.title}`;
    t.title = t.textContent;
    dots.innerHTML = d.cards.map((c, i) => {
      const r = this.result(i);
      const cls = this.view === "card" && i === this.idx ? "now" : !r ? "" : r.status === "passed" ? "done" : FINAL.has(r.status) ? "warn" : "";
      return `<button class="p-dot ${cls}" type="button" data-i="${i}" title="${i + 1}. ${esc(CARD_KICKER[c.type])}" aria-label="Card ${i + 1}"></button>`;
    }).join("");
    for (const p of dots.querySelectorAll(".p-dot")) p.onclick = () => { if (!A.recording) this.show(+p.dataset.i); };
  },

  // ---------------------------------------------------------------- input
  recHandler() {
    const cs = this.cs; if (this.view !== "card" || !cs) return null;
    const T = CARDS[cs.card.type];
    if (!T.onTake || (T.canRecord && !T.canRecord(cs))) return null;
    return blob => T.onTake(cs, blob);
  },
  onKey(e) {
    if (!this.deck) return false;
    if (this.view === "summary") {
      if (e.key === "Enter") { Summary.cont(); return true; }
      if (e.key === "ArrowLeft") { this.show(this.deck.cards.length - 1); return true; }
      return false;
    }
    const cs = this.cs; if (!cs) return false;
    const T = CARDS[cs.card.type];
    if (T.onKey && T.onKey(cs, e)) return true;
    if (e.key === "Enter" || e.key === "ArrowRight") { this.next(); return true; }
    if (e.key === "ArrowLeft") { if (this.idx > 0) this.show(this.idx - 1); return true; }
    return false;
  },
  onEscape() { const cs = this.cs; if (cs && cs.card.type === "custom_widget" && cs.pending) { CARDS.custom_widget.cancel(cs); return true; } return false; },
  debugText() {
    const cs = this.cs; if (!cs) return null; const c = cs.card;
    return { teach: () => c.items[cs.sel || 0].text, shadow: () => c.text, speak_from_cue: () => c.target_text,
      minimal_pair: () => cs.target === "b" ? c.word_b : c.word_a, custom_widget: () => cs.pending && cs.pending.text }[c.type]?.() || null;
  },

  // ---------------------------------------------------------------- summary
  showSummary() {
    if (A.recording || !this.deck || this.deferWhileScoring(() => this.showSummary())) return;
    stopPlayback(); this.unmount();
    this.view = "summary";
    trace("view", { view: "summary", deck_id: this.deck.id });
    this.prog().current = this.deck.cards.length;
    this.event("summary");
    Summary.render();
    this.renderHead();
    window.scrollTo({ top: 0, behavior: "smooth" });
    setKeys(`${K("Enter")} continue · ${K("←")} back to the last card · ${K("/")} ask your Tutor`);
  },
};

// ------------------------------------------------------------------ card helpers
// Dev mode only (CSS hides it otherwise): which primitive this is and where it lives.
const devTag = (type, i) => `<div class="dev-tag">${esc(type)}${Deck.deck ? ` · ${esc(Deck.deck.id)}${i !== undefined ? ` #${i}` : ""}` : ""}</div>`;
const posPill = cs => `<span class="pill">${cs.i + 1} / ${Deck.deck.cards.length}</span>`;
const setPill = html => { const el = $("cardPill"); if (el) el.innerHTML = html; };
const okPill = t => `<span class="pill ok"><span class="dot"></span>${esc(t)}</span>`;
const warnPill = t => `<span class="pill warn"><span class="dot"></span>${esc(t)}</span>`;
const tutorNote = t => t ? `<div class="coach-note"><span class="coach-glyph ok-g">语</span><div>${esc(t)}</div></div>` : "";
const voiceFor = role => role === "partner" ? otherVoice(S.voice) : S.voice;
const deckFields = cs => Deck.deck.local ? {} : { deck_id: Deck.deck.id, card_index: cs.i, card_type: cs.card.type };
async function deckScore(cs, blob, text) {
  const r = await scoreShadow(blob, Deck.deck.lang, text, deckFields(cs));
  S.last = r;
  return r;
}
function setHoldVerb(verb) { for (const b of $("card").querySelectorAll(".rec")) b.innerHTML = `Hold <span class="kbd">Space</span> ${esc(verb)}`; }

// Compact take digest for deck telemetry (what the Tutor reads back).
function takeDigest(r) {
  const flagged = r.phones.filter(p => p.flag !== "ok").sort((a, b) => a.gop - b.gop).slice(0, 6).map(p => {
    const u = r.units.find(x => x.i === p.unit);
    return `${u ? u.text + ": " : ""}${p.phone}→${p.best_alt} (${p.flag})`;
  });
  const g = r.lang !== "cmn" ? [] : r.units.filter(gradedTone), exp = u => `T${u.tones_ok.join("/")}`;
  const tone_misses = g.filter(u => u.tone_eval.grade === "miss").map(u => sandhiLow(u)
    ? `${u.text} stayed low (3-3 sandhi: rise it)` : `${u.text} ${exp(u)}→T${u.tone_eval.detected_tone}${nativeOff(u) ? " (native too)" : ""}`);
  const tone_shaky = g.filter(u => u.tone_eval.grade === "close" && !nativeOff(u)).map(u => `${u.text} ${exp(u)}≈T${u.tone_eval.detected_tone}`);
  const d = { score: r.overall_score, flagged, tone_misses };
  if (tone_shaky.length) d.tone_shaky = tone_shaky;
  if (r.focus) { d.focus_ok = r.focus.ok; if (r.focus.problems.length) d.focus_problems = r.focus.problems; }
  return d;
}
// focus: a word/character that must be right for the take to count (gate=false: native audio
// fails it too, so it's shown but not enforced).
const focusGate = cs => !!(cs.card.focus && cs.card.focus.gate);
const takePasses = (cs, t) => !!t && t.score >= cs.card.pass_score && (!focusGate(cs) || t.focus_ok !== false);
function speakingOutcome(cs) {
  const t = cs.takes; if (!t.length) return null;
  const best = t.reduce((a, b) => (b.score > a.score ? b : a)), last = t[t.length - 1];
  const o = { n_takes: t.length, first_score: t[0].score, best_score: best.score, pass_score: cs.card.pass_score,
    passed_take: t.some(x => takePasses(cs, x)), flagged: best.flagged, tone_misses: best.tone_misses, last_take: last };
  if (best.tone_shaky) o.tone_shaky = best.tone_shaky;
  if (cs.card.focus) o.focus = { text: cs.card.focus.text, gate: focusGate(cs), ok_takes: t.filter(x => x.focus_ok).length,
    last_ok: last.focus_ok ?? null, last_problems: last.focus_problems || [] };
  return o;
}
function shuffle(a) { for (let i = a.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [a[i], a[j]] = [a[j], a[i]]; } return a; }

// Shared speaking surface (shadow / speak_from_cue / teach test takes): tiles -> verdict -> one cue -> Inspect.
function speakSetup(cs, text, ann) {
  const lang = Deck.lang();
  cs.speak = { text, ann, layout: tileLayout(text, ann, lang), spans: cs.card.gloss_spans || [] };
  cs.speak.unitIdx = cs.speak.layout.filter(t => t.kind === "unit").map(t => t.i);
  cs.speak.focusSet = new Set((cs.card.focus && cs.card.focus.units) || []);
  return tilesHtml(cs.speak.layout, lang, null, cs.speak.focusSet, cs.speak.spans);
}
function stuckAskHtml(cs, label, detail) {
  if (!Coach.state.attached || cs.askedStuck) return "";
  return `<div class="stuck-row"><button class="chip-btn" id="stuckBtn" type="button" data-lbl="${esc(label)}" data-det="${esc(detail)}">Stuck? Ask Tutor for a tip</button></div>`;
}
function bindStuck(cs) {
  const b = $("stuckBtn"); if (!b) return;
  b.onclick = async () => {
    cs.askedStuck = true;
    b.disabled = true; b.textContent = "Asked Tutor ✓";
    const msg = `I'm stuck on "${b.dataset.lbl}"${b.dataset.det ? ` (${b.dataset.det})` : ""} — can you give me a quick physical tip on how to fix it?`;
    await Coach.respond("learner_message", msg);
  };
}
function speakResult(cs, r) {
  const sp = cs.speak, lang = Deck.lang();
  const a = analyzeTake(r, cs.card, sp.unitIdx);
  const passScore = cs.card.pass_score ?? 78;
  const passes = r.overall_score >= passScore && !a.focusFail;
  $("tiles").innerHTML = tilesHtml(sp.layout, lang, a.states, sp.focusSet, sp.spans);
  bindWordTiles($("tiles"), lang);
  setPill(passes ? okPill(a.solid === a.total ? (a.total > 1 ? `All ${a.total} solid` : "Solid") : `${a.solid} of ${a.total} solid`) : warnPill("Try again"));
  const misses = !passes && cs.takes.length >= 2 ? cs.takes.filter(t => !takePasses(cs, t)).length : 0;
  const last = cs.takes[cs.takes.length - 1] || {};
  const detail = [last.tone_misses && last.tone_misses[0], last.flagged && last.flagged[0]].filter(Boolean).join("; ")
    || `${misses} tries, best ${Math.round(Math.max(...cs.takes.map(t => t.score)))}`;
  $("noteSlot").innerHTML = noteHtml(coachNote(a, r, passes, sp.ann)) + (misses >= 2 ? stuckAskHtml(cs, sp.text, detail) : "");
  bindStuck(cs);
  $("afterSlot").innerHTML = speakInspect(r, a, sp.ann);
  bindInspect($("afterSlot"));
  return passes;
}
const speakKeys = (extra = "") => `${K("R")} listen · ${K("Space")} hold to speak · ${K("D")} model → you${extra} · ${K("Enter")} next · ${K("/")} ask your Tutor`;

const CARDS = {
  // -------------------------------------------------------------- scene (a story; web/scene.js plays it)
  scene: {
    mount(cs, c) {
      const prev = Deck.result(cs.i), o = (prev && prev.outcome) || {}, lang = Deck.lang();
      const report = st => { const { trail, ...story } = st; cs.outcome = { story, trail }; };
      cs.outcome = o;
      $("card").className = "card card-scene scene-card";
      ScenePlayer.start($("card"), c, {
        url: async (text, voice) => { const r = await ensureRef(text, { lang, voice: voice === "main" ? S.voice : voice }); return r && r.audio_url; },
        rate: () => speedPlan().rate,
        trail: o.trail, finished: cs.review && !!(o.story && o.story.done),
        onPlay: text => trace("play_start", { label: text.slice(0, 60) }),
        onStep: st => { if (cs.done || cs.review) return; report(st); Deck.attempt(cs.outcome, cs); },
        onDone: st => { if (cs.done || cs.review) return; report(st); cs.done = true; Deck.complete("passed", cs.outcome, cs); },
        end: { label: "Finish round →", go: () => Deck.next() },
        skip: () => Deck.skip(),
      });
      setKeys(`${K("1")}–${K("9")} choose · ${K("Enter")} go on · ${K("S")} speed · ${K("/")} ask your Tutor about anything here`);
    },
    unmount() { ScenePlayer.stop(); },
    nextState: cs => (cs.done ? "go" : "locked"),
    finalize(cs) { return cs.done ? null : { status: "skipped", outcome: cs.outcome }; },
    onKey: (cs, e) => ScenePlayer.key(e.key),
  },
  // -------------------------------------------------------------- teach
  teach: {
    mount(cs, c) {
      cs.sel = 0; cs.plays = 0; cs.tests = [];
      const lang = Deck.lang(), multi = c.items.length > 1;
      const short = c.items.every(it => [...it.text].length <= 6);
      const list = !multi ? "" : short
        ? `<div class="chunk-grid" style="grid-template-columns:repeat(${Math.min(4, c.items.length)},minmax(0,1fr))">${c.items.map((it, k) => `
            <button class="chunk-chip${k === 0 ? " sel" : ""}" type="button" data-k="${k}"><span class="play-pip" aria-hidden="true">▶</span>${it.speaker ? `<span class="chunk-spk">${esc(it.speaker)}</span>` : ""}
              ${readingOf(it.ann) ? `<span class="chunk-py">${esc(readingOf(it.ann))}</span>` : ""}<span class="chunk-hz ${phraseCls(it.text)}">${esc(it.text)}</span>
              ${it.gloss ? `<span class="chunk-en">${esc(it.gloss)}</span>` : ""}</button>`).join("")}</div>`
        : `<div class="line-list">${c.items.map((it, k) => `
            <button class="line-row${k === 0 ? " sel" : ""}" type="button" data-k="${k}"><span class="line-play">▶</span>
              <span class="line-body">${it.speaker ? `<span class="chunk-spk">${esc(it.speaker)}</span>` : ""}${readingOf(it.ann) ? `<span class="line-py">${esc(readingOf(it.ann))}</span>` : ""}
              <span class="line-hz ${phraseCls(it.text)}">${esc(it.text)}</span>${it.gloss ? `<span class="line-en">${esc(it.gloss)}</span>` : ""}</span></button>`).join("")}</div>`;
      const nextCard = Deck.deck.cards[cs.i + 1];
      Deck.paint(cs, {
        kicker: c.title || CARD_KICKER.teach,
        body: `<div class="hero-phrase" id="hero"></div>${list}<div id="teachFb"><div id="tiles" class="hidden"></div></div>
          <div id="noteSlot">${tutorNote(c.coaching_note)}${tutorNote(c.note)}</div>`,
        actions: `<button class="btn" id="listenBtn" type="button">▶ Listen</button>`,
        speaking: true,
        next: { grow: true, label: nextCard && ["shadow", "speak_from_cue"].includes(nextCard.type) ? "Got it, try saying it →" : "Got it →" },
      });
      this.hero(cs);
      for (const b of $("card").querySelectorAll("[data-k]")) b.onclick = () => this.playItem(cs, +b.dataset.k);
      if (multi) $("listenBtn").textContent = `▶ Play ${c.items.length === 2 ? "both" : "all"}`;
      $("listenBtn").onclick = () => multi ? this.playAll(cs) : this.playItem(cs, 0);
      setKeys(`${multi ? `${K("1")}–${K(String(c.items.length))} play a line · ` : ""}${K("R")} listen · ${K("S")} speed · ${K("Space")} try saying it (optional) · ${K("Enter")} got it · ${K("/")} ask your Tutor`);
      c.items.forEach(it => ensureRef(it.text, { lang, voice: voiceFor(it.voice_role) }));
    },
    hero(cs) {
      const it = cs.card.items[cs.sel], py = readingOf(it.ann);
      $("hero").innerHTML = `${py ? `<span class="hero-py">${esc(py)}</span>` : ""}<span class="hero-hanzi ${phraseCls(it.text)}" lang="${langAttr(Deck.lang())}">${esc(it.text)}</span>
        ${it.gloss ? `<span class="hero-gloss">“${esc(it.gloss)}”</span>` : ""}${it.literal ? `<span class="hero-lit">lit. ${esc(it.literal)}</span>` : ""}`;
    },
    select(cs, k) {
      if (cs.sel !== k) { cs.sel = k; $("tiles").classList.add("hidden"); setPill(CARD_POSTURE.teach.pill); }
      for (const b of $("card").querySelectorAll("[data-k]")) b.classList.toggle("sel", +b.dataset.k === k);
      this.hero(cs);
    },
    playItem(cs, k, seq) {
      this.select(cs, k); cs.plays++;
      const it = cs.card.items[k];
      return playText(it.text, { lang: Deck.lang(), voice: voiceFor(it.voice_role), seq });
    },
    async playAll(cs) {
      cs.plays++;
      const g = newPlay();
      for (let k = 0; k < cs.card.items.length; k++) {
        if (Deck.cs !== cs || !playLive(g)) return;
        this.select(cs, k);
        const it = cs.card.items[k];
        if (!(await playText(it.text, { lang: Deck.lang(), voice: voiceFor(it.voice_role), seq: g }))) return;
        await sleep(450);
      }
    },
    async onTake(cs, blob) {   // optional: try saying the selected line
      const it = cs.card.items[cs.sel];
      const r = await deckScore(cs, blob, it.text);
      cs.tests.push({ text: it.text, score: r.overall_score });
      speakSetup(cs, it.text, it.ann);
      $("tiles").classList.remove("hidden");
      speakResult(cs, r);
      $("listenBtn").textContent = "▶ Model → You";
      $("listenBtn").onclick = () => this.both(cs);
      Deck.attempt(this.outcome(cs), cs);
      return r;
    },
    async both(cs) { const g = newPlay(); if (await this.playItem(cs, cs.sel, g)) { await sleep(250); await playMine(g); } },
    outcome: cs => ({ plays: cs.plays, test_takes: cs.tests.slice(-6) }),
    nextState: () => "go",
    finalize(cs) { return { status: "passed", outcome: this.outcome(cs) }; },
    onKey(cs, e) {
      const n = +e.key;
      if (n >= 1 && n <= cs.card.items.length && cs.card.items.length > 1) { this.playItem(cs, n - 1); return true; }
      const k = e.key.toLowerCase();
      if (k === "r") { cs.card.items.length > 1 ? this.playAll(cs) : this.playItem(cs, 0); return true; }
      if (k === "p") { playMine(); return true; }
      if (k === "d") { this.both(cs); return true; }
      return false;
    },
  },

  // -------------------------------------------------------------- listen_pick
  listen_pick: {
    mount(cs, c) {
      cs.replays = 0; cs.answer = null;
      const ch = c.choices.map((x, k) => {
        const py = x.ann ? readingOf(x.ann) : "";
        return `<button class="opt-btn" type="button" data-k="${k}"><span class="radio-ring" aria-hidden="true"></span>
          <span class="opt-body"><span class="opt-top"><span class="opt-hz ${phraseCls(x.label)}">${esc(x.label)}</span>${py ? `<span class="opt-py">${esc(py)}</span>` : ""}</span>
          ${x.sublabel ? `<span class="opt-en">${esc(x.sublabel)}</span>` : ""}</span><span class="kbd">${k + 1}</span></button>`;
      }).join("");
      Deck.paint(cs, {
        kicker: c.prompt || CARD_KICKER.listen_pick,
        body: `<div class="audio-well"><button class="btn btn-primary" id="lpPlay" type="button">▶ Play audio</button>
            <span class="well-note${lpForcedNormal(c) ? "" : " hidden"}" id="lpSpeedNote" title="This card is meant to be heard at full speed">Normal speed</span></div>
          <div class="pick-lead" id="lpLead">Choose what you heard:</div>
          <div class="opt-grid">${ch}</div><div id="noteSlot">${tutorNote(c.coaching_note)}</div>`,
        actions: `<button class="btn hidden" id="againBtn" type="button">▶ Hear it again</button><span class="wait-hint${cs.review ? " hidden" : ""}" id="lpWait">Pick an option to continue</span>`,
        next: { grow: true, hideLocked: true },
      });
      $("lpPlay").onclick = () => this.play(cs);
      $("againBtn").onclick = () => this.replayAction(cs);
      for (const b of $("card").querySelectorAll(".opt-btn")) b.onclick = () => {
        if (cs.answer === null) this.pick(cs, +b.dataset.k);
        else this.playChoice(cs, +b.dataset.k);
      };
      setKeys(`${K("R")} replay · ${K("S")} speed · ${K("1")}–${K(String(c.choices.length))} pick · ${K("Enter")} next · ${K("/")} ask your Tutor`);
      setTimeout(() => { if (Deck.cs === cs) this.play(cs, true); }, 300);
    },
    // slow_allowed: false keeps this card's prompt at 1x even when the global speed is 0.75x
    // (a quiet "Normal speed" note says so); 1.2x still applies.
    play(cs, auto, seq) {
      if (!auto) cs.replays++;
      return playText(cs.card.audio_text, { lang: Deck.lang(), voice: S.voice, ...(lpForcedNormal(cs.card) ? { speed: 1 } : {}), seq });
    },
    // Resolve playable target-language text for choice k: explicit speak_text, hanzi label,
    // answer_index -> audio_text, or a matching pinyin reading elsewhere in the same deck.
    speakOf(cs, k) {
      const c = cs.card, x = c.choices[k]; if (!x) return null;
      if (x.speak_text) return x.speak_text;
      if (k === c.answer_index && c.audio_text) return c.audio_text;
      if (x.ann && x.ann.units && x.ann.units.length) return x.label;
      if (!cs._pyMap) {
        const norm = s => String(s || "").normalize("NFC").replace(/[\s·•]+/g, "").toLowerCase();
        const m = new Map(), add = (txt, ann) => { const p = norm(readingOf(ann)); if (txt && p && !m.has(p)) m.set(p, txt); };
        for (const card of (Deck.deck && Deck.deck.cards) || []) {
          if (card.type === "listen_pick") add(card.audio_text, card.ann);
          else if (card.type === "teach") (card.items || []).forEach(it => add(it.text, it.ann));
          else if (card.type === "explain") (card.examples || []).forEach(ex => add(ex.text, ex.ann));
          else if (card.type === "shadow") add(card.text, card.ann);
          else if (card.type === "speak_from_cue") add(card.target_text, card.ann);
          else if (card.type === "minimal_pair") { add(card.word_a, card.ann_a); add(card.word_b, card.ann_b); }
        }
        cs._pyMap = m;
      }
      const norm = s => String(s || "").normalize("NFC").replace(/[\s·•]+/g, "").toLowerCase();
      return cs._pyMap.get(norm(x.label)) || null;
    },
    async playChoice(cs, k, seq) {
      const txt = this.speakOf(cs, k); if (!txt) return false;
      const g = seq ?? newPlay();
      const btns = [...$("card").querySelectorAll(".opt-btn")];
      for (const b of btns) b.classList.toggle("playing", +b.dataset.k === k);
      const ok = await playText(txt, { lang: Deck.lang(), voice: S.voice, seq: g });
      if (Deck.cs === cs && playLive(g)) for (const b of btns) b.classList.remove("playing");
      return ok;
    },
    async replayAction(cs) {
      const c = cs.card, chosenTxt = cs.answer !== null ? this.speakOf(cs, cs.answer) : null;
      if (cs.answer !== null && cs.answer !== c.answer_index && chosenTxt && chosenTxt !== c.audio_text) {
        const g = newPlay();
        if (await this.playChoice(cs, cs.answer, g)) {
          await sleep(420);
          if (Deck.cs === cs && playLive(g)) await this.playChoice(cs, c.answer_index, g);
        }
        return;
      }
      this.play(cs);
    },
    pick(cs, k) {
      if (cs.answer !== null || k >= cs.card.choices.length) return;
      const c = cs.card, ok = k === c.answer_index;
      cs.answer = k;
      let playable = 0;
      for (const b of $("card").querySelectorAll(".opt-btn")) {
        const i = +b.dataset.k, txt = this.speakOf(cs, i);
        if (i === c.answer_index) b.classList.add("correct"); else if (i === k) b.classList.add("wrong");
        if (txt) {
          playable++;
          b.disabled = false; b.classList.add("playable");
          const ring = b.querySelector(".radio-ring");
          if (ring) ring.outerHTML = `<span class="play-pip" aria-hidden="true">▶</span>`;
        } else b.disabled = true;
      }
      if ($("lpLead") && playable >= 2) $("lpLead").textContent = `Compare how they sound (tap or press 1–${c.choices.length}):`;
      const py = readingOf(c.ann);
      const said = `<span class="coach-hl">${esc(c.audio_text)}${py ? " " + esc(py) : ""}</span>`;
      $("noteSlot").innerHTML = `<div class="coach-note"><span class="coach-glyph${ok ? " ok-g" : ""}">${ok ? "✓" : "↻"}</span>
        <div>${ok ? "Nice ear!" : "Not quite."} It said ${said}.${c.explanation ? " " + esc(c.explanation) : ""}</div></div>`;
      setPill(ok ? okPill("Correct") : warnPill("Not quite"));
      const chosenTxt = this.speakOf(cs, k);
      $("againBtn").textContent = !ok && chosenTxt && chosenTxt !== c.audio_text ? "▶ Compare (yours → right)" : "▶ Hear it again";
      $("againBtn").classList.remove("hidden");
      if ($("lpWait")) $("lpWait").classList.add("hidden");
      if (playable >= 2) setKeys(`${K("1")}–${K(String(c.choices.length))} hear each choice · ${K("R")} ${!ok && chosenTxt && chosenTxt !== c.audio_text ? "compare" : "replay"} · ${K("S")} speed · ${K("Enter")} next · ${K("/")} ask your Tutor`);
      if (!ok) this.play(cs, true);
      if (!cs.review) Deck.complete(ok ? "passed" : "struggled", this.outcome(cs), cs);
      Deck.updateNext();
    },
    outcome: cs => ({ correct: cs.answer === cs.card.answer_index, chosen_index: cs.answer, replays: cs.replays, speed: S.speed }),
    nextState: cs => cs.answer === null ? "locked" : "go",
    finalize(cs) { return cs.answer === null ? null : { status: cs.answer === cs.card.answer_index ? "passed" : "struggled", outcome: this.outcome(cs) }; },
    onKey(cs, e) {
      const n = +e.key;
      if (n >= 1 && n <= cs.card.choices.length) {
        if (cs.answer === null) this.pick(cs, n - 1); else this.playChoice(cs, n - 1);
        return true;
      }
      const k = e.key.toLowerCase();
      if (k === "r") { cs.answer !== null ? this.replayAction(cs) : this.play(cs); return true; }
      return false;
    },
  },

  // -------------------------------------------------------------- chunk_build
  chunk_build: {
    mount(cs, c) {
      const ca = c.chunk_ann || {};
      const bank = c.target_chunks.map((t, k) => ({ text: t, units: ca.target ? ca.target[k] : null }))
        .concat(c.distractors.map((t, k) => ({ text: t, units: ca.distractors ? ca.distractors[k] : null })));
      for (let tries = 0; tries < 6; tries++) {
        shuffle(bank);
        if (bank.length < 2 || bank.slice(0, c.target_chunks.length).map(b => b.text).join("\u0001") !== c.target_chunks.join("\u0001")) break;
      }
      cs.bank = bank; cs.tray = []; cs.wrong = 0; cs.solved = false; cs.bad = null;
      Deck.paint(cs, {
        kicker: `Build this in ${LANG_NAME[Deck.lang()]}`,
        body: `<div class="cue-big">“${esc(c.cue)}”</div>
          ${c.audio_prompt ? `<div><button class="btn btn-sm" id="cbPlay" type="button">▶ Play the sentence</button></div>` : ""}
          <div class="answer-tray" id="tray"></div><div class="word-bank" id="bank"></div>
          <div id="noteSlot">${tutorNote(c.coaching_note)}</div>`,
        actions: `<button class="btn" id="resetBtn" type="button">Reset</button><button class="btn hidden" id="hearBtn" type="button">▶ Hear it</button>
          <button class="btn btn-cobalt btn-grow" id="checkBtn" type="button" disabled>Check phrase →</button>`,
        next: { grow: true, hideLocked: true },
      });
      if (c.audio_prompt) {
        $("cbPlay").onclick = () => this.play(cs);
        setTimeout(() => { if (Deck.cs === cs) this.play(cs); }, 300);
      }
      $("resetBtn").onclick = () => { if (!cs.solved) { cs.tray = []; cs.bad = null; this.render(cs); status(""); } };
      $("checkBtn").onclick = () => this.check(cs);
      $("hearBtn").onclick = () => this.play(cs);
      this.render(cs);
      setKeys(`${K("1")}–${K(String(cs.bank.length))} add a tile · ${K("Backspace")} take back the last one · ${K("Enter")} check / next${c.audio_prompt ? ` · ${K("R")} replay` : ""} · ${K("/")} ask your Tutor`);
      ensureRef(c.sentence, { lang: Deck.lang() });
    },
    play(cs) { return playText(cs.card.sentence, { lang: Deck.lang() }); },
    tile(b, cls, attr) {
      const py = b.units && b.units.length ? b.units.map(surfaceOf).join(" ") : "";
      return `<button class="word-tile ${cls}" type="button" ${attr}>${py ? `<span class="wt-py">${esc(py)}</span>` : ""}<span class="wt-hz ${phraseCls(b.text)}">${esc(b.text)}</span></button>`;
    },
    render(cs) {
      const n = cs.card.target_chunks.length;
      $("tray").innerHTML = cs.tray.map((k, p) => this.tile(cs.bank[k], `placed${cs.bad === p ? " bad" : ""}`, `data-p="${p}"`)).join("") ||
        `<span class="tray-hint">Tap the tiles in order</span>`;
      $("bank").innerHTML = cs.bank.map((b, k) => cs.tray.includes(k) ? "" : this.tile(b, "", `data-k="${k}"${cs.solved ? " disabled" : ""}`)).join("");
      $("tray").classList.toggle("solved", cs.solved);
      for (const b of $("tray").querySelectorAll(".word-tile")) b.onclick = () => this.remove(cs, +b.dataset.p);
      for (const b of $("bank").querySelectorAll(".word-tile")) b.onclick = () => this.add(cs, +b.dataset.k);
      $("checkBtn").disabled = cs.tray.length !== n;
    },
    add(cs, k) {
      if (cs.solved || !cs.bank[k] || cs.tray.includes(k) || cs.tray.length >= cs.card.target_chunks.length) return;
      cs.tray.push(k); cs.bad = null; this.render(cs);
    },
    remove(cs, p) {
      if (cs.solved || p < 0 || p >= cs.tray.length) return;
      cs.tray.splice(p, 1); cs.bad = null; this.render(cs); status("");
    },
    check(cs) {
      const c = cs.card;
      if (cs.solved || cs.tray.length !== c.target_chunks.length) return;
      const got = cs.tray.map(k => cs.bank[k].text);
      const bad = got.findIndex((t, p) => t !== c.target_chunks[p]);
      if (bad === -1) {
        cs.solved = true; this.render(cs);
        const py = readingOf(c.ann);
        $("noteSlot").innerHTML = `<div class="coach-note"><span class="coach-glyph ok-g">✓</span><div>${cs.wrong ? "Got it!" : "Perfect, first try!"}
          <span class="coach-hl">${esc(c.sentence)}${py ? " " + esc(py) : ""}</span></div></div>`;
        setPill(cs.wrong ? warnPill("Got it") : okPill("First try"));
        for (const id of ["checkBtn", "resetBtn"]) $(id).classList.add("hidden");
        $("hearBtn").classList.remove("hidden");
        status("");
        this.play(cs);
        if (!cs.review) Deck.complete(cs.wrong ? "struggled" : "passed", this.outcome(cs), cs);
        Deck.updateNext();
      } else {
        cs.wrong++; cs.bad = bad; this.render(cs);
        const el = $("tray"); el.classList.remove("shake"); void el.offsetWidth; el.classList.add("shake");
        status(`Not quite: tile ${bad + 1} is out of place. Tap it to send it back.`, true);
        Deck.attempt(this.outcome(cs), cs);
      }
    },
    outcome: cs => ({ correct_first_try: cs.solved && cs.wrong === 0, wrong_checks: cs.wrong, solved: cs.solved }),
    nextState: cs => cs.solved ? "go" : "locked",
    finalize(cs) { return cs.solved ? { status: cs.wrong ? "struggled" : "passed", outcome: this.outcome(cs) } : null; },
    onKey(cs, e) {
      const n = +e.key;
      if (n >= 1 && n <= 9) {   // number = n-th tile still in the bank
        const left = cs.bank.map((_, k) => k).filter(k => !cs.tray.includes(k));
        if (left[n - 1] !== undefined) this.add(cs, left[n - 1]);
        return true;
      }
      if (e.key === "Backspace") { this.remove(cs, cs.tray.length - 1); return true; }
      if (e.key === "Enter" && !cs.solved) { this.check(cs); return true; }
      if (e.key.toLowerCase() === "r" && (cs.card.audio_prompt || cs.solved)) { this.play(cs); return true; }
      return false;
    },
  },

  // -------------------------------------------------------------- shadow
  shadow: {
    mount(cs, c) {
      const tiles = speakSetup(cs, c.text, c.ann);
      Deck.paint(cs, {
        kicker: CARD_KICKER.shadow,
        body: `<div class="speak-hero"><div id="tiles">${tiles}</div>${c.gloss ? `<div class="hero-gloss">“${esc(c.gloss)}”</div>` : ""}${focusLine(c)}</div>
          <div id="noteSlot">${tutorNote(c.coaching_note)}</div>`,
        actions: `<button class="btn" id="refBtn" type="button">▶ Listen</button>${holdBtn("to speak")}`,
        speaking: true,
      });
      $("refBtn").onclick = () => cs.takes.length ? this.both(cs) : this.ref(cs);
      bindWordTiles($("tiles"), Deck.lang());
      setKeys(speakKeys());
      ensureRef(c.text, { lang: Deck.lang() });
    },
    ref: (cs, seq) => playText(cs.card.text, { lang: Deck.lang(), seq }),
    async both(cs) { const g = newPlay(); if (await this.ref(cs, g)) { await sleep(250); await playMine(g); } },
    async onTake(cs, blob) {
      const r = await deckScore(cs, blob, cs.card.text);
      cs.takes.push(takeDigest(r));
      speakResult(cs, r);
      $("refBtn").textContent = "▶ Model → You";
      setHoldVerb("to retry");
      Deck.attempt(speakingOutcome(cs), cs); Deck.updateNext();
      return r;
    },
    nextState: cs => !cs.takes.length ? "locked" : cs.takes.some(t => takePasses(cs, t)) ? "go" : "soft",
    finalize(cs) { const o = speakingOutcome(cs); return o && { status: o.passed_take ? "passed" : "struggled", outcome: o }; },
    onKey(cs, e) { return speakKey(this, cs, e); },
  },

  // -------------------------------------------------------------- speak_from_cue
  speak_from_cue: {
    mount(cs, c) {
      cs.hint = 0; cs.peeked = false; cs.revealed = false;
      const lang = Deck.lang(), pl = c.partner_line;
      const tiles = speakSetup(cs, c.target_text, c.ann);
      const plPy = pl ? readingOf(pl.ann) : "";
      Deck.paint(cs, {
        kicker: CARD_KICKER.speak_from_cue,
        body: `${pl ? `<div class="bubble tutor partner"><button class="play-mini" id="plPlay" type="button" title="Replay (Q)">▶</button><div class="bubble-body">
              <span class="bubble-who">${esc(pl.speaker || "Partner")}</span>${plPy ? `<span class="bubble-py">${esc(plPy)}</span>` : ""}
              <span class="bubble-hz ${phraseCls(pl.text)}" lang="${langAttr(lang)}">${esc(pl.text)}</span>${pl.gloss ? `<span class="bubble-en">“${esc(pl.gloss)}”</span>` : ""}</div></div>` : ""}
          <div class="cue-big"><span class="cue-small">Your turn</span>${esc(c.cue)}</div>
          <div class="target blurred" id="target"><div class="tgt" id="tiles">${tiles}</div>
            <div class="veil"><span>Hidden until you answer: hold Space and say it from memory</span></div></div>
          ${focusLine(c)}<div id="hintSlot"></div><div id="noteSlot">${tutorNote(c.coaching_note)}</div>`,
        actions: `<button class="btn" id="hintBtn" type="button">${c.hint ? "Hint" : "Show answer"}</button>
          <button class="btn hidden" id="refBtn" type="button">▶ Model → You</button>${holdBtn("to answer")}`,
        speaking: true,
      });
      if (pl) { $("plPlay").onclick = () => this.partner(cs); setTimeout(() => { if (Deck.cs === cs) this.partner(cs); }, 300); }
      $("hintBtn").onclick = () => this.hintStep(cs);
      $("refBtn").onclick = () => this.both(cs);
      bindWordTiles($("tiles"), lang);
      setKeys(`${pl ? `${K("Q")} partner line · ` : ""}${K("Space")} hold and answer from memory · ${K("H")} hint, then peek · ${K("D")} model → you (after answering) · ${K("Enter")} next · ${K("/")} ask your Tutor`);
      ensureRef(c.target_text, { lang });
    },
    partner(cs) { const pl = cs.card.partner_line; return pl ? playText(pl.text, { lang: Deck.lang(), voice: otherVoice(S.voice) }) : false; },
    ref(cs, seq) { return cs.revealed ? playText(cs.card.target_text, { lang: Deck.lang(), seq }) : false; },
    async both(cs) { const g = newPlay(); if (await this.ref(cs, g)) { await sleep(250); if (cs.takes.length) await playMine(g); } },
    hintStep(cs) {
      const c = cs.card;
      if (cs.revealed) return;
      if (cs.hint === 0 && c.hint) {
        cs.hint = 1;
        $("hintSlot").innerHTML = `<div class="coach-note"><span class="coach-glyph">?</span><div>${esc(c.hint)}</div></div>`;
        $("hintBtn").textContent = "Show answer";
      } else {
        cs.hint = 2; cs.peeked = true; this.reveal(cs);
        status("Peeked: that's fine. Say it now, and your Tutor will know this one wants another pass.");
      }
      Deck.attempt(this.outcome(cs), cs); Deck.updateNext();
    },
    reveal(cs) {
      cs.revealed = true; $("target").classList.remove("blurred");
      $("hintBtn").classList.add("hidden"); $("refBtn").classList.remove("hidden");
      if (!cs.takes.length) $("refBtn").textContent = "▶ Listen";
    },
    async onTake(cs, blob) {
      const r = await deckScore(cs, blob, cs.card.target_text);
      cs.takes.push(takeDigest(r));
      if (!cs.revealed) this.reveal(cs);
      $("refBtn").textContent = "▶ Model → You";
      speakResult(cs, r);
      setHoldVerb("to retry");
      Deck.attempt(this.outcome(cs), cs); Deck.updateNext();
      return r;
    },
    outcome: cs => ({ ...(speakingOutcome(cs) || { n_takes: 0, pass_score: cs.card.pass_score }), hint_used: cs.hint >= 1, peeked: cs.peeked }),
    nextState: cs => !cs.takes.length ? "locked" : cs.takes.some(t => takePasses(cs, t)) && !cs.peeked ? "go" : "soft",
    finalize(cs) {
      if (!cs.takes.length && !cs.hint) return null;
      const o = this.outcome(cs);
      return { status: o.passed_take && !cs.peeked ? "passed" : "struggled", outcome: o };
    },
    onKey(cs, e) {
      const k = e.key.toLowerCase();
      if (k === "q") { this.partner(cs); return true; }
      if (k === "h") { this.hintStep(cs); return true; }
      return speakKey(this, cs, e);
    },
  },

  // -------------------------------------------------------------- minimal_pair
  minimal_pair: {
    mount(cs, c) {
      cs.attempts = 0; cs.passes = 0; cs.verdicts = []; cs.lastMeter = "";
      if (c.target === "random") {
        // Balanced queue: reps=2 always practices both A and B (random order, never A twice).
        const pair = Math.random() < 0.5 ? ["a", "b"] : ["b", "a"];
        cs.queue = Array.from({ length: c.reps }, (_, k) => pair[k % 2]);
        cs.target = cs.queue[0];
      } else {
        cs.queue = null;
        cs.target = c.target;
      }
      Deck.paint(cs, {
        kicker: "Minimal pair · keep these two apart",
        body: `<div class="name-grid" id="pairGrid"></div><div id="pairMeter"></div><div id="noteSlot">${tutorNote(c.coaching_note)}</div>`,
        actions: `<button class="btn" id="refBtn" type="button">▶ Compare A → B</button>${holdBtn("to say it")}`,
        speaking: true,
      });
      this.render(cs);
      $("refBtn").onclick = () => this.compare(cs);
      setKeys(`${K("R")} compare A → B · ${K("Space")} hold and say the highlighted word · ${K("P")} your take · ${K("T")} switch target · ${K("Enter")} next · ${K("/")} ask your Tutor`);
      [c.word_a, c.word_b].forEach(t => ensureRef(t, { lang: Deck.lang() }));
    },
    word: (cs, k) => k === "a" ? cs.card.word_a : cs.card.word_b,
    async playSide(cs, k, seq) {
      const g = seq ?? newPlay();
      const cards = [...$("pairGrid").querySelectorAll(".choice-card")];
      for (const el of cards) el.classList.toggle("playing", el.dataset.k === k);
      const ok = await playText(this.word(cs, k), { lang: Deck.lang(), seq: g });
      if (Deck.cs === cs && playLive(g)) for (const el of cards) el.classList.remove("playing");
      return ok;
    },
    async compare(cs) {
      const g = newPlay();
      if (await this.playSide(cs, "a", g)) { await sleep(380); if (Deck.cs === cs && playLive(g)) await this.playSide(cs, "b", g); }
    },
    render(cs) {
      const c = cs.card;
      const one = (k, w, gloss, ann) => `<div class="choice-card pair${cs.target === k ? " picked" : " contrast"}" data-k="${k}" role="button" tabindex="-1" title="Click to hear ${esc(w)}">
          <span class="pair-tag">${cs.target === k ? "Say this" : "Not this one"}</span><span class="play-mini corner" aria-hidden="true">▶</span>
          ${readingOf(ann) ? `<span class="choice-py">${esc(readingOf(ann))}</span>` : ""}<span class="choice-hz ${phraseCls(w)}">${esc(w)}</span>
          ${gloss ? `<span class="choice-en">${esc(gloss)}</span>` : ""}</div>`;
      $("pairGrid").innerHTML = one("a", c.word_a, c.gloss_a, c.ann_a) + one("b", c.word_b, c.gloss_b, c.ann_b);
      if ($("pairMeter")) $("pairMeter").innerHTML = cs.lastMeter || "";
      setPill(`<span class="pill ${cs.passes >= c.reps ? "ok" : "turn-speak"}"><span class="dot"></span>${cs.passes} / ${c.reps} clear</span>`);
      setHoldVerb(`to say “${this.word(cs, cs.target)}”`);
      for (const el of $("pairGrid").querySelectorAll(".choice-card")) el.onclick = () => { if (!A.recording) this.playSide(cs, el.dataset.k); };
    },
    async onTake(cs, blob) {
      const c = cs.card;
      const r = await scorePair(blob, Deck.lang(), c.word_a, c.word_b, cs.target, deckFields(cs));
      cs.attempts++; cs.verdicts.push(r.verdict); if (r.verdict === "pass") cs.passes++;
      S.last = r;
      const said = `<span class="coach-hl">${esc(r.intended_text)}</span>`, heard = `<span class="coach-hl">${esc(r.heard_text)}</span>`;
      const nextWord = cs.queue && cs.passes < c.reps ? this.word(cs, cs.queue[cs.passes]) : null;
      const note = r.verdict === "pass"
        ? { glyph: "✓", ok: true, html: `Clear! The grader heard ${said}.${cs.passes < c.reps ? (nextWord ? ` Now try ${nextWord}.` : " One more to lock it in.") : ""}` }
        : r.verdict === "ambiguous"
          ? { glyph: "~", ok: false, html: `Close call: landed right in the middle. Tap both cards to hear the contrast, then exaggerate ${said} a little.` }
          : { glyph: "↻", ok: false, html: `It landed closer to ${heard} than ${said}. Tap both cards (or Compare A → B) and listen for what changes.` };
      const pB = r.intended === "a" ? 1 - r.conf : r.conf;
      cs.lastMeter = `<div class="pair-meter"><div class="tuglab"><span>${esc(c.word_a)}</span><span>${esc(c.word_b)}</span></div>
        <div class="tug"><div class="mid"></div><div class="knob" style="left:${(6 + 88 * pB).toFixed(1)}%"></div></div>
        <div class="tug-cap">Where your take landed between the two</div></div>`;
      const tones = (r.tones || []).filter(t => t.posterior).map(t => `${esc(t.syllable)}: ` + Object.entries(t.posterior).map(([k, v]) => `T${k} ${Math.round(100 * v)}%`).join(" · ")).join("<br>");
      $("afterSlot").innerHTML = inspectHtml(`<div class="insp-kv">verdict <b>${esc(r.verdict)}</b> · margin <b>${(+r.margin).toFixed(2)}</b> (pass ≥ ${r.pass_margin}) · sounds <b>${(+r.components.seg_margin).toFixed(2)}</b>${r.lang === "cmn" ? ` · tone <b>${(+r.components.tone_margin).toFixed(2)}</b>` : ""}</div>
        ${tones ? `<div class="insp-ipa">${tones}</div>` : ""}
        <div class="insp-ipa">heard [${esc(r.recognized)}] · A /${esc(r.candidates.a.ipa)}/ · B /${esc(r.candidates.b.ipa)}/</div>
        ${S.dev && r.timing_ms ? `<div class="insp-kv">latency: model <b>${r.timing_ms.total} ms</b></div>` : ""}`);
      bindInspect($("afterSlot"));
      Deck.attempt(this.outcome(cs), cs);
      this.render(cs);
      const misses = cs.verdicts.filter(v => v !== "pass").length;
      $("noteSlot").innerHTML = noteHtml(note) + (r.verdict !== "pass" && misses >= 2 ? stuckAskHtml(cs, `${c.word_a} vs ${c.word_b}`, `aiming for ${r.intended_text}, heard ${r.heard_text}`) : "");
      bindStuck(cs);
      if (r.verdict === "pass" && cs.queue && cs.passes < c.reps)
        setTimeout(() => { if (Deck.cs === cs && !A.recording) { cs.target = cs.queue[cs.passes]; this.render(cs); } }, 1100);
      Deck.updateNext();
      return r;
    },
    outcome: cs => ({ attempts: cs.attempts, passes: cs.passes, reps: cs.card.reps, verdicts: cs.verdicts.slice(-8) }),
    nextState: cs => cs.passes >= cs.card.reps ? "go" : cs.attempts ? "soft" : "locked",
    finalize(cs) { return cs.attempts ? { status: cs.passes >= cs.card.reps ? "passed" : "struggled", outcome: this.outcome(cs) } : null; },
    onKey(cs, e) {
      const k = e.key.toLowerCase();
      if (k === "r") { this.compare(cs); return true; }
      if (k === "p") { playMine(); return true; }
      if (k === "t") { cs.target = cs.target === "a" ? "b" : "a"; this.render(cs); return true; }
      return false;
    },
  },

  // -------------------------------------------------------------- custom_widget
  custom_widget: {
    mount(cs, c) {
      cs.done = false; cs.summary = null; cs.pending = null;
      Deck.paint(cs, {
        kicker: c.title || CARD_KICKER.custom_widget,
        body: `${tutorNote(c.coaching_note)}<div class="cw-wrap"><iframe class="cw-frame" id="cwFrame" sandbox="allow-scripts" style="height:${c.height}px" title="${esc(c.title || "custom widget")}"></iframe>
          <div class="cw-rec hidden" id="cwRec"></div></div>`,
        speaking: true,
      });
      cs.frame = $("cwFrame");
      cs.frame.srcdoc = widgetDoc(c.html, Deck.lang());
      setKeys(`Interact with the widget · ${K("Enter")} next once it's done (click outside the widget first) · ${K("/")} ask your Tutor`);
    },
    unmount(cs) { if (cs.pending) { cs.pending.reject(new Error("card closed")); cs.pending = null; } },
    canRecord: cs => !!cs.pending,
    askTake(cs, text, prompt) {
      if (cs.pending) cs.pending.reject(new Error("superseded by a new scoreAudio call"));
      return new Promise((resolve, reject) => {
        cs.pending = { text, resolve, reject };
        const ov = $("cwRec"); ov.classList.remove("hidden");
        ov.innerHTML = `<span class="kicker">${esc(prompt || "Say this")}</span><div class="say ${phraseCls(text)}" lang="${langAttr(Deck.lang())}">${esc(text)}</div>
          ${recStrip()}<div class="action-row">${holdBtn("to speak")}<button class="btn" id="cwCancel" type="button">Cancel</button></div>`;
        const rb = ov.querySelector(".rec"); bindRec(rb);
        $("cwCancel").onclick = () => this.cancel(cs);
        rb.focus();   // pull keyboard focus out of the iframe so Space reaches this page
      });
    },
    cancel(cs) {
      const p = cs.pending; if (!p) return;
      cs.pending = null; $("cwRec").classList.add("hidden"); p.reject(new Error("cancelled by learner"));
    },
    async onTake(cs, blob) {
      const p = cs.pending; if (!p) return null;
      try {
        const r = await deckScore(cs, blob, p.text);
        cs.takes.push(takeDigest(r));
        cs.pending = null; $("cwRec").classList.add("hidden");
        p.resolve(r);
        return r;
      } catch (e) { cs.pending = null; $("cwRec").classList.add("hidden"); p.reject(e); throw e; }
    },
    finish(cs, summary) {
      let s = {};
      try { s = JSON.parse(JSON.stringify(summary ?? {})); } catch {}
      if (JSON.stringify(s).length > 4000) s = { note: "summary too large; truncated", status: s.status };
      cs.done = true; cs.summary = s;
      Deck.complete(this.status(cs), { summary: s }, cs);
      Deck.updateNext(); status("Done: press Next (or click outside the widget and press Enter).");
    },
    status: cs => ["passed", "struggled"].includes(cs.summary && cs.summary.status) ? cs.summary.status : "passed",
    nextState: cs => cs.done ? "go" : "locked",
    finalize(cs) { return cs.done ? { status: this.status(cs), outcome: { summary: cs.summary } } : null; },
  },

  // -------------------------------------------------------------- input_choice (Phase 1)
  input_choice: {
    mount(cs, c) {
      cs.sel = null; cs.value = c.input ? (c.input.default || "") : "";
      const speakable = c.choices.filter(x => x.speak_text);
      const grid = c.choices.length ? `<div class="name-grid${c.choices.length > 2 ? " many" : ""}">${c.choices.map((x, k) => `
          <button class="choice-card" type="button" data-k="${k}">${x.reading ? `<span class="choice-py">${esc(x.reading)}</span>` : ""}
            <span class="choice-hz ${phraseCls(x.text)}">${esc(x.text)}</span>${x.description ? `<span class="choice-en">${esc(x.description)}</span>` : ""}</button>`).join("")}</div>` : "";
      const field = c.input ? `<div class="field-wrap">${c.input.label ? `<label class="field-label" for="icField">${esc(c.input.label)}</label>` : ""}
          <div class="field-row"><input class="text-field" id="icField" type="text" maxlength="80" autocomplete="off"
            placeholder="${esc(c.input.placeholder || "Type here…")}" value="${esc(cs.value)}" aria-label="${esc(c.input.label || c.prompt)}"></div></div>` : "";
      Deck.paint(cs, {
        kicker: c.prompt,
        pill: `<span class="pill turn-pick"><span class="dot"></span>${c.choices.length ? "Your turn · Pick one" : "Your turn"}</span>`,
        body: `${field}${grid}<div id="noteSlot">${tutorNote(c.coaching_note)}</div>`,
        actions: speakable.length >= 2 ? `<button class="btn" id="hearAll" type="button">▶ Hear ${speakable.length === 2 ? "both" : "all"}</button>` : "",
        next: { grow: true, primary: true },
      });
      for (const b of $("card").querySelectorAll(".choice-card")) b.onclick = () => this.pick(cs, +b.dataset.k);
      if ($("hearAll")) $("hearAll").onclick = () => this.hearAll(cs);
      const f = $("icField");
      if (f) {
        f.oninput = () => { cs.value = f.value; Deck.updateNext(); };
        f.onkeydown = e => { if (e.key === "Enter") { e.preventDefault(); f.blur(); Deck.next(); } };
        if (!c.choices.length) setTimeout(() => { if (Deck.cs === cs) f.focus(); }, 50);
      }
      setKeys(`${c.choices.length ? `${K("1")}–${K(String(c.choices.length))} pick (and hear it) · ` : ""}${K("Enter")} ${esc(c.submit_label.replace("{choice}", "").replace(/\s+/g, " ").trim())} · ${K("/")} ask your Tutor`);
      speakable.forEach(x => ensureRef(x.speak_text, { lang: Deck.lang() }));
    },
    pick(cs, k) {
      const x = cs.card.choices[k]; if (!x) return;
      cs.sel = k;
      for (const b of $("card").querySelectorAll(".choice-card")) b.classList.toggle("picked", +b.dataset.k === k);
      if (x.speak_text) playText(x.speak_text, { lang: Deck.lang() });
      Deck.updateNext();
    },
    async hearAll(cs) {
      const g = newPlay();
      for (const [k, x] of cs.card.choices.entries()) {
        if (!x.speak_text || Deck.cs !== cs || !playLive(g)) continue;
        for (const b of $("card").querySelectorAll(".choice-card")) b.classList.toggle("playing", +b.dataset.k === k);
        const ok = await playText(x.speak_text, { lang: Deck.lang(), seq: g });
        if (!ok) break;
        await sleep(400);
      }
      for (const b of $("card").querySelectorAll(".choice-card")) b.classList.remove("playing");
    },
    nextLabel(cs) {
      const x = cs.sel === null ? null : cs.card.choices[cs.sel];
      return cs.card.submit_label.replace("{choice}", x ? x.text : "").replace(/\s+/g, " ").trim();
    },
    outcome(cs) {
      const c = cs.card, x = cs.sel === null ? null : c.choices[cs.sel], o = {};
      if (c.input) o.input_value = (cs.value || "").trim();
      if (x) { o.selected_id = x.id; o.selected_text = x.text; }
      return o;
    },
    nextState(cs) {
      const c = cs.card;
      if (c.choices.length) return cs.sel === null ? "locked" : "go";
      return (cs.value || "").trim() ? "go" : "locked";
    },
    finalize(cs) { return this.nextState(cs) === "go" ? { status: "passed", outcome: this.outcome(cs) } : null; },
    onKey(cs, e) {
      const n = +e.key;
      if (n >= 1 && n <= cs.card.choices.length) { this.pick(cs, n - 1); return true; }
      return false;
    },
  },

  // -------------------------------------------------------------- explain (Phase 1B)
  // A 30-second mini-lesson with tappable audio examples; finishing it saves the concept to
  // Lexicon → Notes (server side, on "complete").
  explain: {
    mount(cs, c) {
      cs.played = new Set();
      const words = c.sections.reduce((n, x) => n + `${x.heading} ${x.text}`.split(/\s+/).length, 0);
      const secs = Math.max(15, Math.round(words / 3.3 / 5) * 5);   // ~200 wpm, rounded to 5 s
      Deck.paint(cs, {
        kicker: `${CARD_KICKER.explain} · ${secs} sec`,
        body: `<div class="explain-title">${esc(c.title)}</div>
          <div class="explain-body">${c.sections.map(x => `<div class="explain-sec">${x.heading ? `<h4>${inlineMd(x.heading)}</h4>` : ""}<p>${inlineMd(x.text)}</p></div>`).join("")}</div>
          ${exampleGrid(c.examples, Deck.lang())}<div id="noteSlot">${tutorNote(c.coaching_note)}</div>`,
        next: { grow: true, label: c.cta_label },
      });
      for (const b of $("card").querySelectorAll(".ex-chip")) b.onclick = () => this.playEx(cs, +b.dataset.k);
      setKeys(`${c.examples.length ? `${K("1")}–${K(String(c.examples.length))} hear an example · ` : ""}${K("S")} speed · ${K("Enter")} ${esc(c.cta_label.replace(/\s*→\s*$/, "").toLowerCase())} · ${K("/")} ask your Tutor`);
      c.examples.forEach(x => ensureRef(x.text, { lang: Deck.lang() }));
    },
    playEx(cs, k) {
      const x = cs.card.examples[k]; if (!x) return;
      cs.played.add(k);
      for (const b of $("card").querySelectorAll(".ex-chip")) b.classList.toggle("playing", +b.dataset.k === k);
      playText(x.text, { lang: Deck.lang() }).then(() => { const b = $("card").querySelector(`.ex-chip[data-k="${k}"]`); if (b) b.classList.remove("playing"); });
    },
    outcome: cs => ({ concept_id: cs.card.concept_id, examples_played: cs.played.size }),
    nextState: () => "go",
    nextLabel: cs => cs.card.cta_label,
    finalize(cs) { return { status: "passed", outcome: this.outcome(cs) }; },
    onKey(cs, e) {
      const n = +e.key;
      if (n >= 1 && n <= cs.card.examples.length) { this.playEx(cs, n - 1); return true; }
      return false;
    },
  },
};
const lpForcedNormal = c => c.slow_allowed === false && S.speed < 1;
// Tappable audio examples (explain Card, Lexicon → Notes): reading · tag on top, the phrase, the gloss.
function exampleGrid(examples, lang) {
  if (!examples || !examples.length) return "";
  return `<div class="ex-grid">${examples.map((x, k) => {
    const top = [x.reading || readingOf(x.ann), x.tag].filter(Boolean).join(" · ");
    return `<button class="ex-chip" type="button" data-k="${k}"><span class="play-pip" aria-hidden="true">▶</span><div class="ex-body">${top ? `<div class="ex-py">${esc(top)}</div>` : ""}<div class="ex-hz ${phraseCls(x.text)}" lang="${langAttr(lang)}">${esc(x.text)}</div>${x.gloss ? `<div class="ex-en">${esc(x.gloss)}</div>` : ""}</div></button>`;
  }).join("")}</div>`;
}
function focusLine(c) {
  return c.focus ? `<div class="focus-line">Focus on <span class="coach-hl">${esc(c.focus.text)}</span>${c.focus.gate ? "" : " <span class=\"muted-sm\">(practice only: not graded on this line)</span>"}</div>` : "";
}
function speakKey(T, cs, e) {
  const k = e.key.toLowerCase();
  if (k === "r") { T.ref(cs); return true; }
  if (k === "p") { playMine(); return true; }
  if (k === "d") { T.both(cs); return true; }
  return false;
}

// ------------------------------------------------------------------ custom_widget sandbox + bridge
// The widget runs in <iframe sandbox="allow-scripts"> (opaque origin: no cookies, no DOM access to
// this page) with a CSP that blocks all network access, so it can only talk through DeckBridge.
// It gets the documented theme variables (--bg --panel --ink --muted --line --accent --ok --warn
// --err --chip) mapped from the Paper Press tokens, plus the Paper Press names themselves.
function widgetDoc(html, lang) {
  const cs = getComputedStyle(document.documentElement), v = n => cs.getPropertyValue(n).trim();
  const map = { "--bg": "--bg", "--panel": "--surface", "--ink": "--ink", "--muted": "--muted", "--line": "--border-soft",
    "--accent": "--accent", "--accent-ink": "--accent-ink", "--ok": "--ok-fg", "--warn": "--warn-fg", "--err": "--err-fg",
    "--chip": "--chip-bg", "--surface": "--surface", "--surface-sub": "--surface-sub", "--border-ink": "--border-ink",
    "--cobalt": "--cobalt", "--ok-bg": "--ok-bg", "--warn-bg": "--warn-bg" };
  const vars = Object.entries(map).map(([k, src]) => `${k}:${v(src)}`).join(";");
  const head = `<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; media-src data: blob:; font-src data:">
<style>:root{${vars}}html,body{margin:0;background:var(--panel);color:var(--ink);font:500 15px/1.45 "Avenir Next",-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif}body{padding:14px}button{font:inherit}</style>
<script>(function(){var seq=0,pend={};function call(t,p){return new Promise(function(res,rej){var id=++seq;pend[id]={res:res,rej:rej};parent.postMessage({__deck:1,id:id,type:t,payload:p},"*")})}
window.addEventListener("message",function(e){if(e.source!==parent)return;var m=e.data;if(!m||m.__deck!==1||!pend[m.id])return;var q=pend[m.id];delete pend[m.id];m.ok?q.res(m.result):q.rej(new Error(m.error||"DeckBridge call failed"))});
window.DeckBridge={lang:${JSON.stringify(lang)},
playTTS:function(text,opts){return call("playTTS",{text:String(text),opts:opts||{}})},
scoreAudio:function(text,opts){return call("scoreAudio",{text:String(text),opts:opts||{}})},
complete:function(summary){return call("complete",{summary:summary||{}})}};})();</script>`;
  const hm = html.match(/<head[^>]*>/i);
  if (hm) return html.replace(hm[0], () => hm[0] + head);
  const ht = html.match(/<html[^>]*>/i);
  if (ht) return html.replace(ht[0], () => ht[0] + "<head>" + head + "</head>");
  return `<!doctype html><html><head>${head}</head><body>${html}</body></html>`;
}
window.addEventListener("message", async e => {
  const cs = Deck.cs, m = e.data;
  if (!cs || cs.card.type !== "custom_widget" || !cs.frame || e.source !== cs.frame.contentWindow || !m || m.__deck !== 1) return;
  const win = cs.frame.contentWindow;
  const reply = (ok, result, error) => { try { win.postMessage({ __deck: 1, id: m.id, ok, result, error }, "*"); } catch {} };
  const p = m.payload || {}, T = CARDS.custom_widget;
  try {
    if (m.type === "playTTS") {
      const text = String(p.text || "").trim().slice(0, 200);
      if (!text) throw new Error("playTTS needs text");
      const sp = speedPlan(p.opts && p.opts.slow ? { speed: 0.75 } : {});   // {slow: true} forces the slow take
      const r = await ensureRef(text, { lang: Deck.lang(), slow: sp.slow });
      if (!r) throw new Error("reference audio unavailable");
      reply(true, { played: await play(r.audio_url, "widget: " + text, sp.rate), duration_ms: r.duration_ms });
    } else if (m.type === "scoreAudio") {
      const text = String(p.text || "").trim().slice(0, 200);
      if (!text) throw new Error("scoreAudio needs the expected text");
      reply(true, await T.askTake(cs, text, p.opts && p.opts.prompt));
    } else if (m.type === "complete") {
      T.finish(cs, p.summary); reply(true, { ok: true });
    } else reply(false, null, "unknown DeckBridge call: " + m.type);
  } catch (err) { reply(false, null, String((err && err.message) || err)); }
});

// ------------------------------------------------------------------ round summary
const Summary = {
  stats() {
    const d = Deck.deck, res = Deck.prog().results;
    const rows = d.cards.map((c, i) => ({ c, r: res[String(i)], o: (res[String(i)] || {}).outcome || {} }));
    const of = (...t) => rows.filter(x => t.includes(x.c.type));
    const story = of("scene").map(x => x.o.story || {}), asked = story.flatMap(s => (s.picks || []).filter(p => "right" in p)), built = story.flatMap(s => s.builds || []);
    const lp = of("listen_pick").filter(x => x.r && x.o.chosen_index !== undefined && x.o.chosen_index !== null);
    const cb = of("chunk_build").filter(x => x.o.solved);
    const sp = of("shadow", "speak_from_cue").filter(x => x.o.n_takes);
    const mp = of("minimal_pair").filter(x => x.o.attempts);
    const polish = [...new Set(rows.flatMap(x => [...(x.o.tone_misses || []), ...(x.o.flagged || []).filter(f => /\(err\)$/.test(f))]
      .map(s => s.split(/[:\s]/)[0]).filter(Boolean)))];
    const practiced = [...new Set(rows.flatMap(({ c }) => c.type === "teach" ? c.items.map(it => it.text) :
      c.type === "shadow" ? [c.text] : c.type === "speak_from_cue" ? [c.target_text] : c.type === "chunk_build" ? [c.sentence] :
      c.type === "listen_pick" ? [c.audio_text] : c.type === "minimal_pair" ? [c.word_a, c.word_b] : c.type === "scene" ? c.new_words.map(w => w.text) : []))];
    return {
      listen: lp.length + asked.length ? [lp.filter(x => x.o.correct).length + asked.filter(p => p.right).length, lp.length + asked.length] : null,
      build: cb.length + built.length ? [cb.filter(x => x.o.correct_first_try).length + built.filter(b => b.tries === 1).length, cb.length + built.length] : null,
      speak: sp.length ? [sp.filter(x => x.o.passed_take && !x.o.peeked).length, sp.length] : null,
      pairs: mp.length ? [mp.filter(x => x.o.passes >= x.o.reps).length, mp.length] : null,
      peeks: rows.filter(x => x.o.peeked).length, skipped: rows.filter(x => x.r && x.r.status === "skipped").length,
      polish, practiced, notes: of("explain").filter(x => x.r && x.r.status !== "skipped").map(x => x.c.title),
    };
  },
  render() {
    const d = Deck.deck, st = this.stats(), lang = d.lang;
    const box = (v, lbl, tone) => `<div class="stat-box${tone ? " " + tone : ""}"><div class="stat-num">${v}</div><div class="stat-lbl">${esc(lbl)}</div></div>`;
    const frac = (x, lbl) => x && box(`${x[0]}/${x[1]}`, lbl, x[0] === x[1] ? "ok" : x[0] < x[1] / 2 ? "warn" : "");
    const boxes = [frac(st.listen, "Heard right"), frac(st.build, "Built first try"), frac(st.speak, "Said it solid"),
      frac(st.pairs, "Pairs cleared")].filter(Boolean);
    const qr = d.quick_replies && d.quick_replies.length ? d.quick_replies : ["Good pace — continue", "More speaking", "Drill what I missed"];
    const chips = list => `<div class="chip-row">${list.map(t => `<span class="lex-chip ${phraseCls(t)}" lang="${langAttr(lang)}">${esc(t)}</span>`).join("")}</div>`;
    $("card").className = "card card-summary";
    $("card").innerHTML = `${devTag("summary")}<div class="card-head"><span class="kicker">Round complete</span><span class="pill ok"><span class="dot"></span>${d.cards.length} card${d.cards.length === 1 ? "" : "s"}</span></div>
      <div class="sum-title">${esc(d.title)}</div>
      ${boxes.length ? `<div class="stat-row" style="grid-template-columns:repeat(${boxes.length},1fr)">${boxes.join("")}</div>` : `<p class="muted-line">No answers recorded this round.</p>`}
      ${st.polish.length ? `<div class="sum-sec"><span class="sec-lbl">To polish next</span>${chips(st.polish.slice(0, 8))}</div>` : ""}
      ${st.practiced.length ? `<div class="sum-sec"><span class="sec-lbl">Practiced · saved to your Lexicon</span>${chips(st.practiced.slice(0, 12))}</div>` : ""}
      ${st.notes.length ? `<div class="sum-sec"><span class="sec-lbl">Explained · saved to Notes</span><div class="chip-row">${st.notes.map(t => `<span class="lex-chip latin">${esc(t)}</span>`).join("")}</div></div>` : ""}
      <div class="coach-note"><span class="coach-glyph ok-g">语</span><div id="sumCoach"></div></div>
      <div class="sum-sec"><span class="sec-lbl">Steer the next round</span><div class="chip-row">${qr.map(q => `<button class="chip-btn" type="button" data-q="${esc(q)}">${esc(q)}</button>`).join("")}</div></div>
      <div class="action-row"><button class="btn" id="deskBtn" type="button">Back to desk</button><button class="btn" id="againBtn" type="button">Play again</button>
        <button class="btn btn-cobalt btn-grow" id="contBtn" type="button">${Coach.state.attached && !d.local ? "Continue →" : "Next round →"}</button></div>
      <div class="card-foot"><span class="status" id="status"></span><button class="link-btn" id="reviewBtn" type="button">Review cards</button></div>`;
    $("contBtn").onclick = () => this.cont();
    $("deskBtn").onclick = () => this.back();
    $("reviewBtn").onclick = () => Deck.show(0);
    $("againBtn").onclick = () => this.again();
    for (const b of $("card").querySelectorAll("[data-q]")) b.onclick = () => this.cont(b.dataset.q);
    this.renderCoach();
  },
  renderCoach() {
    const el = $("sumCoach"); if (!el || Deck.view !== "summary") return;
    const st = Coach.state;
    const cb = $("contBtn");
    if (cb && !cb.disabled) cb.textContent = st.attached && !Deck.deck.local ? "Continue →" : "Next round →";
    let h = Deck.sumNote ? `${Deck.sumNote} ` : "";
    if (!st.attached) {
      const others = Deck.demo.filter(x => x.id !== Deck.deck.id);
      h += `No Tutor connected: run <code>claude</code> in this folder and say <strong>start</strong> for rounds built around your results.` +
        (others.length ? `<div class="welcome-more">${others.map(o => `<button class="link-btn" data-open="${esc(o.id)}">Try “${esc(o.title)}” →</button>`).join("")}</div>` : "");
    } else if (st.thinking) h += `<span class="thinking"><span class="spin"></span>Your Tutor is building the next round…</span>`;
    else if (!Deck.prog().completed) h += "Your Tutor gets these results in a few seconds. Tap a chip first to steer the next round.";
    else if (!h) h = "Your Tutor has this round's results.";
    el.innerHTML = h;
    for (const b of el.querySelectorAll("[data-open]")) b.onclick = () => Deck.open(b.dataset.open, false);
  },
  // The server reports the round ~15 s after the summary appears even if nothing is tapped; a chip
  // tapped before the Tutor picks that report up rides along with it, a later one becomes a message.
  async nextLocal() {
    const btn = $("contBtn"); if (btn) { btn.disabled = true; btn.textContent = "Building next round…"; }
    try {
      await Deck._q;
      const r = await postJSON("/api/deck/local", { lang: Deck.lang() });
      if (r && r.deck) { Deck.addPushed(r.deck); Deck.open(r.deck.id, false); return; }
    } catch {}
    this.back();
  },
  async cont(message) {
    if (Deck.deck.local || !Coach.state.attached) { await this.nextLocal(); return; }
    const r = await Coach.respond("deck_completed", message || "continue");
    Deck.prog().completed = true;
    Deck.sumNote = !r || !r.coach_attached ? "" : r.already_completed ? "Your Tutor already has this round's results."
      : `Sent${message ? `: “${esc(message)}”` : ""}.`;
    Deck.renderHead(); this.renderCoach();
    if (!r || !r.coach_attached) await this.nextLocal();
  },
  // Back to desk: the round is done; Home Base opens with one quiet line of what actually changed.
  // A connected Tutor still gets the results (it can set out the next round; that waits on the desk).
  async back() {
    const d = Deck.deck; if (!d || this._leaving) return;
    this._leaving = true;
    try {
      const st = this.stats(), p = Deck.prog();
      if (!d.local && !p.completed && Coach.state.attached) await Coach.respond("deck_completed", "Back to desk (taking a breather)");
      p.completed = true;
      await Deck._q;            // the last card events have reached the Lexicon
      await Lex.refresh();
      Deck.home(Home.closureText(d, st));
    } finally { this._leaving = false; }
  },
  again() {
    Deck.event("reset");
    Deck.progress[Deck.deck.id] = { current: 0, results: {}, completed: false };
    Deck.sumNote = "";
    Deck.show(0);
  },
};
