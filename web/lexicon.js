"use strict";
// Lexicon & Spine drawer: the learner's auto-tracked words/chunks (GET /api/lexicon), the concept
// Notes saved by explain Cards (Words | Notes tabs), and the unlocked starter Spine. Tapping a Spine
// cluster steers the Tutor toward it.
const LEVEL_NAME = { novice: "Novice", beginner: "Beginner", intermediate: "Intermediate" };
const Lex = {
  data: null, isOpen: false, tab: store.get("lexTab", "words"), openNote: null,

  async refresh() {
    const lang = S.lang;
    try { const d = await api(`/api/lexicon?lang=${encodeURIComponent(lang)}`); if (lang !== S.lang) return; this.data = d; }
    catch { return; }
    this.renderCount();
    if (this.isOpen) this.render();
    Home.render(); Trail.render();   // no-ops unless that view is showing
  },
  noteHtml(n, lang) {
    const open = this.openNote === n.id;
    const day = n.last_seen_at ? new Date(n.last_seen_at).toLocaleDateString(undefined, { month: "short", day: "numeric" }) : "";
    return `<div class="note-item${open ? " open" : ""}" data-id="${esc(n.id)}">
      <button class="note-toggle" type="button" data-id="${esc(n.id)}" aria-expanded="${open}">
        <span class="note-head"><span class="note-title">${esc(n.title)}</span>${day ? `<span class="pill">${esc(day)}</span>` : ""}</span>
        ${n.summary ? `<span class="note-sum">${inlineMd(n.summary)}</span>` : ""}</button>
      ${open ? `<div class="note-body"><div class="explain-body">${(n.sections || []).map(x => `<div class="explain-sec">${x.heading ? `<h4>${inlineMd(x.heading)}</h4>` : ""}<p>${inlineMd(x.text)}</p></div>`).join("")}</div>
        ${exampleGrid(n.examples, lang)}</div>` : ""}</div>`;
  },
  renderCount() { $("lexBtn").textContent = `Lexicon (${this.data ? this.data.stats.total : 0})`; },
  toggle(on = !this.isOpen) {
    this.isOpen = on;
    $("drawer").classList.toggle("open", on);
    $("drawer").setAttribute("aria-hidden", on ? "false" : "true");
    if (on) { this.render(); this.refresh(); $("drawerX").focus(); }
  },
  pill(it) {
    const m = (it.last_issue || "").match(/^T(\d)/), tag = m ? ` · T${m[1]}` : /sandhi/.test(it.last_issue || "") ? " · sandhi" : "";
    if (it.status === "shaky") return `<span class="pill warn" title="${esc(it.last_issue || "")}">Shaky${tag}</span>`;
    if (it.due) return `<span class="pill warn">Due today</span>`;
    if (it.status === "solid" || it.status === "mastered") return `<span class="pill ok">${it.status === "solid" ? "Solid" : "Mastered"} · ${it.due_in_days}d</span>`;
    if (it.status === "learning") return `<span class="pill">Learning · ${it.due_in_days}d</span>`;
    return `<span class="pill">New</span>`;
  },
  render() {
    const d = this.data, lang = S.lang, body = $("drawerBody");
    const prof = (d && d.profile) || {};
    $("drawerSub").textContent = [LANG_NAME[lang], prof.name && `You: ${prof.name}${prof.target_name ? " · " + prof.target_name : ""}`].filter(Boolean).join(" · ");
    if (!d) { body.innerHTML = `<p class="muted-line">Loading…</p>`; return; }
    const st = d.stats, notes = d.concepts || [];
    const tab = this.tab === "notes" ? "notes" : "words";
    const order = it => (it.status === "shaky" ? 0 : it.due ? 1 : 2);
    const items = [...d.items].sort((a, b) => order(a) - order(b));
    const list = items.length ? `<div class="lex-list lex-scroll">${items.map(it => `<div class="lex-item">
        <div class="lex-word"><span class="lex-hz ${phraseCls(it.text)}" lang="${langAttr(lang)}">${esc(it.text)}</span>${it.reading ? `<span class="lex-py">${esc(it.reading)}</span>` : ""}${it.gloss ? `<span class="lex-en">${esc(it.gloss)}</span>` : ""}</div>
        ${this.pill(it)}</div>`).join("")}</div>`
      : `<p class="muted-line">Nothing yet. Every Card you finish lands here automatically: what you've seen, what's solid, and what's due for review.</p>`;
    let spine = "";
    const sp = d.spine;
    if (sp) {
      const rows = sp.clusters.map((c, k) => {
        const pill = c.status === "done" ? `<span class="pill ok">✓ ${c.known}/${c.n}</span>`
          : c.status === "next" ? `<span class="pill accent">Next · ${c.known}/${c.n}</span>` : `<span class="pill">${c.known}/${c.n}</span>`;
        return `<button class="spine-row${c.status === "next" ? " active" : ""}" type="button" data-title="${esc(c.title)}">
          <div><div class="spine-title">${k + 1}. ${esc(c.title)}</div><div class="spine-words">${c.preview.slice(0, 6).map(esc).join(" · ")}</div></div>${pill}</button>`;
      }).join("");
      spine = `<article class="card"><div class="card-head"><span class="kicker">Spine · ${esc(sp.title)}</span><span class="pill">${sp.n_known} / ${sp.n_items}</span></div>
        <p class="muted-sm">A suggested path, never locked. Tap any cluster to ask your Tutor for it next.</p>
        <div class="spine-list">${rows}</div></article>`;
    } else {
      spine = `<article class="card"><div class="card-head"><span class="kicker">Spine</span></div>
        <p class="muted-line">No starter Spine for ${LANG_NAME[lang]} yet. Ask your Tutor for a topic list in the bar below.</p></article>`;
    }
    const words = `<div class="stat-row">
          <div class="stat-box"><div class="stat-num">${st.total}</div><div class="stat-lbl">Words / Chunks</div></div>
          <div class="stat-box ok"><div class="stat-num">${st.solid}</div><div class="stat-lbl">Solid</div></div>
          <div class="stat-box warn"><div class="stat-num">${st.due_today}</div><div class="stat-lbl">Due today</div></div></div>
        ${list}`;
    const noteList = notes.length ? `<div class="note-list">${notes.map(n => this.noteHtml(n, lang)).join("")}</div>`
      : `<p class="muted-line">No notes yet. When your Tutor explains a concept (tones, sandhi, a grammar pattern), it's saved here to reread and replay.</p>`;
    const level = LEVEL_NAME[prof.level];
    body.innerHTML = `<article class="card"><div class="card-head">
          <div class="seg-tabs" id="lexTabs"><button class="seg-tab${tab === "words" ? " active" : ""}" data-tab="words" type="button">Words (${st.total})</button><button class="seg-tab${tab === "notes" ? " active" : ""}" data-tab="notes" type="button">Notes (${notes.length})</button></div>
          ${level ? `<span class="pill">Level: ${esc(level)}</span>` : ""}</div>
        ${tab === "notes" ? noteList : words}</article>${spine}`;
    for (const b of body.querySelectorAll("#lexTabs .seg-tab")) b.onclick = () => {
      this.tab = b.dataset.tab; store.set("lexTab", this.tab);
      trace("lexicon_tab", { tab: this.tab });
      this.render();
    };
    for (const b of body.querySelectorAll(".note-toggle")) b.onclick = () => {
      this.openNote = this.openNote === b.dataset.id ? null : b.dataset.id;
      this.render();
    };
    for (const b of body.querySelectorAll(".note-item .ex-chip")) b.onclick = () => {
      const n = notes.find(x => x.id === b.closest(".note-item").dataset.id), x = n && n.examples[+b.dataset.k];
      if (!x) return;
      b.classList.add("playing");
      playText(x.text, { lang }).then(() => b.classList.remove("playing"));
    };
    for (const b of body.querySelectorAll(".spine-row")) b.onclick = async () => {
      const msg = `Let's practice ${b.dataset.title} next`;
      this.toggle(false);
      const r = await Coach.respond("learner_message", msg);
      if (r && r.coach_attached) Coach.flash(`Sent: “${msg}”`);
    };
  },
};
$("lexBtn").onclick = () => Lex.toggle();
$("drawerX").onclick = () => Lex.toggle(false);
$("drawerScrim").onclick = () => Lex.toggle(false);
