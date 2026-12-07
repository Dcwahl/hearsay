#!/usr/bin/env python3
"""Pronunciation loop: resident model server on http://127.0.0.1:8787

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
SESSION_FILE = ROOT / "recordings" / "session" / "coach_state.json"
WAIT_MAX_S = 55.0     # long-poll ceiling; MCP clients default to 40 s
ATTACH_S = 90.0       # a coach that long-polled this recently counts as connected
THINK_MAX_S = 300.0   # "coach is building..." spinner gives up after this
EVENT_MAX_AGE_S = 1800.0  # undelivered deck_completed / messages older than this are dropped
MAX_PUSHED = 30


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
        self.prewarming = 0  # background reference-audio jobs running (verify waits for 0)
        # "real" = the learner's browser; "test" = verify scripts (never shown, never persisted)
        self.coach = {"real": Coach(), "test": Coach()}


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


@contextlib.asynccontextmanager
async def lifespan(_app):
    await startup()
    yield


app = FastAPI(title="pronunciation-loop", lifespan=lifespan)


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
        asyncio.create_task(coach_watch())
        if KEEPWARM_S > 0:
            asyncio.create_task(keep_warm())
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

    asyncio.create_task(boot())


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
            tones.append({"syllable": u["text"], "pinyin": u.get("pinyin"), "expected": u["tones_ok"],
                          "detected": te["detected_tone"], "ok": te["tone_ok"], "p_ok": te.get("p_ok"),
                          "prev_tone": r["units"][u["i"] - 1]["tone"] if u["i"] > 0 else None})
    return {**base, "text": r.get("text"), "overall_score": r.get("overall_score"), "per": r.get("per"),
            "mean_gop": r.get("mean_gop"), "tone_accuracy": r.get("tone_accuracy"), "recognized": r.get("recognized"),
            "expected_ipa": r.get("expected_ipa"), "flagged": flagged,
            "tone_misses": [t for t in tones if not t["ok"]], "tones": tones}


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


@app.middleware("http")
async def no_cache_web(request: Request, call_next):
    resp = await call_next(request)
    if request.url.path.startswith("/web/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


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
    out = {"ipa": e.ipa}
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
        asyncio.create_task(_safe_ref(eng, lang, text, voice, slow))
    baseline = resolve_baseline(f)
    try:
        with busy():
            res = await asyncio.to_thread(eng.analyze, lang, text, x, baseline, ref)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    track_rolling(x, f)
    res["timing_ms"]["server_total"] = round((time.perf_counter() - t0) * 1000)
    res["ref"] = {"audio_url": ref["audio_url"], "voice": ref["voice"]} if ref else None
    aid, res = save_take(x, res, "shadow", f)
    summ = summarize(res)
    S.attempts.append(summ)
    await broadcast("attempt", summ)
    return JSONResponse(res)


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
        asyncio.create_task(_safe_ref(eng, lang, t, "female", False))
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


async def prewarm(eng: Engine, d: dict):
    """Fetch + analyze reference audio for every line of a deck, yielding to live takes."""
    S.prewarming += 1
    try:
        for text, role, slow in decklib.tts_texts(d):
            voice = S.ui_voice if role == "main" else decklib.other_voice(S.ui_voice)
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
        clean, warnings = await asyncio.to_thread(decklib.validate, body, lambda lang, text: annotate(eng, lang, text))
    except decklib.DeckError as e:
        return JSONResponse(status_code=422, content={"detail": {
            "message": f"deck rejected: {len(e.errors)} problem(s); fix them all and push again",
            "errors": e.errors}})
    ms = round((time.perf_counter() - t0) * 1000)
    if dry_run:
        return {"ok": True, "dry_run": True, "n_cards": len(clean["cards"]), "warnings": warnings, "validate_ms": ms,
                "deck": clean}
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
    c.progress[did] = {"current": 0, "results": {}, "completed": False, "started": time.time()}
    c.active = did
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
        asyncio.create_task(prewarm(eng, clean))
    return {"ok": True, "deck_id": did, "n_cards": len(clean["cards"]), "warnings": warnings, "validate_ms": ms,
            "listeners": len(S.subscribers)}


@app.post("/api/deck/card-event")
async def deck_card_event(request: Request):
    """Browser -> live per-card progress: event 'view' (moved to card), 'attempt', 'complete', 'summary'."""
    b = await request.json()
    ns = ns_of(b.get("test"))
    c = S.coach[ns]
    d = find_deck(ns, b.get("deck_id"))
    if d is None:
        raise HTTPException(404, f"unknown deck {b.get('deck_id')!r}")
    ev = b.get("event", "complete")
    pr = c.progress.setdefault(d["id"], {"current": 0, "results": {}, "completed": False, "started": time.time()})
    c.active = d["id"]
    if ev == "reset":  # "Play again": start the deck over
        pr = c.progress[d["id"]] = {"current": 0, "results": {}, "completed": False, "started": time.time()}
    elif ev == "summary":
        pr["current"] = len(d["cards"])
    else:
        i = b.get("card_index")
        if not isinstance(i, int) or not 0 <= i < len(d["cards"]):
            raise HTTPException(400, "card_index out of range")
        pr["current"] = i
        if ev in ("attempt", "complete") and b.get("outcome") is not None:
            prev = pr["results"].get(str(i), {})
            status = b.get("status") or ("passed" if ev == "complete" else "in_progress")
            if ev == "attempt" and prev.get("status") in ("passed", "struggled", "skipped"):
                status = prev["status"]  # re-practising a finished card keeps its verdict
            pr["results"][str(i)] = {"type": d["cards"][i]["type"], "status": status, "outcome": b["outcome"],
                                     "ts": time.time()}
    pr["updated"] = time.time()
    if ns == "real":
        persist()
    return {"ok": True, "progress": decklib.progress_summary(d, pr)}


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
    out = {"status": "deck_completed" if done else "learner_message",
           "learner_message": "\n".join(e["message"] for e in events if e.get("message")),
           "events": [{"kind": e["kind"], "message": e.get("message"), "card_index": e.get("card_index"),
                       "age_s": round(time.time() - e["ts"], 1)} for e in events]}
    if d:
        out.update(deck_id=d["id"], deck_title=d["title"], deck_lang=d["lang"],
                   progress=decklib.progress_summary(d, pr), card_results=decklib.compact_results(d, pr))
    out["recent_weaknesses"] = _compact_weak(await weaknesses(window=30))
    out["instruction"] = (
        "The learner finished the deck. Read card_results + learner_message and push the next deck with "
        "push_deck_and_wait (adapt style/difficulty to what they asked). Say nothing in the terminal."
        if done else
        "The learner typed in the Coach Bar mid-deck. Answer with send_coach_message (keeps their deck), or push a "
        "new deck if they asked for a change. Say nothing in the terminal.")
    return out


@app.post("/api/session/respond")
async def session_respond(request: Request):
    b = await request.json()
    ns = ns_of(b.get("test"))
    c = S.coach[ns]
    kind = b.get("kind") or b.get("event") or "learner_message"
    if kind not in ("deck_completed", "learner_message"):
        raise HTTPException(400, "kind must be deck_completed or learner_message")
    msg = (b.get("message") or "").strip()[:2000]
    if kind == "learner_message" and not msg:
        raise HTTPException(400, "empty message")
    did = b.get("deck_id") or c.active
    d = find_deck(ns, did)
    if kind == "deck_completed" and d:
        c.progress.setdefault(d["id"], {"current": 0, "results": {}})["completed"] = True
    if msg:
        await add_message(ns, "learner", msg, deck_id=did, kind=kind)
    elif kind == "deck_completed":
        await add_message(ns, "system", f"Finished “{d['title'] if d else did}”", deck_id=did)
    c.queue.append({"kind": kind, "message": msg, "deck_id": did, "card_index": b.get("card_index"), "ts": time.time()})
    del c.queue[:-20]
    st = coach_state(ns)
    if st["attached"]:
        set_thinking(ns, True)
    c.wake.set()
    if ns == "real":
        persist()
        await broadcast_state()
    return {"queued": True, "coach_attached": st["attached"], "coach_waiting": st["waiting"]}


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


@app.get("/api/session/wait")
async def session_wait(timeout_s: float = 40.0, test: bool = False):
    """Long-poll for the coach: returns as soon as the learner finishes a deck or sends a message,
    else 'still_working' after timeout_s (keep it under the MCP client's tool timeout)."""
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
            events = [e for e in c.queue if now - e["ts"] < EVENT_MAX_AGE_S]
            c.queue = []
            if events:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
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
    else:
        set_thinking(ns, False)
        d = find_deck(ns, c.active)
        out = {"status": "still_working",
               "instruction": "The learner is still actively working through the deck in the browser. Call "
                              "wait_for_learner() again immediately with NO chat output to keep waiting."}
        if d:
            out.update(deck_id=d["id"], progress=decklib.progress_summary(d, c.progress.get(d["id"], {})))
    if ns == "real":
        await broadcast_state()
    return out


@app.get("/api/events")
async def events(request: Request):
    q: asyncio.Queue = asyncio.Queue(maxsize=100)
    S.subscribers.add(q)

    async def gen():
        try:
            yield "event: hello\ndata: {}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    yield await asyncio.wait_for(q.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            S.subscribers.discard(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


if __name__ == "__main__":
    # SSE streams never end on their own; don't let an open browser tab block shutdown
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning", timeout_graceful_shutdown=2)
