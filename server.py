#!/usr/bin/env python3
"""Hearsay: resident model server on http://127.0.0.1:8787

    .venv/bin/python server.py            (or ./run.sh)

Loads wav2vec2 once, keeps it warm, serves the browser UI and the JSON API that both
the UI and the thin MCP wrapper (mcp_server.py) talk to. Nothing here calls an LLM.

v2 adds lesson decks (deck.py) and an in-browser coach channel: an LLM pushes a deck,
then long-polls /api/session/wait until the learner finishes it or types in the Coach
Bar, so the whole session happens in the browser.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import json
import os
import random
import re
import sys
import time
import unicodedata
import uuid
from pathlib import Path

import numpy as np
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

import deck as decklib
import lexicon as lexlib
import scene as scenelib
from engine import audio as A
from engine import minimal_pair, pitch
from engine.score import Engine
from engine.vocab_map import self_check

ROOT = Path(__file__).resolve().parent
REC = ROOT / "recordings" / "latest"
DRILL_FILES = {"pt-br": ROOT / "drills" / "pt_br_core.json", "cmn": ROOT / "drills" / "cmn_core.json"}
HOST, PORT = os.environ.get("PL_HOST", "127.0.0.1"), int(os.environ.get("PL_PORT", "8787"))
# Keep-warm heartbeat. Left idle for ~20 s, the first take costs 1-2.5 s: the Apple GPU
# clocks down (MPS), and under memory pressure macOS compresses the idle CPU weights.
# A 0.25 s forward pass every 2 idle seconds (~1% GPU duty) keeps it at ~100 ms. 0 disables.
KEEPWARM_S = float(os.environ.get("PL_KEEPWARM_S", "2"))
DEMO_FILE = ROOT / "drills" / "demo_decks.json"
SESSION_FILE = Path(os.environ.get("PL_SESSION_FILE", ROOT / "recordings" / "session" / "coach_state.json"))
WAIT_MAX_S = 55.0     # long-poll ceiling; MCP clients default to 40 s
ATTACH_S = 90.0       # a coach that long-polled this recently counts as connected
THINK_MAX_S = 300.0   # "coach is building..." spinner gives up after this
EVENT_MAX_AGE_S = 1800.0  # undelivered deck_completed / messages older than this are dropped
MAX_PUSHED = 30
SUMMARY_GRACE_S = 15.0  # reaching the round summary reports the deck finished after this long, unless a chip/Continue came first
IDLE_NUDGE_S = 300.0    # no learner activity this long: the coach nudges once and stops polling
LIVE_MAX = 12           # mid-deck telemetry rows kept between two waits
# Phase 1 learner state. PL_TEST=1 (or PL_LEXICON_DB=:memory:) keeps the real channel's Lexicon in
# memory too; the "test" channel (verify scripts, test=1) always is, so they never touch data/learner.db.
LEXICON_DB = os.environ.get("PL_LEXICON_DB", str(ROOT / "data" / "learner.db"))
if os.environ.get("PL_TEST", "") in ("1", "true"):
    LEXICON_DB = ":memory:"


class State:
    def __init__(self):
        self.engine: Engine | None = None
        self.ready = asyncio.Event()
        self.self_check: dict | None = None
        self.drills: dict = {}
        self.attempts: collections.deque = collections.deque(maxlen=500)  # compact summaries
        self.subscribers: set[asyncio.Queue] = set()
        self.calibration: dict | None = None
        self.rolling_f0: collections.deque = collections.deque(maxlen=20)  # voiced Hz per take
        self.pushed: list[dict] = []
        self.inflight = 0  # takes being scored right now
        self.last_activity = time.time()
        self.demo_decks: list[dict] = []
        self.demo_errors: dict = {}
        self.ui_voice = "female"  # last voice the browser asked TTS for (pre-warm target)
        self.ui_speed = 1.0       # the browser's global playback speed (0.75 pre-warms the slow takes first)
        self.prewarming = 0  # background reference-audio jobs running (verify waits for 0)
        # "real" = the learner's browser; "test" = verify scripts (never shown, never persisted)
        self.coach = {"real": Coach(), "test": Coach()}
        self.lexicon = {"real": lexlib.Lexicon(None if LEXICON_DB == ":memory:" else LEXICON_DB),
                        "test": lexlib.Lexicon(None)}
        self.spines: dict[str, dict | None] = {}
        self.glossaries: dict[str, dict[str, str]] = {}
        self.loop: asyncio.AbstractEventLoop | None = None
        self.closing = False  # Ctrl+C received: long-lived requests (SSE, long-poll) end now
        self.tasks: set[asyncio.Task] = set()


class Coach:
    """One coach channel: pushed decks, per-deck progress, chat, and the long-poll queue."""

    def __init__(self):
        self.decks: dict[str, dict] = {}     # pushed decks, oldest first
        self.progress: dict[str, dict] = {}  # deck id (pushed or demo) -> {current, results, completed}
        self.active: str | None = None
        self.messages: list[dict] = []
        self.thinking = False
        self.thinking_since = 0.0
        self.queue: list[dict] = []          # learner events not yet delivered to a waiter
        self.wake = asyncio.Event()
        self.waiters = 0
        self.last_wait = 0.0
        self.last_state: dict | None = None
        self.live: list[dict] = []           # what the learner did since the coach last checked
        self.last_activity = time.time()     # last card event / take / message from the learner


S = State()


# --------------------------------------------------------------------- startup


def _load_engine():
    t = time.time()
    eng = Engine(ROOT)
    # warm-up so the first real take isn't slow (allocations, kernel selection)
    rng = np.random.default_rng(0)
    for dur in (1.0, 3.0):
        eng.scorer.logprobs((0.01 * rng.standard_normal(int(16000 * dur))).astype(np.float32))
    print(f"[server] model loaded on {eng.scorer.device} + warmed in {time.time() - t:.1f}s", flush=True)
    return eng


def spawn(coro) -> asyncio.Task:
    """Background task, tracked so shutdown can cancel it instead of leaving it dangling."""
    t = asyncio.get_running_loop().create_task(coro)
    S.tasks.add(t)
    t.add_done_callback(S.tasks.discard)
    return t


def begin_shutdown():
    """Runs on the event loop the moment Ctrl+C arrives: end every SSE stream and long-poll so
    uvicorn's graceful shutdown finds no open requests (instead of cancelling them with tracebacks)."""
    if S.closing:
        return
    S.closing = True
    for q in list(S.subscribers):
        with contextlib.suppress(asyncio.QueueFull):
            q.put_nowait(None)
    for c in S.coach.values():
        c.wake.set()


class Server(uvicorn.Server):
    def handle_exit(self, sig, frame):
        if not self.should_exit:
            print("\n[server] shutting down…", flush=True)
            if S.loop is not None:
                S.loop.call_soon_threadsafe(begin_shutdown)
        super().handle_exit(sig, frame)


@contextlib.asynccontextmanager
async def lifespan(_app):
    S.loop = asyncio.get_running_loop()
    await startup()
    yield
    begin_shutdown()
    tasks = [t for t in S.tasks if not t.done()]
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    print("[server] stopped", flush=True)


app = FastAPI(title="Hearsay", lifespan=lifespan)


async def startup():
    REC.mkdir(parents=True, exist_ok=True)
    S.drills = {lang: json.loads(p.read_text()) for lang, p in DRILL_FILES.items()}
    restore_session()
    for p in sorted(REC.glob("*.json"))[-500:]:
        try:
            S.attempts.append(summarize(json.loads(p.read_text())))
        except Exception:  # noqa: BLE001 - skip unreadable logs
            pass

    async def boot():
        S.prewarming += 1
        try:
            await _boot()
        finally:
            S.prewarming -= 1

    async def _boot():
        S.engine = await asyncio.to_thread(_load_engine)
        from engine import variants

        S.self_check = self_check(S.drills, S.engine.vmap, variants.for_language)
        print(f"[server] vocab self-check: {S.self_check['n_items']} items, "
              f"{len(S.self_check['errors'])} OOV errors, {len(S.self_check['decompositions'])} decompositions", flush=True)
        for e in S.self_check["errors"]:
            print("   OOV:", e, flush=True)
        load_demo_decks(S.engine)
        S.ready.set()
        for d in S.demo_decks:
            if decklib.focus_cards(d):
                d["warnings"] = d.get("warnings", []) + await check_focus(S.engine, d)
        spawn(coach_watch())
        if KEEPWARM_S > 0:
            spawn(keep_warm())
        # pre-warm reference audio for every drill (default voice), in the background,
        # always yielding to live takes
        for lang, d in S.drills.items():
            texts = [p["text"] for p in d["phrases"]] + [w["text"] for pr in d["pairs"] for w in (pr["a"], pr["b"])]
            for t in texts:
                while S.inflight:
                    await asyncio.sleep(0.05)
                try:
                    await S.engine.reference(lang, t, "female", False)
                except Exception as ex:  # noqa: BLE001 - offline is fine, TTS is fetched on demand
                    print(f"[server] TTS pre-warm failed ({ex}); continuing", flush=True)
                    return
        for d in S.demo_decks:
            await prewarm(S.engine, d)

    spawn(boot())
    spawn(watch_web())


async def keep_warm():
    noise = (0.01 * np.random.default_rng(1).standard_normal(4000)).astype(np.float32)
    while True:
        await asyncio.sleep(KEEPWARM_S / 2)
        if S.inflight or time.time() - S.last_activity < KEEPWARM_S:
            continue
        await asyncio.to_thread(S.engine.scorer.logprobs, noise)
        S.last_activity = time.time()


@contextlib.contextmanager
def busy():
    S.inflight += 1
    try:
        yield
    finally:
        S.inflight -= 1
        S.last_activity = time.time()


async def engine() -> Engine:
    if not S.ready.is_set():
        await asyncio.wait_for(S.ready.wait(), timeout=120)
    return S.engine


# --------------------------------------------------------------------- helpers


async def read_audio_and_fields(request: Request) -> tuple[np.ndarray, dict]:
    """Accept multipart (field 'audio' + form fields) or a raw WAV body + query/JSON header."""
    ctype = request.headers.get("content-type", "")
    fields = dict(request.query_params)
    if ctype.startswith("multipart/form-data"):
        form = await request.form()
        up = form.get("audio") or form.get("file")
        if up is None:
            raise HTTPException(400, "multipart body needs an 'audio' file field")
        data = await up.read()
        for k, v in form.items():
            if isinstance(v, str):
                fields[k] = v
    else:
        data = await request.body()
        if "x-params" in request.headers:
            fields.update(json.loads(request.headers["x-params"]))
    if not data:
        raise HTTPException(400, "empty audio")
    try:
        x = A.decode(data)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"could not decode audio: {e}") from e
    if len(x) < 0.15 * A.SR:
        raise HTTPException(400, "take too short (< 150 ms)")
    return x, fields


def resolve_baseline(fields: dict) -> dict | None:
    """Calibration sent by the client > server calibration > rolling take median > None."""
    if fields.get("baseline_hz"):
        try:
            b = float(fields["baseline_hz"])
            if 50 < b < 600:
                span = fields.get("pitch_span_st")
                return {"baseline_hz": b, "pitch_span_st": float(span) if span else None, "source": "calibration"}
        except ValueError:
            pass
    if S.calibration:
        return {**S.calibration, "source": "calibration"}
    if len(S.rolling_f0) >= 3:
        st = pitch.speaker_stats(np.concatenate(list(S.rolling_f0)))
        if st:
            return {**st, "source": "rolling"}
    return None


def track_rolling(x: np.ndarray, fields: dict):
    if fields.get("source", "ui") != "ui":
        return  # verify scripts / TTS takes must not pollute the learner's pitch range
    _, f0 = pitch.extract_f0(A.trim_silence(x)[0])
    v = f0[~np.isnan(f0)]
    if len(v) >= 20:
        S.rolling_f0.append(v[::2])


def save_take(x: np.ndarray, result: dict, mode: str, fields: dict) -> tuple[str, dict]:
    ts = time.strftime("%Y%m%d-%H%M%S")
    aid = f"{ts}_{mode}_{result['lang']}_{uuid.uuid4().hex[:6]}"
    A.write_wav(REC / f"{aid}.wav", x)
    result = {**result, "id": aid, "ts": time.time(), "mode": mode, "source": fields.get("source", "ui"),
              "voice": fields.get("voice"), "audio_url": f"/recordings/latest/{aid}.wav"}
    if fields.get("deck_id"):  # take recorded inside a deck card
        try:
            card = int(fields.get("card_index", -1))
        except ValueError:
            card = -1
        result["deck"] = {"id": fields["deck_id"], "card": card, "type": fields.get("card_type")}
    (REC / f"{aid}.json").write_text(json.dumps(result, ensure_ascii=False))
    return aid, result


def summarize(r: dict) -> dict:
    """Compact view of one attempt (what the MCP tools hand to an LLM)."""
    base = {"id": r.get("id"), "ts": r.get("ts"), "mode": r.get("mode", "shadow"), "lang": r.get("lang"),
            "source": r.get("source", "ui")}
    if r.get("deck"):
        base["deck"] = r["deck"]
    if r.get("mode") == "pair":
        return {**base, "pair": [r["text_a"], r["text_b"]], "intended": r["intended_text"], "heard": r["heard_text"],
                "verdict": r["verdict"], "margin": r["margin"], "components": r.get("components")}
    flagged = [{"unit": u["text"], "phone": p["phone"], "best_alt": p["best_alt"], "gop": p["gop"], "flag": p["flag"],
                "hint_key": p.get("hint_key")}
               for u in r.get("units", []) for p in (r["phones"][i] for i in u.get("phones", [])) if p["flag"] != "ok"]
    tones = []
    for u in r.get("units", []):
        te = u.get("tone_eval")
        if te and te.get("status") == "ok" and 5 not in u.get("tones_ok", [5]):
            tones.append(tone_row(r, u))
    out = {**base, "text": r.get("text"), "overall_score": r.get("overall_score"), "per": r.get("per"),
           "mean_gop": r.get("mean_gop"), "tone_accuracy": r.get("tone_accuracy"), "recognized": r.get("recognized"),
           "expected_ipa": r.get("expected_ipa"), "flagged": flagged,
           "tone_misses": [t for t in tones if t["grade"] == "miss"],
           "tone_shaky": [t for t in tones if t["grade"] == "close"], "tones": tones}
    if r.get("focus"):
        out["focus"] = r["focus"]
    return out


def tone_row(r: dict, u: dict) -> dict:
    """One graded syllable for the coach. grade: match | close (shaky: accepted, but the contour
    leans to another tone) | miss. native_ok: did the native reference get this syllable right?
    (False = model blind spot, don't coach it)."""
    te = u["tone_eval"]
    grade = te.get("grade") or ("match" if te["tone_ok"] else "miss")
    row = {"syllable": u["text"], "pinyin": u.get("pinyin"), "expected": u["tones_ok"],
           "detected": te["detected_tone"], "ok": te["tone_ok"], "grade": grade, "p_ok": te.get("p_ok"),
           "prev_tone": r["units"][u["i"] - 1].get("tone") if u["i"] > 0 else None}
    if u.get("ref_tone") is not None:
        row["native_ok"] = u["ref_tone"] in u["tones_ok"]
    if grade == "miss" and u.get("citation_tone") == 3 and u.get("tone") == 2 and te["detected_tone"] in (3, 4):
        row["note"] = "stayed low: 3-3 sandhi wants a rise here"
    return row


async def broadcast(event: str, data: dict):
    msg = f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
    for q in list(S.subscribers):
        try:
            q.put_nowait(msg)
        except asyncio.QueueFull:
            pass


# --------------------------------------------------------------------- routes


@app.get("/")
async def index():
    return FileResponse(ROOT / "web" / "index.html", headers={"Cache-Control": "no-store"})


(ROOT / "cache" / "tts").mkdir(parents=True, exist_ok=True)
REC.mkdir(parents=True, exist_ok=True)
app.mount("/cache/tts", StaticFiles(directory=ROOT / "cache" / "tts"), name="tts")
app.mount("/recordings/latest", StaticFiles(directory=REC), name="recordings")
app.mount("/web", StaticFiles(directory=ROOT / "web"), name="web")


class NoCacheWeb:
    """Serve /web/* with Cache-Control: no-store (edits show up on reload). Plain ASGI rather than
    @app.middleware("http"), which wraps every response, SSE streams included, in a task group."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/web/"):
            return await self.app(scope, receive, send)

        async def send_nc(msg):
            if msg["type"] == "http.response.start":
                msg["headers"] = [(k, v) for k, v in msg.get("headers", []) if k.lower() != b"cache-control"] + \
                                 [(b"cache-control", b"no-store")]
            await send(msg)

        return await self.app(scope, receive, send_nc)


app.add_middleware(NoCacheWeb)


@app.get("/api/health")
async def health():
    return {"ok": True, "ready": S.ready.is_set(), "self_check": S.self_check and {
        k: S.self_check[k] for k in ("ok", "n_items", "errors")}, "calibration": S.calibration,
        "rolling_takes": len(S.rolling_f0), "attempts": len(S.attempts), "prewarming": S.prewarming > 0}


_TONE_MARK = {1: "\u0304", 2: "\u0301", 3: "\u030c", 4: "\u0300"}


def retone(py: str, tone: int) -> str:
    """Re-mark a pinyin syllable with another tone (surface form after sandhi): yī -> yì."""
    base = unicodedata.normalize("NFC", "".join(
        ch for ch in unicodedata.normalize("NFD", py) if ch not in "\u0300\u0301\u0304\u030c"))
    if tone not in _TONE_MARK:
        return base
    low = base.lower()
    k = next((low.index(v) for v in "ae" if v in low), None)
    if k is None and "ou" in low:
        k = low.index("o")
    if k is None:
        k = max((i for i, ch in enumerate(low) if ch in "aeiouü"), default=None)
    if k is None:
        return base
    return unicodedata.normalize("NFC", base[:k + 1] + _TONE_MARK[tone] + base[k + 1:])


def annotate(eng: Engine, lang: str, text: str) -> dict:
    """Expected IPA (+ pinyin, surface tones and sandhi notes for Mandarin) for the UI card.
    `surface` is the pinyin as actually spoken (post-sandhi), `pinyin` the dictionary form."""
    e = eng.expected(lang, text)
    out = {"ipa": e.ipa, "words": [{"i": u.i, "text": u.text} for u in e.units]}
    if lang == "cmn":
        out["units"] = [{"text": u.text, "pinyin": u.pinyin,
                         "surface": retone(u.pinyin, u.tone) if u.tone != u.citation_tone else u.pinyin,
                         "tone": u.tone, "citation_tone": u.citation_tone,
                         "tones_ok": u.tones_ok, "sandhi": u.sandhi} for u in e.units]
    return out


@app.get("/api/drills")
async def drills(lang: str = "cmn"):
    if lang not in S.drills:
        raise HTTPException(404, f"unknown lang {lang}")
    eng = await engine()
    d = json.loads(json.dumps(S.drills[lang]))
    for p in d["phrases"]:
        p.update(annotate(eng, lang, p["text"]))
    for pr in d["pairs"]:
        for k in ("a", "b"):
            pr[k].update(annotate(eng, lang, pr[k]["text"]))
    d["pushed"] = [p for p in S.pushed if p["lang"] == lang]
    return d


@app.post("/api/tts")
async def tts(request: Request):
    body = await request.json()
    lang, text = body.get("lang"), (body.get("text") or "").strip()
    if lang not in ("cmn", "pt-br") or not text:
        raise HTTPException(400, "need lang (cmn|pt-br) and text")
    eng = await engine()
    if body.get("ui") and body.get("voice") in ("female", "male"):
        S.ui_voice = body["voice"]
    if body.get("ui") and body.get("speed") in (0.75, 1, 1.2):
        S.ui_speed = float(body["speed"])
    if body.get("ui"):  # replaying audio on a teach / explain Card is the learner working, not idle
        S.coach[ns_of(body.get("test"))].last_activity = time.time()
    try:
        ref = await eng.reference(lang, text, body.get("voice", "female"), bool(body.get("slow")))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"TTS failed: {e}") from e
    return {"audio_url": ref["audio_url"], "duration_ms": ref["duration_ms"], "voice": ref["voice"],
            "syllables_or_words": ref["units"], "ref_f0": ref["full_curve"], "expected_ipa": ref["expected_ipa"],
            "baseline_hz": ref["baseline_hz"], "key": ref["key"]}


@app.post("/api/calibrate")
async def calibrate(request: Request):
    x, fields = await read_audio_and_fields(request)
    xt, _ = A.trim_silence(x)
    _, f0 = pitch.extract_f0(xt)
    stats = pitch.speaker_stats(f0)
    if not stats or stats["voiced_s"] < 1.0:
        raise HTTPException(422, "not enough voiced speech: read the whole sentence at a comfortable pitch")
    _, f0 = pitch.extract_f0(xt, baseline_hz=stats["baseline_hz"])  # second pass, octave-safe range
    stats = pitch.speaker_stats(f0) or stats
    if fields.get("store", "1") in ("0", "false"):
        return stats  # measure only (e.g. calibrating a TTS voice in verify_pipeline.py)
    S.calibration = {"baseline_hz": stats["baseline_hz"], "pitch_span_st": stats["pitch_span_st"],
                     "p10_hz": stats["p10_hz"], "p90_hz": stats["p90_hz"], "ts": time.time()}
    await broadcast("calibration", S.calibration)
    return stats


@app.post("/api/score")
async def score(request: Request):
    x, f = await read_audio_and_fields(request)
    lang, text = f.get("lang"), (f.get("text") or "").strip()
    if lang not in ("cmn", "pt-br") or not text:
        raise HTTPException(400, "need lang (cmn|pt-br) and text")
    eng = await engine()
    t0 = time.perf_counter()
    voice, slow = f.get("voice", "female"), f.get("slow") in ("1", "true", "True")
    ref = eng.cached_reference(lang, text, voice, slow) or eng.cached_reference(lang, text, "female", False)
    if ref is None:  # don't block the take on the network; warm it for next time
        spawn(_safe_ref(eng, lang, text, voice, slow))
    baseline = resolve_baseline(f)
    try:
        with busy():
            res = await asyncio.to_thread(eng.analyze, lang, text, x, baseline, ref)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    track_rolling(x, f)
    res["timing_ms"]["server_total"] = round((time.perf_counter() - t0) * 1000)
    res["ref"] = {"audio_url": ref["audio_url"], "voice": ref["voice"]} if ref else None
    card, ns = deck_card(f.get("deck_id"), f.get("card_index"))
    if card is not None:
        S.coach[ns].last_activity = time.time()
        if card.get("focus"):
            res["focus"] = decklib.focus_eval(res, card["focus"])
        await lexicon_take(ns, card, f, res)
    aid, res = save_take(x, res, "shadow", f)
    summ = summarize(res)
    S.attempts.append(summ)
    await broadcast("attempt", summ)
    return JSONResponse(res)


def deck_card(deck_id, card_index) -> tuple[dict | None, str]:
    """The deck card a take was recorded on (pushed in either channel, or a demo deck)."""
    if not deck_id:
        return None, "real"
    ns = "test" if deck_id in S.coach["test"].decks else "real"
    d = find_deck(ns, deck_id)
    try:
        i = int(card_index)
    except (TypeError, ValueError):
        return None, ns
    if d is None or not 0 <= i < len(d["cards"]):
        return None, ns
    return d["cards"][i], ns


async def check_focus(eng: Engine, d: dict, timeout_s: float = 20.0) -> list[str]:
    """Score each focus card's line on native audio (both voices). If native speech fails the
    focus rule, the card must not gate on it: turn the gate off and warn the coach."""
    warnings = []
    for i, text in decklib.focus_cards(d):
        f = d["cards"][i]["focus"]
        verdicts = {}
        try:
            for voice in ("female", "male"):
                ev = await asyncio.wait_for(eng.native_eval(d["lang"], text, voice), timeout=timeout_s)
                fe = decklib.focus_eval(ev, f)
                verdicts[voice] = fe
        except Exception as e:  # noqa: BLE001 - offline TTS etc.
            f["gate"] = False
            warnings.append(f"card {i}: couldn't check focus “{f['text']}” on native audio ({e}); "
                            "it won't gate the card")
            continue
        bad = {v: fe["problems"] for v, fe in verdicts.items() if fe and not fe["ok"]}
        f["native"] = {v: (fe["ok"] if fe else None) for v, fe in verdicts.items()}
        if bad:
            f["gate"] = False
            why = "; ".join(f"{v}: " + ", ".join(p) for v, p in bad.items())
            warnings.append(f"card {i}: focus “{f['text']}” fails on native audio too ({why}); the model can't "
                            "grade it reliably here, so it won't gate the card. Pick another word or line.")
    return warnings


async def _safe_ref(eng, lang, text, voice, slow):
    try:
        await eng.reference(lang, text, voice, slow)
    except Exception:  # noqa: BLE001
        pass


@app.post("/api/score-pair")
async def score_pair(request: Request):
    x, f = await read_audio_and_fields(request)
    lang = f.get("lang")
    a, b, intended = (f.get("text_a") or "").strip(), (f.get("text_b") or "").strip(), f.get("intended", "a")
    if lang not in ("cmn", "pt-br") or not a or not b:
        raise HTTPException(400, "need lang, text_a, text_b, intended (a|b)")
    eng = await engine()
    t0 = time.perf_counter()
    try:
        with busy():
            res = await asyncio.to_thread(minimal_pair.score_pair, eng, lang, x, a, b, intended, resolve_baseline(f))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    track_rolling(x, f)
    res["timing_ms"]["server_total"] = round((time.perf_counter() - t0) * 1000)
    card, ns = deck_card(f.get("deck_id"), f.get("card_index"))
    if card is not None:
        S.coach[ns].last_activity = time.time()
    aid, res = save_take(x, res, "pair", f)
    summ = summarize(res)
    S.attempts.append(summ)
    await broadcast("attempt", summ)
    return JSONResponse(res)


@app.get("/api/session/latest")
async def session_latest(limit: int = 5, full: bool = False, include_tests: bool = False):
    items = [a for a in S.attempts if include_tests or a.get("source", "ui") == "ui"][-max(1, min(limit, 100)):]
    if full:
        out = []
        for a in items:
            p = REC / f"{a['id']}.json"
            out.append(json.loads(p.read_text()) if p.exists() else a)
        return {"attempts": out}
    return {"attempts": items}


_TAKE_CACHE: dict[str, dict] = {}


def _take_phones(aid: str) -> dict | None:
    if aid not in _TAKE_CACHE:
        p = REC / f"{aid}.json"
        if not p.exists():
            return None
        r = json.loads(p.read_text())
        _TAKE_CACHE[aid] = {"lang": r["lang"], "phones": r.get("phones", [])}
        if len(_TAKE_CACHE) > 2000:
            _TAKE_CACHE.pop(next(iter(_TAKE_CACHE)))
    return _TAKE_CACHE[aid]


@app.get("/api/session/weaknesses")
async def weaknesses(window: int = 50):
    items = [a for a in S.attempts if a.get("source", "ui") == "ui"][-window:]
    phones: dict = {}
    for a in items:
        if a["mode"] != "shadow":
            continue
        r = _take_phones(a["id"])
        if r is None:
            continue
        for ph in r.get("phones", []):
            key = f"{r['lang']}:{ph['phone']}"
            d = phones.setdefault(key, {"lang": r["lang"], "phone": ph["phone"], "n": 0, "flagged": 0, "gop_sum": 0.0,
                                        "subs": collections.Counter(), "hints": collections.Counter()})
            d["n"] += 1
            d["gop_sum"] += ph["gop"]
            if ph["flag"] != "ok":
                d["flagged"] += 1
                d["subs"][ph["best_alt"]] += 1
                if ph.get("hint_key"):
                    d["hints"][ph["hint_key"]] += 1
    phone_list = sorted(
        ({"lang": d["lang"], "phone": d["phone"], "n": d["n"], "error_rate": round(d["flagged"] / d["n"], 3),
          "mean_gop": round(d["gop_sum"] / d["n"], 3), "top_substitutions": d["subs"].most_common(3),
          "hint_keys": [h for h, _ in d["hints"].most_common(2)]} for d in phones.values() if d["n"] >= 2),
        key=lambda d: (-d["error_rate"], d["mean_gop"]))
    tones: dict = {}
    for a in items:
        for t in a.get("tones", []) or []:
            exp = "/".join(map(str, t["expected"]))
            key = f"T{exp} after T{t['prev_tone']}" if t.get("prev_tone") else f"T{exp} (initial)"
            d = tones.setdefault(key, {"context": key, "n": 0, "miss": 0, "heard_as": collections.Counter()})
            d["n"] += 1
            if not t["ok"]:
                d["miss"] += 1
                d["heard_as"][f"T{t['detected']}"] += 1
    tone_list = sorted(({"context": d["context"], "n": d["n"], "miss_rate": round(d["miss"] / d["n"], 3),
                         "heard_as": d["heard_as"].most_common(2)} for d in tones.values()), key=lambda d: -d["miss_rate"])
    pairs: dict = {}
    for a in items:
        if a["mode"] == "pair":
            key = f"{a['lang']}:{a['pair'][0]}/{a['pair'][1]}"
            d = pairs.setdefault(key, {"pair": key, "n": 0, "pass": 0, "confused": 0, "margin_sum": 0.0})
            d["n"] += 1
            d["pass"] += a["verdict"] == "pass"
            d["confused"] += a["verdict"] == "confused"
            d["margin_sum"] += a["margin"]
    pair_list = [{"pair": d["pair"], "n": d["n"], "pass_rate": round(d["pass"] / d["n"], 3),
                  "confused_rate": round(d["confused"] / d["n"], 3), "mean_margin": round(d["margin_sum"] / d["n"], 2)}
                 for d in pairs.values()]
    return {"window": len(items), "phones": phone_list[:15], "tones": tone_list, "minimal_pairs": pair_list}


@app.post("/api/session/push-drill")
async def push_drill(request: Request):
    body = await request.json()
    lang, mode, prompt = body.get("lang"), body.get("mode", "shadow"), body.get("prompt") or {}
    if lang not in ("cmn", "pt-br") or mode not in ("shadow", "pair"):
        raise HTTPException(400, "need lang (cmn|pt-br), mode (shadow|pair), prompt")
    eng = await engine()
    texts = [prompt.get("text", "")] if mode == "shadow" else [prompt.get("a", {}).get("text", ""), prompt.get("b", {}).get("text", "")]
    if not all(t.strip() for t in texts):
        raise HTTPException(400, "prompt text missing")
    try:  # validate it maps to the model vocab (and annotate it) before showing it to the learner
        if mode == "shadow":
            prompt.update(annotate(eng, lang, prompt["text"]))
        else:
            for k in ("a", "b"):
                prompt[k].update(annotate(eng, lang, prompt[k]["text"]))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(422, f"cannot score that text: {e}") from e
    drill = {"id": f"push-{uuid.uuid4().hex[:6]}", "lang": lang, "mode": mode, "prompt": prompt, "ts": time.time(), "pushed": True}
    S.pushed.append(drill)
    for t in texts:
        spawn(_safe_ref(eng, lang, t, "female", False))
    await broadcast("drill", drill)
    return {"ok": True, "drill": drill, "listeners": len(S.subscribers)}


# --------------------------------------------------------------------- v2: decks + coach channel


def load_demo_decks(eng: Engine):
    """Validate + annotate the built-in demo decks with the same code path as pushed decks."""
    S.demo_decks, S.demo_errors = [], {}
    if not DEMO_FILE.exists():
        return
    for raw in json.loads(DEMO_FILE.read_text()):
        try:
            d, warnings = decklib.validate(raw, lambda lang, text: annotate(eng, lang, text))
        except decklib.DeckError as e:
            S.demo_errors[raw.get("id", "?")] = e.errors
            print(f"[server] demo deck {raw.get('id')!r} invalid: {e.errors}", flush=True)
            continue
        decklib.attach_word_glosses(d, glossary_for("real", d["lang"]))
        d.update(id=raw["id"], demo=True, warnings=warnings)
        S.demo_decks.append(d)
    print(f"[server] demo decks: {len(S.demo_decks)} ok, {len(S.demo_errors)} invalid", flush=True)


def restore_session():
    if not SESSION_FILE.exists():
        return
    try:
        data = json.loads(SESSION_FILE.read_text())
    except Exception as e:  # noqa: BLE001 - a corrupt session file must not stop the server
        print(f"[server] could not read {SESSION_FILE.name}: {e}", flush=True)
        return
    c = S.coach["real"]
    c.decks = {d["id"]: d for d in data.get("decks", [])}
    c.progress = data.get("progress", {})
    c.active = data.get("active")
    c.messages = data.get("messages", [])
    now = time.time()
    for did, pr in c.progress.items():  # a summary the server restarted on still owes the coach a report
        t = pr.get("summary_at")
        if t and not pr.get("completed") and now - t < EVENT_MAX_AGE_S:
            spawn(auto_complete("real", did, t, max(0.0, t + SUMMARY_GRACE_S - now)))


def persist():
    c = S.coach["real"]
    keep = set(c.decks) | {d["id"] for d in S.demo_decks}
    data = {"decks": list(c.decks.values()), "progress": {k: v for k, v in c.progress.items() if k in keep},
            "active": c.active, "messages": c.messages[-300:]}
    SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SESSION_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    tmp.replace(SESSION_FILE)


def ns_of(test) -> str:
    return "test" if str(test).lower() in ("1", "true", "yes") else "real"


def find_deck(ns: str, deck_id: str | None) -> dict | None:
    if not deck_id:
        return None
    return S.coach[ns].decks.get(deck_id) or next((d for d in S.demo_decks if d["id"] == deck_id), None)


def coach_state(ns: str = "real") -> dict:
    c, now = S.coach[ns], time.time()
    if c.thinking and now - c.thinking_since > THINK_MAX_S:
        c.thinking = False
    return {"attached": c.waiters > 0 or c.thinking or (c.last_wait > 0 and now - c.last_wait < ATTACH_S),
            "waiting": c.waiters > 0, "thinking": c.thinking,
            "last_seen_s": round(now - c.last_wait, 1) if c.last_wait else None, "attach_window_s": ATTACH_S}


async def broadcast_state(force: bool = False):
    st = coach_state("real")
    key = {k: st[k] for k in ("attached", "waiting", "thinking")}
    c = S.coach["real"]
    if force or key != c.last_state:
        c.last_state = key
        await broadcast("coach_state", st)


async def coach_watch():
    """Push connected/thinking flips (time-based ones have no request to trigger them)."""
    while True:
        await asyncio.sleep(3)
        await broadcast_state()


def set_thinking(ns: str, on: bool):
    c = S.coach[ns]
    if on and not c.thinking:
        c.thinking_since = time.time()
    c.thinking = on


async def add_message(ns: str, role: str, text: str, **extra) -> dict:
    m = {"id": uuid.uuid4().hex[:8], "role": role, "text": text, "ts": time.time(), **extra}
    c = S.coach[ns]
    c.messages.append(m)
    del c.messages[:-300]
    if ns == "real":
        await broadcast("coach_message", m)
    return m


def scene_checker(eng: Engine, ns: str):
    """scene.validate bound to this learner: words they've met, plus the bundled glossary (the Lexicon's
    own glosses are whole phrases and study notes, which would split and label a story badly)."""
    def check(raw: dict, lang: str):
        lex = S.lexicon[ns]
        glossary_for(ns, lang)  # loads the bundled file
        gloss = dict(S.glossaries[lang])
        name = (lex.profile(lang, compact=True).get("target_name") or "").strip()
        if name:
            gloss[name] = "your name"
        known = {it["text"] for it in lex.items(lang)} | ({name} if name else set())
        return scenelib.validate(raw, lang, lambda la, t: annotate(eng, la, t), gloss, known, lexlib.check_desk_svg)
    return check


async def prewarm(eng: Engine, d: dict):
    """Fetch + analyze reference audio for every line of a deck, yielding to live takes."""
    S.prewarming += 1
    try:
        lines = decklib.tts_texts(d)
        if S.ui_speed < 1:  # global 0.75x plays the natural slow take of every line: warm those first
            lines = [(t, r, True) for t, r, _ in lines] + [x for x in lines if not x[2]]
        jobs = [(t, {"main": S.ui_voice, "partner": decklib.other_voice(S.ui_voice)}.get(r, r), slow)
                for t, r, slow in dict.fromkeys(lines)]
        if any(c["type"] == "scene" for c in d["cards"]):  # a story has ~50 lines: download ahead, a few at a time
            gate = asyncio.Semaphore(4)

            async def fetch(text, voice, slow):
                async with gate:
                    with contextlib.suppress(Exception):  # offline: each line is fetched again on demand
                        await eng.tts.get(d["lang"], text, voice, slow)
            await asyncio.gather(*(fetch(*j) for j in jobs))
        for text, voice, slow in jobs:
            while S.inflight:
                await asyncio.sleep(0.05)
            await _safe_ref(eng, d["lang"], text, voice, slow)
    finally:
        S.prewarming -= 1


@app.get("/api/decks")
async def list_decks(include_tests: bool = False):
    await engine()
    ns = ns_of(include_tests)
    c = S.coach[ns]
    return {"demo": S.demo_decks, "demo_errors": S.demo_errors, "pushed": list(reversed(c.decks.values())),
            "active_deck_id": c.active, "progress": c.progress, "coach_messages": c.messages[-80:],
            "coach_state": coach_state(ns), "server_time": time.time()}


@app.post("/api/deck/push")
async def deck_push(request: Request, dry_run: bool = False, test: bool = False):
    body = await request.json()
    ns = ns_of(test or body.get("test"))
    eng = await engine()
    t0 = time.perf_counter()
    try:
        clean, warnings = await asyncio.to_thread(decklib.validate, body, lambda lang, text: annotate(eng, lang, text),
                                                  scene_checker(eng, ns))
    except decklib.DeckError as e:
        return JSONResponse(status_code=422, content={"detail": {
            "message": f"deck rejected: {len(e.errors)} problem(s); fix them all and push again",
            "errors": e.errors}})
    decklib.attach_word_glosses(clean, glossary_for(ns, clean["lang"]))
    warnings += await check_focus(eng, clean)
    ms = round((time.perf_counter() - t0) * 1000)
    if dry_run:
        return {"ok": True, "dry_run": True, "n_cards": len(clean["cards"]), "warnings": warnings, "validate_ms": ms,
                "deck": clean}
    did = await install_deck(ns, eng, clean, warnings)
    return {"ok": True, "deck_id": did, "n_cards": len(clean["cards"]), "warnings": warnings, "validate_ms": ms,
            "listeners": len(S.subscribers)}


async def install_deck(ns: str, eng: Engine, clean: dict, warnings: list[str]) -> str:
    """Put a validated deck on the Stage: it becomes the active round, the browser gets it over SSE
    and its reference audio is pre-warmed."""
    c = S.coach[ns]
    did = clean["id"] or f"deck-{uuid.uuid4().hex[:6]}"
    if any(d["id"] == did for d in S.demo_decks):
        did = f"{did}-{uuid.uuid4().hex[:4]}"
    clean.update(id=did, pushed=True, ts=time.time(), warnings=warnings)
    c.decks.pop(did, None)
    c.decks[did] = clean
    while len(c.decks) > MAX_PUSHED:
        old = next(iter(c.decks))
        c.decks.pop(old)
        c.progress.pop(old, None)
    c.progress[did] = new_progress()
    c.active = did
    c.live = []
    c.last_activity = time.time()  # idle time counts from the moment the round appears
    set_thinking(ns, False)
    # a fresh deck answers any pending "deck finished" wakeups; words the learner typed meanwhile stay queued
    c.queue = [e for e in c.queue if e["kind"] == "learner_message"]
    if ns == "real":
        persist()
        await broadcast("deck", {"deck": clean})
    if clean["coach_intro"]:
        await add_message(ns, "coach", clean["coach_intro"], quick_replies=clean["quick_replies"], deck_id=did)
    if ns == "real":
        await broadcast_state(force=True)
        spawn(prewarm(eng, clean))
    return did


LOCAL_PASS = {"cmn": 70, "pt-br": 76}


def local_deck_spec(ns: str, lang: str, cluster_id: str | None = None) -> dict | None:
    """A short self-practice round for when no Tutor is connected (Home Base / Trail): a Spine
    cluster's chunks, or what's due in the Lexicon topped up from the next cluster. Same Card
    primitives and validation as a Tutor deck, so takes and finished Cards feed the Lexicon."""
    lex, spine = S.lexicon[ns], spine_for(lang)
    items = lex.items(lang)
    by_key = {lexlib.match_key(i["text"]): i for i in items}
    sp = lex.spine_progress(lang, spine, items)
    pool: list[dict] = []
    if cluster_id:
        cl = next((c for c in (spine or {}).get("clusters", []) if c["id"] == cluster_id), None)
        if cl is None:
            return None
        title = f"Practice · {cl['title']}"
        rows = [{"text": it["text"], "gloss": it.get("gloss"), "seen": lexlib.match_key(it["text"]) in by_key,
                 "known": bool((by_key.get(lexlib.match_key(it["text"])) or {}).get("known"))} for it in cl["items"]]
        pool = [r for r in rows if not r["known"]] + [r for r in rows if r["known"]]
    else:
        due = sorted((i for i in items if i["due"]), key=lambda i: (i["status"] != "shaky", i["box"] == 0))
        pool = [{"text": i["text"], "gloss": i.get("gloss"), "seen": True, "known": False} for i in due]
        title = "Quick review"
        nxt = next((c for c in (sp or {}).get("clusters", []) if c["status"] == "next"), None)
        if len(pool) < 3 and nxt:
            cl = next(c for c in spine["clusters"] if c["id"] == nxt["id"])
            have = {lexlib.match_key(r["text"]) for r in pool}
            pool += [{"text": it["text"], "gloss": it.get("gloss"), "seen": lexlib.match_key(it["text"]) in by_key,
                      "known": False} for it in cl["items"] if lexlib.match_key(it["text"]) not in have]
            title = "Quick review" if len(due) >= 2 else f"Practice · {nxt['title']}"
    # 2+ syllable chunks only (CLAUDE.md §6), no unfinished "我要一杯…" frames as speaking targets
    pool = [r for r in pool if len(re.sub(r"[\W_]", "", r["text"])) >= 2]
    speakable = [r for r in pool if "…" not in r["text"]]
    if not speakable:
        return None
    pick = speakable[:4]
    new = [r for r in pick if not r["seen"]][:3]
    pass_score = LOCAL_PASS.get(lang, 75)
    cards: list[dict] = []
    if new:
        cards.append({"type": "teach", "items": [{"text": r["text"], **({"gloss": r["gloss"]} if r["gloss"] else {})} for r in new]})
    if len(pick) >= 2:
        ch = pick[:3]
        ans = random.randrange(len(ch))
        order = ch[1:ans + 1] + [ch[0]] + ch[ans + 1:]
        cards.append({"type": "listen_pick", "audio_text": ch[0]["text"], "answer_index": ans,
                      "choices": [{"label": r["text"], **({"sublabel": r["gloss"]} if r["gloss"] else {})} for r in order]})
    for r in pick[:3]:
        cards.append({"type": "shadow", "text": r["text"], **({"gloss": r["gloss"]} if r["gloss"] else {}), "pass_score": pass_score})
    cue = next((r for r in pick if r["gloss"]), None)
    if cue:
        cards.append({"type": "speak_from_cue", "cue": f"Say “{cue['gloss']}”", "target_text": cue["text"], "pass_score": pass_score})
    return {"lang": lang, "title": title, "style_tag": "self-practice", "coach_intro": "", "cards": cards,
            "quick_replies": ["Again, slower", "Something new"]}


@app.post("/api/deck/local")
async def deck_local(request: Request):
    """Home Base / Trail with no Tutor connected: build and start a self-practice round
    ({lang, cluster_id?}). 404 when there's nothing to practice yet (the page falls back to the intro)."""
    b = await request.json()
    ns, lang = ns_of(b.get("test")), _lang(b.get("lang") or "cmn")
    eng = await engine()
    spec = local_deck_spec(ns, lang, b.get("cluster_id") or None)
    if spec is None:
        raise HTTPException(404, "nothing to practice yet")
    ann = lambda lg, text: annotate(eng, lg, text)  # noqa: E731
    for _ in range(2):
        try:
            clean, warnings = await asyncio.to_thread(decklib.validate, spec, ann)
            break
        except decklib.DeckError as e:  # drop any Card the annotator can't score, then retry once
            bad = {x.get("card_index") for x in e.errors}
            spec = {**spec, "cards": [c for k, c in enumerate(spec["cards"]) if k not in bad]}
            if not spec["cards"]:
                raise HTTPException(404, "nothing to practice yet") from e
    else:
        raise HTTPException(404, "nothing to practice yet")
    decklib.attach_word_glosses(clean, glossary_for(ns, clean["lang"]))
    clean["self_practice"] = True
    did = await install_deck(ns, eng, clean, warnings)
    return {"ok": True, "deck_id": did, "deck": clean}


def new_progress() -> dict:
    return {"current": 0, "results": {}, "completed": False, "started": time.time()}


@app.post("/api/deck/card-event")
async def deck_card_event(request: Request):
    """Browser -> live per-card progress: 'view' (moved to a card), 'attempt', 'complete', 'summary'
    (reached the round summary), 'reset' (play again). Only 'view' / 'summary' / 'reset' move the
    current position, so a late 'complete' for the card just left can't drag progress backwards."""
    b = await request.json()
    ns = ns_of(b.get("test"))
    c = S.coach[ns]
    d = find_deck(ns, b.get("deck_id"))
    if d is None:
        raise HTTPException(404, f"unknown deck {b.get('deck_id')!r}")
    ev = b.get("event", "complete")
    if ev not in ("view", "attempt", "complete", "summary", "reset"):
        raise HTTPException(400, "event must be view | attempt | complete | summary | reset")
    pr = c.progress.setdefault(d["id"], new_progress())
    c.active = d["id"]
    c.last_activity = time.time()
    if ev == "reset":  # "Play again": start the deck over (also cancels a pending auto-complete)
        pr = c.progress[d["id"]] = new_progress()
    elif ev == "summary":
        pr["current"] = len(d["cards"])
        if not pr.get("completed"):
            grace = SUMMARY_GRACE_S
            if ns == "test" and isinstance(b.get("grace_s"), (int, float)):
                grace = max(0.0, min(float(b["grace_s"]), 60.0))
            pr["summary_at"] = token = time.time()
            spawn(auto_complete(ns, d["id"], token, grace))
    else:
        i = b.get("card_index")
        if not isinstance(i, int) or not 0 <= i < len(d["cards"]):
            raise HTTPException(400, "card_index out of range")
        if ev == "view":
            pr["current"] = i
        elif b.get("outcome") is not None:
            prev = pr["results"].get(str(i), {})
            if ev == "complete" and prev.get("status") not in ("passed", "struggled", "skipped"):
                await lexicon_complete(ns, d, i, b.get("status") or "passed", b["outcome"])
            status = b.get("status") or ("passed" if ev == "complete" else "in_progress")
            if ev == "attempt" and prev.get("status") in ("passed", "struggled", "skipped"):
                status = prev["status"]  # re-practising a finished card keeps its verdict
            pr["results"][str(i)] = {"type": d["cards"][i]["type"], "status": status, "outcome": b["outcome"],
                                     "ts": time.time()}
            c.live = [r for r in c.live if r["i"] != i] + [decklib.live_row(d, i, status, b["outcome"])]
            del c.live[:-LIVE_MAX]
    pr["updated"] = time.time()
    if ns == "real":
        persist()
    return {"ok": True, "progress": decklib.progress_summary(d, pr)}


async def auto_complete(ns: str, deck_id: str, token: float, delay: float):
    """The learner reached the round summary and didn't tap Continue or a chip within the grace
    period (or closed the tab): tell the coach the deck is finished anyway."""
    await asyncio.sleep(delay)
    await S.ready.wait()  # demo decks are only known once the engine has booted
    c = S.coach[ns]
    pr = c.progress.get(deck_id)
    if not pr or pr.get("completed") or pr.get("summary_at") != token:
        return  # already reported, or the learner started the deck over
    if c.active != deck_id and any(d == deck_id for d in c.decks):
        return  # the Tutor already pushed a newer round: a late report would leak into its wait
    await queue_event(ns, "deck_completed", "", deck_id, None, auto=True)


def _compact_weak(w: dict) -> dict:
    return {"phones": [{k: p[k] for k in ("lang", "phone", "n", "error_rate", "top_substitutions")}
                       for p in w["phones"] if p["error_rate"] > 0][:5],
            "tones": [t for t in w["tones"] if t["miss_rate"] > 0][:3],
            "minimal_pairs": [m for m in w["minimal_pairs"] if m["pass_rate"] < 1][:3]}


async def wait_payload(ns: str, events: list[dict]) -> dict:
    c = S.coach[ns]
    did = next((e["deck_id"] for e in reversed(events) if e.get("deck_id")), None) or c.active
    d = find_deck(ns, did)
    pr = c.progress.get(did, {}) if d else {}
    done = any(e["kind"] == "deck_completed" for e in events)
    msgs = [e["message"] for e in events if e.get("message")]
    out = {"status": "deck_completed" if done else "learner_message",
           "learner_message": "\n".join(msgs) or ("continue" if done else ""),
           "events": [{"kind": e["kind"], "message": e.get("message"), "card_index": e.get("card_index"),
                       "auto": e.get("auto", False), "age_s": round(time.time() - e["ts"], 1)} for e in events]}
    if d:
        out.update(deck_id=d["id"], deck_title=d["title"], deck_lang=d["lang"],
                   progress=decklib.progress_summary(d, pr), card_results=decklib.compact_results(d, pr))
    out["recent_weaknesses"] = _compact_weak(await weaknesses(window=30))
    auto = done and not msgs and all(e.get("auto") for e in events if e["kind"] == "deck_completed")
    out["instruction"] = (
        ("The learner reached the round summary but didn't pick a steering chip (they may have stepped away). "
         if auto else "The learner finished the deck. ") +
        "Read card_results + learner_message and push the next deck with push_deck_and_wait (adapt style/difficulty "
        "to what they asked). Say nothing in the terminal."
        if done else
        "The learner typed in the Coach Bar mid-deck. Answer with send_coach_message (keeps their deck), or push a "
        "new deck if they asked for a change. Say nothing in the terminal.")
    if d and not done and any(c_["type"] == "scene" for c_ in d["cards"]):
        out["instruction"] += (
            " They're mid-story: card_results[0].story has the recent lines and `now`, what they're being asked. If they "
            "ask about something else, just answer. If they ask for the thing they're working out, nudge first (what to "
            "listen for) without naming the answer or quoting a line marked hidden; if they ask again or say to just "
            "tell them, tell them and say how they could have heard it.")
    c.live = []
    return out


async def queue_event(ns: str, kind: str, msg: str, deck_id: str | None, card_index, auto: bool = False) -> dict:
    """Hand a learner event to the coach's long-poll. 'deck_completed' for a deck that was already
    reported turns into a steering message (merged into the undelivered report when possible)."""
    c = S.coach[ns]
    d = find_deck(ns, deck_id)
    delivered_as = kind
    if kind == "deck_completed" and d and c.progress.get(d["id"], {}).get("completed"):
        pending = next((e for e in c.queue if e["kind"] == "deck_completed" and e.get("deck_id") == d["id"]), None)
        if not msg or msg == "continue":
            return {"queued": False, "already_completed": True, "delivered_as": None, **_attach(ns)}
        if pending is not None:  # coach hasn't picked the report up yet: ride along with it
            pending["message"] = msg
            pending["auto"] = False
            await add_message(ns, "learner", msg, deck_id=d["id"], kind="deck_completed")
            return await _woke(ns, "deck_completed")
        kind = delivered_as = "learner_message"
    if kind == "deck_completed" and d:
        pr = c.progress.setdefault(d["id"], new_progress())
        pr["completed"] = True
        pr["current"] = len(d["cards"])
        if ns == "real":
            await broadcast("deck_completed", {"deck_id": d["id"], "auto": auto})
        if d.get("pushed") and c.active and c.active != d["id"]:
            # an older round finished after the Tutor pushed a new one: never hand its report to the
            # new deck's wait; a steering chip tapped on it still reaches the Tutor as a message
            if not msg or msg == "continue":
                if ns == "real":
                    persist()
                return {"queued": False, "stale": True, "delivered_as": None, **_attach(ns)}
            kind = delivered_as = "learner_message"
    if msg:
        await add_message(ns, "learner", msg, deck_id=deck_id, kind=kind)
    elif kind == "deck_completed":
        await add_message(ns, "system", f"Finished “{d['title'] if d else deck_id}”", deck_id=deck_id)
    c.queue.append({"kind": kind, "message": msg, "deck_id": deck_id, "card_index": card_index, "auto": auto,
                    "ts": time.time()})
    del c.queue[:-20]
    return await _woke(ns, delivered_as)


def _attach(ns: str) -> dict:
    st = coach_state(ns)
    return {"coach_attached": st["attached"], "coach_waiting": st["waiting"]}


async def _woke(ns: str, delivered_as: str) -> dict:
    c = S.coach[ns]
    att = _attach(ns)
    if att["coach_attached"]:
        set_thinking(ns, True)
    c.wake.set()
    if ns == "real":
        persist()
        await broadcast_state()
    return {"queued": True, "delivered_as": delivered_as, **att}


@app.post("/api/session/respond")
async def session_respond(request: Request):
    b = await request.json()
    ns = ns_of(b.get("test"))
    kind = b.get("kind") or b.get("event") or "learner_message"
    if kind not in ("deck_completed", "learner_message"):
        raise HTTPException(400, "kind must be deck_completed or learner_message")
    msg = (b.get("message") or "").strip()[:2000]
    if kind == "learner_message" and not msg:
        raise HTTPException(400, "empty message")
    S.coach[ns].last_activity = time.time()
    return await queue_event(ns, kind, msg, b.get("deck_id") or S.coach[ns].active, b.get("card_index"))


@app.post("/api/session/coach-message")
async def session_coach_message(request: Request):
    b = await request.json()
    ns = ns_of(b.get("test"))
    text = (b.get("text") or "").strip()
    if not text:
        raise HTTPException(400, "empty text")
    qr = b.get("quick_replies")
    qr = [q.strip()[:60] for q in qr if isinstance(q, str) and q.strip()][:6] if isinstance(qr, list) else None
    m = await add_message(ns, "coach", text[:4000], quick_replies=qr, deck_id=S.coach[ns].active)
    set_thinking(ns, bool(b.get("thinking")))
    if ns == "real":
        persist()
        await broadcast_state(force=True)
    return {"ok": True, "message_id": m["id"], "listeners": len(S.subscribers)}


def still_working(ns: str) -> dict:
    c = S.coach[ns]
    d = find_deck(ns, c.active)
    idle = round(time.time() - c.last_activity)
    out = {"status": "still_working", "idle_s": idle}
    if d:
        pr = c.progress.get(d["id"], {})
        prog = decklib.progress_summary(d, pr)
        cur = min(pr.get("current", 0), len(d["cards"]) - 1)
        out.update(deck_id=d["id"], progress=prog,
                   live={"on_card": None if prog["on_summary"] else {"i": cur, "type": d["cards"][cur]["type"],
                                                                     "text": decklib.card_text(d["cards"][cur])[:80]},
                         "since_last_check": c.live})
    c.live = []
    if idle >= IDLE_NUDGE_S:
        out["instruction"] = (
            f"The learner has been idle for {idle // 60} min (no card activity or messages). Send ONE short, friendly "
            "nudge with send_coach_message(text, wait=False) if you haven't already, then stop polling: end your turn "
            "with one terminal line like 'Paused. Say resume when you're back.' Don't call wait_for_learner again "
            "until the user says resume.")
    else:
        out["instruction"] = (
            "The learner is still working through the deck in the browser. `live.since_last_check` lists what they "
            "did since your last check (scores, flagged sounds, tone misses). Usually just call wait_for_learner() "
            "again immediately with NO chat output. Only interject (send_coach_message) if the same miss repeats on "
            "3+ takes of one card and a single physical cue would unblock them.")
    return out


def stale_completion(c: Coach, e: dict) -> bool:
    """A 'deck finished' event for a deck other than the one now on the Stage (the Tutor pushed a
    newer round since): dropped so it can't be misread as the new deck finishing instantly."""
    return e["kind"] == "deck_completed" and bool(c.active) and e.get("deck_id") not in (None, c.active)


@app.get("/api/session/wait")
async def session_wait(timeout_s: float = 40.0, test: bool = False):
    """Long-poll for the coach: returns as soon as the learner finishes a deck or sends a message,
    else 'still_working' (with live mid-deck telemetry) after timeout_s (keep it under the MCP
    client's tool timeout)."""
    ns = ns_of(test)
    c = S.coach[ns]
    timeout_s = max(0.0, min(float(timeout_s), WAIT_MAX_S))
    deadline = time.monotonic() + timeout_s
    c.waiters += 1
    c.last_wait = time.time()
    if ns == "real":
        await broadcast_state()
    events: list[dict] = []
    try:
        while True:
            now = time.time()
            events = [e for e in c.queue if now - e["ts"] < EVENT_MAX_AGE_S and not stale_completion(c, e)]
            c.queue = []
            if events:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0 or S.closing:
                break
            c.wake.clear()  # no await since the queue check, so no wakeup can be lost here
            try:
                await asyncio.wait_for(c.wake.wait(), timeout=remaining)
            except asyncio.TimeoutError:
                pass
    finally:
        c.waiters -= 1
        c.last_wait = time.time()
    if events:
        set_thinking(ns, True)
        out = await wait_payload(ns, events)
    elif S.closing:
        return {"status": "server_stopped",
                "instruction": "The pronunciation server was stopped (Ctrl+C). Stop polling and tell the user in one "
                               "terminal line that the session is paused: restart ./run.sh, then say resume."}
    else:
        set_thinking(ns, False)
        out = still_working(ns)
    if ns == "real":
        await broadcast_state()
    return out


# --------------------------------------------------------------------- Phase 1: Lexicon + Spine


def spine_for(lang: str) -> dict | None:
    if lang not in S.spines:
        try:
            S.spines[lang] = lexlib.load_spine(ROOT, lang)
        except Exception as e:  # noqa: BLE001 - a broken spine file must not take the server down
            print(f"[server] spine {lang} unreadable: {e}", flush=True)
            S.spines[lang] = None
    return S.spines[lang]


def glossary_for(ns: str, lang: str) -> dict[str, str]:
    """Word -> short English gloss for hover tooltips on speaking Cards.
    Priority (lowest -> highest): bundled glossary < Spine chunks < learner's Lexicon + target_name."""
    if lang not in S.glossaries:
        p = ROOT / "spines" / f"{lang.replace('-', '_')}_glossary.json"
        try:
            S.glossaries[lang] = json.loads(p.read_text()) if p.exists() else {}
        except Exception:  # noqa: BLE001
            S.glossaries[lang] = {}
    out = dict(S.glossaries[lang])
    sp = spine_for(lang)
    if sp:
        for cl in sp.get("clusters", []):
            for it in cl.get("items", []):
                k = (it.get("text") or "").rstrip("…").strip()
                if k and it.get("gloss"):
                    out[k] = it["gloss"]
    lex = S.lexicon.get(ns)
    if lex:
        for it in lex.items(lang):
            k = (it.get("text") or "").rstrip("…").strip()
            if k and it.get("gloss"):
                out[k] = it["gloss"]
        prof = lex.profile(lang, compact=True)
        tn = (prof.get("target_name") or "").strip()
        if tn and prof.get("name"):
            out[tn] = f"{prof['name']} (your name)"
    return out


def card_gloss(c: dict) -> str | None:
    t = c["type"]
    if t == "shadow":
        return c.get("gloss") or None
    if t in ("speak_from_cue", "chunk_build"):
        return c.get("cue") or None
    if t == "listen_pick":
        ai = c.get("answer_index")
        ch = c["choices"][ai] if isinstance(ai, int) and 0 <= ai < len(c["choices"]) else {}
        return ch.get("sublabel") or None
    return None


def card_lexicon_texts(c: dict) -> list[tuple[str, dict | None, str | None]]:
    """(phrase, annotation, gloss) a finished card puts into the Lexicon. minimal_pair (isolated
    contrast words), custom_widget and input_choice are not vocabulary; the Tutor saves names
    and other choices explicitly with save_learner_note."""
    t = c["type"]
    if t == "teach":
        return [(it["text"], it.get("ann"), it.get("gloss")) for it in c["items"]]
    if t == "listen_pick":
        return [(c["audio_text"], c.get("ann"), card_gloss(c))]
    if t == "chunk_build":
        return [(c["sentence"], c.get("ann"), card_gloss(c))]
    if t == "shadow":
        return [(c["text"], c.get("ann"), card_gloss(c))]
    if t == "speak_from_cue":
        return [(c["target_text"], c.get("ann"), card_gloss(c))]
    if t == "scene":
        return [(w["text"], None, w["gloss"]) for w in c["new_words"]]
    return []


async def lexicon_changed(ns: str, lang: str):
    if ns == "real":
        await broadcast("lexicon", {"lang": lang, "stats": S.lexicon[ns].stats(lang)})


def _lex_ns(ns: str, fields: dict | None = None) -> str | None:
    """Which store a deck event writes to: test traffic -> the in-memory test store; on the real
    channel only the learner's own takes count (not verify / debug TTS takes)."""
    if ns == "test":
        return "test"
    if fields is not None and fields.get("source", "ui") != "ui":
        return None
    return "real"


async def lexicon_take(ns: str, card: dict, fields: dict, res: dict):
    """A speaking take scored on a deck card: log it against the card's phrase. Never fails the take."""
    lns = _lex_ns(ns, fields)
    if lns is None or card["type"] not in ("shadow", "speak_from_cue", "teach"):
        return
    try:
        lang, text = res["lang"], (fields.get("text") or res.get("text") or "").strip()
        pass_score = card.get("pass_score", decklib.DEFAULT_PASS["shadow"])
        fo = res.get("focus")
        passed = res["overall_score"] >= pass_score and not (fo and fo.get("gate") and not fo.get("ok"))
        issue = lexlib.issue_from_result(res)
        if not passed and not issue:
            issue = f"focus {fo['text']}" if fo and not fo.get("ok") else None
        ann = next((a for t, a, _ in card_lexicon_texts(card) if lexlib.norm_text(t) == lexlib.norm_text(text)), None)
        hit = lexlib.spine_item(spine_for(lang), text)
        S.lexicon[lns].record_take(lang, text, passed, res["overall_score"], issue, card["type"],
                                   reading=(hit[1].get("reading") if hit else None) or lexlib.reading_from_ann(lang, ann),
                                   gloss=(hit[1].get("gloss") if hit else None) or card_gloss(card),
                                   cluster_id=hit[0]["id"] if hit else None)
        await lexicon_changed(lns, lang)
    except Exception as e:  # noqa: BLE001
        print(f"[server] lexicon take capture failed: {e}", flush=True)


async def lexicon_complete(ns: str, d: dict, i: int, status: str, outcome: dict):
    """A deck card finished (first time): Leitner-review its phrase (+ Spine items inside it)."""
    lns = _lex_ns(ns)
    c = d["cards"][i]
    if c["type"] == "explain" and status in ("passed", "struggled"):
        try:
            S.lexicon[lns].save_concept(d["lang"], c["concept_id"], c["title"], c.get("summary"), c.get("sections"),
                                        [{**x, "reading": lexlib.reading_from_ann(d["lang"], x.get("ann"))}
                                         for x in c.get("examples") or []])
            await lexicon_changed(lns, d["lang"])
        except Exception as e:  # noqa: BLE001
            print(f"[server] concept capture failed: {e}", flush=True)
        return
    if status not in ("passed", "struggled") or not card_lexicon_texts(c):
        return
    try:
        lex, lang, spine = S.lexicon[lns], d["lang"], spine_for(d["lang"])
        kind = {"listen_pick": "listen", "chunk_build": "build"}.get(c["type"], "spoken")
        if c["type"] == "scene":  # a story only ever adds: its new words, and sentences built first try
            for w in c["new_words"]:
                lex.expose(lang, w["text"], w["words"][0]["reading"], w["gloss"])
            built = {b["answer"]: b for b in c["beats"] if b["beat"] == "build"}
            for b in (outcome.get("story") or {}).get("builds") or []:
                if b.get("tries") == 1 and b.get("answer") in built:
                    lex.capture(lang, b["answer"], "pass", kind="build", gloss=built[b["answer"]]["prompt"], spine=spine,
                                ann=annotate(S.engine, lang, b["answer"]), card_type="scene")
            await lexicon_changed(lns, lang)
            return
        for text, ann, gloss in card_lexicon_texts(c):
            if c["type"] == "teach":
                outcome_kind, issue = "expose", None
            else:
                outcome_kind = "pass" if status == "passed" else "miss"
                issue = None
                if outcome_kind == "miss":
                    issue = ((outcome.get("tone_misses") or [None])[0] or
                             {"listen_pick": "misheard in listen & pick", "chunk_build": "word order (build)"}.get(c["type"]) or
                             ("peeked at the answer" if outcome.get("peeked") else None))
            lex.capture(lang, text, outcome_kind, kind=kind, ann=ann, gloss=gloss, spine=spine, issue=issue,
                        score=outcome.get("best_score"), card_type=c["type"])
        await lexicon_changed(lns, lang)
    except Exception as e:  # noqa: BLE001
        print(f"[server] lexicon capture failed: {e}", flush=True)


def _lang(lang: str) -> str:
    if lang not in decklib.LANGS:
        raise HTTPException(400, f"lang must be one of {decklib.LANGS}")
    return lang


@app.get("/api/lexicon")
async def get_lexicon(lang: str = "cmn", test: bool = False):
    """Everything the browser's Lexicon & Spine drawer shows."""
    lang, lex = _lang(lang), S.lexicon[ns_of(test)]
    items = lex.items(lang)
    keep = ("text", "reading", "gloss", "cluster_id", "box", "status", "due", "due_in_days", "last_issue", "seen_count",
            "spoken_attempts", "spoken_passes", "listen_passes", "last_score", "last_seen_at", "next_due_at")
    return {"lang": lang, "stats": lex.stats(lang, items), "profile": lex.profile(lang),
            "items": [{k: it[k] for k in keep} for it in items], "concepts": lex.concepts(lang),
            "spine": lex.spine_progress(lang, spine_for(lang), items)}


@app.get("/api/learner/state")
async def learner_state(lang: str = "cmn", test: bool = False):
    """Compact (~200 token) Tutor briefing: profile, stats, due items, weak spots, concepts already
    explained (concepts_covered, last 15), next Spine cluster."""
    lang = _lang(lang)
    return S.lexicon[ns_of(test)].state(lang, spine_for(lang))


@app.post("/api/lexicon/upsert")
async def lexicon_upsert(request: Request):
    """Explicit Tutor saves: {lang, profile?: {key: value}, items?: [{text, reading?, gloss?, cluster_id?}],
    concepts?: [{concept_id?, title, summary?, sections?: [{heading?, text}], examples?: [{text, gloss?, tag?}]}]}."""
    b = await request.json()
    ns, lang = ns_of(b.get("test")), _lang(b.get("lang"))
    lex, prof, items = S.lexicon[ns], b.get("profile"), b.get("items")
    errors = []
    concepts = _clean_concepts(lang, b.get("concepts"), errors)
    if prof is not None and not isinstance(prof, dict):
        errors.append({"field": "profile", "error": "profile must be an object {key: value}"})
    if isinstance(prof, dict) and prof.get(lexlib.DESK_SVG_KEY) not in (None, ""):
        svg, why = lexlib.check_desk_svg(prof[lexlib.DESK_SVG_KEY])
        if svg is None:
            raise HTTPException(400, f"desk_doodle_svg rejected (nothing saved): {why}")
        prof = {**prof, lexlib.DESK_SVG_KEY: svg}
    if items is not None and not isinstance(items, list):
        errors.append({"field": "items", "error": "items must be a list of {text, reading?, gloss?}"})
    clean = []
    for k, it in enumerate(items if isinstance(items, list) else []):
        it = {"text": it} if isinstance(it, str) else it
        text = lexlib.norm_text(it.get("text") if isinstance(it, dict) else "")
        if not text or len(text) > decklib.MAX_TEXT:
            errors.append({"field": f"items[{k}].text", "error": "need non-empty text (max 200 chars)", "text": text})
        elif lang == "cmn" and decklib._LATIN_OR_DIGIT.search(text):
            errors.append({"field": f"items[{k}].text", "error": "cmn text must be hanzi only (put pinyin in reading)",
                           "text": text})
        else:
            clean.append({**it, "text": text})
    if errors:
        return JSONResponse(status_code=422, content={"detail": {"message": "nothing saved", "errors": errors}})
    if prof:
        lex.set_profile(lang, prof)
    eng = S.engine if S.ready.is_set() else None
    saved = []
    for it in clean:
        reading = it.get("reading") if isinstance(it.get("reading"), str) else None
        if not reading and eng is not None:
            with contextlib.suppress(Exception):
                reading = lexlib.reading_from_ann(lang, annotate(eng, lang, it["text"]))
        hit = lexlib.spine_item(spine_for(lang), it["text"])
        row = lex.expose(lang, it["text"], reading or (hit[1].get("reading") if hit else None),
                         (it.get("gloss") if isinstance(it.get("gloss"), str) else None) or (hit[1].get("gloss") if hit else None),
                         it.get("cluster_id") or (hit[0]["id"] if hit else None), overwrite=True)
        saved.append({k: row[k] for k in ("text", "reading", "gloss", "box", "status")})
    saved_c = [lex.save_concept(lang, **c) for c in concepts]
    await lexicon_changed(ns, lang)
    out = {"ok": True, "profile": lex.profile(lang, compact=True), "items": saved, "stats": lex.stats(lang)}
    if concepts:
        out["concepts"] = [{k: c[k] for k in ("id", "title", "summary", "seen_count")} for c in saved_c if c]
    return out


def _clean_concepts(lang: str, raw, errors: list) -> list[dict]:
    """Validate Tutor-saved concept notes with the explain Card's own rules (title, 1-4 sections,
    <= 1600 chars, 0-6 examples). Examples get their reading when the engine is up."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        errors.append({"field": "concepts", "error": "concepts must be a list of {concept_id?, title, summary?, sections, examples?}"})
        return []
    eng = S.engine if S.ready.is_set() else None
    out = []
    for k, x in enumerate(raw):
        if not isinstance(x, dict):
            errors.append({"field": f"concepts[{k}]", "error": "concept must be an object"})
            continue
        if not x.get("sections") and isinstance(x.get("summary"), str) and x["summary"].strip():
            x = {**x, "sections": [{"text": x["summary"]}]}   # a one-line note is fine
        c, errs = {}, []

        def tl(_i, _t, field, text, required=True):
            text = text.strip() if isinstance(text, str) else ""
            if not text or len(text) > decklib.MAX_TEXT:
                errs.append((field, "need non-empty text (max 200 chars)", text))
            elif lang == "cmn" and decklib._LATIN_OR_DIGIT.search(text):
                errs.append((field, "cmn example text must be hanzi only", text))
            elif eng is not None:
                with contextlib.suppress(Exception):
                    return annotate(eng, lang, text)
            return None

        decklib._explain(c, x, lang, k, "explain", lambda _i, _t, f, m, t=None: errs.append((f, m, t)), tl)
        for f, m, t in errs:
            errors.append({"field": f"concepts[{k}].{f}", "error": m, **({"text": t} if t is not None else {})})
        if not errs:
            out.append({"concept_id": c["concept_id"], "title": c["title"], "summary": c["summary"], "sections": c["sections"],
                        "examples": [{**e, "reading": lexlib.reading_from_ann(lang, e.get("ann"))} for e in c["examples"]]})
    return out


@app.post("/api/lexicon/reset")
async def lexicon_reset(request: Request):
    """Wipe the isolated test store (verify scripts). The learner's real store can't be reset here."""
    b = await request.json()
    if ns_of(b.get("test")) != "test":
        raise HTTPException(403, "only the test store (test=true) can be reset over HTTP")
    S.lexicon["test"].reset()
    return {"ok": True}


# --------------------------------------------------------------------- dev tracing (local only)
# The browser batches UI events (card open/close, audio plays, recording, takes, actions, JS errors)
# into an in-memory ring buffer per channel, plus its latest state snapshot. Nothing is persisted
# or sent anywhere: it exists so the Tutor / a developer can see what the page actually did.
TRACE_MAX = 2000


class Trace:
    def __init__(self):
        self.events: collections.deque = collections.deque(maxlen=TRACE_MAX)
        self.seq = 0
        self.dropped = 0
        self.state: dict | None = None
        self.state_at = 0.0

    def add(self, events: list, state):
        for e in events[:500]:
            if not isinstance(e, dict):
                continue
            self.seq += 1
            if len(self.events) == self.events.maxlen:
                self.dropped += 1
            ev = {k: v for k, v in e.items() if k not in ("seq", "rx")}
            ev.update(seq=self.seq, rx=round(time.time(), 3))
            self.events.append(ev)
        if isinstance(state, dict):
            self.state, self.state_at = state, time.time()


TRACES = {"real": Trace(), "test": Trace()}
# Browser trace kinds that mean a learner is at the page (listening, opening Cards, pressing keys or
# buttons): they reset the Tutor's idle clock like a take or a card event does.
ACTIVITY_TRACE_KINDS = {"audio_play", "play_start", "card_open", "key", "click", "action", "rec_start", "speed_change",
                        "lexicon_tab", "view"}


@app.post("/api/debug/trace")
async def debug_trace_post(request: Request):
    b = await request.json()
    ev = b.get("events")
    if not isinstance(ev, list):
        raise HTTPException(400, "events must be a list")
    ns = ns_of(b.get("test"))
    t = TRACES[ns]
    t.add(ev, b.get("state"))
    if any(isinstance(e, dict) and e.get("kind") in ACTIVITY_TRACE_KINDS for e in ev):
        S.coach[ns].last_activity = time.time()
    return {"ok": True, "seq": t.seq}


@app.get("/api/debug/trace")
async def debug_trace_get(limit: int = 40, since: int = 0, kind: str = "", test: bool = False):
    """Newest-last slice of the browser trace. `since` = last seq you saw; `kind` = comma list filter."""
    t = TRACES[ns_of(test)]
    kinds = {k.strip() for k in kind.split(",") if k.strip()}
    ev = [e for e in t.events if e["seq"] > since and (not kinds or e.get("kind") in kinds)]
    limit = max(1, min(int(limit), TRACE_MAX))
    return {"events": ev[-limit:], "n_matched": len(ev), "last_seq": t.seq, "buffer": len(t.events),
            "buffer_max": TRACE_MAX, "dropped": t.dropped}


@app.get("/api/debug/state")
async def debug_state(test: bool = False):
    """One-glance snapshot: what the server thinks is on the Stage vs. what the browser last reported."""
    ns = ns_of(test)
    c, t = S.coach[ns], TRACES[ns]
    d = find_deck(ns, c.active)
    pr = c.progress.get(c.active or "", {})
    cur = pr.get("current")
    card = d["cards"][cur] if d and isinstance(cur, int) and cur < len(d["cards"]) else None
    return {
        "server": {"active_deck": c.active, "deck_title": d and d.get("title"), "n_cards": d and len(d["cards"]),
                   "current_card": cur, "card_type": card and card["type"], "deck_completed": bool(pr.get("completed")),
                   "ready": S.ready.is_set(), "sse_listeners": len(S.subscribers)},
        "tutor": {**coach_state(ns), "queued_events": len(c.queue), "idle_s": round(time.time() - c.last_activity, 1)},
        "browser": {"state": t.state, "age_s": round(time.time() - t.state_at, 1) if t.state_at else None,
                    "last_seq": t.seq},
    }


async def watch_web():
    """Dev auto-reload: tell open pages when a file in web/ changes (the page acts only in Dev mode)."""
    def snap():
        return {p.name: p.stat().st_mtime_ns for p in (ROOT / "web").glob("*") if p.is_file()}
    last = await asyncio.to_thread(snap)
    while not S.closing:
        await asyncio.sleep(0.5)
        try:
            cur = await asyncio.to_thread(snap)
        except OSError:
            continue
        changed = sorted(k for k in cur.keys() | last.keys() if cur.get(k) != last.get(k))
        last = cur
        if changed:
            await broadcast("reload", {"files": changed})


@app.get("/api/events")
async def events(request: Request):
    q: asyncio.Queue = asyncio.Queue(maxsize=100)
    S.subscribers.add(q)

    async def gen():
        try:
            yield "event: hello\ndata: {}\n\n"
            while not S.closing:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                if msg is None:  # shutting down
                    break
                yield msg
        finally:
            S.subscribers.discard(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


if __name__ == "__main__":
    # Ctrl+C ends SSE streams and long-polls first (begin_shutdown), so an open tab or a waiting coach never blocks shutdown
    Server(uvicorn.Config(app, host=HOST, port=PORT, log_level="warning", timeout_graceful_shutdown=3)).run()
    # Shutdown is complete and everything is on disk; skip the interpreter's ~2 s teardown of the
    # model (torch / MPS buffers), which only delays getting the prompt back.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
