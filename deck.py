"""v2 lesson decks: schema validation, annotation, TTS pre-warm lists and compact telemetry.

A deck is {lang, title, style_tag, coach_intro, quick_replies, cards: [...]} where every
card is one of CARD_TYPES (see SPEC_V2.md §3). `validate()` returns a cleaned, annotated
copy (Mandarin ruby pinyin / surface tones / IPA attached to every target-language
string) or raises DeckError with one entry per problem, each naming the card index,
the field and the offending text, so an LLM can fix everything in one retry.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Callable

import scene

CARD_TYPES = ("teach", "listen_pick", "chunk_build", "shadow", "speak_from_cue", "minimal_pair", "custom_widget",
              "input_choice", "explain", "scene")
LANGS = ("cmn", "pt-br")
MAX_CARDS = 20
MAX_TEXT = 200  # chars per target-language string
MAX_WIDGET_BYTES = 200_000
DEFAULT_QUICK_REPLIES = ["Good pace — continue", "More speaking", "Drill what I missed", "Make it harder"]
SCENE_QUICK_REPLIES = ["Another story", "Practice those words", "Something harder"]
DEFAULT_PASS = {"shadow": 78, "speak_from_cue": 75}
EXPLAIN_MAX_BODY = 1600  # chars over all sections: a mini-lesson, not a textbook chapter
EXPLAIN_MAX_EXAMPLES = 6

_HANZI = re.compile(r"[㐀-鿿豈-﫿]")
_LATIN_OR_DIGIT = re.compile(r"[A-Za-z0-9０-９]+")
_DIGIT = re.compile(r"[0-9０-９]")
_ID = re.compile(r"[^a-zA-Z0-9_-]+")

# Minimal pairs that do not separate reliably even on native TTS (README "Known limitations",
# re-measured for v2). Pushing them is allowed but the coach gets a warning.
WEAK_PAIRS = {
    frozenset(("filho", "filo")): "the model hears native lh [ʎ] as l",
    frozenset(("avô", "avó")): "isolated o/ɔ merge without context",
    frozenset(("sê", "sé")): "isolated e/ɛ merge without context",
    frozenset(("麻", "马")): "isolated T2 vs T3 is unreliable",
    frozenset(("女", "努")): "native female ü is heard as i/u",
    frozenset(("帮", "班")): "native female -ng/-n is unreliable",
    frozenset(("西", "诗")): "native takes are mostly 'ambiguous' (margin < 1)",
    frozenset(("早", "找")): "native female z is often 'ambiguous'",
    frozenset(("mão", "mau")): "native female mão is heard as mau",
    frozenset(("tia", "dia")): "native female takes are 'ambiguous'",
    frozenset(("caro", "carro")): "native male caro is 'ambiguous'",
}


class DeckError(ValueError):
    def __init__(self, errors: list[dict]):
        super().__init__(f"{len(errors)} problem(s) in deck")
        self.errors = errors


def joiner(lang: str) -> str:
    return "" if lang == "cmn" else " "


def other_voice(v: str) -> str:
    return "male" if v == "female" else "female"


def validate(deck: dict, annotate: Callable[[str, str], dict],
             check_scene: Callable[[dict, str], tuple[dict, list[dict], list[str]]] | None = None) -> tuple[dict, list[str]]:
    """Return (clean annotated deck, warnings). `annotate(lang, text)` must raise on text the
    acoustic model cannot score (OOV, no words) and return {"ipa", "units"?}. `check_scene(card, lang)`
    is scene.validate bound to the learner's vocabulary."""
    errors: list[dict] = []
    warnings: list[str] = []

    def err(i, ctype, field, msg, text=None):
        e = {"card_index": i, "card_type": ctype, "field": field, "error": msg}
        if text is not None:
            e["text"] = text
        errors.append(e)

    if not isinstance(deck, dict):
        raise DeckError([{"card_index": None, "field": "deck", "error": "deck must be a JSON object"}])
    lang = deck.get("lang")
    if lang not in LANGS:
        err(None, None, "lang", f"lang must be one of {LANGS}", lang)
    cards = deck.get("cards")
    if not isinstance(cards, list) or not cards:
        err(None, None, "cards", "cards must be a non-empty list")
        cards = []
    elif len(cards) > MAX_CARDS:
        err(None, None, "cards", f"at most {MAX_CARDS} cards per deck (got {len(cards)})")
    title = _s(deck.get("title")) or "Coach deck"
    qr = deck.get("quick_replies")
    if qr is None:
        qr = SCENE_QUICK_REPLIES if any(isinstance(c, dict) and c.get("type") == "scene" for c in cards) else DEFAULT_QUICK_REPLIES
    if not isinstance(qr, list) or not all(isinstance(q, str) and q.strip() for q in qr):
        err(None, None, "quick_replies", "quick_replies must be a list of short strings")
        qr = DEFAULT_QUICK_REPLIES
    if errors and lang not in LANGS:
        raise DeckError(errors)

    def tl(i, ctype, field, text, required=True):
        """Validate + annotate one target-language string; returns annotation or None."""
        if text is None or (isinstance(text, str) and not text.strip()):
            if required:
                err(i, ctype, field, "missing or empty target-language text", text)
            return None
        if not isinstance(text, str):
            err(i, ctype, field, "must be a string", text)
            return None
        text = text.strip()
        if len(text) > MAX_TEXT:
            err(i, ctype, field, f"too long ({len(text)} chars, max {MAX_TEXT}): keep spoken lines short", text)
            return None
        if lang == "cmn":
            bad = _LATIN_OR_DIGIT.findall(text)
            if bad:
                err(i, ctype, field, f"cmn text must be hanzi + punctuation only (found {bad!r}; write numbers in hanzi, "
                    "no pinyin or English)", text)
                return None
        elif _DIGIT.search(text):
            err(i, ctype, field, "write numbers as words (digits are not scored)", text)
            return None
        try:
            ann = annotate(lang, text)
        except Exception as e:  # noqa: BLE001 - OOV / no words / phonemizer failure
            err(i, ctype, field, f"cannot score this text: {e}", text)
            return None
        if not ann.get("ipa"):
            err(i, ctype, field, "no scorable sounds in this text", text)
            return None
        return ann

    out_cards = []
    for i, raw in enumerate(cards):
        if not isinstance(raw, dict):
            err(i, None, "card", "card must be an object")
            continue
        ctype = raw.get("type")
        if ctype not in CARD_TYPES:
            err(i, ctype, "type", f"type must be one of {CARD_TYPES}", ctype)
            continue
        c = dict(raw)
        c["id"] = _s(raw.get("id")) or f"c{i + 1}"
        if raw.get("coaching_note") is not None and not isinstance(raw.get("coaching_note"), str):
            err(i, ctype, "coaching_note", "must be a string")
        n0 = len(errors)

        if ctype == "teach":
            items = raw.get("items")
            if not isinstance(items, list) or not 1 <= len(items) <= 4:
                err(i, ctype, "items", "teach needs 1-4 items ({speaker?, text, gloss?, literal?})")
                items = []
            clean = []
            for k, it in enumerate(items):
                if isinstance(it, str):
                    it = {"text": it}
                if not isinstance(it, dict):
                    err(i, ctype, f"items[{k}]", "item must be an object")
                    continue
                it = dict(it)
                it["ann"] = tl(i, ctype, f"items[{k}].text", it.get("text"))
                it["text"] = _s(it.get("text"))
                clean.append(it)
            c["items"] = clean
            speakers = []
            for it in clean:  # first speaker gets the learner's chosen voice, the second the other one
                sp = _s(it.get("speaker"))
                if sp and sp not in speakers:
                    speakers.append(sp)
            for it in clean:
                sp = _s(it.get("speaker"))
                it["voice_role"] = "partner" if sp and speakers.index(sp) % 2 == 1 else "main"

        elif ctype == "listen_pick":
            c["ann"] = tl(i, ctype, "audio_text", raw.get("audio_text"))
            c["audio_text"] = _s(raw.get("audio_text"))
            ch = raw.get("choices")
            if not isinstance(ch, list) or not 2 <= len(ch) <= 4:
                err(i, ctype, "choices", "listen_pick needs 2-4 choices ({label, sublabel?, speak_text?})")
                ch = []
            choices = []
            for k, x in enumerate(ch):
                x = {"label": x} if isinstance(x, str) else (dict(x) if isinstance(x, dict) else {})
                lbl = _s(x.get("label"))
                if not lbl:
                    err(i, ctype, f"choices[{k}].label", "choice needs a non-empty label")
                else:
                    x["label"] = lbl
                    x["ann"] = _label_ann(lang, lbl, annotate)
                st = x.get("speak_text")
                if st is not None:
                    st_ann = tl(i, ctype, f"choices[{k}].speak_text", st, required=False)
                    x["speak_text"] = _s(st) if st_ann else None
                elif x.get("ann") and x["ann"].get("units"):
                    x["speak_text"] = lbl
                else:
                    x["speak_text"] = None
                choices.append(x)
            c["choices"] = choices
            ai = raw.get("answer_index")
            if ai is None:
                ai = next((k for k, x in enumerate(choices)
                           if _s(x.get("label")) == c["audio_text"] or x.get("speak_text") == c["audio_text"]), None)
            if not isinstance(ai, int) or isinstance(ai, bool) or not 0 <= ai < len(choices):
                err(i, ctype, "answer_index", f"answer_index must be an integer 0..{max(0, len(choices) - 1)}", ai)
            elif not choices[ai].get("speak_text") and c["audio_text"]:
                choices[ai]["speak_text"] = c["audio_text"]
            c["answer_index"] = ai
            c["slow_allowed"] = bool(raw.get("slow_allowed", True))
            c["prompt"] = _s(raw.get("prompt")) or "Which did you hear?"

        elif ctype == "chunk_build":
            tc = raw.get("target_chunks")
            ds = raw.get("distractors") or []
            if not isinstance(tc, list) or not tc or not all(isinstance(x, str) and x.strip() for x in tc):
                err(i, ctype, "target_chunks", "target_chunks must be a non-empty list of strings")
                tc = []
            if not isinstance(ds, list) or not all(isinstance(x, str) and x.strip() for x in ds):
                err(i, ctype, "distractors", "distractors must be a list of strings")
                ds = []
            tc, ds = [x.strip() for x in tc], [x.strip() for x in ds]
            if len(tc) + len(ds) > 9:
                err(i, ctype, "target_chunks", f"at most 9 chunks in the bank incl. distractors (keys 1-9), got {len(tc) + len(ds)}")
            dup = sorted(set(ds) & set(tc))
            if dup:
                err(i, ctype, "distractors", f"distractor identical to a target chunk: {dup}")
            if not _s(raw.get("cue")):
                err(i, ctype, "cue", "chunk_build needs a cue (the meaning to assemble, usually English)")
            c["target_chunks"], c["distractors"] = tc, ds
            c["sentence"] = joiner(lang).join(tc)
            c["audio_prompt"] = bool(raw.get("audio_prompt", False))
            if tc:
                ann = tl(i, ctype, "target_chunks", c["sentence"])
                if ann is None:  # point at the offending chunk(s)
                    for k, x in enumerate(tc):
                        tl(i, ctype, f"target_chunks[{k}]", x)
                c["ann"] = ann
                c["chunk_ann"] = _chunk_units(lang, tc, ds, ann, annotate)

        elif ctype == "shadow":
            c["ann"] = tl(i, ctype, "text", raw.get("text"))
            c["text"] = _s(raw.get("text"))
            c["pass_score"] = _score(raw.get("pass_score"), DEFAULT_PASS["shadow"], i, ctype, err)
            c["focus"] = _focus(raw.get("focus"), c["ann"], lang, annotate, lambda f, m, t=None: err(i, ctype, f, m, t))
            if isinstance(raw.get("word_glosses"), dict):
                c["word_glosses"] = {str(k).strip(): _s(v)[:80] for k, v in raw["word_glosses"].items() if _s(v)}

        elif ctype == "speak_from_cue":
            c["ann"] = tl(i, ctype, "target_text", raw.get("target_text"))
            c["target_text"] = _s(raw.get("target_text"))
            if not _s(raw.get("cue")):
                err(i, ctype, "cue", "speak_from_cue needs a cue (what to say, in the learner's language)")
            pl = raw.get("partner_line")
            if pl is not None:
                pl = {"text": pl} if isinstance(pl, str) else (dict(pl) if isinstance(pl, dict) else None)
                if pl is None:
                    err(i, ctype, "partner_line", "partner_line must be {text, gloss?, speaker?}")
                else:
                    pl["ann"] = tl(i, ctype, "partner_line.text", pl.get("text"))
                    pl["text"] = _s(pl.get("text"))
            c["partner_line"] = pl
            c["pass_score"] = _score(raw.get("pass_score"), DEFAULT_PASS["speak_from_cue"], i, ctype, err)
            c["focus"] = _focus(raw.get("focus"), c["ann"], lang, annotate, lambda f, m, t=None: err(i, ctype, f, m, t))
            if isinstance(raw.get("word_glosses"), dict):
                c["word_glosses"] = {str(k).strip(): _s(v)[:80] for k, v in raw["word_glosses"].items() if _s(v)}

        elif ctype == "minimal_pair":
            a, b = _s(raw.get("word_a")), _s(raw.get("word_b"))
            c["ann_a"] = tl(i, ctype, "word_a", raw.get("word_a"))
            c["ann_b"] = tl(i, ctype, "word_b", raw.get("word_b"))
            c["word_a"], c["word_b"] = a, b
            if a and a == b:
                err(i, ctype, "word_b", "word_a and word_b must differ", b)
            tgt = raw.get("target", "random")
            if tgt not in ("a", "b", "random"):
                err(i, ctype, "target", "target must be 'a', 'b' or 'random'", tgt)
            c["target"] = tgt
            reps = raw.get("reps", 2)
            if not isinstance(reps, int) or isinstance(reps, bool) or not 1 <= reps <= 5:
                err(i, ctype, "reps", "reps must be an integer 1-5", reps)
                reps = 2
            c["reps"] = reps
            weak = WEAK_PAIRS.get(frozenset((a, b)))
            if weak:
                warnings.append(f"card {i} ({a}/{b}): unreliable pair on native TTS — {weak}; the learner may fail "
                                "through no fault of their own")

        elif ctype == "custom_widget":
            html = raw.get("html")
            if not isinstance(html, str) or not html.strip():
                err(i, ctype, "html", "custom_widget needs non-empty html")
            elif len(html.encode()) > MAX_WIDGET_BYTES:
                err(i, ctype, "html", f"html too large ({len(html.encode())} bytes, max {MAX_WIDGET_BYTES})")
            h = raw.get("height", 420)
            if not isinstance(h, int) or isinstance(h, bool) or not 120 <= h <= 1400:
                err(i, ctype, "height", "height must be an integer 120-1400 (px)", h)
                h = 420
            c["height"] = h

        elif ctype == "input_choice":
            _input_choice(c, raw, lang, i, ctype, err, tl, annotate)

        elif ctype == "explain":
            _explain(c, raw, lang, i, ctype, err, tl)

        elif ctype == "scene":
            if len(cards) != 1:
                err(i, ctype, "cards", "a scene is a round of its own: push it as the only card")
            if lang != "cmn":
                err(i, ctype, "lang", "scenes are cmn only for now", lang)
            elif check_scene is None:
                err(i, ctype, "type", "scenes can't be checked here")
            else:
                try:
                    sc, problems, notes = check_scene(raw, lang)
                except Exception as e:  # noqa: BLE001 - a wrongly shaped scene (list for object etc.)
                    sc, problems, notes = {}, [{"field": "scene", "error": f"malformed scene: {type(e).__name__}: {e}"}], []
                for p in problems:
                    err(i, ctype, p["field"], p["error"], p.get("text"))
                warnings += [f"card {i}: {w}" for w in notes]
                c = {**sc, "id": c["id"]}

        if len(errors) == n0:
            c["type"] = ctype
            out_cards.append(c)

    if errors:
        raise DeckError(errors)
    _backfill_listen_pick_speak_text(out_cards)
    clean = {
        "id": _ID.sub("-", _s(deck.get("id")))[:64].strip("-") or None,
        "lang": lang, "title": title[:120],
        "style_tag": (_s(deck.get("style_tag")) or "mixed")[:40],
        "coach_intro": _s(deck.get("coach_intro")),
        "quick_replies": [q.strip()[:60] for q in qr][:6],
        "cards": out_cards,
    }
    return clean, warnings


def _norm_reading(s: str) -> str:
    return re.sub(r"[\s·•]+", "", unicodedata.normalize("NFC", s or "")).lower()


def _ann_reading(ann: dict | None) -> str:
    units = (ann or {}).get("units") or []
    return _norm_reading(" ".join((u.get("surface") or u.get("pinyin") or "") for u in units))


def _backfill_listen_pick_speak_text(cards: list[dict]) -> None:
    """When a listen_pick choice uses pinyin labels (e.g. 'tāng' / 'táng') without explicit
    speak_text, match against annotated target-language items elsewhere in the same deck."""
    by_py: dict[str, str] = {}
    def rec(text, ann):
        py = _ann_reading(ann)
        if text and py and py not in by_py:
            by_py[py] = text
    for c in cards:
        t = c.get("type")
        if t == "listen_pick":
            rec(c.get("audio_text"), c.get("ann"))
        elif t == "teach":
            for it in c.get("items") or []:
                rec(it.get("text"), it.get("ann"))
        elif t == "explain":
            for ex in c.get("examples") or []:
                rec(ex.get("text"), ex.get("ann"))
        elif t == "shadow":
            rec(c.get("text"), c.get("ann"))
        elif t == "speak_from_cue":
            rec(c.get("target_text"), c.get("ann"))
        elif t == "minimal_pair":
            rec(c.get("word_a"), c.get("ann_a"))
            rec(c.get("word_b"), c.get("ann_b"))
    if not by_py:
        return
    for c in cards:
        if c.get("type") != "listen_pick":
            continue
        for x in c.get("choices") or []:
            if not x.get("speak_text"):
                hit = by_py.get(_norm_reading(x.get("label")))
                if hit:
                    x["speak_text"] = hit


def _label_ann(lang, label, annotate):
    """Best-effort ruby for a listen_pick choice label written in the target script (cmn only):
    labels may be English ("greeting"), so a label that can't be annotated just has no reading."""
    if lang != "cmn" or not _HANZI.search(label) or _LATIN_OR_DIGIT.search(label):
        return None
    try:
        return {"units": annotate(lang, label).get("units")}
    except Exception:  # noqa: BLE001 - never scored, purely visual
        return None


def _input_choice(c, raw, lang, i, ctype, err, tl, annotate):
    """input_choice: a text field, 2-4 selectable choice cards, or both (onboarding / personalisation).
    Choice `text` is display text (any script); `speak_text` is target-language audio, validated and
    pre-warmed like a teach line; a hanzi-only cmn choice without one is spoken as its own text. `reading`
    defaults to the choice text's own pinyin. Completing the card reports {input_value?, selected_id?, selected_text?}."""
    c["prompt"] = _s(raw.get("prompt")) or "Your answer"
    c["submit_label"] = (_s(raw.get("submit_label")) or "Continue →")[:60]
    inp = raw.get("input")
    if inp is True:
        inp = {}
    if inp is not None and not isinstance(inp, dict):
        err(i, ctype, "input", "input must be an object {placeholder?, default?, label?}", inp)
        inp = None
    if inp is not None:
        inp = {k: _s(inp.get(k))[:120] for k in ("placeholder", "default", "label")}
    c["input"] = inp
    ch = raw.get("choices")
    choices = []
    if ch is not None:
        if not isinstance(ch, list) or not 2 <= len(ch) <= 4:
            err(i, ctype, "choices", "input_choice choices must be a list of 2-4 {id?, text, reading?, description?, "
                "speak_text?}")
            ch = []
        ids = set()
        for k, x in enumerate(ch):
            x = {"text": x} if isinstance(x, str) else (dict(x) if isinstance(x, dict) else None)
            if x is None:
                err(i, ctype, f"choices[{k}]", "choice must be an object")
                continue
            x["text"] = _s(x.get("text"))
            if not x["text"]:
                err(i, ctype, f"choices[{k}].text", "choice needs non-empty text")
            x["id"] = _ID.sub("-", _s(x.get("id")))[:40].strip("-") or f"c{k + 1}"
            if x["id"] in ids:
                err(i, ctype, f"choices[{k}].id", "choice ids must be unique", x["id"])
            ids.add(x["id"])
            for f in ("reading", "description"):
                if x.get(f) is not None and not isinstance(x.get(f), str):
                    err(i, ctype, f"choices[{k}].{f}", "must be a string")
                x[f] = _s(x.get(f))[:160]
            own = _label_ann(lang, x["text"], annotate) if x["text"] else None   # the choice text's own pinyin
            st = x.get("speak_text")
            if st is not None:
                x["ann"] = tl(i, ctype, f"choices[{k}].speak_text", st, required=False)
                x["speak_text"] = _s(st) or None
            elif own and own.get("units"):
                x["speak_text"], x["ann"] = x["text"], own
            else:
                x["speak_text"], x["ann"] = None, None
            if not x["reading"] and own and own.get("units"):
                x["reading"] = " ".join(u.get("surface") or u.get("pinyin") for u in own["units"])
            choices.append(x)
    c["choices"] = choices
    if inp is None and not choices:
        err(i, ctype, "input", "input_choice needs an input, choices, or both")


_SLUG = re.compile(r"[^a-z0-9]+")


def concept_slug(lang: str, title: str) -> str:
    """'The 4 Mandarin Tones' -> 'cmn-the-4-mandarin-tones' (ASCII only; a title with no ASCII
    letters still gets a stable id from its code points)."""
    base = _SLUG.sub("-", unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()).strip("-")
    if not base:
        base = "-".join(f"{ord(ch):x}" for ch in title if not ch.isspace())[:48]
    return f"{lang}-{base}"[:64].strip("-")


def strip_md(text: str) -> str:
    return re.sub(r"\*\*(.+?)\*\*|\*(.+?)\*", lambda m: m.group(1) or m.group(2), text)


def _first_sentence(text: str) -> str:
    t = strip_md(text).strip()
    m = re.match(r"(.+?(?:[.!?](?=\s|$)|[。！？]))", t, re.S)
    return (m.group(1) if m else t)[:220]


def _explain(c, raw, lang, i, ctype, err, tl):
    """explain: a short concept mini-lesson (tones, sandhi, a grammar pattern) with tappable audio
    examples. Saved to the learner's Notes (learner_concepts) when the card is finished.
    Section text is plain text with **bold** / *italic*; the browser escapes everything else."""
    title = raw.get("title")
    if not isinstance(title, str) or not title.strip():
        err(i, ctype, "title", "explain needs a non-empty title")
        title = ""
    elif len(title.strip()) > 120:
        err(i, ctype, "title", f"title too long ({len(title.strip())} chars, max 120)", title)
    c["title"] = _s(title)[:120]
    cid = raw.get("concept_id")
    if cid is not None and not isinstance(cid, str):
        err(i, ctype, "concept_id", "concept_id must be a slug string like 'cmn-4-tones'", cid)
        cid = None
    cid = _SLUG.sub("-", _s(cid).lower()).strip("-")[:64]
    c["concept_id"] = cid or (concept_slug(lang, c["title"]) if c["title"] else "")
    secs = raw.get("sections")
    if not isinstance(secs, list) or not 1 <= len(secs) <= 4:
        err(i, ctype, "sections", "explain needs 1-4 sections ({heading?, text})")
        secs = []
    sections, body = [], 0
    for k, x in enumerate(secs):
        x = {"text": x} if isinstance(x, str) else (dict(x) if isinstance(x, dict) else None)
        if x is None or not _s(x.get("text")):
            err(i, ctype, f"sections[{k}].text", "each section needs non-empty text")
            continue
        if x.get("heading") is not None and not isinstance(x.get("heading"), str):
            err(i, ctype, f"sections[{k}].heading", "heading must be a string")
        sec = {"heading": _s(x.get("heading"))[:120], "text": _s(x.get("text"))}
        body += len(sec["heading"]) + len(sec["text"])
        sections.append(sec)
    if body > EXPLAIN_MAX_BODY:
        err(i, ctype, "sections", f"too much text ({body} chars, max {EXPLAIN_MAX_BODY}): keep it to a 30-second read "
            "and split bigger topics over several rounds")
    c["sections"] = sections
    summ = raw.get("summary")
    if summ is not None and not isinstance(summ, str):
        err(i, ctype, "summary", "summary must be a one-sentence string")
        summ = None
    elif summ and len(summ.strip()) > 220:
        err(i, ctype, "summary", f"summary too long ({len(summ.strip())} chars, max 220): one sentence", summ)
    c["summary"] = _s(summ)[:220] or (_first_sentence(sections[0]["text"]) if sections else "")
    exs = raw.get("examples") or []
    if not isinstance(exs, list) or len(exs) > EXPLAIN_MAX_EXAMPLES:
        err(i, ctype, "examples", f"examples must be a list of 0-{EXPLAIN_MAX_EXAMPLES} {{text, gloss?, tag?}}")
        exs = []
    examples = []
    for k, x in enumerate(exs):
        x = {"text": x} if isinstance(x, str) else (dict(x) if isinstance(x, dict) else None)
        if x is None:
            err(i, ctype, f"examples[{k}]", "example must be an object {text, gloss?, tag?}")
            continue
        for f in ("gloss", "tag"):
            if x.get(f) is not None and not isinstance(x.get(f), str):
                err(i, ctype, f"examples[{k}].{f}", "must be a string")
        ex = {"text": _s(x.get("text")), "gloss": _s(x.get("gloss"))[:80], "tag": _s(x.get("tag"))[:24]}
        ex["ann"] = tl(i, ctype, f"examples[{k}].text", x.get("text"))
        examples.append(ex)
    c["examples"] = examples
    cta = raw.get("cta_label")
    if cta is not None and not isinstance(cta, str):
        err(i, ctype, "cta_label", "cta_label must be a string")
    c["cta_label"] = (_s(cta) or "Got it →")[:60]


def _norm_word(w: str) -> str:
    w = unicodedata.normalize("NFC", w).lower()
    return "".join(ch for ch in w if ch.isalnum() or ch == "-")


def _focus(raw, ann, lang, annotate, err):
    """`focus`: a word (pt-br) or one or more characters (cmn) of the spoken text that must be
    right for the card to pass. Returns {text, units: [unit indices], gate} or None."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if not isinstance(raw, str):
        err("focus", "focus must be a string: one word / characters from the text", raw)
        return None
    if ann is None:
        return None  # the text itself was rejected; that error is already reported
    raw = raw.strip()
    try:
        want = [_norm_word(w["text"]) for w in annotate(lang, raw).get("words", [])]
    except Exception as e:  # noqa: BLE001
        err("focus", f"cannot score the focus text: {e}", raw)
        return None
    words = ann.get("words") or []
    have = [_norm_word(w["text"]) for w in words]
    hits = [k for k in range(len(have) - len(want) + 1) if want and have[k:k + len(want)] == want]
    if not hits:
        err("focus", "focus must appear in the spoken text exactly (a whole word for pt-br, characters for cmn)", raw)
        return None
    units = sorted({words[k + j]["i"] for k in hits for j in range(len(want))})
    return {"text": raw, "units": units, "gate": True}


def focus_eval(res: dict, focus: dict | None) -> dict | None:
    """Did this take get the card's focus sound right? A focus unit fails on any phone flagged
    'err' (GOP < -2.5) or, for Mandarin, a clear tone miss. Same rule for learner and native audio."""
    if not focus or not res.get("phones"):
        return None
    problems, seen = [], 0
    for u in res.get("units", []):
        if u["i"] not in focus["units"]:
            continue
        seen += 1
        for k in u.get("phones", []):
            p = res["phones"][k]
            if p["flag"] == "err":
                problems.append(f"{u['text']}: {p['phone']}→{p['best_alt']}")
        te = u.get("tone_eval") or {}
        if te.get("status") == "ok" and 5 not in u.get("tones_ok", [5]) and te.get("grade") == "miss":
            problems.append(f"{u['text']}: T{'/'.join(map(str, u['tones_ok']))}→T{te.get('detected_tone')}")
    if not seen:
        return None
    return {"text": focus["text"], "ok": not problems, "gate": bool(focus.get("gate", True)), "problems": problems}


def focus_cards(deck: dict) -> list[tuple[int, str]]:
    """(card index, spoken text) for every card with a focus."""
    return [(i, c["text"] if c["type"] == "shadow" else c["target_text"])
            for i, c in enumerate(deck["cards"]) if c.get("focus")]


def _chunk_units(lang, chunks, distractors, ann, annotate):
    """Per-chunk ruby for Mandarin, sliced from the *sentence* annotation so tone sandhi is
    right in context (一杯 -> yì bēi). Distractors are annotated on their own, best-effort."""
    if lang != "cmn":
        return None
    out = {"target": None, "distractors": []}
    units = (ann or {}).get("units") or []
    counts = [len(_HANZI.findall(x)) for x in chunks]
    if units and sum(counts) == len(units):
        k, tgt = 0, []
        for n in counts:
            tgt.append(units[k:k + n])
            k += n
        out["target"] = tgt
    for d in distractors:
        try:
            out["distractors"].append(annotate(lang, d).get("units"))
        except Exception:  # noqa: BLE001 - distractors are never scored
            out["distractors"].append(None)
    return out


def tts_texts(deck: dict) -> list[tuple[str, str, bool]]:
    """(text, voice_role, slow) for every line the browser will play, in card order. voice_role is
    "main", "partner" or, in a scene, a cast voice."""
    out = []
    for c in deck["cards"]:
        t = c["type"]
        if t == "teach":
            out += [(it["text"], it.get("voice_role", "main"), False) for it in c["items"]]
        elif t == "listen_pick":
            out.append((c["audio_text"], "main", False))
            if c.get("slow_allowed"):
                out.append((c["audio_text"], "main", True))
            for x in c.get("choices") or []:
                if x.get("speak_text"):
                    out.append((x["speak_text"], "main", False))
        elif t == "chunk_build":
            out.append((c["sentence"], "main", False))
        elif t == "shadow":
            out.append((c["text"], "main", False))
        elif t == "speak_from_cue":
            if c.get("partner_line"):
                out.append((c["partner_line"]["text"], "partner", False))
            out.append((c["target_text"], "main", False))
        elif t == "minimal_pair":
            out += [(c["word_a"], "main", False), (c["word_b"], "main", False)]
        elif t == "input_choice":
            out += [(x["speak_text"], "main", False) for x in c.get("choices") or [] if x.get("speak_text")]
        elif t == "explain":
            out += [(x["text"], "main", False) for x in c.get("examples") or []]
        elif t == "scene":
            out += [(text, voice, False) for text, voice in scene.clips(c)]
    seen, uniq = set(), []
    for x in out:
        if x not in seen:
            seen.add(x)
            uniq.append(x)
    return uniq


def resolve_gloss_spans(lang: str, ann: dict | None, glossary: dict[str, str],
                        extra: dict[str, str] | None = None) -> list[dict]:
    """Attach word-level hover glosses to a Card's annotated units via greedy longest-match.
    Returns [{start, end, text, gloss}] (inclusive unit indices). Never raises."""
    if not ann:
        return []
    merged = {**glossary, **(extra or {})}
    if not merged:
        return []
    spans: list[dict] = []
    if lang == "cmn":
        units = ann.get("units") or []
        n, i = len(units), 0
        while i < n:
            matched = None
            for length in range(min(4, n - i), 0, -1):
                w = "".join(units[k]["text"] for k in range(i, i + length))
                g = merged.get(w)
                if g:
                    matched = (length, w, g)
                    break
            if matched:
                length, w, g = matched
                spans.append({"start": i, "end": i + length - 1, "text": w, "gloss": g})
                i += length
            else:
                i += 1
    else:
        low = {_norm_word(k): v for k, v in merged.items() if _norm_word(k)}
        for w in ann.get("words") or []:
            g = low.get(_norm_word(w.get("text", "")))
            if g:
                spans.append({"start": w["i"], "end": w["i"], "text": w["text"], "gloss": g})
    return spans


def attach_word_glosses(deck: dict, glossary: dict[str, str]) -> None:
    """Populate `gloss_spans` on speaking Cards (shadow, speak_from_cue) in place."""
    lang = deck.get("lang", "cmn")
    for c in deck.get("cards") or []:
        if c.get("type") in ("shadow", "speak_from_cue"):
            spans = resolve_gloss_spans(lang, c.get("ann"), glossary, c.get("word_glosses"))
            if spans:
                c["gloss_spans"] = spans


def card_text(c: dict) -> str:
    t = c["type"]
    return {"teach": lambda: " / ".join(it["text"] for it in c["items"]), "listen_pick": lambda: c["audio_text"],
            "chunk_build": lambda: c["sentence"], "shadow": lambda: c["text"], "speak_from_cue": lambda: c["target_text"],
            "minimal_pair": lambda: f"{c['word_a']} / {c['word_b']}",
            "custom_widget": lambda: c.get("title") or "custom widget",
            "input_choice": lambda: c.get("prompt") or "input",
            "explain": lambda: c.get("title") or "explain",
            "scene": lambda: c["title"]}[t]()


_KEEP = ("correct", "chosen_index", "replays", "correct_first_try", "wrong_checks", "n_takes", "first_score", "best_score",
         "pass_score", "peeked", "hint_used", "flagged", "tone_misses", "tone_shaky", "focus", "passes", "attempts", "reps",
         "verdicts", "test_takes", "summary", "skipped", "input_value", "selected_id", "selected_text", "concept_id",
         "examples_played", "story")
_LIVE_KEEP = ("correct", "chosen_index", "wrong_checks", "solved", "n_takes", "best_score", "pass_score", "peeked",
              "hint_used", "focus", "passes", "attempts", "reps", "last_take", "summary", "input_value", "selected_id",
              "selected_text", "examples_played", "story")


def compact_results(deck: dict, progress: dict) -> list[dict]:
    """One short row per card for the LLM: what it was, how it went."""
    res = (progress or {}).get("results", {})
    rows = []
    for i, c in enumerate(deck["cards"]):
        r = res.get(str(i))
        row = {"i": i, "type": c["type"], "text": card_text(c)}
        if not r:
            row["status"] = "not_reached"
        else:
            row["status"] = r.get("status")
            o = r.get("outcome") or {}
            row.update({k: o[k] for k in _KEEP if k in o and o[k] not in (None, [], {})})
        rows.append(row)
    return rows


def live_row(deck: dict, i: int, status: str | None, outcome: dict | None) -> dict:
    """One line of mid-deck telemetry for the waiting coach (what just happened on card i)."""
    c = deck["cards"][i]
    o = outcome or {}
    row = {"i": i, "type": c["type"], "text": card_text(c)[:80], "status": status}
    row.update({k: o[k] for k in _LIVE_KEEP if k in o and o[k] not in (None, [], {})})
    return row


def progress_summary(deck: dict, progress: dict) -> dict:
    progress = progress or {}
    res = progress.get("results", {})
    n = len(deck["cards"])
    done = sum(1 for r in res.values() if r.get("status") in ("passed", "struggled", "skipped"))
    cur = progress.get("current", 0)
    return {"current_card": min(n, cur + 1), "total_cards": n, "completed_cards": done,
            "on_summary": cur >= n, "deck_completed": bool(progress.get("completed"))}


def _s(x) -> str:
    return x.strip() if isinstance(x, str) else ""


def _score(v, default, i, ctype, err):
    if v is None:
        return default
    if not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 <= v <= 100:
        err(i, ctype, "pass_score", "pass_score must be a number 0-100", v)
        return default
    return int(v)
