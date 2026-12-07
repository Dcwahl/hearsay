"use strict";
// v1 browsing modes: "shadow" (Phrases) and "pair" (Pairs). Unchanged behaviour, shared core.
const Practice = {
  async load() {
    status("Loading drills…");
    for (;;) {
      try { S.drills[S.lang] = await api(`/api/drills?lang=${S.lang}`); break; }
      catch (e) { status("Waiting for the model server… " + e.message); await sleep(1500); }
    }
    status("");
    this.build(); this.renderList(); this.select(Math.min(S.idx, S.items.length - 1));
  },
  build() {
    const d = S.drills[S.lang]; if (!d) { S.items = []; return; }
    const pushed = S.pushed.filter(p => p.lang === S.lang && p.mode === S.mode).map(p =>
      S.mode === "shadow" ? { ...p.prompt, id: p.id, pushed: true } : { ...p.prompt, id: p.id, pushed: true, contrast: "coach pick" });
    S.items = [...pushed.reverse(), ...(S.mode === "shadow" ? d.phrases : d.pairs)];
  },
  cur: () => S.items[S.idx],
  key: it => S.mode === "shadow" ? `${S.lang}|${it.text}` : `${S.lang}|${it.a.text}|${it.b.text}`,
  renderList() {
    const title = S.mode === "shadow" ? "Phrases" : "Minimal pairs";
    $("list").innerHTML = `<h3>${title}</h3>` + S.items.map((it, i) => {
      const t = S.mode === "shadow" ? esc(it.text) : `${esc(it.a.text)} / ${esc(it.b.text)}`;
      const best = S.history.filter(h => h.key === this.key(it)).map(h => h.score);
      const s = best.length ? `<span class="s">${Math.max(...best)}</span>` : "";
      return `<div class="item${i === S.idx ? " on" : ""}" data-i="${i}">${it.pushed ? '<span class="badge">coach</span>' : ""}<span class="t">${t}</span>${s}</div>`;
    }).join("");
    for (const el of $("list").querySelectorAll(".item")) el.onclick = () => this.select(+el.dataset.i);
  },
  renderCard() {
    const it = this.cur(); if (!it) { $("card").innerHTML = "<p>No drills.</p>"; return; }
    const coach = it.coaching_note;
    $("coach").classList.toggle("hidden", !coach); $("coachText").textContent = coach || "";
    let html;
    if (S.mode === "shadow") {
      html = `<div class="prompt">${annText(it.text, it, { ipa: false })}</div>
        <div class="gloss">${esc(it.gloss || "")}</div>
        ${it.ipa ? `<div class="ipa">/${esc(it.ipa)}/</div>` : ""}
        ${(it.units || []).some(u => u.sandhi) ? `<div class="sandhi">Tone sandhi · ${esc(it.units.filter(u => u.sandhi).map(u => `${u.text}: ${u.sandhi}`).join(" · "))}</div>` : ""}
        ${it.focus ? `<div class="chips">${it.focus.map(f => `<span class="chip">${esc(f)}</span>`).join("")}</div>` : ""}`;
    } else {
      html = `<div class="pairs">${pairWord("a", it.a, it.a, S.target, S.lang)}${pairWord("b", it.b, it.b, S.target, S.lang)}</div>
        <div class="chips"><span class="chip">${esc(it.contrast || "")}</span>
        <span class="chip">${S.randomTarget ? "random target (T)" : "fixed target: click a word"}</span>
        <span class="chip">streak ${S.streak}</span></div>`;
    }
    html += `<div class="controls">
        <button class="btn" id="refBtn">▶ Reference<kbd>R</kbd></button>
        ${recBtn()}
        <button class="btn" id="mineBtn">▶ Your take<kbd>P</kbd></button>
        <button class="btn" id="bothBtn">⇄ Reference → you<kbd>D</kbd></button>
      </div><div class="status" id="status"></div>`;
    $("card").innerHTML = html;
    $("refBtn").onclick = () => this.playRef();
    $("mineBtn").onclick = playMine; $("bothBtn").onclick = () => this.playBoth();
    bindRec($("card").querySelector(".rec"));
    for (const el of $("card").querySelectorAll(".word")) el.onclick = e => {
      if (e.target.closest(".play")) return;
      S.randomTarget = false; store.set("random", false); S.target = el.dataset.k; this.renderCard(); };
    for (const el of $("card").querySelectorAll(".play")) el.onclick = () => this.playRef(el.dataset.k);
    setKeys(`${K("R")} reference · ${K("Space")} hold to record · ${K("P")} your take · ${K("D")} reference → you · ` +
      `${K("←")}${K("→")} prev / next${S.mode === "pair" ? ` · ${K("T")} random target` : ""} · ${K("/")} message coach`);
  },
  select(i) {
    if (!S.items.length) { this.renderCard(); return; }
    S.idx = (i + S.items.length) % S.items.length;
    if (S.takeUrl) { URL.revokeObjectURL(S.takeUrl); S.takeUrl = null; }
    if (S.mode === "pair") S.target = S.randomTarget ? (Math.random() < 0.5 ? "a" : "b") : (this.cur().target === "b" ? "b" : "a");
    this.renderList(); this.renderCard(); $("result").classList.add("hidden");
    const it = this.cur();
    (S.mode === "shadow" ? [it.text] : [it.a.text, it.b.text]).forEach(t => ensureRef(t));  // pre-warm
  },
  refText(which) { const it = this.cur(); return it ? (S.mode === "pair" ? it[which || S.target].text : it.text) : null; },
  async playRef(which) { const t = this.refText(which); if (t) await playText(t); },
  async playBoth() { if (await this.playRef()) { await sleep(250); await playMine(); } },
  recHandler() {
    const it = this.cur(); if (!it) return null;
    return async blob => {
      let r;
      if (S.mode === "shadow") { r = await scoreShadow(blob, S.lang, it.text); renderShadow(r); }
      else { r = await scorePair(blob, S.lang, it.a.text, it.b.text, S.target); this.afterPair(r, it); }
      S.last = r;
      const score = S.mode === "shadow" ? r.overall_score : Math.round(100 * r.conf);
      S.history.push({ key: this.key(it), score });
      addHistory(S.mode === "shadow" ? `${it.text.slice(0, 10)} · ${score}` : `${r.intended_text}: ${r.verdict}`);
      this.renderList();
      return r;
    };
  },
  afterPair(r, it) {
    if (r.verdict === "pass") S.streak++; else S.streak = 0;
    renderPairResult(r, it.a.text, it.b.text, `<div class="kv">streak <b>${S.streak}</b></div>`);
    if (S.randomTarget) setTimeout(() => { if (this.cur() === it && S.mode === "pair") { S.target = Math.random() < 0.5 ? "a" : "b"; this.renderCard(); } }, 1200);
    else this.renderCard();
  },
  onKey(e) {
    const k = e.key.toLowerCase();
    if (k === "r") this.playRef();
    else if (k === "p") playMine();
    else if (k === "d") this.playBoth();
    else if (e.key === "ArrowRight") this.select(S.idx + 1);
    else if (e.key === "ArrowLeft") this.select(S.idx - 1);
    else if (k === "t" && S.mode === "pair") { S.randomTarget = !S.randomTarget; store.set("random", S.randomTarget); this.select(S.idx); }
    else return false;
    return true;
  },
};
