"use strict";
// Plays a scene.py-validated story. Everything on screen comes from the JSON; no story logic lives here.
// Used by the scene Card (web/deck.js) and by the standalone preview (design/scenes/index.html), so it
// only talks to its page through `host`:
//   url(text, voice) -> audio URL or null (voice: a cast voice, or "main" for a tapped word)
//   rate()           -> playback rate
//   trail            decisions to replay silently before the story carries on (what onStep last reported)
//   finished         the trail runs to the end: show the finished story
//   onStep(state)    a question opened or was answered; onDone(state) the story ended
//   end {label, go}  the button after the story; skip() adds a "Skip story" link
//   onPlay(text)     something is about to be heard
const ScenePlayer = (() => {
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
const wait = ms => new Promise(r => setTimeout(r, ms));
let host = {}, root = null;
const $ = c => root.querySelector("." + c);

const Sound = {
  stop() {},
  // several voices = a crowd: the same line, slightly out of step. Resolves false if nothing could be heard.
  async play(text, voices, el) {
    this.stop();
    let over = false, all = [], done;
    const ended = new Promise(r => { done = r; });
    const fin = ok => { if (over) return; over = true; all.forEach(a => a.pause()); el && el.classList.remove("playing"); done(ok); };
    this.stop = () => fin(true);
    el && el.classList.add("playing");
    host.onPlay && host.onPlay(text);
    Promise.all(voices.map(v => host.url(text, v))).then(urls => {
      urls = urls.filter(Boolean);
      if (over) return;
      if (!urls.length) return fin(false);
      let left = urls.length, heard = false;
      const one = ok => { heard = heard || ok; if (!--left) fin(heard); };
      all = urls.map(u => new Audio(u));
      all.forEach((a, i) => {
        if (all.length > 1) a.volume = 0.6;
        const rate = host.rate ? host.rate() : 1;
        if (rate !== 1) { a.preservesPitch = true; a.defaultPlaybackRate = a.playbackRate = rate; }
        a.onended = () => one(true); a.onerror = () => one(false);
        setTimeout(() => { if (!over) a.play().catch(() => one(false)); }, i * 70);
      });
    }, () => fin(false));
    return ended;
  },
};

const zw = (w, py) => w.reading
  ? `<button class="zw" type="button" data-w="${esc(w.text)}" data-tip="${esc(w.reading)}|${esc(w.gloss)}">${py ? `<span class="bubble-py">${esc(w.reading)}</span>` : ""}<span class="${py ? "bubble-hz" : ""}">${esc(w.text)}</span></button>`
  : `<span class="${py ? "bubble-hz" : ""}">${esc(w.text)}</span>`;
const zhLine = ws => `<span class="zh-line" lang="zh">${ws.map(w => zw(w, true)).join("")}</span>`;
const reading = ws => ws.filter(w => w.reading).map(w => w.reading).join(" ");
const prose = parts => parts.map(p => typeof p === "string" ? esc(p) : zw(p)).join("").replace(/\*([^*]+)\*/g, "<em>$1</em>");

const Scene = {
  start(el, sc, h) {
    this.stop();
    host = h; root = el;
    const me = this.run = {}; // a newer run makes every await in the old one inert
    this.sc = sc; this.heard = []; this.hidden = []; this.picks = []; this.builds = []; this.recent = [];
    this.now = null; this.at = 0; this.trail = []; this.queue = [...(h.trail || [])]; this.finished = !!h.finished;
    root.innerHTML = `<div class="scene-pic" role="img" aria-label="${esc(sc.picture.alt)}"${sc.picture.night ? ' data-theme="dark"' : ""}>${sc.picture.svg}</div>
      <div class="scene-side"><div class="card-head"><span class="kicker">Story</span><span class="scene-pill"></span>${h.skip ? `<button class="link-btn scene-skip" type="button">Skip story</button>` : ""}</div>
      <div class="scene-log" aria-live="polite"></div><div class="scene-turn"></div></div>`;
    if (h.skip) $("scene-skip").onclick = h.skip;
    for (const x of root.children) bindWords(x);
    this.show(sc.picture.start); this.pill(false);
    this.add(`<h2 class="scene-title">${esc(sc.title)}</h2>`);
    this.tell(me);
  },
  async tell(me) {
    // the first tap also lets the browser play sound
    if (!this.finished) await this.button(this.queue.length ? "Pick up where you left off" : "Start the story");
    if (me !== this.run) return;
    await this.play(this.sc.beats, me, true);
    if (me === this.run) this.end();
  },
  stop() { this.run = {}; this.onkey = null; Sound.stop(); tipFor(null); },
  // replaying earlier decisions: no sound, no pauses
  get quick() { return this.finished || this.queue.length > 0; },
  state(done) {
    return { beat: Math.min(this.at + 1, this.sc.beats.length), of: this.sc.beats.length, picks: this.picks, builds: this.builds,
      ...(done ? { done: true } : { now: this.now, recent: this.recent.slice(-8) }), trail: [...this.trail] };
  },
  step(now) { this.now = now; if (!this.quick && host.onStep) host.onStep(this.state()); },
  show(layers) { for (const g of root.querySelectorAll('.scene-pic g[class^="on-"]')) g.classList.toggle("show", layers.some(l => g.classList.contains("on-" + l))); },
  pill(turn) { $("scene-pill").innerHTML = turn ? `<span class="pill turn-pick"><span class="dot"></span>Your turn</span>` : ""; },
  add(html) {
    const t = document.createElement("template"); t.innerHTML = html.trim();
    const el = t.content.firstElementChild; $("scene-log").append(el); this.down(); return el;
  },
  down() { const l = $("scene-log"); l.scrollTo({ top: l.scrollHeight, behavior: calm || this.quick ? "auto" : "smooth" }); },
  async play(beats, me, top) {
    for (const [i, b] of beats.entries()) {
      if (me !== this.run) return;
      if (top) this.at = i;
      await this[b.beat](b, me);
      if (me !== this.run) return;
      if (b.next) await this.next(b.next, me);
    }
  },
  async narrate(b) {
    this.add(`<p>${prose(b.parts)}</p>`);
    this.recent.push({ text: b.parts.map(p => p.text || p).join("") });
    if (!this.quick) await wait(calm ? 0 : 350);
  },
  async picture(b) { this.show(b.show); },
  async line(b) { await this.speak(b.who, b.text, b.words, b); },
  async speak(who, text, words, { as, hidden } = {}) {
    const c = this.sc.cast[who];
    const el = this.add(`<div class="bubble ${who === "you" ? "you" : "tutor"}"><button class="line-play" type="button" aria-label="Play this line">▶</button>
      <span class="bubble-body"><span class="bubble-who">${esc(as || c.name)}</span>${hidden ? `<span class="muted-line" data-hid>Just listen first</span>` : zhLine(words)}</span></div>`);
    const go = () => Sound.play(text, c.voices, el);
    el.querySelector(".line-play").onclick = go;
    this.heard.push([text, c.voices, el]);
    const row = { who: as || c.name, text };
    this.recent.push(row);
    const reveal = () => { delete row.hidden; const h = el.querySelector("[data-hid]"); if (h) h.outerHTML = zhLine(words); };
    if (hidden) { row.hidden = true; this.hidden.push(reveal); }
    if (this.quick) return;
    if (!(await go()) && hidden) reveal(); // no sound to go on: let them read it
  },
  mark(ok, text) { this.add(`<span class="pill mark ${ok ? "ok" : "warn"}">${ok ? "✓ " : ""}${esc(text)}</span>`); },
  turn(html, isTurn = true) { $("scene-turn").innerHTML = html; this.pill(isTurn); this.down(); },
  clear() { this.onkey = null; $("scene-turn").innerHTML = ""; this.pill(false); Sound.stop(); },
  key(k) { return !!(this.onkey && this.onkey(k)); },
  button(label) {
    this.turn(`<button class="btn btn-cobalt" type="button">${esc(label)} →</button>`, false);
    return new Promise(r => {
      const go = () => { this.clear(); r(); };
      $("scene-turn").firstElementChild.onclick = go;
      this.onkey = k => k === "Enter" && (go(), true);
    });
  },
  // Every decision goes through here: taken from the trail when replaying, else asked for.
  async decide(now, ask, me) {
    if (this.queue.length) { const v = this.queue.shift(); this.trail.push(v); return v; }
    if (this.finished) return null;
    this.step(now);
    const v = await ask();
    if (me === this.run) { this.trail.push(v); this.now = null; }
    return v;
  },
  async next(label, me) { await this.decide(null, () => this.button(label).then(() => 0), me); },
  async choice(b, me) {
    const right = b.options.find(x => x.answer), name = o => o.text || o.label;
    const k = await this.decide({ ask: b.prompt, options: b.options.map(name), ...(right ? { answer: name(right) } : {}) }, () => this.pick(b), me);
    if (me !== this.run || !b.options[k]) return;
    this.hidden.splice(0).forEach(f => f());
    const o = b.options[k];
    if (b.options.length > 1) this.picks.push({ ask: b.prompt, picked: name(o), ...(right ? { right: right === o } : {}) });
    this.step(null);
    if (o.text) await this.speak("you", o.text, o.words);
    else this.add(`<p class="muted-line picked">→ ${esc(o.label)}</p>`);
    if (me !== this.run) return;
    if (right === o) this.mark(true, b.options.some(x => x.text) ? "That’s it" : "You heard it right");
    await this.play(o.then, me);
    // the consequence lands first, then the plain answer
    if (right && right !== o && me === this.run) this.mark(false, `It was: ${name(right)}`);
  },
  pick(b) {
    const one = b.options.length === 1 || b.options.some(o => (o.label || "").length > 24);
    this.turn(`<div class="pick-lead">${esc(b.prompt)}</div><div class="opt-grid${one ? " one" : ""}">${b.options.map((o, k) => `
      <button class="opt-btn" type="button"><span class="opt-body">${o.text ? `<span class="opt-top"><span class="opt-hz" lang="zh">${esc(o.text)}</span><span class="opt-py">${esc(reading(o.words))}</span></span>` : `<span class="opt-en">${esc(o.label)}</span>`}</span><span class="kbd">${k + 1}</span></button>`).join("")}</div>
      ${b.hint ? `<div class="muted-line">${esc(b.hint)}</div>` : ""}`);
    return new Promise(r => {
      const btns = [...root.querySelectorAll(".scene-turn .opt-btn")], go = k => { this.clear(); r(k); };
      btns.forEach((x, i) => { x.onclick = () => go(i); });
      this.onkey = key => btns[+key - 1] ? (go(+key - 1), true) : key === "Enter" && btns.length === 1 && (go(0), true);
    });
  },
  async build(b, me) {
    let solo = true;
    const tried = [];
    for (let miss = 0; me === this.run;) {
      const said = await this.decide({ ask: b.prompt, tiles: b.tiles.map(t => t.text), answer: b.answer }, () => this.tiles(b), me);
      if (me !== this.run || said === null) return;
      tried.push(said);
      if (said === b.answer) break;
      if (b.reactions[said]) { await this.speak("you", said + "。", b.said[said]); await this.play(b.reactions[said], me); }
      else await this.play(b.otherwise, me);
      if (++miss === 3) { solo = false; await this.play(b.rescue, me); break; }
    }
    if (me !== this.run) return;
    this.builds.push({ ask: b.prompt, answer: b.answer, tries: tried.length, ...(solo ? {} : { rescued: true }), said: tried.slice(0, 4) });
    this.step(null);
    await this.speak("you", b.answer + "。", b.said[b.answer]);
    if (me === this.run) this.mark(true, solo ? "That’s it" : "There it is");
    await this.play(b.then, me);
  },
  tiles(b) {
    const tray = [], tile = (k, cls) => `<button class="word-tile ${cls}" type="button" data-k="${k}"><span class="wt-py">${esc(reading(b.tiles[k].words))}</span><span class="wt-hz" lang="zh">${esc(b.tiles[k].text)}</span></button>`;
    this.turn(`<div class="pick-lead">${esc(b.prompt)}</div><div class="answer-tray"></div><div class="word-bank"></div><button class="btn btn-cobalt" type="button">Say it →</button>`);
    const [, trayEl, bank, go] = $("scene-turn").children;
    return new Promise(r => {
      const draw = () => {
        trayEl.innerHTML = tray.map(k => tile(k, "placed")).join("") || `<span class="tray-hint">Tap the tiles in order</span>`;
        bank.innerHTML = b.tiles.map((_, k) => tray.includes(k) ? "" : tile(k, "")).join("");
        go.disabled = !tray.length;
      };
      const add = k => { tray.push(k); Sound.play(b.tiles[k].text, ["main"]); draw(); };
      const say = () => { const s = tray.map(k => b.tiles[k].text).join(""); this.clear(); r(s); };
      trayEl.onclick = e => { const t = e.target.closest("[data-k]"); if (t) { tray.splice(tray.indexOf(+t.dataset.k), 1); draw(); } };
      bank.onclick = e => { const t = e.target.closest("[data-k]"); if (t) add(+t.dataset.k); };
      go.onclick = say;
      this.onkey = key => {
        if (key === "Enter" && tray.length) return say(), true;
        if (key === "Backspace" && tray.length) return tray.pop(), draw(), true;
        if (b.tiles[+key - 1] && !tray.includes(+key - 1)) return add(+key - 1), true;
        return false;
      };
      draw(); this.down();
    });
  },
  end() {
    const sc = this.sc, me = this.run;
    if (host.skip) $("scene-skip").remove();
    this.add(`<div class="coach-note scene-end"><div><h2>${esc(sc.end.title)}</h2>${sc.end.text ? `<p>${esc(sc.end.text)}</p>` : ""}
      <ul>${sc.new_words.map(w => `<li>${zw(w.words[0])}${esc(w.gloss)}</li>`).join("")}</ul></div></div>`);
    const heard = this.heard.length, go = host.end && host.end.go;
    this.turn(`<div class="action-row">${heard ? `<button class="btn scene-replay" type="button">▶ Hear the conversation</button>` : ""}<button class="btn scene-again" type="button">Play again</button>
      ${go ? `<button class="btn btn-cobalt btn-grow scene-out" type="button">${esc(host.end.label)}</button>` : ""}</div>`, false);
    let on = false;
    if (heard) $("scene-replay").onclick = async e => {
      const b = e.currentTarget, log = $("scene-log");
      if (on) { on = false; Sound.stop(); return; }
      on = true; b.textContent = "■ Stop"; log.classList.add("replaying");
      for (const [t, v, el] of this.heard) { // follow along: scroll to each line and light it up
        if (!on || me !== this.run) break;
        log.scrollTo({ top: el.offsetTop - log.offsetTop - (log.clientHeight - el.offsetHeight) / 2, behavior: calm ? "auto" : "smooth" });
        await wait(250);
        if (!on || me !== this.run) break;
        await Sound.play(t, v, el);
        if (on) await wait(300);
      }
      if (me !== this.run) return;
      on = false; b.textContent = "▶ Hear the conversation"; log.classList.remove("replaying"); this.down();
    };
    $("scene-again").onclick = () => this.start(root, sc, { ...host, trail: null, finished: false });
    if (go) $("scene-out").onclick = () => { this.stop(); go(); };
    this.onkey = k => k === "Enter" && go ? (this.stop(), go(), true) : false;
    if (!this.finished && host.onDone) host.onDone(this.state(true));
  },
};

// hover = meaning, click = sound (same as the app's speaking Cards)
let tip = null;
function tipFor(el) {
  if (!el) { if (tip) tip.classList.add("hidden"); return; }
  if (!tip) { tip = document.createElement("div"); tip.className = "word-tip"; tip.style.position = "fixed"; tip.style.transform = "none"; document.body.append(tip); }
  const [py, g] = el.dataset.tip.split("|"), r = el.getBoundingClientRect();
  tip.innerHTML = `<span class="wt-w">${esc(py)}</span><span class="wt-g">${esc(g)}</span><span class="wt-h">Click to hear</span>`;
  tip.classList.remove("hidden");
  tip.style.left = Math.max(8, Math.min(innerWidth - tip.offsetWidth - 8, r.left + r.width / 2 - tip.offsetWidth / 2)) + "px";
  tip.style.top = r.top - tip.offsetHeight - 6 + "px";
}
function bindWords(el) {
  const word = e => e.target.closest(".zw");
  el.addEventListener("mouseover", e => tipFor(word(e)));
  el.addEventListener("mouseleave", () => tipFor(null));
  el.addEventListener("focusin", e => tipFor(word(e)));
  el.addEventListener("focusout", () => tipFor(null));
  el.addEventListener("scroll", () => tipFor(null), true);
  el.addEventListener("click", e => { const w = word(e); if (w) Sound.play(w.dataset.w, ["main"]); });
}
return Scene;
})();
