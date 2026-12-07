"use strict";
// In-browser Coach Bar: chat with the LLM coach without leaving the page. Messages and
// connected/thinking state arrive over SSE; sending wakes the coach's long-poll.
const Coach = {
  messages: [], state: { attached: false, waiting: false, thinking: false }, open: store.get("cbOpen", false), notice: "",

  load(msgs, st) { this.messages = msgs || []; if (st) this.state = st; this.render(); },
  add(m) { if (this.messages.some(x => x.id === m.id)) return; this.messages.push(m); this.notice = ""; this.render(); },
  setState(st) { this.state = st; this.render(); Summary.renderCoach(); },
  lastCoach() { for (let i = this.messages.length - 1; i >= 0; i--) if (this.messages[i].role === "coach") return this.messages[i]; return null; },
  render() {
    const st = this.state, lc = this.lastCoach(), last = this.messages[this.messages.length - 1];
    $("cbDot").className = "cb-dot" + (st.attached ? " on" : "") + (st.waiting ? " wait" : "");
    const paused = !st.attached && this.messages.some(m => m.role === "coach");
    $("cbDot").title = st.attached ? (st.waiting ? "coach connected and listening" : "coach connected") : paused ? "coach paused" : "no coach connected";
    $("cbWho").textContent = st.attached ? "Coach" : paused ? "Coach paused · say “resume” in the terminal" : "No coach connected";
    $("cbLatest").textContent = this.notice || (lc ? lc.text : st.attached
      ? "Connected. Type below to steer the next round or ask anything."
      : "Run `claude` in this folder and say “start” for a live coach. Demo decks work without one.");
    $("cbLatest").title = $("cbLatest").textContent;
    $("cbThink").classList.toggle("hidden", !st.thinking);
    const qr = lc && last === lc && lc.quick_replies ? lc.quick_replies : [];
    $("cbChips").innerHTML = qr.map(q => `<button type="button" data-q="${esc(q)}">${esc(q)}</button>`).join("");
    for (const b of $("cbChips").querySelectorAll("button")) b.onclick = () => this.respond("learner_message", b.dataset.q);
    $("cbChips").classList.toggle("hidden", !qr.length);
    $("cbToggle").textContent = this.open ? "Hide history" : `History${this.messages.length ? ` (${this.messages.length})` : ""}`;
    const log = $("cbLog"); log.classList.toggle("hidden", !this.open);
    if (this.open) {
      log.innerHTML = this.messages.length ? this.messages.map(m => `<div class="msg ${esc(m.role)}">${esc(m.text)}</div>`).join("")
        : `<div class="msg system">No messages yet.</div>`;
      log.scrollTop = log.scrollHeight;
    }
  },
  async respond(kind, message) {
    try {
      const r = await postJSON("/api/session/respond", { kind, message, deck_id: Deck.deck ? Deck.deck.id : null,
        card_index: Deck.view === "card" ? Deck.idx : null });
      if (!r.coach_attached) this.flash(this.messages.some(m => m.role === "coach")
        ? "Coach is paused: say “resume” in the terminal and it will read this."
        : "No coach connected yet: run `claude` in this folder and say “start”. It will read this when it connects.");
      return r;
    } catch (e) { this.flash("Couldn't reach the server: " + e.message); return null; }
  },
  flash(t) {
    this.notice = t; this.render();
    clearTimeout(this._nt); this._nt = setTimeout(() => { this.notice = ""; this.render(); }, 9000);
  },
};
$("cbForm").onsubmit = e => {
  e.preventDefault();
  const t = $("cbInput").value.trim(); if (!t) return;
  $("cbInput").value = ""; $("cbInput").blur();   // hand the keyboard straight back to the card
  Coach.respond("learner_message", t);
};
$("cbToggle").onclick = () => { Coach.open = !Coach.open; store.set("cbOpen", Coach.open); Coach.render(); };
new ResizeObserver(() => document.documentElement.style.setProperty("--cbh", $("coachBar").offsetHeight + "px")).observe($("coachBar"));
