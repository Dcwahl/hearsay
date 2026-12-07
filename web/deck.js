"use strict";
// v2 deck runner: progress header, the 7 card primitives, round summary.
// Every card type implements: mount(cs, card), nextState(cs) -> "locked" | "soft" | "go",
// finalize(cs) -> {status, outcome} | null, and optionally onKey(cs, e) / onTake(cs, blob) / canRecord(cs).
const CARD_LABEL = { teach: "Learn", listen_pick: "Listen & pick", chunk_build: "Build it", shadow: "Say it",
  speak_from_cue: "Say it from memory", minimal_pair: "Minimal pair", custom_widget: "Experiment" };
const FINAL = new Set(["passed", "struggled", "skipped"]);

const Deck = {
  demo: [], pushed: [], progress: {}, activeId: null, loaded: false,
  deck: null, idx: 0, view: "none", cs: null, sumNote: "", _q: Promise.resolve(),

  all() { return [...this.pushed, ...this.demo]; },
  byId(id) { return this.all().find(d => d.id === id) || null; },
  prog(id = this.deck && this.deck.id) { return this.progress[id] || (this.progress[id] = { current: 0, results: {} }); },
  result(i) { return this.prog().results[String(i)]; },
  lang() { return this.deck ? this.deck.lang : S.lang; },

  async load() {
    for (;;) {
      try { const d = await api("/api/decks"); this.ingest(d); return d; }
      catch (e) {
        if (S.mode === "deck") $("card").innerHTML = `<p class="status">Waiting for the model server… ${esc(e.message)}</p>`;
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

  // ---------------------------------------------------------------- navigation
  enter() {
    if (this.deck) { this.view === "summary" ? this.showSummary() : this.show(this.idx); }
    else if (this.activeId && this.byId(this.activeId)) this.open(this.activeId, true);
    else this.welcome();
    this.renderList();
  },
  welcome() {
    this.deck = null; this.cs = null; this.view = "none";
    for (const id of ["deckHead", "coach", "result"]) $(id).classList.add("hidden");
    $("card").innerHTML = `<div class="welcome"><h2>Decks</h2>
      <p>Pick a demo deck on the left to try every card type: no coach needed.</p>
      <p>For a live coach, run <code>claude</code> in the project folder and type <code>start</code>. Its rounds appear here
      as they're pushed, and you can steer it from the bar at the bottom without ever touching the terminal.</p></div>`;
    setKeys(`${K("/")} message coach · ${K("Esc")} leave the text box`);
    this.renderList();
  },
  open(id, resume) {
    const d = this.byId(id); if (!d) return;
    this.deck = d; this.activeId = id; this.sumNote = "";
    if (S.lang !== d.lang) { S.lang = d.lang; store.set("lang", d.lang); renderTop(); }
    const p = this.prog(id), n = d.cards.length, i = resume ? (p.current || 0) : 0;
    if (resume && (p.completed || i >= n)) this.showSummary();
    else this.show(Math.min(i, n - 1));
    this.renderList();
  },
  // A take still being scored belongs to the card it was recorded on: navigation waits for it.
  deferWhileScoring(fn) {
    if (!S.busy) return false;
    S.afterScore = fn; status("Scoring… moving on as soon as it's done.");
    return true;
  },
  show(i) {
    if (A.recording || !this.deck || this.deferWhileScoring(() => this.show(i))) return;
    stopPlayback();
    this.unmount();
    this.idx = i; this.view = "card";
    if (S.takeUrl) { URL.revokeObjectURL(S.takeUrl); S.takeUrl = null; }
    $("result").classList.add("hidden");
    const c = this.deck.cards[i];
    $("coach").classList.toggle("hidden", !c.coaching_note); $("coachText").textContent = c.coaching_note || "";
    const prev = this.result(i);
    this.cs = { card: c, i, review: !!(prev && FINAL.has(prev.status)), takes: [] };
    CARDS[c.type].mount(this.cs, c);
    this.renderHead();
    this.event("view");
    window.scrollTo({ top: 0, behavior: "smooth" });
  },
  unmount() { if (this.cs && CARDS[this.cs.card.type].unmount) CARDS[this.cs.card.type].unmount(this.cs); this.cs = null; },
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
    this.renderHead(); this.renderList();
  },
  // Card events go out strictly in order (a "complete" for the card just left can never land after
  // the "view" of the next one).
  event(event, extra = {}, i = this.idx) {
    if (!this.deck) return;
    const body = { deck_id: this.deck.id, event, ...extra };
    if (event !== "summary" && event !== "reset") { body.card_index = i; body.card_type = this.deck.cards[i] && this.deck.cards[i].type; }
    this._q = this._q.then(() => postJSON("/api/deck/card-event", body)).catch(() => {});
  },

  // ---------------------------------------------------------------- chrome
  paint(body) {     // card body + footer (status line, skip, next)
    const c = this.cs.card;
    $("card").innerHTML = `<div class="cardkind">${CARD_LABEL[c.type]}</div>${body}
      <div class="cardfoot"><div class="status" id="status"></div>
        <button class="linkbtn" id="skipBtn">skip card</button>
        <button class="btn" id="nextBtn">Next →<kbd>Enter</kbd></button></div>`;
    $("skipBtn").onclick = () => this.skip();
    $("nextBtn").onclick = () => this.next();
    for (const b of $("card").querySelectorAll(".rec")) bindRec(b);
    this.updateNext();
  },
  updateNext() {
    const b = $("nextBtn"); if (!b || !this.cs) return;
    const st = this.state(), last = this.idx === this.deck.cards.length - 1;
    b.disabled = st === "locked";
    b.className = "btn" + (st === "go" ? " go" : "");
    b.innerHTML = `${st === "soft" ? "Continue anyway →" : last ? "Finish round →" : "Next →"}<kbd>Enter</kbd>`;
    $("skipBtn").classList.toggle("hidden", st === "go");
  },
  renderHead() {
    if (S.mode !== "deck" || !this.deck) return;
    const d = this.deck, n = d.cards.length, el = $("deckHead");
    el.classList.remove("hidden");
    const pills = d.cards.map((c, i) => {
      const r = this.result(i);
      const cls = !r ? "" : r.status === "passed" ? "ok" : FINAL.has(r.status) ? "warn" : "prog";
      return `<button class="pill ${cls}${this.view === "card" && i === this.idx ? " cur" : ""}" data-i="${i}" title="${esc(CARD_LABEL[c.type])}">${i + 1}</button>`;
    }).join("") + `<button class="pill${this.prog().completed ? " ok" : ""}${this.view === "summary" ? " cur" : ""}" data-i="sum" title="Round summary">✓</button>`;
    const done = d.cards.filter((_, i) => FINAL.has((this.result(i) || {}).status)).length;
    el.innerHTML = `<div class="dh-top"><span class="dh-title">${esc(d.title)}</span><span class="badge soft">${esc(d.style_tag)}</span>
        ${d.pushed ? '<span class="badge live">LIVE</span>' : '<span class="badge soft">demo</span>'}
        <span class="dh-count">${this.view === "summary" ? "Round summary" : `Card ${this.idx + 1} of ${n}`}</span></div>
      <div class="progress"><div style="width:${(100 * done / n).toFixed(1)}%"></div></div>
      <div class="pills">${pills}</div>`;
    for (const p of el.querySelectorAll(".pill")) p.onclick = () => { if (A.recording) return; p.dataset.i === "sum" ? this.showSummary() : this.show(+p.dataset.i); };
  },
  renderList() {
    if (S.mode !== "deck") return;
    const row = (d, live) => {
      const p = this.progress[d.id] || {}, n = d.cards.length;
      const done = Object.values(p.results || {}).filter(r => FINAL.has(r.status)).length;
      const s = p.completed ? "✓ done" : done ? `${done}/${n}` : `${n} cards`;
      return `<div class="item${this.deck && this.deck.id === d.id ? " on" : ""}" data-id="${esc(d.id)}">
        ${live ? '<span class="badge live">LIVE</span>' : d.pushed ? '<span class="badge">coach</span>' : ""}
        <span class="t">${d.lang === "cmn" ? "🇨🇳" : "🇧🇷"} ${esc(d.title)}<span class="sub">${esc(d.style_tag)}</span></span>
        <span class="s" title="cards done">${s}</span></div>`;
    };
    $("list").innerHTML = `<h3>Coach decks</h3>` +
      (this.pushed.length ? this.pushed.map((d, i) => row(d, i === 0)).join("")
        : `<div class="empty">None yet. Run <code>claude</code> here and say “start”.</div>`) +
      `<h3>Demo decks</h3>` + this.demo.map(d => row(d, false)).join("");
    for (const el of $("list").querySelectorAll(".item")) el.onclick = () => { if (!A.recording) this.open(el.dataset.id, true); };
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
    for (const id of ["coach", "result"]) $(id).classList.add("hidden");
    this.prog().current = this.deck.cards.length;
    this.event("summary");
    Summary.render();
    this.renderHead(); this.renderList();
    window.scrollTo({ top: 0, behavior: "smooth" });
    setKeys(`${K("Enter")} continue round · ${K("←")} back to the last card · ${K("/")} message coach`);
  },
};

// ------------------------------------------------------------------ card helpers
const voiceFor = role => role === "partner" ? otherVoice(S.voice) : S.voice;
const deckFields = cs => ({ deck_id: Deck.deck.id, card_index: cs.i, card_type: cs.card.type });
async function deckScore(cs, blob, text) {
  const r = await scoreShadow(blob, Deck.deck.lang, text, deckFields(cs));
  renderShadow(r); S.last = r;
  addHistory(`${text.slice(0, 12)} · ${r.overall_score}`);
  return r;
}
// focus: a word/character that must be right for the take to count (gate=false: native audio
// fails it too, so it's shown but not enforced).
const focusGate = cs => !!(cs.card.focus && cs.card.focus.gate);
const takePasses = (cs, t) => t.score >= cs.card.pass_score && (!focusGate(cs) || t.focus_ok !== false);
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
const bestScore = cs => cs.takes.length ? Math.max(...cs.takes.map(t => t.score)) : null;
function bestChip(cs) {
  const el = $("best"); if (el) { const b = bestScore(cs); el.textContent = `best ${b ?? "–"}`; }
  const f = cs.card.focus, fc = $("focusChip"), last = cs.takes[cs.takes.length - 1];
  if (!f || !fc || !last || last.focus_ok === undefined) return;
  fc.className = "chip " + (last.focus_ok ? "okchip" : "errchip");
  fc.textContent = `focus “${f.text}” ${last.focus_ok ? "✓" : "✗"}`;
  if (!last.focus_ok && f.gate && last.score >= cs.card.pass_score)
    status(`${last.score} overall, but “${f.text}” isn't there yet (${(last.focus_problems || []).join(", ")}). This card passes when it is.`, true);
}
const focusChip = c => c.focus ? `<span class="chip" id="focusChip" title="${c.focus.gate ? "this card passes only when this word is right"
  : "the model can't grade this word reliably on this line (native audio fails it too): practise it, but it won't block you"}">focus “${esc(c.focus.text)}”${c.focus.gate ? "" : " · not graded"}</span>` : "";
const spokenKeys = extra => `${K("R")} reference · ${K("Space")} hold to record · ${K("P")} your take · ${K("D")} reference → you${extra || ""} · ${K("Enter")} next · ${K("←")} back · ${K("/")} message coach`;
function shuffle(a) { for (let i = a.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [a[i], a[j]] = [a[j], a[i]]; } return a; }

const CARDS = {
  // -------------------------------------------------------------- teach
  teach: {
    mount(cs, c) {
      cs.sel = 0; cs.plays = 0; cs.tests = [];
      const lang = Deck.lang();
      const rows = c.items.map((it, k) => `<div class="trow${k === 0 ? " sel" : ""}" data-k="${k}">
          <button class="tplay" data-k="${k}" title="play line ${k + 1}">▶</button>
          <div><div class="tspk">${it.speaker ? esc(it.speaker) + " " : ""}<span class="kbd">${k + 1}</span></div>
            <div class="ttext">${annText(it.text, it.ann, { lang, sandhi: true })}</div>
            ${it.gloss ? `<div class="gloss">${esc(it.gloss)}</div>` : ""}${it.literal ? `<div class="lit">lit. ${esc(it.literal)}</div>` : ""}</div>
          <div class="tscore" id="tscore${k}"></div></div>`).join("");
      Deck.paint(`${c.title ? `<div class="t-title">${esc(c.title)}</div>` : ""}
        ${c.note ? `<div class="t-note">${esc(c.note)}</div>` : ""}
        <div class="tlist">${rows}</div>
        <div class="controls"><button class="btn" id="allBtn">▶ Play all<kbd>R</kbd></button>
          ${recBtn("● Hold to try the selected line")}
          <button class="btn" id="mineBtn">▶ Your take<kbd>P</kbd></button></div>`);
      for (const r of $("card").querySelectorAll(".trow")) r.onclick = e => { if (!e.target.closest(".tplay")) this.select(cs, +r.dataset.k); };
      for (const b of $("card").querySelectorAll(".tplay")) b.onclick = () => this.playItem(cs, +b.dataset.k);
      $("allBtn").onclick = () => this.playAll(cs); $("mineBtn").onclick = playMine;
      setKeys(`${K("1")}–${K(c.items.length)} play a line · ${K("R")} play all · ${K("Space")} hold to try the selected line (optional) · ${K("P")} your take · ${K("D")} line → you · ${K("Enter")} got it · ${K("/")} message coach`);
      c.items.forEach(it => ensureRef(it.text, { lang, voice: voiceFor(it.voice_role) }));
    },
    select(cs, k) { cs.sel = k; for (const r of $("card").querySelectorAll(".trow")) r.classList.toggle("sel", +r.dataset.k === k); },
    playItem(cs, k) {
      this.select(cs, k); cs.plays++;
      const it = cs.card.items[k];
      return playText(it.text, { lang: Deck.lang(), voice: voiceFor(it.voice_role) });
    },
    async playAll(cs) {
      cs.plays++;
      for (let k = 0; k < cs.card.items.length; k++) {
        if (Deck.cs !== cs) return;
        this.select(cs, k);
        const it = cs.card.items[k];
        if (!(await playText(it.text, { lang: Deck.lang(), voice: voiceFor(it.voice_role) }))) return;
        await sleep(450);
      }
    },
    async onTake(cs, blob) {
      const k = cs.sel, it = cs.card.items[k];
      const r = await deckScore(cs, blob, it.text);
      cs.tests.push({ text: it.text, score: r.overall_score });
      const el = $("tscore" + k); if (el) { el.textContent = r.overall_score; el.className = "tscore " + scoreClass(r.overall_score, 78); }
      Deck.attempt(this.outcome(cs), cs);
      return r;
    },
    outcome: cs => ({ plays: cs.plays, test_takes: cs.tests.slice(-6) }),
    nextState: () => "go",
    finalize(cs) { return { status: "passed", outcome: this.outcome(cs) }; },
    onKey(cs, e) {
      const n = +e.key;
      if (n >= 1 && n <= cs.card.items.length) { this.playItem(cs, n - 1); return true; }
      const k = e.key.toLowerCase();
      if (k === "r") { this.playAll(cs); return true; }
      if (k === "p") { playMine(); return true; }
      if (k === "d") { (async () => { if (await this.playItem(cs, cs.sel)) { await sleep(250); await playMine(); } })(); return true; }
      return false;
    },
  },

  // -------------------------------------------------------------- listen_pick
  listen_pick: {
    mount(cs, c) {
      cs.replays = 0; cs.slow = 0; cs.answer = null;
      const ch = c.choices.map((x, k) => `<button class="choice" data-k="${k}"><span class="kbd">${k + 1}</span>
          <span class="cl">${esc(x.label)}</span>${x.sublabel ? `<span class="cs">${esc(x.sublabel)}</span>` : ""}</button>`).join("");
      Deck.paint(`<div class="lp-prompt">${esc(c.prompt)}</div>
        <div class="controls"><button class="btn primary" id="lpPlay">▶ Play<kbd>R</kbd></button>
          ${c.slow_allowed ? `<button class="btn" id="lpSlow">🐢 Slow<kbd>S</kbd></button>` : ""}</div>
        <div class="choices">${ch}</div>
        <div class="reveal hidden" id="reveal"></div>`);
      $("lpPlay").onclick = () => this.play(cs, false);
      if (c.slow_allowed) $("lpSlow").onclick = () => this.play(cs, true);
      for (const b of $("card").querySelectorAll(".choice")) b.onclick = () => this.pick(cs, +b.dataset.k);
      setKeys(`${K("R")} replay · ${c.slow_allowed ? `${K("S")} slow · ` : ""}${K("1")}–${K(c.choices.length)} pick · ${K("Enter")} next (after you pick) · ${K("/")} message coach`);
      setTimeout(() => { if (Deck.cs === cs) this.play(cs, false, true); }, 300);
    },
    play(cs, slow, auto) {
      if (!auto) { if (slow) cs.slow++; else cs.replays++; }
      return playText(cs.card.audio_text, { lang: Deck.lang(), voice: S.voice, slow: !!slow });
    },
    pick(cs, k) {
      if (cs.answer !== null || k >= cs.card.choices.length) return;
      const c = cs.card, ok = k === c.answer_index, lang = Deck.lang();
      cs.answer = k;
      for (const b of $("card").querySelectorAll(".choice")) {
        const i = +b.dataset.k; b.disabled = true;
        if (i === c.answer_index) b.classList.add("right"); else if (i === k) b.classList.add("wrong");
      }
      const rv = $("reveal"); rv.classList.remove("hidden");
      rv.innerHTML = `<div class="verdictline ${ok ? "ok" : "err"}">${ok ? "✓ Correct" : "✗ Not quite"}</div>
        <div class="rt">${annText(c.audio_text, c.ann, { lang, ipa: true, sandhi: true })}</div>
        ${c.explanation ? `<div class="gloss">${esc(c.explanation)}</div>` : ""}`;
      if (!cs.review) Deck.complete(ok ? "passed" : "struggled", this.outcome(cs), cs);
      Deck.updateNext();
    },
    outcome: cs => ({ correct: cs.answer === cs.card.answer_index, chosen_index: cs.answer, replays: cs.replays, slow_replays: cs.slow }),
    nextState: cs => cs.answer === null ? "locked" : "go",
    finalize(cs) { return cs.answer === null ? null : { status: cs.answer === cs.card.answer_index ? "passed" : "struggled", outcome: this.outcome(cs) }; },
    onKey(cs, e) {
      const n = +e.key;
      if (n >= 1 && n <= cs.card.choices.length) { this.pick(cs, n - 1); return true; }
      const k = e.key.toLowerCase();
      if (k === "r") { this.play(cs, false); return true; }
      if (k === "s" && cs.card.slow_allowed) { this.play(cs, true); return true; }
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
      cs.bank = bank.map(b => ({ ...b, used: false })); cs.tray = []; cs.wrong = 0; cs.solved = false; cs.bad = null;
      Deck.paint(`<div class="cue">${esc(c.cue)}</div>
        ${c.audio_prompt ? `<div class="controls"><button class="btn" id="cbPlay">▶ Play<kbd>R</kbd></button></div>` : ""}
        <div class="tray" id="tray"></div><div class="bank" id="bank"></div>
        <div class="reveal hidden" id="reveal"></div>`);
      if (c.audio_prompt) {
        $("cbPlay").onclick = () => this.play(cs);
        setTimeout(() => { if (Deck.cs === cs) this.play(cs); }, 300);
      }
      this.render(cs);
      setKeys(`${K("1")}–${K(cs.bank.length)} add a chunk · ${K("Backspace")} take back the last one · click a placed chunk to return it${c.audio_prompt ? ` · ${K("R")} replay` : ""} · ${K("Enter")} next (once solved) · ${K("/")} message coach`);
      ensureRef(c.sentence, { lang: Deck.lang() });
    },
    play(cs) { return playText(cs.card.sentence, { lang: Deck.lang() }); },
    chip(b) { return b.units && b.units.length ? `<span lang="${langAttr(Deck.lang())}">${rubyText(b.units, b.text)}</span>` : esc(b.text); },
    render(cs) {
      const n = cs.card.target_chunks.length;
      $("tray").innerHTML = cs.tray.map((k, p) => `<button class="cchip${cs.bad === p ? " bad" : ""}" data-p="${p}">${this.chip(cs.bank[k])}</button>`).join("") +
        Array.from({ length: n - cs.tray.length }, () => `<span class="slot"></span>`).join("");
      $("bank").innerHTML = cs.bank.map((b, k) => `<button class="cchip${b.used ? " used" : ""}" data-k="${k}"${b.used || cs.solved ? " disabled" : ""}>${this.chip(b)}<span class="kbd">${k + 1}</span></button>`).join("");
      $("tray").classList.toggle("solved", cs.solved);
      for (const b of $("tray").querySelectorAll(".cchip")) b.onclick = () => this.remove(cs, +b.dataset.p);
      for (const b of $("bank").querySelectorAll(".cchip")) b.onclick = () => this.add(cs, +b.dataset.k);
    },
    add(cs, k) {
      const b = cs.bank[k];
      if (cs.solved || !b || b.used || cs.tray.length >= cs.card.target_chunks.length) return;
      b.used = true; cs.tray.push(k); cs.bad = null; this.render(cs);
      if (cs.tray.length === cs.card.target_chunks.length) this.check(cs);
    },
    remove(cs, p) {
      if (cs.solved || p < 0 || p >= cs.tray.length) return;
      cs.bank[cs.tray[p]].used = false; cs.tray.splice(p, 1); cs.bad = null; this.render(cs); status("");
    },
    check(cs) {
      const c = cs.card, got = cs.tray.map(k => cs.bank[k].text);
      const bad = got.findIndex((t, p) => t !== c.target_chunks[p]);
      if (bad === -1) {
        cs.solved = true; this.render(cs);
        const rv = $("reveal"); rv.classList.remove("hidden");
        rv.innerHTML = `<div class="verdictline ok">✓ ${cs.wrong ? "Got it" : "Perfect, first try"}</div>
          <div class="rt">${annText(c.sentence, c.ann, { lang: Deck.lang(), ipa: true, sandhi: true })}</div>
          <div class="controls"><button class="btn" id="rvPlay">▶ Hear it<kbd>R</kbd></button></div>`;
        $("rvPlay").onclick = () => this.play(cs);
        status("");
        this.play(cs);
        if (!cs.review) Deck.complete(cs.wrong ? "struggled" : "passed", this.outcome(cs), cs);
        Deck.updateNext();
      } else {
        cs.wrong++; cs.bad = bad; this.render(cs);
        const el = $("tray"); el.classList.remove("shake"); void el.offsetWidth; el.classList.add("shake");
        status(`Not quite: chunk ${bad + 1} is off. Click it or press Backspace to fix.`, true);
        Deck.attempt(this.outcome(cs), cs);
      }
    },
    outcome: cs => ({ correct_first_try: cs.solved && cs.wrong === 0, wrong_checks: cs.wrong, solved: cs.solved }),
    nextState: cs => cs.solved ? "go" : "locked",
    finalize(cs) { return cs.solved ? { status: cs.wrong ? "struggled" : "passed", outcome: this.outcome(cs) } : null; },
    onKey(cs, e) {
      const n = +e.key;
      if (n >= 1 && n <= 9) { this.add(cs, n - 1); return true; }
      if (e.key === "Backspace") { this.remove(cs, cs.tray.length - 1); return true; }
      if (e.key.toLowerCase() === "r" && (cs.card.audio_prompt || cs.solved)) { this.play(cs); return true; }
      return false;
    },
  },

  // -------------------------------------------------------------- shadow
  shadow: {
    mount(cs, c) {
      const lang = Deck.lang();
      Deck.paint(`<div class="prompt">${annText(c.text, c.ann, { lang })}</div>
        ${c.gloss ? `<div class="gloss">${esc(c.gloss)}</div>` : ""}
        ${c.ann && c.ann.ipa ? `<div class="ipa">/${esc(c.ann.ipa)}/</div>` : ""}${sandhiLine(c.ann)}
        <div class="chips"><span class="chip">pass ${c.pass_score}</span>${focusChip(c)}<span class="chip" id="best">best –</span></div>
        <div class="controls"><button class="btn" id="refBtn">▶ Reference<kbd>R</kbd></button>${recBtn()}
          <button class="btn" id="mineBtn">▶ Your take<kbd>P</kbd></button><button class="btn" id="bothBtn">⇄ Reference → you<kbd>D</kbd></button></div>`);
      $("refBtn").onclick = () => this.ref(cs); $("mineBtn").onclick = playMine; $("bothBtn").onclick = () => this.both(cs);
      setKeys(spokenKeys());
      ensureRef(c.text, { lang });
    },
    ref: cs => playText(cs.card.text, { lang: Deck.lang() }),
    async both(cs) { if (await this.ref(cs)) { await sleep(250); await playMine(); } },
    async onTake(cs, blob) {
      const r = await deckScore(cs, blob, cs.card.text);
      cs.takes.push(takeDigest(r)); bestChip(cs);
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
      Deck.paint(`${pl ? `<div class="partner"><button class="tplay" id="plPlay" title="replay (Q)">▶</button>
          <div class="pbody"><div class="pspk">${esc(pl.speaker || "Partner")} <span class="kbd">Q</span></div>
          <div class="ptext">${annText(pl.text, pl.ann, { lang })}</div>${pl.gloss ? `<div class="gloss">${esc(pl.gloss)}</div>` : ""}</div></div>` : ""}
        <div class="cue"><small>Your turn</small>${esc(c.cue)}</div>
        <div class="hint hidden" id="hint"></div>
        <div class="target blurred" id="target"><div class="tgt"><div class="prompt" style="font-size:28px">${annText(c.target_text, c.ann, { lang })}</div>
          ${c.ann && c.ann.ipa ? `<div class="ipa">/${esc(c.ann.ipa)}/</div>` : ""}</div>
          <div class="veil"><span>Hidden until you answer: hold Space and say it from memory${c.hint ? " · H for a hint" : ""}</span></div></div>
        <div class="chips"><span class="chip">pass ${c.pass_score}</span>${focusChip(c)}<span class="chip" id="best">best –</span></div>
        <div class="controls">${recBtn("● Hold to answer")}
          <button class="btn" id="hintBtn">💡 ${c.hint ? "Hint" : "Show answer"}<kbd>H</kbd></button>
          <button class="btn" id="refBtn" disabled>▶ Reference<kbd>R</kbd></button>
          <button class="btn" id="mineBtn">▶ Your take<kbd>P</kbd></button>
          <button class="btn" id="bothBtn" disabled>⇄ Reference → you<kbd>D</kbd></button></div>`);
      if (pl) { $("plPlay").onclick = () => this.partner(cs); setTimeout(() => { if (Deck.cs === cs) this.partner(cs); }, 300); }
      $("hintBtn").onclick = () => this.hintStep(cs);
      $("refBtn").onclick = () => this.ref(cs); $("mineBtn").onclick = playMine; $("bothBtn").onclick = () => this.both(cs);
      setKeys(`${pl ? `${K("Q")} partner line · ` : ""}${K("Space")} hold and answer from memory · ${K("H")} hint, then peek · ${K("R")} reference (after answering) · ${K("P")} your take · ${K("D")} reference → you · ${K("Enter")} next · ${K("/")} message coach`);
      ensureRef(c.target_text, { lang });
    },
    partner(cs) { const pl = cs.card.partner_line; return pl ? playText(pl.text, { lang: Deck.lang(), voice: otherVoice(S.voice) }) : false; },
    ref(cs) { return cs.revealed ? playText(cs.card.target_text, { lang: Deck.lang() }) : false; },
    async both(cs) { if (await this.ref(cs)) { await sleep(250); await playMine(); } },
    hintStep(cs) {
      const c = cs.card;
      if (cs.revealed) return;
      if (cs.hint === 0 && c.hint) {
        cs.hint = 1; const h = $("hint"); h.textContent = "💡 " + c.hint; h.classList.remove("hidden");
        $("hintBtn").innerHTML = `👀 Show answer<kbd>H</kbd>`;
      } else {
        cs.hint = 2; cs.peeked = true; this.reveal(cs);
        status("Peeked: that's fine, now say it and the coach will know this one needs another pass.");
      }
      Deck.attempt(this.outcome(cs), cs); Deck.updateNext();
    },
    reveal(cs) {
      cs.revealed = true; $("target").classList.remove("blurred");
      $("refBtn").disabled = false; $("bothBtn").disabled = false; $("hintBtn").disabled = true;
    },
    async onTake(cs, blob) {
      const r = await deckScore(cs, blob, cs.card.target_text);
      cs.takes.push(takeDigest(r)); bestChip(cs);
      if (!cs.revealed) this.reveal(cs);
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
      cs.attempts = 0; cs.passes = 0; cs.verdicts = [];
      cs.target = c.target === "random" ? (Math.random() < 0.5 ? "a" : "b") : c.target;
      this.render(cs);
      setKeys(`${K("R")} hear the target · ${K("Space")} hold and say the target · ${K("P")} your take · ${K("T")} switch target · ${K("Enter")} next · ${K("/")} message coach`);
      [c.word_a, c.word_b].forEach(t => ensureRef(t, { lang: Deck.lang() }));
    },
    word: (cs, k) => k === "a" ? cs.card.word_a : cs.card.word_b,
    render(cs) {
      const c = cs.card, lang = Deck.lang();
      Deck.paint(`<div class="pairs">${pairWord("a", { text: c.word_a, gloss: c.gloss_a }, c.ann_a, cs.target, lang)}${pairWord("b", { text: c.word_b, gloss: c.gloss_b }, c.ann_b, cs.target, lang)}</div>
        <div class="chips"><span class="chip">${cs.passes} / ${c.reps} clear passes</span>
          <span class="chip">${c.target === "random" ? "target changes after each pass" : "click a word to change target"}</span></div>
        <div class="controls"><button class="btn" id="refBtn">▶ Target word<kbd>R</kbd></button>
          ${recBtn(`● Hold and say “${this.word(cs, cs.target)}”`)}
          <button class="btn" id="mineBtn">▶ Your take<kbd>P</kbd></button></div>`);
      for (const el of $("card").querySelectorAll(".word")) el.onclick = e => {
        if (e.target.closest(".play")) return;
        cs.target = el.dataset.k; this.render(cs); };
      for (const el of $("card").querySelectorAll(".play")) el.onclick = () => playText(this.word(cs, el.dataset.k), { lang: Deck.lang() });
      $("refBtn").onclick = () => playText(this.word(cs, cs.target), { lang: Deck.lang() });
      $("mineBtn").onclick = playMine;
    },
    async onTake(cs, blob) {
      const c = cs.card;
      const r = await scorePair(blob, Deck.lang(), c.word_a, c.word_b, cs.target, deckFields(cs));
      cs.attempts++; cs.verdicts.push(r.verdict); if (r.verdict === "pass") cs.passes++;
      S.last = r;
      renderPairResult(r, c.word_a, c.word_b, `<div class="kv">clear passes <b>${cs.passes} / ${c.reps}</b></div>`);
      addHistory(`${r.intended_text}: ${r.verdict}`);
      Deck.attempt(this.outcome(cs), cs);
      if (r.verdict === "pass" && c.target === "random" && cs.passes < c.reps)
        setTimeout(() => { if (Deck.cs === cs && !A.recording) { cs.target = Math.random() < 0.5 ? "a" : "b"; this.render(cs); status(`New target: “${this.word(cs, cs.target)}”`); } }, 1200);
      else this.render(cs);
      return r;
    },
    outcome: cs => ({ attempts: cs.attempts, passes: cs.passes, reps: cs.card.reps, verdicts: cs.verdicts.slice(-8) }),
    nextState: cs => cs.passes >= cs.card.reps ? "go" : cs.attempts ? "soft" : "locked",
    finalize(cs) { return cs.attempts ? { status: cs.passes >= cs.card.reps ? "passed" : "struggled", outcome: this.outcome(cs) } : null; },
    onKey(cs, e) {
      const k = e.key.toLowerCase();
      if (k === "r") { playText(this.word(cs, cs.target), { lang: Deck.lang() }); return true; }
      if (k === "p") { playMine(); return true; }
      if (k === "t") { cs.target = cs.target === "a" ? "b" : "a"; this.render(cs); return true; }
      return false;
    },
  },

  // -------------------------------------------------------------- custom_widget
  custom_widget: {
    mount(cs, c) {
      cs.done = false; cs.summary = null; cs.pending = null;
      Deck.paint(`${c.title ? `<div class="t-title">${esc(c.title)}</div>` : ""}
        <div class="cw-wrap"><iframe class="cw-frame" id="cwFrame" sandbox="allow-scripts" style="height:${c.height}px" title="${esc(c.title || "custom widget")}"></iframe>
          <div class="cw-rec hidden" id="cwRec"></div></div>`);
      cs.frame = $("cwFrame");
      cs.frame.srcdoc = widgetDoc(c.html, Deck.lang());
      setKeys(`Interact with the widget · ${K("Enter")} next (once it reports done; click outside the widget first) · ${K("/")} message coach`);
    },
    unmount(cs) { if (cs.pending) { cs.pending.reject(new Error("card closed")); cs.pending = null; } },
    canRecord: cs => !!cs.pending,
    askTake(cs, text, prompt) {
      if (cs.pending) cs.pending.reject(new Error("superseded by a new scoreAudio call"));
      return new Promise((resolve, reject) => {
        cs.pending = { text, resolve, reject };
        const ov = $("cwRec"); ov.classList.remove("hidden");
        ov.innerHTML = `<div class="kv">${esc(prompt || "Say this")}</div><div class="say" lang="${langAttr(Deck.lang())}">${esc(text)}</div>
          <div class="controls">${recBtn()}<button class="btn" id="cwCancel">Cancel<kbd>Esc</kbd></button></div>`;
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
      Deck.updateNext(); status("Widget finished: press Next (or click outside the widget and press Enter).");
    },
    status: cs => ["passed", "struggled"].includes(cs.summary && cs.summary.status) ? cs.summary.status : "passed",
    nextState: cs => cs.done ? "go" : "locked",
    finalize(cs) { return cs.done ? { status: this.status(cs), outcome: { summary: cs.summary } } : null; },
  },
};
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
function widgetDoc(html, lang) {
  const cs = getComputedStyle(document.documentElement);
  const vars = ["--bg", "--panel", "--ink", "--muted", "--line", "--accent", "--accent-ink", "--ok", "--warn", "--err", "--chip"]
    .map(v => `${v}:${cs.getPropertyValue(v).trim()}`).join(";");
  const head = `<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; media-src data: blob:; font-src data:">
<style>:root{${vars}}html,body{margin:0;background:var(--panel);color:var(--ink);font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI","Noto Sans","PingFang SC",sans-serif}body{padding:14px}button{font:inherit}</style>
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
      const r = await ensureRef(text, { lang: Deck.lang(), slow: !!(p.opts && p.opts.slow) });
      if (!r) throw new Error("reference audio unavailable");
      reply(true, { played: await play(r.audio_url), duration_ms: r.duration_ms });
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
    const of = t => rows.filter(x => x.c.type === t);
    const lp = of("listen_pick").filter(x => x.r && x.o.chosen_index !== undefined && x.o.chosen_index !== null);
    const cb = of("chunk_build").filter(x => x.o.solved);
    const sp = [...of("shadow"), ...of("speak_from_cue"), ...of("custom_widget")].filter(x => x.o.best_score !== undefined && x.o.best_score !== null);
    const mp = of("minimal_pair").filter(x => x.o.attempts);
    const count = list => { const m = new Map(); for (const s of list) m.set(s, (m.get(s) || 0) + 1); return [...m].sort((a, b) => b[1] - a[1]); };
    const flagged = count(rows.flatMap(x => (x.o.flagged || []).map(f => f.replace(/^[^:]*:\s*/, "").replace(/\s*\(.*\)$/, ""))));
    const tones = count(rows.flatMap(x => x.o.tone_misses || []));
    const practiced = [...new Set(rows.flatMap(({ c }) => c.type === "teach" ? c.items.map(it => it.text) :
      c.type === "shadow" ? [c.text] : c.type === "speak_from_cue" ? [c.target_text] : c.type === "chunk_build" ? [c.sentence] :
      c.type === "minimal_pair" ? [c.word_a, c.word_b] : []))];
    return {
      listen: lp.length ? [lp.filter(x => x.o.correct).length, lp.length] : null,
      build: cb.length ? [cb.filter(x => x.o.correct_first_try).length, cb.length] : null,
      speak: sp.length ? Math.round(sp.reduce((a, x) => a + x.o.best_score, 0) / sp.length) : null, nSpeak: sp.length,
      pairs: mp.length ? [mp.filter(x => x.o.passes >= x.o.reps).length, mp.length] : null,
      peeks: rows.filter(x => x.o.peeked).length, skipped: rows.filter(x => x.r && x.r.status === "skipped").length,
      flagged, tones, practiced,
    };
  },
  render() {
    const d = Deck.deck, st = this.stats();
    const tile = (v, k) => `<div class="tile"><div class="v">${v}</div><div class="k">${k}</div></div>`;
    const tiles = [st.listen && tile(`${st.listen[0]}/${st.listen[1]}`, "listening right"),
      st.build && tile(`${st.build[0]}/${st.build[1]}`, "built first try"),
      st.speak !== null && tile(st.speak, `speaking average (best take, ${st.nSpeak} card${st.nSpeak === 1 ? "" : "s"})`),
      st.pairs && tile(`${st.pairs[0]}/${st.pairs[1]}`, "minimal pairs cleared"),
      st.peeks && tile(st.peeks, "peeked at the answer"),
      st.skipped && tile(st.skipped, "skipped")].filter(Boolean).join("");
    const qr = (d.quick_replies && d.quick_replies.length ? d.quick_replies : ["Good pace — continue", "More speaking", "Drill what I missed"]);
    $("card").innerHTML = `<div class="cardkind">Round summary</div>
      <div class="t-title">Round complete · ${esc(d.title)}</div>
      ${tiles ? `<div class="tiles">${tiles}</div>` : `<p class="gloss">No answers recorded this round.</p>`}
      ${st.flagged.length ? `<div class="sumlist"><h4>Sounds to watch</h4><div class="chips">${st.flagged.slice(0, 8).map(([f, n]) => `<span class="chip">${esc(f)}${n > 1 ? ` ×${n}` : ""}</span>`).join("")}</div></div>` : ""}
      ${st.tones.length ? `<div class="sumlist"><h4>Tone misses</h4><div class="chips">${st.tones.slice(0, 8).map(([f, n]) => `<span class="chip">${esc(f)}${n > 1 ? ` ×${n}` : ""}</span>`).join("")}</div></div>` : ""}
      ${st.practiced.length ? `<div class="sumlist"><h4>Practiced</h4><div class="chips">${st.practiced.map(t => `<span class="chip" lang="${langAttr(d.lang)}">${esc(t)}</span>`).join("")}</div></div>` : ""}
      <div class="controls" style="margin-top:20px"><button class="btn primary" id="contBtn">Continue round<kbd>Enter</kbd></button>
        <button class="btn" id="reviewBtn">Review cards</button><button class="btn" id="againBtn">Play again</button></div>
      <div class="sumlist"><h4>Or steer the next round</h4><div class="qr">${qr.map(q => `<button data-q="${esc(q)}">${esc(q)}</button>`).join("")}</div></div>
      <div class="sumcoach" id="sumCoach"></div><div class="status" id="status"></div>`;
    $("contBtn").onclick = () => this.cont();
    $("reviewBtn").onclick = () => Deck.show(0);
    $("againBtn").onclick = () => this.again();
    for (const b of $("card").querySelectorAll(".qr button")) b.onclick = () => this.cont(b.dataset.q);
    this.renderCoach();
  },
  renderCoach() {
    const el = $("sumCoach"); if (!el || Deck.view !== "summary") return;
    const st = Coach.state;
    let h = Deck.sumNote ? `<p>${Deck.sumNote}</p>` : "";
    if (!st.attached) {
      const others = Deck.demo.filter(x => x.id !== Deck.deck.id);
      h += `<p>No coach connected: run <code>claude</code> in this folder and say “start” for rounds built around your results.</p>` +
        (others.length ? `<div class="controls">${others.map(o => `<button class="btn" data-open="${esc(o.id)}">Try “${esc(o.title)}” →</button>`).join("")}</div>` : "");
    } else if (st.thinking) h += `<p><span class="cb-think"><span class="spin"></span>Coach is building your next round…</span></p>`;
    else if (!Deck.prog().completed) h += `<p>Your coach gets this round's results in a few seconds: tap a chip first to steer the next one.</p>`;
    el.innerHTML = h;
    for (const b of el.querySelectorAll("[data-open]")) b.onclick = () => Deck.open(b.dataset.open, false);
  },
  // The server reports the round ~15 s after the summary appears even if nothing is tapped; a chip
  // tapped before the coach picks that report up rides along with it, a later one becomes a message.
  async cont(message) {
    const r = await Coach.respond("deck_completed", message || "continue");
    Deck.prog().completed = true;
    Deck.sumNote = !r || !r.coach_attached ? "" : r.already_completed ? "Your coach already has this round's results."
      : `Sent${message ? `: “${esc(message)}”` : ""}.`;
    Deck.renderHead(); Deck.renderList(); this.renderCoach();
  },
  again() {
    Deck.event("reset");
    Deck.progress[Deck.deck.id] = { current: 0, results: {}, completed: false };
    Deck.sumNote = "";
    Deck.show(0); Deck.renderList();
  },
};
