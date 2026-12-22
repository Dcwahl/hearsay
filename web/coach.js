"use strict";
// Tutor Bar: talk to the LLM Tutor without leaving the page. Messages and connected/thinking
// state arrive over SSE; sending wakes the Tutor's long-poll. Quick-reply chips sit directly
// above the bar, and only when the Tutor's latest message offers them.
const Coach = {
  messages: [], state: { attached: false, waiting: false, thinking: false }, open: false, notice: "",
  dismissed: store.get("tDismissed", null),

  load(msgs, st) { this.messages = msgs || []; if (st) this.state = st; this.render(); },
  add(m) {
    if (this.messages.some(x => x.id === m.id)) return;
    this.messages.push(m); this.notice = "";
    if (m.role === "coach") this.dismissed = null;
    this.render();
  },
  setState(st) { this.state = st; this.render(); Summary.renderCoach(); Home.renderStatus(); },
  lastCoach() { for (let i = this.messages.length - 1; i >= 0; i--) if (this.messages[i].role === "coach") return this.messages[i]; return null; },
  paused() { return !this.state.attached && this.messages.some(m => m.role === "coach"); },
  render() {
    const st = this.state, lc = this.lastCoach(), last = this.messages[this.messages.length - 1];
    $("tDot").className = "live-dot" + (st.attached ? " on" : this.paused() ? " wait" : "");
    $("tDot").title = st.attached ? "Tutor connected" : this.paused() ? "Tutor paused: say “resume” in the terminal" : "No Tutor connected";
    // the note above the bar: a notice, the Tutor thinking, or its latest message
    let note = "", who = "Tutor";
    if (this.notice) { note = esc(this.notice); who = "Note"; }
    else if (st.thinking) note = `<span class="thinking"><span class="spin"></span>${Deck.view === "card" ? "Your Tutor is thinking…" : "Your Tutor is building the next round…"}</span>`;
    else if (lc && lc.id !== this.dismissed && last === lc) note = esc(lc.text);
    $("tNote").classList.toggle("hidden", !note);
    $("tNoteText").innerHTML = note ? `<span class="t-who">${who}</span>${note}` : "";
    const qr = !st.thinking && lc && last === lc && lc.id !== this.dismissed && lc.quick_replies ? lc.quick_replies : [];
    $("tChips").innerHTML = qr.map(q => `<button class="chip-btn" type="button" data-q="${esc(q)}">${esc(q)}</button>`).join("");
    for (const b of $("tChips").querySelectorAll("button")) b.onclick = () => this.respond("learner_message", b.dataset.q);
    $("tChips").classList.toggle("hidden", !qr.length);
    $("tLogBtn").classList.toggle("on", this.open);
    const log = $("tLog"); log.classList.toggle("hidden", !this.open);
    if (this.open) {
      log.innerHTML = this.messages.length ? this.messages.slice(-80).map(m => `<div class="msg ${esc(m.role)}">${esc(m.text)}</div>`).join("")
        : `<div class="msg system">Nothing yet. Ask your Tutor anything below.</div>`;
      log.scrollTop = log.scrollHeight;
    }
  },
  async respond(kind, message) {
    trace("tutor_send", { kind, text: String(message || "").slice(0, 120) });
    try {
      const r = await postJSON("/api/session/respond", { kind, message, deck_id: Deck.deck && !Deck.deck.local ? Deck.deck.id : null,
        card_index: Deck.view === "card" ? Deck.idx : null });
      if (!r.coach_attached) this.flash(this.paused()
        ? "Your Tutor is paused: say “resume” in the terminal and it will read this."
        : "No Tutor connected yet: run `claude` in this folder and say “start”. It will read this when it connects.");
      return r;
    } catch (e) { this.flash("Couldn't reach the local server: " + e.message); return null; }
  },
  flash(t) {
    this.notice = t; this.render();
    clearTimeout(this._nt); this._nt = setTimeout(() => { this.notice = ""; this.render(); }, 9000);
  },
};
$("tForm").onsubmit = e => {
  e.preventDefault();
  const t = $("tInput").value.trim(); if (!t) return;
  $("tInput").value = ""; $("tInput").blur();   // hand the keyboard straight back to the card
  if (App.mode !== "stage") Home.expectRound();   // asked from the desk: the round it sets out opens right away
  Coach.respond("learner_message", t);
};
$("tNoteX").onclick = () => {
  if (Coach.notice) { Coach.notice = ""; }
  else { const lc = Coach.lastCoach(); Coach.dismissed = lc ? lc.id : null; store.set("tDismissed", Coach.dismissed); }
  Coach.render();
};
$("tLogBtn").onclick = () => { Coach.open = !Coach.open; Coach.render(); };
new ResizeObserver(() => document.documentElement.style.setProperty("--dock-h", $("dock").offsetHeight + "px")).observe($("dock"));
