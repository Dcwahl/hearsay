"""Engine C: blind minimal-pair discrimination.

Given a take and a pair {A, B} plus which one the learner intended, could an unprimed
listener (the acoustic model, with no sentence context) tell which word was said?

    S(X) = seg(X) + W_TONE * tone(X)
    seg(X)  = best CTC log-likelihood over X's accepted realisations (canonical phones,
              single accepted variants, accepted multi-token expansions), so a native
              variant of X is not penalised. The A-B difference is divided by the
              number of phones that differ, putting it on the per-phone (GOP) scale.
    tone(X) = sum over syllables of log P(X's surface tone | pitch contour)  (cmn only)

    margin = S(intended) - S(foil);   conf = sigmoid(margin)
      margin >= PASS_MARGIN      pass       (clear contrast)
      0 <= margin < PASS_MARGIN  ambiguous  (leaned right, too close without context)
      margin < 0                 confused   (the machine heard the other word)

PASS_MARGIN and W_TONE are calibrated in scripts/verify_pipeline.py on native TTS
(matching vs. swapped pairs); see README for the values it reports.
"""

from __future__ import annotations

import math
import time

import numpy as np

from . import pitch
from .acoustic import FRAME_MS
from .score import align

PASS_MARGIN = 1.0
W_TONE = 1.5


def _realisations(engine, lang, exp, rules, pool):
    """[(id list, description)] for the canonical sequence and every single accepted
    deviation from it."""
    sc = engine.scorer
    ids = [sc.vocab[p.tok] for p in exp.phones]
    out = [(ids, "canonical")]
    for i, ph in enumerate(exp.phones):
        for a in pool:
            if a != ids[i] and rules.acceptable(exp.phones, i, sc.id2tok[a]):
                out.append((ids[:i] + [a] + ids[i + 1:], f"{ph.disp}->{sc.tok_name(a, lang == 'cmn')}"))
        if len(ids) > 1 and rules.acceptable(exp.phones, i, None):
            out.append((ids[:i] + ids[i + 1:], f"{ph.disp}->∅"))
        for seq in rules.expansions(exp.phones, i):
            tids = [sc.vocab.get(t) for t in seq]
            if all(t is not None for t in tids):
                out.append((ids[:i] + tids + ids[i + 1:], f"{ph.disp}->{' '.join(seq)}"))
    return out


def _tone_ll(units, curves, span, iso):
    total, per = 0.0, []
    for k, u in enumerate(units):
        pc, nc, pt = pitch.neighbours(units, curves, k)
        ll = pitch.tone_loglik(curves[k], u.tones_ok, span, u.phrase_final, iso, pc, nc, pt)
        per.append(round(ll, 3))
        total += ll
    return total, per


def score_pair(engine, lang: str, x: np.ndarray, text_a: str, text_b: str, intended: str,
               baseline: dict | None = None) -> dict:
    t0 = time.perf_counter()
    if intended not in ("a", "b"):
        raise ValueError("intended must be 'a' or 'b'")
    sc = engine.scorer
    xt, off, logp = engine.prepare(lang, x)
    pool = sc.pool_cmn if lang == "cmn" else sc.pool_plain
    exps = {"a": engine.expected(lang, text_a), "b": engine.expected(lang, text_b)}
    cand = {}
    for k, e in exps.items():
        rules = engine.rules(lang, e)
        reals = _realisations(engine, lang, e, rules, pool)
        ll = sc.batch_ll(logp, [r for r, _ in reals])
        j = int(np.argmax(ll))
        cand[k] = {"exp": e, "ids": reals[0][0], "seg_ll": float(ll[j]), "seg_ll_canonical": float(ll[0]),
                   "best_realisation": reals[j][1], "best_ids": reals[j][0]}

    ia, ib = cand["a"]["ids"], cand["b"]["ids"]
    disp = lambda e: [p.disp for p in e.phones]
    n_diff, ops = align(disp(exps["a"]), disp(exps["b"]))
    seg_diff = {"a": cand["a"]["seg_ll"], "b": cand["b"]["seg_ll"]}
    seg_margin_ab = (seg_diff["a"] - seg_diff["b"]) / max(1, n_diff) if n_diff else 0.0

    # ---- tones (cmn): syllable windows from the alignment of whichever word explains
    # the audio better, then score both tone sequences on the same contours.
    tone = {"a": 0.0, "b": 0.0}
    tone_detail = None
    known = float(baseline["baseline_hz"]) if baseline and baseline.get("baseline_hz") else None
    if lang == "cmn" and len(exps["a"].units) == len(exps["b"].units):
        better = "a" if seg_diff["a"] >= seg_diff["b"] else "b"
        e = exps[better]
        spans, _ = sc.viterbi(logp, cand[better]["ids"])
        win = engine.unit_windows(e, spans, logp.shape[0])
        t, f0 = pitch.extract_f0(xt, baseline_hz=known)
        utt = pitch.speaker_stats(f0)
        b_hz = known or (utt["baseline_hz"] if utt else None)
        span = baseline.get("pitch_span_st") if known and baseline else None
        if b_hz:
            st = pitch.semitones(f0, b_hz)
            iso = len(e.units) == 1
            curves = []
            for u in e.units:
                s, en, r = win[u.i]
                curves.append(pitch.window_curve(t, st, r * FRAME_MS / 1000, (en + 1) * FRAME_MS / 1000, trim=0.15,
                                                 end_trim=0.15 if iso else 0.0))
            tone["a"], per_a = _tone_ll(exps["a"].units, curves, span, iso)
            tone["b"], per_b = _tone_ll(exps["b"].units, curves, span, iso)
            tone_detail = []
            for k, c in enumerate(curves):
                pc, nc, pt = pitch.neighbours(e.units, curves, k)
                post = pitch.posterior(c, span, e.units[k].phrase_final, iso, pc, nc, pt)[1] if c is not None else None
                tone_detail.append({"syllable": e.units[k].text, "a_tones": exps["a"].units[k].tones_ok,
                                    "b_tones": exps["b"].units[k].tones_ok, "ll_a": per_a[k], "ll_b": per_b[k],
                                    "posterior": {str(kk): round(v, 3) for kk, v in post.items()} if post else None,
                                    "curve": pitch.round_curve(c)})
    tone_margin_ab = tone["a"] - tone["b"]

    margin_ab = seg_margin_ab + W_TONE * tone_margin_ab
    margin = margin_ab if intended == "a" else -margin_ab
    verdict = "pass" if margin >= PASS_MARGIN else ("ambiguous" if margin >= 0 else "confused")
    foil = "b" if intended == "a" else "a"
    heard = intended if margin >= 0 else foil
    hyp = sc.recognize(logp, strip_tone=lang == "cmn")
    return {
        "lang": lang, "mode": "pair", "text_a": text_a, "text_b": text_b, "intended": intended,
        "intended_text": exps[intended].text, "heard": heard, "heard_text": exps[heard].text,
        "margin": round(margin, 3), "conf": round(1 / (1 + math.exp(-margin)), 3), "verdict": verdict,
        "pass_margin": PASS_MARGIN, "w_tone": W_TONE,
        "components": {
            "seg_margin": round(seg_margin_ab if intended == "a" else -seg_margin_ab, 3),
            "tone_margin": round(tone_margin_ab if intended == "a" else -tone_margin_ab, 3),
            "n_phone_diff": n_diff,
        },
        "candidates": {k: {"text": v["exp"].text, "ipa": v["exp"].ipa, "seg_ll": round(v["seg_ll"], 3),
                           "seg_ll_canonical": round(v["seg_ll_canonical"], 3), "best_realisation": v["best_realisation"],
                           "tone_ll": round(tone[k], 3),
                           "tones": [u.tone for u in v["exp"].units] if lang == "cmn" else None}
                       for k, v in cand.items()},
        "diff": [{"kind": k, "a": exps["a"].phones[i].disp if k != "ins" and i < len(exps["a"].phones) else None, "b": h}
                 for k, i, h in ops if k != "ok"],
        "tones": tone_detail,
        "recognized": " ".join(h["tok"] for h in hyp),
        "duration_ms": round(len(x) / 16000 * 1000), "trim_offset_ms": round(off / 16),
        "timing_ms": {"total": round((time.perf_counter() - t0) * 1000)},
    }
