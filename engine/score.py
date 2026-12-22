"""Orchestration: Engine A (segmental GOP + alignment) + Engine B (pitch/tones) on one
take, plus cached reference analyses of TTS audio."""

from __future__ import annotations

import json
import time
from functools import lru_cache
from pathlib import Path

import numpy as np

from . import audio as A
from . import pitch
from . import variants
from .acoustic import FRAME_MS, Scorer
from .tts import TTSCache
from .vocab_map import Expected, expected

FLAG_OK = -1.0  # gop >= -1.0           ok
FLAG_ERR = -2.5  # -2.5 <= gop < -1.0   warn ; gop < -2.5 err


def flag(g: float) -> str:
    return "ok" if g >= FLAG_OK else ("warn" if g >= FLAG_ERR else "err")


def phone_score(g: float) -> float:
    return 100.0 * float(np.clip(1 + g / 4.0, 0, 1))


def align(ref, hyp, ok=lambda i, h: False):
    """Weighted Levenshtein. ok(i, h): hearing h (None = deleted) at ref[i] is an accepted
    variant (cost 0). Returns (cost, ops[(kind, ref_idx, hyp_tok)])."""
    n, m = len(ref), len(hyp)
    sub = lambda i, j: 0 if ref[i] == hyp[j] or ok(i, hyp[j]) else 1
    dele = [0 if ok(i, None) else 1 for i in range(n)]
    D = np.zeros((n + 1, m + 1), dtype=int)
    D[1:, 0] = np.cumsum(dele)
    D[0, :] = range(m + 1)
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            D[i, j] = min(D[i - 1, j] + dele[i - 1], D[i, j - 1] + 1, D[i - 1, j - 1] + sub(i - 1, j - 1))
    ops, i, j = [], n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0 and D[i, j] == D[i - 1, j - 1] + sub(i - 1, j - 1):
            kind = "ok" if ref[i - 1] == hyp[j - 1] else ("variant" if sub(i - 1, j - 1) == 0 else "sub")
            ops.append((kind, i - 1, hyp[j - 1]))
            i, j = i - 1, j - 1
        elif i > 0 and D[i, j] == D[i - 1, j] + dele[i - 1]:
            ops.append(("del" if dele[i - 1] else "variant", i - 1, None))
            i -= 1
        else:
            ops.append(("ins", i, hyp[j - 1]))
            j -= 1
    return int(D[n, m]), ops[::-1]


class Engine:
    def __init__(self, root: Path, scorer: Scorer | None = None):
        self.root = Path(root)
        self.scorer = scorer or Scorer()
        self.vmap = self.scorer.vmap
        self.tts = TTSCache(self.root / "cache")
        self.refdir = self.root / "cache" / "ref"
        self.refdir.mkdir(parents=True, exist_ok=True)
        self._expected = lru_cache(maxsize=512)(self._expected_uncached)

    # ---------------------------------------------------------------- text
    def _expected_uncached(self, lang: str, text: str) -> Expected:
        return expected(lang, text, self.vmap, variants.for_language(lang))

    def expected(self, lang: str, text: str) -> Expected:
        return self._expected(lang, text.strip())

    def rules(self, lang: str, exp: Expected):
        r = variants.for_language(lang)
        r.units = exp.units
        return r

    # ------------------------------------------------------------ acoustics
    def prepare(self, lang: str, x: np.ndarray):
        xt, off = A.trim_silence(x)
        logp = self.scorer.logprobs(xt)
        if lang == "cmn":
            logp = self.scorer.collapse(logp)
        return xt, off, logp

    def unit_windows(self, exp: Expected, spans, n_frames: int):
        """Per unit: (start_frame, end_frame, rime_start_frame)."""
        first = {}
        rime = {}
        for i, p in enumerate(exp.phones):
            first.setdefault(p.unit, i)
            if p.role in ("medial", "nucleus", "coda", "seg") and p.unit not in rime:
                rime[p.unit] = i
        order = [u.i for u in exp.units if u.i in first]
        out = {}
        for k, u in enumerate(order):
            s = spans[first[u]][0]
            e = spans[first[order[k + 1]]][0] - 1 if k + 1 < len(order) else n_frames - 1
            r = spans[rime.get(u, first[u])][0]
            out[u] = (s, max(s, e), min(max(s, r), max(s, e)))
        return out

    def analyze(self, lang: str, text: str, x: np.ndarray, baseline: dict | None = None,
                ref: dict | None = None, light: bool = False) -> dict:
        """Score one take. baseline: {baseline_hz, pitch_span_st} (calibration / rolling) or
        None for utterance-median fallback. ref: cached reference analysis for DTW/overlay.
        light=True skips GOP (used for reference audio: we only need alignment + F0)."""
        t0 = time.perf_counter()
        exp = self.expected(lang, text)
        rules = self.rules(lang, exp)
        sc = self.scorer
        xt, off, logp = self.prepare(lang, x)
        t_fwd = time.perf_counter()
        ids = [sc.vocab[p.tok] for p in exp.phones]
        spans, _ = sc.viterbi(logp, ids)
        T = logp.shape[0]
        off_ms = off / A.SR * 1000
        fr_ms = lambda f: round(off_ms + f * FRAME_MS)
        win = self.unit_windows(exp, spans, T)

        # ---- Engine A: GOP + free recognition
        phones_out = []
        per = per_strict = None
        hyp_toks = []
        if not light:
            strip = lang == "cmn"
            ok_id = lambda i, a: rules.acceptable(exp.phones, i, None if a is None else sc.id2tok[a])
            pool = sc.pool_cmn if lang == "cmn" else sc.pool_plain
            pool_set = set(pool)

            def extra(i):
                out = []
                for t in variants.confusions(lang, exp.phones[i].tok):
                    tid = sc.vocab.get(t)
                    if tid is None and lang == "cmn" and t in self.vmap.fam.members:
                        tid = sc.vocab[self.vmap.fam.rep(t)]
                    if tid is not None and tid in pool_set:
                        out.append(tid)
                return out

            def expand(i):
                out = []
                for seq in rules.expansions(exp.phones, i):
                    tids = [sc.vocab.get(t) for t in seq]
                    if all(t is not None for t in tids):
                        out.append(tids)
                return out

            gops, _ = sc.gop(logp, ids, spans, ok_id, pool, extra=extra, expand=expand)
            hyp = sc.recognize(logp, strip_tone=strip)
            hyp_toks = [h["tok"] for h in hyp]
            ref_toks = [p.disp if strip else p.tok for p in exp.phones]
            ok_name = lambda i, h: rules.acceptable(exp.phones, i, h)
            d_strict, _ = align(ref_toks, hyp_toks)
            d, ops = align(ref_toks, hyp_toks, ok_name)
            n = max(1, len(ref_toks))
            per, per_strict = round(d / n, 3), round(d_strict / n, 3)
            heard = {i: (k, h) for k, i, h in ops if k != "ins"}
            for i, (p, g) in enumerate(zip(exp.phones, gops)):
                alt = sc.tok_name(g["best_alt"], strip) if g["best_alt"] is not None else None
                f = flag(g["gop"])
                hk, ht = (None, None)
                if f != "ok":
                    hk, ht = rules.hint(exp.phones, i, alt)
                kind, h = heard.get(i, ("ok", p.disp))
                phones_out.append({
                    "i": i, "phone": p.disp, "unit": p.unit, "role": p.role,
                    "gop": g["gop"], "gop_strict": g["gop_strict"], "flag": f,
                    "best_alt": alt or "∅",
                    "variant": (" ".join(sc.tok_name(t, strip) for t in g["variant"]) if isinstance(g["variant"], list)
                                else sc.tok_name(g["variant"], strip) if g["variant"] is not None else None),
                    "heard": h if h is not None else "∅", "align": kind,
                    "start_ms": fr_ms(spans[i][0]), "end_ms": fr_ms(spans[i][1] + 1),
                    "hint_key": hk, "hint": ht,
                })
        t_gop = time.perf_counter()

        # ---- Engine B: pitch
        known = float(baseline["baseline_hz"]) if baseline and baseline.get("baseline_hz") else None
        t, f0 = pitch.extract_f0(xt, baseline_hz=known)
        utt = pitch.speaker_stats(f0)
        if not known and utt:  # second pass with the utterance's own range
            t, f0 = pitch.extract_f0(xt, baseline_hz=utt["baseline_hz"])
            utt = pitch.speaker_stats(f0) or utt
        if baseline and baseline.get("baseline_hz"):
            b_hz, span = float(baseline["baseline_hz"]), baseline.get("pitch_span_st")
            b_src = baseline.get("source", "calibration")
        elif utt:
            b_hz, span, b_src = utt["baseline_hz"], None, "utterance_median"
        else:
            b_hz, span, b_src = None, None, "none"
        st = pitch.semitones(f0, b_hz) if b_hz else np.full_like(f0, np.nan)
        ref_units = {u["i"]: u for u in (ref or {}).get("units", [])}
        curves = {}
        if lang == "cmn" and b_hz:
            for u in exp.units:
                if u.i in win:
                    _, e, r = win[u.i]
                    curves[u.i] = pitch.window_curve(t, st, r * FRAME_MS / 1000, (e + 1) * FRAME_MS / 1000, trim=0.15,
                                                     end_trim=0.15 if len(exp.units) == 1 else 0.0)
        clist = [curves.get(u.i) for u in exp.units]

        units_out = []
        for u in exp.units:
            if u.i not in win:
                continue
            s, e, r = win[u.i]
            s_s, e_s, r_s = s * FRAME_MS / 1000, (e + 1) * FRAME_MS / 1000, r * FRAME_MS / 1000
            ru = ref_units.get(u.i)
            uo = {"i": u.i, "text": u.text, "start_ms": fr_ms(s), "end_ms": fr_ms(e + 1)}
            if lang == "cmn":
                curve = curves.get(u.i)
                pc, nc, pt = pitch.neighbours(exp.units, clist, u.i)
                tone = pitch.score_tone(curve, u.tones_ok, span, u.phrase_final,
                                        np.array(ru["curve"]) if ru and ru.get("curve") else None,
                                        iso=len(exp.units) == 1, prev_curve=pc, next_curve=nc, prev_tone=pt)
                uo.update({"pinyin": u.pinyin, "citation_tone": u.citation_tone, "tone": u.tone,
                           "tones_ok": u.tones_ok, "sandhi": u.sandhi, "rime_start_ms": fr_ms(r),
                           "curve": pitch.round_curve(curve), "tone_eval": tone,
                           # what the grader heard on the native reference for this syllable: tells a
                           # learner wobble apart from a model blind spot (native also off)
                           "ref_tone": ru.get("detected_tone") if ru else None})
            else:
                curve = pitch.window_curve(t, st, s_s, e_s) if b_hz else None
                uo["curve"] = pitch.round_curve(curve)
                if ru and ru.get("curve") and curve is not None:
                    uo["ref_dtw_st"] = round(pitch.dtw(curve, ru["curve"]), 2)
            uo["ref_curve"] = ru.get("curve") if ru else None
            if phones_out:
                ph = [p for p in phones_out if p["unit"] == u.i]
                uo["phones"] = [p["i"] for p in ph]
                uo["seg_score"] = round(float(np.mean([phone_score(p["gop"]) for p in ph]))) if ph else None
                flags = {p["flag"] for p in ph}
                status = "err" if "err" in flags else "warn" if "warn" in flags else "ok"
                te = uo.get("tone_eval") or {}
                if lang == "cmn" and te.get("tone_ok") is False:
                    status = "err" if (te.get("p_ok") or 0) < 0.15 else ("warn" if status == "ok" else status)
                uo["status"] = status
            units_out.append(uo)
        t_pitch = time.perf_counter()

        res = {
            "lang": lang, "text": exp.text, "expected_ipa": exp.ipa,
            "units": units_out, "duration_ms": round(len(x) / A.SR * 1000), "trim_offset_ms": round(off_ms),
            "pitch": {
                "baseline_hz": round(b_hz, 2) if b_hz else None, "baseline_source": b_src,
                "pitch_span_st": span, "utterance": utt, "full_curve": pitch.full_curve(t + off / A.SR, st),
            },
        }
        if not light:
            gl = [p["gop"] for p in phones_out]
            seg = float(np.mean([phone_score(g) for g in gl])) if gl else 0.0
            res.update({
                "recognized": " ".join(hyp_toks), "per": per, "per_strict": per_strict,
                "mean_gop": round(float(np.mean(gl)), 3) if gl else None,
                "mean_gop_strict": round(float(np.mean([p["gop_strict"] for p in phones_out])), 3) if gl else None,
                "n_flagged": sum(p["flag"] != "ok" for p in phones_out),
                "n_err": sum(p["flag"] == "err" for p in phones_out),
                "phones": phones_out, "segmental_score": round(seg),
            })
            overall = seg
            if lang == "cmn":
                graded = [u for u in units_out if 5 not in u["tones_ok"] and u["tone_eval"]["status"] == "ok"]
                res["tone_graded"] = len(graded)
                if graded:
                    acc = sum(bool(u["tone_eval"]["tone_ok"]) for u in graded) / len(graded)
                    tmean = float(np.mean([u["tone_eval"]["tone_score"] for u in graded]))
                    res["tone_accuracy"] = round(acc, 3)
                    res["tone_score"] = round(tmean)
                    overall = 0.6 * seg + 0.4 * tmean
                else:
                    res["tone_accuracy"] = None
            res["overall_score"] = round(overall)
        res["timing_ms"] = {
            "forward": round((t_fwd - t0) * 1000), "gop": round((t_gop - t_fwd) * 1000),
            "pitch": round((t_pitch - t_gop) * 1000), "total": round((time.perf_counter() - t0) * 1000),
        }
        return res

    # ------------------------------------------------------------ references
    async def reference(self, lang: str, text: str, voice: str = "female", slow: bool = False) -> dict:
        info = await self.tts.get(lang, text, voice, slow)
        path = self.refdir / f"{info['key']}.json"
        if path.exists():
            return json.loads(path.read_text())
        vb = await self.tts.voice_baseline(lang, voice)
        import asyncio

        x = self.tts.load(info["key"])
        res = await asyncio.to_thread(self.analyze, lang, text, x, {**vb, "source": "tts_voice"}, None, True)
        ref = {
            "key": info["key"], "lang": lang, "text": text, "voice": info["voice"], "slow": slow,
            "audio_url": f"/cache/tts/{info['key']}.wav", "duration_ms": info["duration_ms"],
            "expected_ipa": res["expected_ipa"], "baseline_hz": vb["baseline_hz"],
            "units": [{**{k: u.get(k) for k in ("i", "text", "start_ms", "end_ms", "curve", "pinyin", "tone",
                                                  "rime_start_ms")},
                       "detected_tone": (u.get("tone_eval") or {}).get("detected_tone")} for u in res["units"]],
            "full_curve": res["pitch"]["full_curve"],
        }
        path.write_text(json.dumps(ref, ensure_ascii=False))
        return ref

    async def native_eval(self, lang: str, text: str, voice: str = "female") -> dict:
        """Full (GOP + tones) analysis of native TTS for `text`, cached. Used to check that a
        deck card's focus word is actually gradeable before it gates the learner."""
        info = await self.tts.get(lang, text, voice, False)
        path = self.refdir / f"{info['key']}.eval2.json"
        if path.exists():
            return json.loads(path.read_text())
        vb = await self.tts.voice_baseline(lang, voice)
        import asyncio

        x = self.tts.load(info["key"])
        res = await asyncio.to_thread(self.analyze, lang, text, x, {**vb, "source": "tts_voice"}, None)
        out = {"lang": lang, "text": text, "voice": info["voice"], "overall_score": res["overall_score"],
               "phones": [{k: p[k] for k in ("phone", "best_alt", "gop", "flag")} for p in res["phones"]],
               "units": [{k: u.get(k) for k in ("i", "text", "phones", "tones_ok", "tone_eval")} for u in res["units"]]}
        for u in out["units"]:
            te = u.get("tone_eval")
            if te:
                u["tone_eval"] = {k: te.get(k) for k in ("status", "detected_tone", "grade", "p_ok")}
        path.write_text(json.dumps(out, ensure_ascii=False))
        return out

    def cached_reference(self, lang: str, text: str, voice: str = "female", slow: bool = False) -> dict | None:
        info = self.tts.cached(lang, text, voice, slow)
        if not info:
            return None
        p = self.refdir / f"{info['key']}.json"
        return json.loads(p.read_text()) if p.exists() else None
