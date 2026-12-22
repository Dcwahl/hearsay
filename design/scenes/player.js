"use strict";
// Plays a scene.py-validated scene. Everything on screen comes from the JSON; no story logic lives here.
const $ = id => document.getElementById(id);
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
const wait = ms => new Promise(r => setTimeout(r, ms));

const Sound = {
  live: [], stop() {},
  // several voices = a crowd: the same line, slightly out of step
  play(text, voices, el) {
    this.stop();
    return new Promise(done => {
      const srcs = voices.map(v => window.SCENE_CLIPS[`${v}|${text}`]).filter(Boolean);
      if (!srcs.length) return done();
      let left = srcs.length, over = false;
      const all = srcs.map(s => new Audio(s));
      const fin = () => { if (over) return; over = true; all.forEach(a => a.pause()); el && el.classList.remove("playing"); done(); };
      this.stop = fin;
      el && el.classList.add("playing");
      all.forEach((a, i) => {
        if (all.length > 1) a.volume = 0.6;
        a.onended = a.onerror = () => { if (!--left) fin(); };
        setTimeout(() => { if (!over) a.play().catch(() => { if (!--left) fin(); }); }, i * 70);
      });
    });
  },
};

const zw = (w, py) => w.reading
  ? `<button class="zw" type="button" data-w="${esc(w.text)}" data-tip="${esc(w.reading)}|${esc(w.gloss)}">${py ? `<span class="bubble-py">${esc(w.reading)}</span>` : ""}<span class="${py ? "bubble-hz" : ""}">${esc(w.text)}</span></button>`
  : `<span class="${py ? "bubble-hz" : ""}">${esc(w.text)}</span>`;
const zhLine = ws => `<span class="zh-line" lang="zh">${ws.map(w => zw(w, true)).join("")}</span>`;
const reading = ws => ws.filter(w => w.reading).map(w => w.reading).join(" ");
const prose = parts => parts.map(p => typeof p === "string" ? esc(p) : zw(p)).join("").replace(/\*([^*]+)\*/g, "<em>$1</em>");

const Scene = {
  start(sc) {
    Sound.stop();
    const me = this.run = {}; // a newer run makes every await in the old one inert
    this.sc = sc; this.heard = []; this.hidden = [];
    $("stageTitle").textContent = sc.title;
    $("card").innerHTML = `<div class="scene-pic" role="img" aria-label="${esc(sc.picture.alt)}"${sc.picture.night ? ' data-theme="dark"' : ""}>${sc.picture.svg}</div>
      <div class="scene-side"><div class="card-head"><span class="kicker">Story</span><span id="pill"></span></div>
      <div class="scene-log" id="log" aria-live="polite"></div><div class="scene-turn" id="turn"></div></div>`;
    this.show(sc.picture.start); this.pill(false);
    this.play(sc.beats, me).then(() => me === this.run && this.end());
  },
  show(layers) { for (const g of document.querySelectorAll('.scene-pic g[class^="on-"]')) g.classList.toggle("show", layers.some(l => g.classList.contains("on-" + l))); },
  pill(turn) { $("pill").innerHTML = turn ? `<span class="pill turn-pick"><span class="dot"></span>Your turn</span>` : ""; },
  add(html) {
    const t = document.createElement("template"); t.innerHTML = html.trim();
    const el = t.content.firstElementChild; $("log").append(el); this.down(); return el;
  },
  down() { const l = $("log"); l.scrollTo({ top: l.scrollHeight, behavior: calm ? "auto" : "smooth" }); },
  async play(beats, me) {
    for (const b of beats) {
      if (me !== this.run) return;
      await this[b.beat](b, me);
      if (me !== this.run) return;
      if (b.next) await this.next(b.next);
    }
  },
  async narrate(b) { this.add(`<p>${prose(b.parts)}</p>`); await wait(calm ? 0 : 350); },
  async picture(b) { this.show(b.show); },
  async line(b) { await this.speak(b.who, b.text, b.words, b); },
  async speak(who, text, words, { as, hidden } = {}) {
    const c = this.sc.cast[who];
    const el = this.add(`<div class="bubble ${who === "you" ? "you" : "tutor"}"><button class="line-play" type="button" aria-label="Play this line">▶</button>
      <span class="bubble-body"><span class="bubble-who">${esc(as || c.name)}</span>${hidden ? `<span class="muted-line" data-hid>Just listen first</span>` : zhLine(words)}</span></div>`);
    const go = () => Sound.play(text, c.voices, el);
    el.querySelector(".line-play").onclick = go;
    this.heard.push([text, c.voices, el]);
    if (hidden) this.hidden.push(() => { el.querySelector("[data-hid]").outerHTML = zhLine(words); });
    await go();
  },
  mark(ok, text) { this.add(`<span class="pill mark ${ok ? "ok" : "warn"}">${ok ? "✓ " : ""}${esc(text)}</span>`); },
  keys(fn) { // one key handler at a time
    document.removeEventListener("keydown", this._k || (() => {}));
    this._k = fn && (e => { if (!e.metaKey && !e.ctrlKey && !e.altKey && !e.repeat && fn(e.key)) e.preventDefault(); });
    if (fn) document.addEventListener("keydown", this._k);
  },
  turn(html, isTurn = true) { $("turn").innerHTML = html; this.pill(isTurn); this.down(); },
  clear() { this.keys(null); $("turn").innerHTML = ""; this.pill(false); Sound.stop(); },
  next(label) {
    this.turn(`<button class="btn btn-cobalt" type="button">${esc(label)} →</button>`, false);
    return new Promise(r => {
      const go = () => { this.clear(); r(); };
      $("turn").firstElementChild.onclick = go;
      this.keys(k => k === "Enter" && (go(), true));
    });
  },
  async choice(b, me) {
    const one = b.options.length === 1 || b.options.some(o => (o.label || "").length > 24);
    this.turn(`<div class="pick-lead">${esc(b.prompt)}</div><div class="opt-grid${one ? " one" : ""}">${b.options.map((o, k) => `
      <button class="opt-btn" type="button"><span class="opt-body">${o.text ? `<span class="opt-top"><span class="opt-hz" lang="zh">${esc(o.text)}</span><span class="opt-py">${esc(reading(o.words))}</span></span>` : `<span class="opt-en">${esc(o.label)}</span>`}</span><span class="kbd">${k + 1}</span></button>`).join("")}</div>
      ${b.hint ? `<div class="muted-line">${esc(b.hint)}</div>` : ""}`);
    const k = await new Promise(r => {
      const btns = [...$("turn").querySelectorAll(".opt-btn")];
      btns.forEach((x, i) => x.onclick = () => r(i));
      this.keys(key => btns[+key - 1] ? (r(+key - 1), true) : key === "Enter" && btns.length === 1 && (r(0), true));
    });
    this.clear();
    this.hidden.splice(0).forEach(f => f());
    const o = b.options[k];
    if (o.text) await this.speak("you", o.text, o.words);
    else this.add(`<p class="muted-line picked">→ ${esc(o.label)}</p>`);
    const right = b.options.find(x => x.answer);
    if (right === o) this.mark(true, b.options.some(x => x.text) ? "That’s it" : "You heard it right");
    await this.play(o.then, me);
    // the consequence lands first, then the plain answer
    if (right && right !== o && me === this.run) this.mark(false, `It was: ${right.text || right.label}`);
  },
  async build(b, me) {
    let solo = true;
    for (let miss = 0; me === this.run;) {
      const said = await this.tiles(b);
      if (me !== this.run) return;
      if (said === b.answer) break;
      if (b.reactions[said]) { await this.speak("you", said + "。", b.said[said]); await this.play(b.reactions[said], me); }
      else await this.play(b.otherwise, me);
      if (++miss === 3) { solo = false; await this.play(b.rescue, me); break; }
    }
    if (me !== this.run) return;
    await this.speak("you", b.answer + "。", b.said[b.answer]);
    if (me === this.run) this.mark(true, solo ? "That’s it" : "There it is");
    await this.play(b.then, me);
  },
  tiles(b) {
    const tray = [], tile = (k, cls) => `<button class="word-tile ${cls}" type="button" data-k="${k}"><span class="wt-py">${esc(reading(b.tiles[k].words))}</span><span class="wt-hz" lang="zh">${esc(b.tiles[k].text)}</span></button>`;
    this.turn(`<div class="pick-lead">${esc(b.prompt)}</div><div class="answer-tray"></div><div class="word-bank"></div><button class="btn btn-cobalt" type="button">Say it →</button>`);
    const [, trayEl, bank, go] = $("turn").children;
    return new Promise(r => {
      const draw = () => {
        trayEl.innerHTML = tray.map(k => tile(k, "placed")).join("") || `<span class="tray-hint">Tap the tiles in order</span>`;
        bank.innerHTML = b.tiles.map((_, k) => tray.includes(k) ? "" : tile(k, "")).join("");
        go.disabled = !tray.length;
      };
      const add = k => { tray.push(k); Sound.play(b.tiles[k].text, ["female"]); draw(); };
      const say = () => { const s = tray.map(k => b.tiles[k].text).join(""); this.clear(); r(s); };
      trayEl.onclick = e => { const t = e.target.closest("[data-k]"); if (t) { tray.splice(tray.indexOf(+t.dataset.k), 1); draw(); } };
      bank.onclick = e => { const t = e.target.closest("[data-k]"); if (t) add(+t.dataset.k); };
      go.onclick = say;
      this.keys(key => {
        if (key === "Enter" && tray.length) return say(), true;
        if (key === "Backspace" && tray.length) return tray.pop(), draw(), true;
        if (b.tiles[+key - 1] && !tray.includes(+key - 1)) return add(+key - 1), true;
      });
      draw(); this.down();
    });
  },
  end() {
    const sc = this.sc, me = this.run, i = window.SCENES.indexOf(sc), nx = window.SCENES[i + 1];
    this.add(`<div class="coach-note scene-end"><div><h2>${esc(sc.end.title)}</h2>${sc.end.text ? `<p>${esc(sc.end.text)}</p>` : ""}
      <ul>${sc.new_words.map(w => `<li>${zw(w.words[0])}${esc(w.gloss)}</li>`).join("")}</ul></div></div>`);
    this.turn(`<div class="action-row"><button class="btn" id="replay" type="button">▶ Hear the conversation</button><button class="btn" id="again" type="button">Play again</button>
      ${nx ? `<button class="btn btn-cobalt btn-grow" id="nx" type="button">${esc(nx.title)} →</button>` : ""}</div>`, false);
    let on = false;
    $("replay").onclick = async e => {
      const b = e.currentTarget;
      if (on) { on = false; Sound.stop(); return; }
      const log = $("log");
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
    $("again").onclick = () => this.start(sc);
    if (nx) $("nx").onclick = () => location.hash = nx.id;
  },
};

// hover = meaning, click = sound (same as the app's speaking Cards)
const tip = document.createElement("div"); tip.className = "word-tip hidden"; tip.style.position = "fixed"; document.body.append(tip);
const tipFor = el => {
  if (!el) return tip.classList.add("hidden");
  const [py, g] = el.dataset.tip.split("|"), r = el.getBoundingClientRect();
  tip.innerHTML = `<span class="wt-w">${esc(py)}</span><span class="wt-g">${esc(g)}</span><span class="wt-h">Click to hear</span>`;
  tip.classList.remove("hidden");
  tip.style.transform = "none";
  tip.style.left = Math.max(8, Math.min(innerWidth - tip.offsetWidth - 8, r.left + r.width / 2 - tip.offsetWidth / 2)) + "px";
  tip.style.top = r.top - tip.offsetHeight - 6 + "px";
};
document.addEventListener("mouseover", e => tipFor(e.target.closest?.(".zw")));
document.addEventListener("focusin", e => tipFor(e.target.closest?.(".zw")));
document.addEventListener("scroll", () => tipFor(null), true);
document.addEventListener("click", e => { const w = e.target.closest(".zw"); if (w) Sound.play(w.dataset.w, ["female"]); });

$("themeBtn").onclick = () => { const d = document.documentElement.dataset; d.theme = d.theme === "dark" ? "light" : "dark"; $("themeBtn").textContent = d.theme === "dark" ? "☀" : "☾"; };
$("picker").innerHTML = window.SCENES.map(s => `<a class="btn btn-sm" href="#${s.id}">${esc(s.title)}</a>`).join("");
const open = () => {
  const sc = window.SCENES.find(s => "#" + s.id === location.hash) || window.SCENES[0];
  for (const a of $("picker").children) a.classList.toggle("btn-cobalt", a.hash === "#" + sc.id);
  Scene.start(sc);
};
addEventListener("hashchange", open);
open();
