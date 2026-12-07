#!/usr/bin/env python3
"""Pronunciation loop: resident model server on http://127.0.0.1:8787

    .venv/bin/python server.py            (or ./run.sh)

Loads wav2vec2 once, keeps it warm, serves the browser UI and the JSON API that both
the UI and the thin MCP wrapper (mcp_server.py) talk to. Nothing here calls an LLM.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import json
import os
import time
import uuid
from pathlib import Path

import numpy as np
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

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
    for p in sorted(REC.glob("*.json"))[-500:]:
        try:
            S.attempts.append(summarize(json.loads(p.read_text())))
        except Exception:  # noqa: BLE001 - skip unreadable logs
            pass

    async def boot():
        S.engine = await asyncio.to_thread(_load_engine)
        from engine import variants

        S.self_check = self_check(S.drills, S.engine.vmap, variants.for_language)
        print(f"[server] vocab self-check: {S.self_check['n_items']} items, "
              f"{len(S.self_check['errors'])} OOV errors, {len(S.self_check['decompositions'])} decompositions", flush=True)
        for e in S.self_check["errors"]:
            print("   OOV:", e, flush=True)
        S.ready.set()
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
    (REC / f"{aid}.json").write_text(json.dumps(result, ensure_ascii=False))
    return aid, result


def summarize(r: dict) -> dict:
    """Compact view of one attempt (what the MCP tools hand to an LLM)."""
    base = {"id": r.get("id"), "ts": r.get("ts"), "mode": r.get("mode", "shadow"), "lang": r.get("lang"),
            "source": r.get("source", "ui")}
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


@app.get("/api/health")
async def health():
    return {"ok": True, "ready": S.ready.is_set(), "self_check": S.self_check and {
        k: S.self_check[k] for k in ("ok", "n_items", "errors")}, "calibration": S.calibration,
        "rolling_takes": len(S.rolling_f0), "attempts": len(S.attempts)}


def annotate(eng: Engine, lang: str, text: str) -> dict:
    """Expected IPA (+ pinyin, surface tones and sandhi notes for Mandarin) for the UI card."""
    e = eng.expected(lang, text)
    out = {"ipa": e.ipa}
    if lang == "cmn":
        out["units"] = [{"text": u.text, "pinyin": u.pinyin, "tone": u.tone, "citation_tone": u.citation_tone,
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


@app.get("/api/session/weaknesses")
async def weaknesses(window: int = 50):
    items = [a for a in S.attempts if a.get("source", "ui") == "ui"][-window:]
    phones: dict = {}
    for a in items:
        if a["mode"] != "shadow":
            continue
        p = REC / f"{a['id']}.json"
        if not p.exists():
            continue
        r = json.loads(p.read_text())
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
