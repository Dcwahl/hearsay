#!/usr/bin/env python3
"""Thin, stateless stdio MCP bridge to the resident pronunciation server.

Every tool is one or two HTTP calls to http://127.0.0.1:8787/api/... - no model is loaded
here, so an LLM client (Claude Code / Claude Desktop / agy) attaches instantly and shares
the browser's live session and the already-warm model.

v2 loop (zero alt-tab): push_deck_and_wait -> (still_working -> wait_for_learner)* ->
deck_completed / learner_message -> push the next deck or send_coach_message.

    claude mcp add pronunciation-loop -- /path/to/.venv/bin/python /path/to/mcp_server.py

PL_URL overrides the server address; PL_TEST=1 routes every call to the server's isolated
test channel (used by scripts/verify_v2.py, never shown in the learner's browser).
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer  # mcp >= 2 (FastMCP was renamed)

import scene

ROOT = Path(__file__).resolve().parent

BASE = os.environ.get("PL_URL", "http://127.0.0.1:8787")
TEST = os.environ.get("PL_TEST", "") in ("1", "true")
WAIT_DEFAULT = 40.0  # keep each long-poll well under the MCP client's per-call timeout
logging.getLogger("httpx").setLevel(logging.WARNING)  # keep the client's stderr quiet
mcp = MCPServer("pronunciation-loop", instructions=(
    "Live pronunciation coach for a learner practising Mandarin (cmn) and Brazilian Portuguese (pt-br) in a local "
    "browser app. Drive sessions with push_deck_and_wait; when it returns status 'still_working', call "
    "wait_for_learner again immediately with no chat output. The learner talks to you from the browser's Tutor Bar, "
    "so answer with send_coach_message or the next deck, not in the terminal."))


def _call(method: str, path: str, timeout: float = 30, **kw) -> dict:
    if TEST:
        if method == "GET":
            kw["params"] = {**kw.get("params", {}), "test": 1}
        elif "json" in kw:
            kw["json"] = {**kw["json"], "test": True}
    try:
        r = httpx.request(method, BASE + path, timeout=timeout, **kw)
    except httpx.ConnectError:
        return {"error": f"pronunciation server is not running at {BASE}. Start it with ./run.sh"}
    except httpx.TimeoutException:
        return {"error": f"server did not answer {path} within {timeout:.0f}s"}
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail")
        except ValueError:
            detail = r.text[:2000]
        return {"error": f"HTTP {r.status_code}", "detail": detail}
    return r.json()


def _wait(timeout_s: float) -> dict:
    t = max(0.0, min(float(timeout_s), 55.0))
    return _call("GET", "/api/session/wait", params={"timeout_s": t}, timeout=t + 15)


# ------------------------------------------------------------------ v2: decks + coach channel


@mcp.tool()
def push_deck_and_wait(lang: str, title: str, cards: list[dict[str, Any]], coach_intro: str = "",
                       style_tag: str = "mixed", quick_replies: list[str] | None = None,
                       timeout_s: float = WAIT_DEFAULT) -> dict:
    """Show a lesson deck (a short round of cards) in the learner's browser, then wait for them.

    Returns as soon as the learner finishes the deck ("deck_completed", with per-card results,
    flagged sounds/tones and their steering message; reaching the round summary reports it after
    ~15 s even if they tap nothing) or types in the Coach Bar mid-deck ("learner_message");
    otherwise "still_working" after timeout_s (with `live` mid-deck telemetry and `idle_s`), then
    call wait_for_learner() again with NO chat output. A rejected deck returns {"error", "detail":
    {"errors": [...]}} naming each card_index / field / text: fix all of them and push again.

    lang: "cmn" (hanzi only, no pinyin/latin/digits in spoken text) or "pt-br" (no digits).
    title / style_tag / coach_intro: shown in the browser. quick_replies: up to 6 short steering
    chips shown on the round summary. Aim for 4-8 cards; one weakness per round.

    Card types (each also accepts "coaching_note": short tip shown above the card):
    - {"type":"teach","title"?,"note"?,"items":[{"speaker"?,"text","gloss"?,"literal"?}] (1-4)}
      exposure / mini-dialogue, nothing graded; first speaker uses the learner's voice, second the other.
    - {"type":"listen_pick","prompt"?,"audio_text","choices":[{"label","sublabel"?}] (2-4),
       "answer_index","explanation"?,"slow_allowed"?:true}  ear training, text hidden until answered.
    - {"type":"chunk_build","cue","target_chunks":[...],"distractors"?:[...],"audio_prompt"?:false}
      assemble target-language chunks in order (<= 9 chunks incl. distractors).
    - {"type":"shadow","text","gloss"?,"pass_score"?:78,"focus"?}  read aloud with full phone/tone diagnostics.
    - {"type":"speak_from_cue","cue","target_text","hint"?,"partner_line"?:{"text","gloss"?,"speaker"?},
       "pass_score"?:75,"focus"?}  recall from memory; text hidden until the first take; peeks are reported.
      focus: one word (pt-br) or character(s) (cmn) of the spoken text that must be right for the
      card to pass (no error-level phone, no clear tone miss), so a 95 with a broken "pão" doesn't
      pass. It's checked on native audio at push: if native fails it too, `pushed.warnings` says so
      and the card falls back to score-only.
    - {"type":"minimal_pair","word_a","gloss_a"?,"word_b","gloss_b"?,"target"?:"random","reps"?:2}
      blind contrast: the scorer must hear the target word, not the other.
    - {"type":"custom_widget","title"?,"height"?:420,"html"}  your own interactive exercise in a
      sandboxed iframe with no network; window.DeckBridge offers playTTS(text,{slow}),
      scoreAudio(expectedText,{prompt}) -> /api/score result, complete(summaryObj) (summary.status
      "passed"|"struggled" colours the progress pill). Inline all JS/CSS.
    - {"type":"input_choice","prompt","input"?:{"placeholder"?,"default"?,"label"?},
       "choices"?:[{"id"?,"text","reading"?,"description"?,"speak_text"?}] (2-4),"submit_label"?}
      text field and/or pick-one cards (onboarding: the learner's name, then a Chinese name). Either
      input, choices, or both. speak_text is target-language audio played when the choice is tapped.
      submit_label may contain {choice} (the picked text). Reports input_value / selected_id /
      selected_text in card_results.
    - {"type":"explain","concept_id"?,"title","summary"?,"sections":[{"heading"?,"text"}] (1-4),
       "examples"?:[{"text","gloss"?,"tag"?}] (0-6),"cta_label"?:"Got it →"}  a 30-second mini-lesson
      before testing a NEW concept (tones, 3-3 sandhi, 吗 questions, 不 negation, measure words).
      Section text is plain English with **bold** / *italic* (<= 1600 chars total); examples are
      target-language chunks the learner taps to hear. Each example's reading is filled in for you
      (cmn: post-sandhi spoken pinyin, e.g. 你好 -> ní hǎo), so examples[].tag is ONLY a short
      tone/grammar label ("T3+T3", "T1+T2", "question", "measure word"): never put pinyin in tag.
      Finishing it saves the concept to their Notes (concepts_covered in get_learner_state): never
      re-explain a covered concept unasked. concept_id defaults to a slug of the title; reuse the
      same id for the same concept.

    - {"type":"scene","file":"design/scenes/soup.json"}  an illustrated story they play by listening and
      choosing replies (cmn only, no mic). Always the only card in its round. `file` is a scene JSON
      written per skills/scene/SKILL.md (path relative to the repo); the fields may also be given
      inline. A story using words this learner hasn't met is rejected with the list. card_results[0].story
      reports picks (right?) and builds (tries); new words go into the Lexicon by themselves.

    The learner lands on Home Base (their desk) between rounds. A round you push while they're on
    the desk waits there ("Ready") until they sit down; if they asked for it (Sit down, a Trail stop,
    the ask bar) it opens at once. learner_message "Back to desk (taking a breather)" means they
    left the summary for the desk: push the next round anyway (it waits for them), keep it short.
    """
    try:
        cards = [{**scene.load(ROOT / c["file"]), "type": "scene"}
                 if isinstance(c, dict) and c.get("type") == "scene" and c.get("file") else c for c in cards]
    except (OSError, ValueError) as e:
        return {"error": f"can't read the scene file: {e}"}
    pushed = _call("POST", "/api/deck/push", json={
        "lang": lang, "title": title, "cards": cards, "coach_intro": coach_intro, "style_tag": style_tag,
        "quick_replies": quick_replies})
    if "error" in pushed:
        return pushed
    out = _wait(timeout_s)
    out["pushed"] = {k: pushed.get(k) for k in ("deck_id", "n_cards", "warnings", "listeners")}
    if not pushed.get("listeners"):
        out["pushed"]["note"] = "no browser tab is listening: ask the learner to open http://127.0.0.1:8787"
    return out


@mcp.tool()
def wait_for_learner(timeout_s: float = WAIT_DEFAULT) -> dict:
    """Long-poll the browser: returns when the learner finishes the current deck
    ("deck_completed") or sends a Coach Bar message ("learner_message"), else "still_working"
    after timeout_s. On "still_working", call this again immediately and say nothing; it carries
    `live` (the card they're on + what they did since your last check) and `idle_s`. After ~5 min
    idle its instruction says to send one nudge and stop polling until the user says "resume"."""
    return _wait(timeout_s)


@mcp.tool()
def send_coach_message(text: str, quick_replies: list[str] | None = None, wait: bool = True,
                       timeout_s: float = WAIT_DEFAULT) -> dict:
    """Post a message into the browser's Coach Bar without replacing the learner's deck (answer a
    question, give one articulation cue, confirm a style change you'll apply next round).
    quick_replies: optional reply chips. wait=True then waits for the learner like wait_for_learner."""
    sent = _call("POST", "/api/session/coach-message", json={"text": text, "quick_replies": quick_replies})
    if "error" in sent or not wait:
        return sent
    return _wait(timeout_s)


# ------------------------------------------------------------------ Phase 1: learner state (Lexicon + Spine)


@mcp.tool()
def get_learner_state(lang: str = "cmn") -> dict:
    """Compact briefing on the learner (~200 tokens): call it at the start of every session.

    Returns profile (name, level, target_name, target_name_reading, has_desk_doodle?, ...), stats {total, solid, shaky,
    due_today}, due_today (up to 6 {text, reading?, gloss?, issue?}: shaky items first),
    known_solid (texts they can already use), recurring_weaknesses (repeated issues such as
    "T2 heard as T3 on 迭 (×3)"), concepts_covered (the last 15 concepts an explain Card taught:
    {id, title, summary, last_seen}; check it and profile.level before designing a deck) and, for
    Mandarin, spine {completed_clusters, next_cluster {id, title, progress, unseen | to_review}}
    from the starter Spine. The Lexicon updates itself
    whenever a deck card finishes or a take is scored on one: you never need to log practice."""
    return _call("GET", "/api/learner/state", params={"lang": lang})


@mcp.tool()
def save_learner_note(lang: str, profile: dict[str, Any] | None = None,
                      items: list[dict[str, Any]] | None = None,
                      concepts: list[dict[str, Any]] | None = None) -> dict:
    """Save something the auto-capture can't know: profile facts, explicit Lexicon items, notes.

    profile: {key: value} merged into the learner profile, e.g. {"name": "Diego", "level": "novice",
    "target_name": "迭戈", "target_name_reading": "Diégē"} (a null/empty value deletes the key).
    level is "novice" | "beginner" | "intermediate" (set at onboarding; it drives deck pacing).
    items: [{text, reading?, gloss?, cluster_id?}] added to the Lexicon as seen (box 0, due now)
    or updated in place; cmn text must be hanzi (put pinyin in reading).
    concepts: [{concept_id?, title, summary?, sections?: [{heading?, text}], examples?: [{text,
    gloss?, tag?}]}] saved to the learner's Notes, e.g. after answering a "why?" in the Tutor Bar
    (explain Cards save themselves). Same limits as the explain Card.

    profile.desk_doodle_svg (optional, occasional): a small keepsake drawn on the learner's Home
    Base desk, e.g. when they finish a Spine cluster or learn a fun word (珍珠奶茶). One inline
    <svg viewBox="0 0 120 120"> (<= 8 KB) of plain shapes/text only: svg g path circle ellipse rect
    line polyline polygon text tspan. Colour it with the theme variables so it fits Light and
    Dark: var(--accent) var(--ok-tile) var(--ok-fg) var(--warn-bg) var(--border-ink) var(--surface)
    (class="steam" adds the gentle float). Scripts, styles, images, <use>, animation, on* handlers,
    href and url() are rejected/stripped (an unsafe one fails with HTTP 400, nothing saved); "" removes
    it. get_learner_state only reports has_desk_doodle: true, never the SVG itself."""
    return _call("POST", "/api/lexicon/upsert", json={"lang": lang, "profile": profile, "items": items,
                                                      "concepts": concepts})


# ------------------------------------------------------------------ v1 tools (still supported)


@mcp.tool()
def get_recent_attempts(limit: int = 5) -> dict:
    """The learner's most recent takes (newest last), compact: text, overall score, phone
    error rate, flagged phonemes (expected phone -> best competing phone, GOP, hint key;
    GOP <= -1 is a warning, <= -2.5 an error) and Mandarin tone misses (expected vs.
    detected tone, P(expected)). Every graded syllable has grade match | close | miss: "close"
    (tone_shaky) is accepted but leans toward another tone; native_ok=false means the native
    reference was off on that syllable too (model blind spot: don't coach it). Minimal-pair takes
    report verdict (pass / ambiguous / confused) and margin. Takes recorded inside a deck carry
    deck {id, card, type} and, on focus cards, focus {text, ok, problems}."""
    return _call("GET", "/api/session/latest", params={"limit": limit})


@mcp.tool()
def get_phoneme_weaknesses() -> dict:
    """Rolling error rates over the session's recent takes: per expected phoneme (error
    rate, mean GOP, most common substitutions), per Mandarin tone in context (e.g.
    "T2 after T4": miss rate and what it was heard as), and per minimal pair (pass /
    confused rates). Sorted worst first."""
    return _call("GET", "/api/session/weaknesses")


@mcp.tool()
def push_shadowing_drill(lang: str, text: str, gloss: str = "", coaching_note: str = "") -> dict:
    """(v1) Show one custom shadowing sentence in the Phrases view. Prefer push_deck_and_wait.
    lang: "cmn" (write hanzi) or "pt-br". Keep it short (2-10 words) and aimed at one weakness."""
    return _call("POST", "/api/session/push-drill", json={
        "lang": lang, "mode": "shadow", "prompt": {"text": text, "gloss": gloss, "coaching_note": coaching_note}})


@mcp.tool()
def push_minimal_pair(lang: str, word_a: str, gloss_a: str, word_b: str, gloss_b: str,
                      target: str = "random", coaching_note: str = "") -> dict:
    """(v1) Push one blind minimal-pair challenge to the Pairs view. Prefer a minimal_pair card
    in push_deck_and_wait. target: "a", "b" or "random". lang: "cmn" or "pt-br"."""
    return _call("POST", "/api/session/push-drill", json={
        "lang": lang, "mode": "pair",
        "prompt": {"a": {"text": word_a, "gloss": gloss_a}, "b": {"text": word_b, "gloss": gloss_b},
                   "target": target, "coaching_note": coaching_note}})


@mcp.tool()
def debug_trace(limit: int = 40, kind: str = "", since: int = 0) -> dict:
    """Debugging only: call this ONLY when the learner reports something broken or confusing in the
    browser ("Listen plays the wrong line", "the button does nothing"), never as part of a normal
    session. Returns {state, trace}: state = what the server thinks is on the Stage (active deck,
    current card + type, SSE listeners, Tutor attached / waiting) next to the browser's last reported
    snapshot (deck, card, view, settings, recording / scoring flags) and its age; trace = the newest
    `limit` browser events (default 40, oldest first): card_open / card_close, play_start / play_end
    (play_id, gen, label, how it ended), rec_start / rec_stop, take (score, latency), action (a
    shortcut or button), tutor_send, error. `kind` filters with a comma list (e.g. "play_start,play_end");
    pass the previous trace.last_seq as `since` to get only newer events."""
    limit = max(1, min(int(limit), 200))
    return {"state": _call("GET", "/api/debug/state"),
            "trace": _call("GET", "/api/debug/trace", params={"limit": limit, "kind": kind, "since": since})}


if __name__ == "__main__":
    mcp.run()
