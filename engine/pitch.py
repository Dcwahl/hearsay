"""Engine B: F0 extraction, speaker-relative semitones, Mandarin tone scoring, DTW.

Pitch is always compared in semitones relative to the *speaker's* baseline
(st = 12 * log2(f0 / baseline_hz)), never in raw Hz: a 115 Hz male learner and a
220 Hz female TTS voice must land on the same scale. The baseline comes from the
5-second calibration take (or the rolling median of recent takes), falling back to
the utterance median, which can't tell a lone high-level T1 from a low-level T3.
"""

from __future__ import annotations

import math

import numpy as np
import parselmouth

STEP = 0.01  # 10 ms pitch frames
M = 15  # samples per syllable curve
DEFAULT_SPAN_ST = 9.0  # typical p10..p90 pitch span of a Mandarin speaker in connected speech
ACCEPT_P = 0.25  # tone_ok if P(expected tone | contour) >= chance level among 4 tones

# Tone prototype parameters (semitones relative to baseline, before span scaling).
# Tuned on held-out TTS sentences (scripts/tune_tones.py), sanity-checked against the
# spec's canonical values: T1 high-level, T2 rise > +2 st, T3 low (half-third) or
# dipping, T4 fall < -2.5 st starting above 0.
P = {
    "t1_flat": 2.0,  # |slope| allowed before penalising T1
    "t1_high": 1.0,  # mean height T1 should reach
    "t2_rise": 1.8,  # minimum slope for T2
    "t2_late": 0.3,  # second-half rise for T2
    "t3_low": -0.5,  # mean below this is "low" (half-third)
    "t3_flat": 1.5,  # half-third may not rise more than this
    "t3_dip": 1.2,  # dip depth for full 214
    "t4_fall": -2.0,  # maximum slope for T4
    "t4_start": 0.0,  # T4 starts at or above this
    "sharp": 1.0,  # softmax temperature on the scores
}


# ---------------------------------------------------------------------------- F0


def extract_f0(x: np.ndarray, sr: int = 16000, floor: float = 75.0, ceiling: float = 500.0,
               baseline_hz: float | None = None):
    """Return (times_s, f0_hz) with NaN for unvoiced frames, cleaned of octave jumps
    and with micro-gaps (< 30 ms) interpolated.

    With a known speaker baseline the search range is narrowed to [0.55x, 2.3x] of it
    (about -10..+14 st): phrase-final creak otherwise reads as a sudden -9 st "fall"."""
    if len(x) < sr * 0.05:
        return np.zeros(0), np.zeros(0)
    snd = parselmouth.Sound(x.astype(np.float64), sampling_frequency=sr)
    if baseline_hz:
        floor, ceiling = max(50.0, 0.55 * baseline_hz), min(800.0, 2.3 * baseline_hz)
    p = snd.to_pitch_ac(time_step=STEP, pitch_floor=floor, pitch_ceiling=ceiling)
    t = p.xs()
    f = p.selected_array["frequency"].astype(float)
    f[f <= 0] = np.nan
    return t, clean_f0(f)


def clean_f0(f: np.ndarray) -> np.ndarray:
    f = f.copy()
    v = ~np.isnan(f)
    if v.sum() < 3:
        return f
    lf = np.log2(np.where(v, f, 1.0))
    # octave-jump repair against a running median of voiced neighbours
    n = len(f)
    for i in np.flatnonzero(v):
        lo, hi = max(0, i - 5), min(n, i + 6)
        nb = lf[lo:hi][v[lo:hi]]
        if len(nb) < 3:
            continue
        med = np.median(nb)
        d = lf[i] - med
        if abs(d) > 0.55:  # > ~6.6 st away from local median
            for cand in (lf[i] - 1, lf[i] + 1):
                if abs(cand - med) < 0.25:
                    lf[i] = cand
                    break
            else:
                v[i] = False
    f = np.where(v, 2**lf, np.nan)
    # drop isolated 1-2 frame voiced blips
    runs = _runs(v)
    for a, b in runs:
        if b - a <= 2:
            f[a:b] = np.nan
            v[a:b] = False
    # interpolate gaps of <= 2 frames (< 30 ms) between voiced frames
    runs = _runs(~v)
    for a, b in runs:
        if a > 0 and b < n and b - a <= 2:
            f[a:b] = np.exp(np.interp(np.arange(a, b), [a - 1, b], np.log([f[a - 1], f[b]])))
    return f


def _runs(mask):
    out, start = [], None
    for i, m in enumerate(mask):
        if m and start is None:
            start = i
        elif not m and start is not None:
            out.append((start, i))
            start = None
    if start is not None:
        out.append((start, len(mask)))
    return out


def speaker_stats(f: np.ndarray) -> dict | None:
    v = f[~np.isnan(f)]
    if len(v) < 20:
        return None
    p10, p50, p90 = np.percentile(v, [10, 50, 90])
    return {
        "baseline_hz": round(float(p50), 2),
        "p10_hz": round(float(p10), 2),
        "p90_hz": round(float(p90), 2),
        "pitch_span_st": round(float(12 * math.log2(p90 / p10)), 2),
        "voiced_s": round(len(v) * STEP, 2),
    }


def semitones(f: np.ndarray, baseline_hz: float) -> np.ndarray:
    return 12 * np.log2(f / baseline_hz)


# ------------------------------------------------------------------- curves


def window_curve(t, st, start_s, end_s, trim: float = 0.0, m: int = M, end_trim: float = 0.0):
    """Resample the voiced part of [start_s, end_s] to m points. None if < 40 ms voiced.
    trim drops the first fraction of the window (consonant-onset F0 perturbation);
    end_trim drops the last fraction of the *voiced* part (utterance-final sag / creak)."""
    s = start_s + trim * (end_s - start_s)
    sel = (t >= s) & (t <= end_s) & ~np.isnan(st)
    if sel.sum() < 4:
        return None
    tv, v = t[sel], st[sel]
    t1 = tv[-1] - end_trim * (tv[-1] - tv[0])
    return np.interp(np.linspace(tv[0], t1, m), tv, v)


def full_curve(t, st, every: int = 2):
    """[[ms, st], ...] for plotting (NaN gaps kept as null)."""
    out = []
    for i in range(0, len(t), every):
        out.append([round(float(t[i]) * 1000), None if np.isnan(st[i]) else round(float(st[i]), 2)])
    return out


def dtw(a, b, band: int = 4) -> float:
    """Mean absolute semitone distance along the best warping path (Sakoe-Chiba band)."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    n, m = len(a), len(b)
    D = np.full((n + 1, m + 1), np.inf)
    L = np.zeros((n + 1, m + 1))
    D[0, 0] = 0
    for i in range(1, n + 1):
        for j in range(max(1, i - band), min(m, i + band) + 1):
            c = abs(a[i - 1] - b[j - 1])
            k = int(np.argmin([D[i - 1, j - 1], D[i - 1, j], D[i, j - 1]]))
            pi, pj = [(i - 1, j - 1), (i - 1, j), (i, j - 1)][k]
            D[i, j] = D[pi, pj] + c
            L[i, j] = L[pi, pj] + 1
    return float(D[n, m] / max(1, L[n, m]))


# --------------------------------------------------------------------- tones


def features(c: np.ndarray) -> dict:
    start, end, mid = float(c[:3].mean()), float(c[-3:].mean()), float(c[6:9].mean())
    mn = float(c.min())
    return {
        "mean_st": round(float(c.mean()), 2),
        "start_st": round(start, 2),
        "end_st": round(end, 2),
        "slope_st": round(end - start, 2),
        "rise2_st": round(end - mid, 2),
        "min_st": round(mn, 2),
        "min_pos": round(float(np.argmin(c)) / (len(c) - 1), 2),
        "dip_st": round(min(start, end) - mn, 2),
    }


def _h(x):
    return max(0.0, x)


def tone_scores(fx: dict, span_st: float | None = None, final: bool = False) -> dict[int, float]:
    """Log-score per lexical tone 1-4 from contour features (higher = better)."""
    k = min(1.5, max(0.6, (span_st or DEFAULT_SPAN_ST) / DEFAULT_SPAN_ST))
    m, s, r2, st0 = fx["mean_st"], fx["slope_st"], fx["rise2_st"], fx["start_st"]
    dip, mn, mpos = fx["dip_st"], fx["min_st"], fx["min_pos"]
    sq = lambda x, w: -((x / (w * k)) ** 2)
    t1 = sq(_h(abs(s) - P["t1_flat"] * k), 1.2) + sq(_h(P["t1_high"] * k - m), 1.5)
    t2 = sq(_h(P["t2_rise"] * k - s), 1.2) + sq(_h(P["t2_late"] * k - r2), 1.0)
    half = sq(_h(m - P["t3_low"] * k), 1.5) + sq(_h(s - P["t3_flat"] * k), 1.5)
    full = sq(_h(P["t3_dip"] * k - dip), 1.0) + sq(_h(mn - (P["t3_low"] - 1.0) * k), 1.5) + sq(_h(abs(mpos - 0.5) - 0.3), 0.3)
    t3 = max(half, full if final else full - 0.5)
    t4 = sq(_h(s - P["t4_fall"] * k), 1.2) + sq(_h(P["t4_start"] * k - st0), 1.5)
    return {1: t1, 2: t2, 3: t3, 4: t4}


def tone_posterior(scores: dict[int, float], sharp: float | None = None) -> dict[int, float]:
    mx = max(scores.values())
    e = {t: math.exp((sharp or P["sharp"]) * (v - mx)) for t, v in scores.items()}
    z = sum(e.values())
    return {t: v / z for t, v in e.items()}


class ToneModel:
    """Context-dependent tone prototypes fitted by scripts/tune_tones.py on held-out native
    TTS (regularised full-covariance Gaussians, i.e. QDA).

    * "iso" classes (the syllable is the whole utterance): one Gaussian per tone over
      the 8 contour features -- full citation shapes like the 214 dip.
    * "run" classes (connected speech): one Gaussian per (tone, expected previous tone)
      over the curve shape (5 points) + height relative to the neighbouring syllables.
      Conditioning on the *expected* previous tone is what makes connected-speech tones
      learnable: a T2 after a T4 starts much higher than a T2 after a T3. If a
      (tone, prev) cell is thin, the pooled per-tone Gaussian is used.
    """

    TEMP = 2.0  # soften the posterior (features are correlated; TTS is cleaner than humans)

    def __init__(self, model: dict):
        self.m = {}
        for ctx in ("iso", "run"):
            self.m[ctx] = {k: (np.array(v["mean"]), np.array(v["inv"]), float(v["logdet"]))
                           for k, v in model[ctx]["classes"].items()}

    def _ll(self, ctx, key, x):
        mu, inv, ld = self.m[ctx][key]
        d = x - mu
        return float(-0.5 * d @ inv @ d - 0.5 * ld)

    def loglik(self, vec, iso: bool, prev_tone: int = 0) -> dict[int, float]:
        x = np.asarray(vec, float)
        out = {}
        for t in (1, 2, 3, 4):
            if iso:
                out[t] = self._ll("iso", str(t), x)
            else:
                key = f"{t}|{prev_tone}"
                out[t] = self._ll("run", key if key in self.m["run"] else f"{t}|*", x)
        return out

    def classify(self, vec, iso: bool, prev_tone: int = 0):
        post = tone_posterior({t: v / self.TEMP for t, v in self.loglik(vec, iso, prev_tone).items()}, sharp=1.0)
        return max(post, key=post.get), post


ISO_FEATS = ["mean_st", "start_st", "end_st", "slope_st", "rise2_st", "min_st", "min_pos", "dip_st"]


def tone_vector(curve, prev_curve=None, next_curve=None, iso=False):
    """Feature vector for ToneModel. Curves must already be span-normalised (norm_curve)."""
    c = np.asarray(curve, float)
    if iso:
        fx = features(c)
        return [fx[f] for f in ISO_FEATS]
    shape = list(c[[0, 3, 7, 11, 14]])
    mean, start = float(c.mean()), float(c[:3].mean())
    rel = [
        mean - (float(np.mean(prev_curve)) if prev_curve is not None else 0.0),
        start - (float(np.mean(prev_curve[-3:])) if prev_curve is not None else start),
        mean - (float(np.mean(next_curve)) if next_curve is not None else 0.0),
    ]
    return shape + rel


def _load_model():
    import json
    from pathlib import Path

    p = Path(__file__).with_name("tone_model.json")
    if not p.exists():
        return None
    d = json.loads(p.read_text())
    return ToneModel(d) if d.get("version") == 2 else None


TONE_MODEL = _load_model()


def norm_curve(curve, span_st):
    """Scale a speaker-relative curve to the reference pitch span, so a monotone speaker's
    3-semitone T4 fall and an expressive speaker's 9-semitone one look alike."""
    if curve is None or not span_st:
        return None if curve is None else np.asarray(curve, float)
    return np.asarray(curve, float) * (DEFAULT_SPAN_ST / min(16.0, max(4.0, float(span_st))))


def posterior(curve, span_st=None, final=False, iso=False, prev_curve=None, next_curve=None, prev_tone=0):
    c = norm_curve(curve, span_st)
    fx = features(c)
    if TONE_MODEL is not None:
        vec = tone_vector(c, norm_curve(prev_curve, span_st), norm_curve(next_curve, span_st), iso)
        return fx, TONE_MODEL.classify(vec, iso, prev_tone if prev_curve is not None else 0)[1]
    return fx, tone_posterior(tone_scores(fx, None, final or iso))


def neighbours(units, curves, k):
    """(prev_curve, next_curve, prev_expected_tone) inside the same phrase."""
    n = len(units)
    prev_ok = k > 0 and not units[k - 1].phrase_final and curves[k - 1] is not None
    next_ok = k + 1 < n and not units[k].phrase_final and curves[k + 1] is not None
    return (curves[k - 1] if prev_ok else None, curves[k + 1] if next_ok else None,
            units[k - 1].tone if prev_ok else 0)


def score_tone(curve, tones_ok, span_st=None, final=False, ref_curve=None, iso=False,
               prev_curve=None, next_curve=None, prev_tone=0) -> dict:
    """Grade one Mandarin syllable. tones_ok: acceptable surface tones (post-sandhi)."""
    if curve is None:
        return {"status": "unvoiced/too_short", "tone_ok": None, "grade": None, "tone_score": None,
                "detected_tone": None, "p_ok": None, "posterior": None, "features": None, "ref_dtw_st": None}
    fx, post = posterior(curve, span_st, final, iso, prev_curve, next_curve, prev_tone)
    detected = max(post, key=post.get)
    if 5 in tones_ok:
        p_ok = 1.0  # neutral tone: accept unless it's absurdly long (not judged here)
    else:
        p_ok = sum(post[t] for t in tones_ok if t in post)
    ref_d = dtw(curve, ref_curve) if ref_curve is not None else None
    sim = math.exp(-ref_d / 2.5) if ref_d is not None else None
    score = 100 * (0.65 * p_ok + 0.35 * sim) if sim is not None else 100 * p_ok
    # Accept unless the contour is evidence *against* the expected tone (P below chance).
    # Chosen from the held-out-voice ROC in scripts/tune_tones.py: ~0.88 true-accept,
    # ~0.25 false-accept of a random wrong tone in connected speech.
    ok = 5 in tones_ok or detected in tones_ok or p_ok >= ACCEPT_P
    grade = "match" if (5 in tones_ok or detected in tones_ok) else ("close" if ok else "miss")
    return {
        "status": "ok",
        "detected_tone": detected,
        "tone_ok": bool(ok),
        "grade": grade,
        "tone_score": round(score),
        "p_ok": round(p_ok, 3),
        "posterior": {str(t): round(v, 3) for t, v in post.items()},
        "features": fx,
        "ref_dtw_st": round(ref_d, 2) if ref_d is not None else None,
    }


def tone_loglik(curve, tones, span_st=None, final=False, iso=False, prev_curve=None, next_curve=None,
                prev_tone=0, floor: float = 1e-3) -> float:
    """log P(acceptable tones | contour), for minimal-pair discrimination."""
    if curve is None or 5 in tones:
        return 0.0
    _, post = posterior(curve, span_st, final, iso, prev_curve, next_curve, prev_tone)
    return math.log(max(floor, sum(post[t] for t in tones if t in post)))


def round_curve(c):
    return None if c is None else [round(float(v), 2) for v in c]
