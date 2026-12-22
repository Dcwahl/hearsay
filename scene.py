"""Scene Card: a short story told in beats, written by the Tutor around words the learner has met.

A scene is a round of its own: one deck holding one `scene` Card.

  {title, title_reading?, setting?, new_words: [{text, gloss}], names?: {hanzi: gloss},
   glosses?: {word: gloss}, readings?: {word: pinyin}, cast: {id: {name, voice}}, picture: {svg, alt, night?, start: [layer]},
   beats: [...], end: {title, text?}}

Beats:
  narrate  {text}                     English; {汉字} marks a woven-in Chinese word, *word* is emphasis
  line     {who, text, as?, hidden?}  a cast member (or "you") speaks; hidden text shows after the next choice
  choice   {prompt, options: [{text | label, answer?, then?}], hint?}   text = you say it, label = you do / decide it;
           answer: true marks the right one when there is one, and the learner is told how they did
  build    {prompt, tiles, answer, then?, reactions?: {sentence: beats}, otherwise: beats, rescue: beats}
  picture  {show: [layer]}            picture layers are <g class="on-NAME"> groups in the SVG
narrate and line also take `next`: a button label that pauses the story there.

`readings` overrides the automatic pinyin of a word.

Branches (then / reactions / otherwise / rescue) hold narrate, line and picture beats only, then
the story rejoins: consequences, not a tree. `validate()` reports every problem at once, like
deck.validate, and attaches readings and glosses to every Chinese word.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Callable

BEATS = ("narrate", "line", "choice", "build", "picture")
BRANCH_BEATS = ("narrate", "line", "picture")
MAX_BEATS = 60
MAX_NARRATE = 320
MAX_LINE = 24  # hanzi per spoken line
MAX_NEW_WORDS = 3
YOU = "you"

# cast voices (engine/tts.py maps them to TTS voices); female / male are the app's default pair
VOICES = {"cmn": ("female", "male", "female2", "male2", "male3", "child")}
WORD_VOICE = "main"  # a tapped word or tile: the learner's own voice setting

_HANZI = re.compile(r"[㐀-鿿豈-﫿]")
_LATIN_OR_DIGIT = re.compile(r"[A-Za-z0-9０-９]")
_WOVEN = re.compile(r"\{([^{}]*)\}")
_LAYER = re.compile(r'class="on-([a-z0-9-]+)"')


def _bare(text: str) -> str:
    return "".join(_HANZI.findall(text))


def _made_of(word: str, met: set[str]) -> bool:
    return not word or any(word.startswith(m) and _made_of(word[len(m):], met) for m in met if m)


def _tiling(text: str, tiles: list[str]) -> list[str] | None:
    """The tiles, each used once, that spell `text`; None if they can't."""
    if not text:
        return []
    for k, t in enumerate(tiles):
        if t and text.startswith(t):
            rest = _tiling(text[len(t):], tiles[:k] + tiles[k + 1:])
            if rest is not None:
                return [t, *rest]
    return None


def split_words(text: str, units: list[dict], gloss: dict[str, str], readings: dict[str, str],
                cuts: list[str] | None = None) -> list[dict]:
    """Longest-match words with their spoken reading; punctuation passes through. `cuts` (the tiles a
    sentence was built from) fixes the word boundaries: 很 + 好吃, not 很好 + 吃."""
    out, i, u = [], 0, 0
    while i < len(text):
        if not _HANZI.match(text[i]):
            out.append({"text": text[i]})
            i += 1
            continue
        n = len(cuts.pop(0)) if cuts else next((n for n in range(min(4, len(text) - i), 1, -1) if text[i:i + n] in gloss), 1)
        w = text[i:i + n]
        out.append({"text": w, "reading": readings.get(w) or " ".join(x.get("surface") or x["pinyin"] for x in units[u:u + n]),
                    "gloss": gloss.get(w, "")})
        i, u = i + n, u + n
    return out


def validate(raw: dict, lang: str, annotate: Callable[[str, str], dict], glossary: dict[str, str],
             known: set[str], check_svg: Callable) -> tuple[dict, list[dict], list[str]]:
    """(clean annotated scene, errors, warnings). `known` is every text in the learner's Lexicon."""
    errors: list[dict] = []
    warnings: list[str] = []

    def err(where, msg, text=None):
        errors.append({"field": where, "error": msg, **({"text": text} if text is not None else {})})

    def s(v):
        return v.strip() if isinstance(v, str) else ""

    out = {"type": "scene", "lang": lang, "title": s(raw.get("title"))}
    if not out["title"]:
        err("title", "a scene needs a title")
    new = [{"text": s(w.get("text")), "gloss": s(w.get("gloss"))} for w in raw.get("new_words") or [] if isinstance(w, dict)]
    names = {k: v for k, v in (raw.get("names") or {}).items()}
    # a stock compound must not swallow a word this scene is teaching (不是 would hide 不 and 是)
    glossary = {k: v for k, v in glossary.items() if not any(w["text"] and w["text"] in k and w["text"] != k for w in new)}
    gloss = {**glossary, **(raw.get("glosses") or {}), **{w["text"]: w["gloss"] for w in new}, **names}
    readings = raw.get("readings") or {}
    if len(new) > MAX_NEW_WORDS:
        warnings.append(f"{len(new)} new words: keep a scene to {MAX_NEW_WORDS} or fewer")

    cast = {}
    for cid, c in (raw.get("cast") or {}).items():
        if not isinstance(c, dict):
            err(f"cast.{cid}", "must be {name, voice}")
            continue
        voices = c.get("voice")
        voices = voices if isinstance(voices, list) else [voices]
        for v in voices:
            if v not in VOICES[lang]:
                err(f"cast.{cid}.voice", f"unknown voice; use one of {', '.join(VOICES[lang])}", v)
        cast[cid] = {"name": s(c.get("name")) or cid, "voices": voices}
        if _HANZI.search(cast[cid]["name"]):
            gloss.setdefault(cast[cid]["name"], "a name")
            names.setdefault(cast[cid]["name"], gloss[cast[cid]["name"]])
    cast.setdefault(YOU, {"name": "You", "voices": ["male"]})
    out["cast"] = cast

    pic = raw.get("picture") or {}
    svg, why = check_svg(pic.get("svg"))
    if why:
        err("picture.svg", why)
    layers = set(_LAYER.findall(svg or ""))
    used_layers: set[str] = set()

    def show(where, v):
        v = v if isinstance(v, list) else []
        for x in v:
            if x not in layers:
                err(where, f"no <g class=\"on-{x}\"> in the picture (it has: {', '.join(sorted(layers)) or 'none'})", x)
        used_layers.update(v)
        return v

    out["picture"] = {"svg": svg, "alt": s(pic.get("alt")), "night": bool(pic.get("night")),
                      "start": show("picture.start", pic.get("start"))}
    if not out["picture"]["alt"]:
        err("picture.alt", "describe the picture in one sentence")

    seen: Counter = Counter()

    def zh(where, text, count=True, cuts=None):
        text = s(text)
        if not _HANZI.search(text) or _LATIN_OR_DIGIT.search(text):
            err(where, "spoken text must be hanzi and punctuation only", text)
            return []
        if len(_bare(text)) > MAX_LINE:
            err(where, f"line too long (max {MAX_LINE} hanzi)", text)
        try:
            ws = split_words(text, annotate(lang, text)["units"], gloss, readings, cuts)
        except Exception as e:  # noqa: BLE001 - OOV etc: report it with the text
            err(where, f"can't annotate: {e}", text)
            return []
        for w in ws:
            if "reading" in w and not w["gloss"]:
                err(where, f"no gloss for {w['text']}: add it to glosses", text)
        if count:
            seen.update(w["text"] for w in ws if "reading" in w)
        return ws

    def narrate(where, text):
        text = s(text)
        if not text:
            err(where, "narrate needs text")
        if len(text) > MAX_NARRATE:
            err(where, f"{len(text)} chars (max {MAX_NARRATE}): split it into two beats", text)
        if _HANZI.search(_WOVEN.sub("", text)):
            err(where, "put Chinese inside {braces} so it can be tapped", text)
        parts, at = [], 0
        for m in _WOVEN.finditer(text):
            parts += [text[at:m.start()], *zh(where, m.group(1))]
            at = m.end()
        return [p for p in [*parts, text[at:]] if p]

    def beats(where, raws, branch=False):
        done = []
        if not isinstance(raws, list):
            err(where, "must be a list of beats")
            return done
        for i, b in enumerate(raws):
            at = f"{where}[{i}]"
            kind = b.get("beat") if isinstance(b, dict) else None
            if kind not in (BRANCH_BEATS if branch else BEATS):
                err(at, f"beat must be one of {', '.join(BRANCH_BEATS if branch else BEATS)}", str(kind))
                continue
            c = {"beat": kind}
            if kind == "narrate":
                c["parts"] = narrate(f"{at}.text", b.get("text"))
            elif kind == "line":
                if b.get("who") not in cast:
                    err(f"{at}.who", f"not in cast ({', '.join(cast)})", str(b.get("who")))
                c |= {"who": b.get("who"), "text": s(b.get("text")), "words": zh(f"{at}.text", b.get("text"))}
                if b.get("as"):
                    c["as"] = s(b["as"])
                if b.get("hidden"):
                    c["hidden"] = True
            elif kind == "picture":
                c["show"] = show(f"{at}.show", b.get("show"))
            elif kind == "choice":
                opts = b.get("options") or []
                if not 1 <= len(opts) <= 4:
                    err(f"{at}.options", "a choice needs 1-4 options")
                c |= {"prompt": s(b.get("prompt")) or "What do you say?", "hint": s(b.get("hint")), "options": []}
                for k, o in enumerate(opts):
                    w = f"{at}.options[{k}]"
                    if bool(o.get("text")) == bool(o.get("label")):
                        err(w, "give either text (hanzi you say) or label (English)")
                    x = {"then": beats(f"{w}.then", o.get("then") or [], True)}
                    x |= {"text": s(o["text"]), "words": zh(f"{w}.text", o["text"])} if o.get("text") else {"label": s(o.get("label"))}
                    if o.get("answer"):
                        x["answer"] = True
                    c["options"].append(x)
                if sum("answer" in o for o in c["options"]) > 1 or (len(opts) == 1 and "answer" in c["options"][0]):
                    err(at, "mark exactly one of several options as the answer, or none")
                if len(opts) > 1 and any(not o["then"] for o in c["options"]):
                    warnings.append(f"{at}: an option has no reaction; every choice should change something")
            elif kind == "build":
                tiles = [s(t) for t in b.get("tiles") or []]
                c |= {"prompt": s(b.get("prompt")), "tiles": [{"text": t, "words": zh(f"{at}.tiles", t, False)} for t in tiles],
                      "answer": s(b.get("answer"))}
                for k in ("then", "otherwise", "rescue"):
                    c[k] = beats(f"{at}.{k}", b.get(k) or [], True)
                if not c["otherwise"] or not c["rescue"]:
                    err(at, "build needs otherwise (any other answer) and rescue (after 3 tries)")
                c["reactions"] = {k: beats(f"{at}.reactions.{k}", v, True) for k, v in (b.get("reactions") or {}).items()}
                for t in (c["answer"], *c["reactions"]):
                    if not _tiling(t, tiles):
                        err(at, "can't be built from these tiles", t)
                c["said"] = {t: zh(at, t + "。", cuts=_tiling(t, tiles)) for t in (c["answer"], *c["reactions"]) if t}
            if b.get("next"):
                c["next"] = s(b["next"])
            done.append(c)
        return done

    out["beats"] = beats("beats", raw.get("beats"))
    if len(out["beats"]) > MAX_BEATS:
        err("beats", f"{len(out['beats'])} beats (max {MAX_BEATS})")
    end = raw.get("end") or {}
    out["end"] = {"title": s(end.get("title")) or "The end", "text": s(end.get("text"))}

    kinds = [b["beat"] for b in out["beats"]]
    heard = asked = False  # is a hidden line followed by a question with a right answer?
    for b in out["beats"]:
        heard = heard or bool(b.get("hidden"))
        if b["beat"] == "choice":
            asked = asked or (heard and any("answer" in o for o in b["options"]))
            heard = False
    if not asked:
        warnings.append("no listening moment: add a hidden line, then a choice with one option marked answer")
    if "build" not in kinds:
        warnings.append("no build beat: let the learner make one sentence themselves")

    pool = [_bare(k) for k in known]
    # a phrase made only of met words is met: 不 + 要 = 不要
    met = {_bare(k) for k in known} | {w["text"] for w in new} | set(names) | {"我", "你"}
    for w in new:
        if not seen[w["text"]]:
            err("new_words", "never appears in the story", w["text"])
        elif seen[w["text"]] < 3:
            warnings.append(f"new word {w['text']} appears only {seen[w['text']]}x; aim for 3 or more")
        w["words"] = zh("new_words", w["text"], False)
    out["new_words"] = new
    stray = sorted(w for w in seen if w not in {x["text"] for x in new} and w not in names and not any(w in k for k in pool) and not _made_of(w, met))
    if stray:
        err("beats", "the learner hasn't met these: say it with known words, or make one of them a new word", "、".join(stray))
    if layers - used_layers:
        warnings.append("picture layers never shown: " + ", ".join(sorted(layers - used_layers)))
    return out, errors, warnings


def load(path: Path) -> dict:
    """A scene file; `"svg": "@picture.svg"` pulls in the picture next to it."""
    raw = json.loads(Path(path).read_text())
    pic = raw.get("picture")
    if isinstance(pic, dict) and str(pic.get("svg", "")).startswith("@"):
        pic["svg"] = (Path(path).parent / pic["svg"][1:]).read_text().strip()
    return raw


def clips(sc: dict) -> list[tuple[str, str]]:
    """(text, voice) for everything the scene can play, in story order: the spoken lines first, then
    each word on its own (WORD_VOICE)."""
    lines: list[tuple[str, str]] = []
    words: list[tuple[str, str]] = []
    you = sc["cast"][YOU]["voices"][0]

    def tap(ws):
        words.extend((w["text"], WORD_VOICE) for w in ws if "reading" in w)

    def walk(bs):
        for b in bs:
            if b["beat"] == "narrate":
                tap([p for p in b["parts"] if isinstance(p, dict)])
            elif b["beat"] == "line":
                lines.extend((b["text"], v) for v in sc["cast"][b["who"]]["voices"])
                tap(b["words"])
            elif b["beat"] == "choice":
                for o in b["options"]:
                    if "text" in o:
                        lines.append((o["text"], you))
                        tap(o["words"])
                    walk(o["then"])
            elif b["beat"] == "build":
                lines.extend((t["text"], WORD_VOICE) for t in b["tiles"])
                lines.extend((t + "。", you) for t in b["said"])
                for ws in b["said"].values():
                    tap(ws)
                for k in ("then", "otherwise", "rescue"):
                    walk(b[k])
                for r in b["reactions"].values():
                    walk(r)
    walk(sc["beats"])
    words.extend((w["text"], WORD_VOICE) for w in sc["new_words"])
    return list(dict.fromkeys(lines + words))
