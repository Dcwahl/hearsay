"use strict";
// Home Base (the Tea Table desk) and the Paper Trail (the Spine as a winding path): the calm places
// the learner lands on and comes back to after every round. The body carries exactly one of
// view-home | view-trail | view-stage; the active deck stays resumable while they're away from it.
const ASK_PH = { stage: "Ask your Tutor anything… (“slower?”, “how do I say iced?”, “let’s roleplay”)",
  desk: "Or tell your Tutor what you feel like doing…" };
const App = {
  mode: "home",
  set(mode) {
    const was = this.mode;
    this.mode = mode;
    for (const m of ["home", "trail", "stage"]) document.body.classList.toggle("view-" + m, m === mode);
    try { sessionStorage.setItem("pl.mode", mode); } catch {}
    $("tInput").placeholder = mode === "stage" ? ASK_PH.stage : ASK_PH.desk;
    $("homeBtn").title = mode === "stage" ? "Back to your desk" : "Your desk";
    if (mode === "stage") Home.closure = null;
    if (was !== mode) trace("view", { view: mode, from: was });
  },
  saved() { try { return sessionStorage.getItem("pl.mode"); } catch { return null; } },
};

// ------------------------------------------------------------------ the desk scene (inline SVG)
const ICON_BOX = 28;
const NOTEBOOK_W = 92;
function fitNotebook(t) {
  const w = ch => (hasHanzi(ch) ? 1 : 0.56);
  let chars = [...String(t)], units = chars.reduce((a, ch) => a + w(ch), 0);
  let fs = Math.min(16, NOTEBOOK_W / Math.max(units, 1));
  if (fs < 10) {
    fs = 10;
    while (chars.length > 1 && chars.reduce((a, ch) => a + w(ch), 0) * fs > NOTEBOOK_W - 8) chars.pop();
    chars.push("…");
  }
  return { text: chars.join(""), fs: Math.round(fs * 10) / 10 };
}
const TEACUP = `<g class="keepsake">
    <path class="steam" d="M342 106 C336 96, 348 88, 342 78" stroke="var(--accent)" stroke-width="2.5" stroke-linecap="round"/>
    <path class="steam-2" d="M360 102 C354 92, 366 84, 360 72" stroke="var(--warn-fg)" stroke-width="2.5" stroke-linecap="round"/>
    <path d="M318 118 H384 V156 C384 172, 370 182, 351 182 C332 182, 318 172, 318 156 Z" fill="var(--ok-tile)" stroke="var(--border-ink)" stroke-width="2.2"/>
    <path d="M384 128 H394 C403 128, 403 154, 394 154 H384" stroke="var(--border-ink)" stroke-width="2.2" stroke-linecap="round"/>
    <ellipse cx="351" cy="183" rx="44" ry="6" fill="var(--surface)" stroke="var(--border-ink)" stroke-width="2"/>
    <path d="M336 149 Q346 158 356 144 T370 144" stroke="var(--ok-fg)" stroke-width="2.6" stroke-linecap="round"/>
  </g>`;
const ESPRESSO = `<g class="keepsake">
    <path class="steam" d="M342 124 C336 114, 348 106, 342 96" stroke="var(--accent)" stroke-width="2.5" stroke-linecap="round"/>
    <path class="steam-2" d="M358 120 C352 110, 364 102, 358 90" stroke="var(--warn-fg)" stroke-width="2.5" stroke-linecap="round"/>
    <ellipse cx="350" cy="183" rx="40" ry="6" fill="var(--surface)" stroke="var(--border-ink)" stroke-width="2"/>
    <path d="M324 136 H376 L372 166 C370 175, 362 180, 350 180 C338 180, 330 175, 328 166 Z" fill="var(--warn-bg)" stroke="var(--border-ink)" stroke-width="2.2" stroke-linejoin="round"/>
    <path d="M376 143 H382 C390 143, 390 160, 382 160 H373" stroke="var(--border-ink)" stroke-width="2.2" stroke-linecap="round"/>
    <ellipse cx="350" cy="137" rx="25" ry="4" fill="var(--accent)" stroke="var(--border-ink)" stroke-width="1.8"/>
    <path d="M334 157 Q342 151 350 157 T366 157" stroke="var(--ok-fg)" stroke-width="2.4" stroke-linecap="round"/>
  </g>`;
function deskSvg({ word, stamp, lang }) {
  const nb = fitNotebook(word);
  return `<svg class="desk-scene" viewBox="0 0 440 210" fill="none" role="img" aria-label="Your study desk">
    <rect x="24" y="14" width="136" height="114" rx="10" fill="var(--scene-sky)" stroke="var(--border-ink)" stroke-width="2"/>
    <g class="scene-stars"><circle cx="120" cy="30" r="1.6" fill="var(--scene-orb)"/><circle cx="140" cy="50" r="1.2" fill="var(--scene-orb)"/>
      <circle cx="108" cy="56" r="1.1" fill="var(--scene-orb)"/><circle cx="38" cy="98" r="1.2" fill="var(--scene-orb)"/></g>
    <circle cx="58" cy="43" r="14" fill="var(--scene-orb)" stroke="var(--border-ink)" stroke-width="2"/>
    <circle class="scene-night" cx="65" cy="38" r="11" fill="var(--scene-sky)"/>
    <line x1="92" y1="14" x2="92" y2="128" stroke="var(--border-ink)" stroke-width="2"/>
    <line x1="24" y1="71" x2="160" y2="71" stroke="var(--border-ink)" stroke-width="2"/>
    <path d="M26 126 Q72 86 118 112 Q140 96 158 126 Z" fill="var(--scene-hill)" stroke="var(--border-ink)" stroke-width="1.8"/>
    <rect x="8" y="142" width="424" height="58" rx="10" fill="var(--surface-sub)" stroke="var(--border-ink)" stroke-width="2"/>
    <g class="desk-notebook" id="deskNotebook" role="button" tabindex="0" aria-label="Open notebook">
      <title>Open notebook</title>
      <path d="M44 134 Q96 126 146 138 L146 184 Q96 174 44 182 Z" fill="var(--surface)" stroke="var(--border-ink)" stroke-width="2" stroke-linejoin="round"/>
      <path d="M146 138 Q196 126 246 134 L246 182 Q196 174 146 184 Z" fill="var(--surface)" stroke="var(--border-ink)" stroke-width="2" stroke-linejoin="round"/>
      <line x1="146" y1="138" x2="146" y2="184" stroke="var(--border-ink)" stroke-width="2"/>
      <text x="95" y="160" text-anchor="middle" font-family="${lang === "cmn" || hasHanzi(nb.text) ? "PingFang SC, Hiragino Sans GB, sans-serif" : "Avenir Next, -apple-system, sans-serif"}" font-size="${nb.fs}" font-weight="700" fill="var(--ink)">${esc(nb.text)}</text>
      <line x1="62" y1="170" x2="124" y2="170" stroke="var(--border-soft)" stroke-width="2.5" stroke-linecap="round"/>
      <line x1="164" y1="152" x2="226" y2="152" stroke="var(--ok-fg)" stroke-width="3" stroke-linecap="round"/>
      <line x1="164" y1="163" x2="214" y2="163" stroke="var(--border-soft)" stroke-width="2.5" stroke-linecap="round"/>
      <line x1="164" y1="172" x2="202" y2="172" stroke="var(--border-soft)" stroke-width="2.5" stroke-linecap="round"/>
    </g>
    ${stamp ? `<g class="desk-stamp"><title>Your name stamp</title><rect x="266" y="146" width="32" height="36" rx="6" fill="var(--accent)" stroke="var(--border-ink)" stroke-width="2"/>
      <text x="282" y="170" text-anchor="middle" font-family="PingFang SC, Hiragino Sans GB, sans-serif" font-size="14" font-weight="700" fill="var(--accent-ink)">${esc(stamp)}</text></g>` : ""}
    <g id="deskSlot" class="desk-slot" data-x="292" data-y="70">${lang === "pt-br" ? ESPRESSO : TEACUP}</g>
  </svg>`;
}
// The Tutor's keepsake doodle: already sanitized by the server (lexicon.sanitize_desk_svg); parsed
// as an inert SVG document and re-checked here so nothing scriptable can reach the page.
const DOODLE_TAGS = new Set(["svg", "g", "path", "circle", "ellipse", "rect", "line", "polyline", "polygon", "text", "tspan"]);
function mountDoodle(slot, raw) {
  let doc;
  try { doc = new DOMParser().parseFromString(raw, "image/svg+xml"); } catch { return false; }
  const root = doc.documentElement;
  if (!root || root.localName !== "svg" || doc.getElementsByTagName("parsererror").length) return false;
  for (const el of [...root.querySelectorAll("*")]) if (!DOODLE_TAGS.has(el.localName)) el.remove();
  for (const el of [root, ...root.querySelectorAll("*")])
    for (const a of [...el.attributes]) if (/^on/i.test(a.name) || /href/i.test(a.name) || /url\s*\(|javascript:/i.test(a.value)) el.removeAttribute(a.name);
  const svg = document.importNode(root, true);
  for (const [k, v] of [["x", slot.dataset.x], ["y", slot.dataset.y], ["width", 120], ["height", 120]]) svg.setAttribute(k, v);
  if (!svg.getAttribute("viewBox")) svg.setAttribute("viewBox", "0 0 120 120");
  slot.replaceChildren(svg);
  return true;
}

// ------------------------------------------------------------------ Home Base
const Home = {
  awaiting: false,   // the learner asked for a round (button, Trail stop or ask bar): open it when it lands
  ready: null,       // a round the Tutor pushed while they were on the desk: it waits for "Sit down"
  closure: null,     // the one-line "Round complete" banner after Back to desk
  baseline: {},      // deck id -> Lexicon counts when the round opened (for the closure deltas)

  data() { return Lex.data && Lex.data.lang === S.lang ? Lex.data : null; },
  profile() { const d = this.data(); return (d && d.profile) || {}; },
  isDay1() { const d = this.data(); return !this.profile().name && (!d || d.stats.total === 0); },
  nextCluster() { const sp = this.data() && this.data().spine; return sp ? sp.clusters.find(c => c.status === "next") || null : null; },
  // An unfinished round in this language: one the Tutor just set out, or one they left mid-way.
  resumable() {
    for (const id of [this.ready, Deck.activeId]) {
      const d = id && Deck.byId(id);
      if (!d || d.lang !== S.lang || d.demo) continue;
      const p = Deck.progress[id] || {};
      if (p.completed || (p.current || 0) >= d.cards.length) continue;
      const fresh = !p.current && !Object.keys(p.results || {}).length;
      return { d, p, fresh };
    }
    return null;
  },
  latestWord() {
    const d = this.data(), items = d ? d.items : [];
    const by = (a, b) => String(b.last_seen_at || "").localeCompare(String(a.last_seen_at || ""));
    const solid = items.filter(i => i.status === "solid" || i.status === "mastered").sort(by)[0];
    const any = [...items].sort(by)[0];
    return (solid || any || {}).text || (S.lang === "pt-br" ? "Olá" : "语");
  },

  show(closure) {
    App.set("home");
    if (closure !== undefined) this.closure = closure;
    this.render();
    window.scrollTo({ top: 0 });
  },
  render() {
    if (App.mode !== "home") return;
    const lang = S.lang, d = this.data(), prof = this.profile(), st = d ? d.stats : { total: 0, solid: 0, due_today: 0 };
    const day1 = this.isDay1(), nc = this.nextCluster(), r = this.resumable();
    const notes = d && d.concepts ? d.concepts.length : 0;
    const stamp = prof.target_name ? [...prof.target_name][0] : "";
    const who = prof.target_name || LANG_NAME[lang];
    const caption = `<span><strong class="${phraseCls(who)}">${esc(who)}</strong>${nc ? ` · ${esc(nc.title)}` : ""}</span>
      <span>${st.due_today} due · ${st.solid} solid · ${notes} note${notes === 1 ? "" : "s"}</span>`;
    const head = day1
      ? `<h1>Take a breath.</h1><p>Let’s get your ${esc(LANG_NAME[lang])} desk set up—about 2 minutes.</p>`
      : `<h1>Take a breath${prof.name ? `, ${esc(prof.name)}` : ""}.</h1><p>Pick up where you left off, or flip through your notebook.</p>`;
    const resume = r ? (r.fresh
      ? `<div class="desk-ready"><span class="pill accent">Ready</span><span>Your Tutor set out <strong>${esc(r.d.title)}</strong> · ${r.d.cards.length} card${r.d.cards.length === 1 ? "" : "s"}</span></div>`
      : `<div class="desk-ready"><span class="pill">Paused</span><span><strong>${esc(r.d.title)}</strong> · card ${Math.min((r.p.current || 0) + 1, r.d.cards.length)} of ${r.d.cards.length}</span>
          <button class="link-btn" id="resumeBtn" type="button">Resume round</button></div>`) : "";
    const actions = day1
      ? `<button class="btn btn-primary btn-hero" id="sitBtn" type="button">▶ Start 2-minute intro</button>`
      : `<button class="btn btn-primary btn-hero" id="sitBtn" type="button">▶ Sit down &amp; practice</button>
         <button class="btn" id="notebookBtn" type="button">Open notebook</button>
         <button class="btn" id="trailBtn" type="button">Trail</button>`;
    $("homeView").innerHTML = `<div class="home-wrap">
      ${this.closure ? `<div class="closure" role="status"><span>${esc(this.closure)}</span><button class="x-btn" id="closureX" type="button" aria-label="Dismiss">×</button></div>` : ""}
      <div class="scene-frame">${deskSvg({ word: this.latestWord(), stamp, lang })}
        <div class="scene-caption">${caption}</div></div>
      <div class="camp-copy">${head}</div>
      ${resume}
      <div class="camp-actions">${actions}</div>
      <div class="home-status" id="homeStatus" aria-live="polite"></div>
      <div class="stage-hint">${K("Enter")} ${day1 ? "start" : "sit down"} · ${K("L")} notebook${day1 ? "" : ` · ${K("T")} trail`} · ${K("/")} ask your Tutor</div>
    </div>`;
    if (prof.desk_doodle_svg) mountDoodle($("deskSlot"), prof.desk_doodle_svg);
    $("sitBtn").onclick = () => this.primary();
    if ($("resumeBtn")) $("resumeBtn").onclick = () => this.sitDown(r.d.id, true);
    if ($("notebookBtn")) $("notebookBtn").onclick = () => Lex.toggle(true);
    if ($("trailBtn")) $("trailBtn").onclick = () => Trail.show();
    if ($("closureX")) $("closureX").onclick = () => { this.closure = null; this.render(); };
    const nb = $("deskNotebook");
    nb.onclick = () => Lex.toggle(true);
    nb.onkeydown = e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); e.stopPropagation(); Lex.toggle(true); } };
    this.renderStatus();
  },
  // Header "● Tutor ready" + the quiet "Preparing your desk…" line while a requested round is built.
  renderStatus() {
    const st = Coach.state, el = $("tutorStatus");
    el.className = "tutor-dot" + (st.attached ? " on" : Coach.paused() ? " wait" : "");
    el.lastChild.textContent = st.attached ? "Tutor ready" : Coach.paused() ? "Tutor paused" : "Tutor offline";
    el.title = st.attached ? "Your Tutor is connected" : "For a live Tutor, run `claude` in this folder and say “start”. Practice works without one.";
    const prep = this.awaiting && st.attached && st.thinking
      ? `<span class="thinking"><span class="spin"></span>Preparing your desk…</span>` : "";
    for (const id of ["homeStatus", "trailStatus"]) { const n = $(id); if (n) n.innerHTML = prep; }
  },
  sitDown(id, resume) {
    this.ready = null; this.awaiting = false;
    Lex.toggle(false);
    Deck.open(id, resume);
  },
  async primary() {
    const r = this.resumable();
    if (r) { this.sitDown(r.d.id, !r.fresh); return; }
    const day1 = this.isDay1();
    if (Coach.state.attached) {
      this.awaiting = true; this.renderStatus();
      const res = await Coach.respond("learner_message", day1 ? `Start my first ${LANG_NAME[S.lang]} onboarding session` : "Start today's session");
      if (res && res.coach_attached) { this.renderStatus(); return; }
      this.awaiting = false; this.renderStatus();
    }
    await this.practiceLocally(day1 ? null : "");
  },
  // No Tutor: a self-practice round built from the Lexicon / a Spine cluster, or the intro deck.
  async practiceLocally(clusterId) {
    if (clusterId !== null) {
      try {
        const r = await postJSON("/api/deck/local", { lang: S.lang, cluster_id: clusterId || null });
        Deck.addPushed(r.deck); this.sitDown(r.deck.id, false); return;
      } catch (e) { trace("local_deck_failed", { msg: String(e.message || e).slice(0, 120) }); }
    }
    const starter = S.lang === "cmn" ? "cmn-demo-cafe" : "pt-demo-padaria";
    const st = Deck.demo.find(d => d.id === starter) || Deck.demo.find(d => d.lang === S.lang);
    if (st) this.sitDown(st.id, false);
  },
  // A learner request from the desk (ask bar or Trail stop): the next pushed round opens right away.
  expectRound() { if (Coach.state.attached) { this.awaiting = true; this.renderStatus(); } },
  arrived(deck) {
    if (this.awaiting) { this.sitDown(deck.id, false); return; }
    this.ready = deck.id;
    if (App.mode === "home") this.render();
  },
  snapshot(d) {
    const L = Lex.data;
    if (this.baseline[d.id] || !L || L.lang !== d.lang) return;
    this.baseline[d.id] = { total: L.stats.total, solid: L.stats.solid, notes: (L.concepts || []).length };
  },
  // "✓ Round complete — +3 chunks · 2 solid · 1 note saved": real deltas only, nothing gamified.
  closureText(d, st) {
    const base = this.baseline[d.id], L = Lex.data, parts = [];
    const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
    if (base && L && L.lang === d.lang) {
      const dn = L.stats.total - base.total, ds = L.stats.solid - base.solid, dc = (L.concepts || []).length - base.notes;
      if (dn > 0) parts.push(`+${plural(dn, "chunk")}`);
      else if (st.practiced.length) parts.push(`${st.practiced.length} practiced`);
      if (ds > 0) parts.push(`${ds} solid`);
      if (dc > 0) parts.push(`${plural(dc, "note")} saved`);
    } else {
      if (st.practiced.length) parts.push(`${st.practiced.length} practiced`);
      if (st.notes.length) parts.push(`${plural(st.notes.length, "note")} saved`);
    }
    return `✓ Round complete — ${parts.length ? parts.join(" · ") : d.title}`;
  },
  onKey(e) {
    if (App.mode === "trail") {
      if (e.key === "Backspace" || e.key === "ArrowLeft") { this.show(); return true; }
      return false;
    }
    if (e.key === "Enter") { this.primary(); return true; }
    if (e.key.toLowerCase() === "t" && !this.isDay1()) { Trail.show(); return true; }
    return false;
  },
};

// ------------------------------------------------------------------ Paper Trail (the Spine)
const TRAIL_ICON = {
  greetings: c => `<path d="M6 8h16a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-9l-5 4v-4H6a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2z" fill="var(--surface)" stroke="${c}" stroke-width="2" stroke-linejoin="round"/><path d="M10 14h8" stroke="${c}" stroke-width="2" stroke-linecap="round"/>`,
  drinks_food: c => `<path class="steam" d="M10 8c0-2 2-2 2-4M15 8c0-2 2-2 2-4" stroke="var(--accent)" stroke-width="2" stroke-linecap="round"/><path d="M6 11h14v7a5 5 0 0 1-5 5h-4a5 5 0 0 1-5-5v-7z" fill="var(--surface)" stroke="${c}" stroke-width="2"/><path d="M20 13h2a2.5 2.5 0 0 1 0 5h-2" stroke="${c}" stroke-width="2" stroke-linecap="round"/>`,
  numbers_prices: c => `<circle cx="14" cy="14" r="9.5" fill="var(--surface)" stroke="${c}" stroke-width="2"/><path d="M14 8.5v11M11 11.5h4.5a2 2 0 0 1 0 4H11" stroke="${c}" stroke-width="2" stroke-linecap="round"/>`,
  basics_people: c => `<circle cx="14" cy="10" r="4.5" fill="var(--surface)" stroke="${c}" stroke-width="2"/><path d="M6 23c1-4.5 4.2-7 8-7s7 2.5 8 7" fill="var(--surface)" stroke="${c}" stroke-width="2" stroke-linecap="round"/>`,
  getting_around: c => `<path d="M14 5l2.5 6.5L23 14l-6.5 2.5L14 23l-2.5-6.5L5 14l6.5-2.5L14 5z" fill="var(--surface)" stroke="${c}" stroke-width="2" stroke-linejoin="round"/>`,
  time_plans: c => `<circle cx="14" cy="14" r="9.5" fill="var(--surface)" stroke="${c}" stroke-width="2"/><path d="M14 9v5.5l3.5 2" stroke="${c}" stroke-width="2" stroke-linecap="round"/>`,
  wants_likes: c => `<path d="M14 22s-8-4.6-8-10a4.5 4.5 0 0 1 8-2.8A4.5 4.5 0 0 1 22 12c0 5.4-8 10-8 10z" fill="var(--surface)" stroke="${c}" stroke-width="2" stroke-linejoin="round"/>`,
  tone_pairs: c => `<path d="M4 17c3-7 6-7 8 0s5 7 8 0 3-5 4-5" stroke="${c}" stroke-width="2.2" stroke-linecap="round"/>`,
  _: c => `<circle cx="14" cy="14" r="9.5" fill="var(--surface)" stroke="${c}" stroke-width="2"/><rect x="11" y="11" width="6" height="6" rx="1" stroke="${c}" stroke-width="2"/>`,
};
const CHECK = `<svg width="30" height="30" viewBox="0 0 32 32" fill="none"><circle cx="16" cy="16" r="11" fill="var(--ok-bg)" stroke="var(--border-ink)" stroke-width="2"/>
  <path d="M11 16.5l3.5 3.5L21.5 12" stroke="var(--ok-fg)" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
const Trail = {
  show() {
    App.set("trail");
    this.render();
    window.scrollTo({ top: 0 });
  },
  render() {
    if (App.mode !== "trail") return;
    const d = Home.data(), sp = d && d.spine, lang = S.lang;
    const due = id => d.items.filter(i => i.cluster_id === id && i.due).length;
    let body;
    if (!sp) {
      body = `<p class="muted-line trail-empty">No starter path for ${esc(LANG_NAME[lang])} yet. Tell your Tutor what you’d like to practice in the bar below.</p>`;
    } else {
      const rows = sp.clusters.map((c, k) => {
        const state = c.status === "done" ? "done" : c.status === "next" ? "now" : "future";
        const icon = (TRAIL_ICON[c.id] || TRAIL_ICON._)(state === "future" ? "var(--muted)" : "var(--border-ink)");
        const preview = c.preview.slice(0, 2).map(esc).join(" · ");
        const meta = state === "done" ? `${preview} · done` : state === "now" ? `${c.known}/${c.n} · ${due(c.id)} due` : preview;
        const sz = state === "now" ? 36 : ICON_BOX;
        return `<button class="node-row ${k % 2 ? "right" : "left"} ${state}" type="button" data-id="${esc(c.id)}" data-title="${esc(c.title)}">
          <span class="node-disc ${state}">${state === "now" ? `<span class="here-flag">Start</span>` : ""}${state === "done" ? CHECK
            : `<svg width="${sz}" height="${sz}" viewBox="0 0 ${ICON_BOX} ${ICON_BOX}" fill="none">${icon}</svg>`}</span>
          <span class="node-label"><span class="node-name">${esc(c.title)}</span><span class="node-meta ${phraseCls(c.preview[0] || "")}">${meta}</span></span></button>`;
      }).join("");
      body = `<div class="trail-map" id="trailMap"><svg class="trail-svg" id="trailSvg" fill="none" aria-hidden="true"></svg>${rows}</div>`;
    }
    $("trailView").innerHTML = `<div class="trail-wrap">
      <div class="trail-top"><button class="btn btn-sm" id="trailBack" type="button">← Back to desk</button></div>
      <div class="trail-header"><h1>${esc(LANG_NAME[lang])} Trail</h1><p>Tap any stop to practice · nothing is locked</p></div>
      ${body}
      <div class="home-status" id="trailStatus" aria-live="polite"></div>
      <div class="stage-hint">${K("←")} back to desk · ${K("L")} notebook · ${K("/")} ask your Tutor</div></div>`;
    $("trailBack").onclick = () => Home.show();
    for (const b of $("trailView").querySelectorAll(".node-row")) b.onclick = () => this.pick(b.dataset.id, b.dataset.title);
    this.draw();
    Home.renderStatus();
  },
  // The dashed ink path runs through every disc center (measured, so it never cuts across a label);
  // the stretch up to the current stop is drawn solid green.
  draw() {
    const map = $("trailMap"), svg = $("trailSvg");
    if (!map || !svg || App.mode !== "trail") return;
    const box = map.getBoundingClientRect();
    const discs = [...map.querySelectorAll(".node-disc")];
    const pts = discs.map(el => { const r = el.getBoundingClientRect(); return [r.left + r.width / 2 - box.left, r.top + r.height / 2 - box.top]; });
    if (pts.length < 2) { svg.innerHTML = ""; return; }
    const path = n => pts.slice(0, n).map(([x, y], i) => {
      if (!i) return `M ${x.toFixed(1)} ${y.toFixed(1)}`;
      const [x0, y0] = pts[i - 1], m = ((y0 + y) / 2).toFixed(1);
      return `C ${x0.toFixed(1)} ${m}, ${x.toFixed(1)} ${m}, ${x.toFixed(1)} ${y.toFixed(1)}`;
    }).join(" ");
    const now = discs.findIndex(el => el.classList.contains("now"));
    const lastDone = discs.reduce((a, el, i) => (el.classList.contains("done") ? i : a), -1);
    const solidTo = now > 0 ? now + 1 : lastDone >= 1 ? lastDone + 1 : 0;
    svg.setAttribute("viewBox", `0 0 ${box.width.toFixed(0)} ${box.height.toFixed(0)}`);
    svg.setAttribute("width", box.width.toFixed(0)); svg.setAttribute("height", box.height.toFixed(0));
    svg.innerHTML = `<path d="${path(pts.length)}" stroke="var(--track)" stroke-width="5" stroke-linecap="round" stroke-dasharray="8 9"/>`
      + (solidTo >= 2 ? `<path d="${path(solidTo)}" stroke="var(--ok-fg)" stroke-width="5" stroke-linecap="round"/>` : "");
  },
  async pick(id, title) {
    const msg = `Let's practice ${title} next`;
    trace("trail_pick", { cluster: id });
    if (Coach.state.attached) {
      Home.expectRound();
      const r = await Coach.respond("learner_message", msg);
      if (r && r.coach_attached) { Coach.flash(`Sent: “${msg}”`); return; }
      Home.awaiting = false; Home.renderStatus();
    }
    await Home.practiceLocally(id);
  },
};
let trailT = null;
window.addEventListener("resize", () => { clearTimeout(trailT); trailT = setTimeout(() => Trail.draw(), 120); });
