#!/usr/bin/env python3
"""End-to-end sanity test of the pronunciation pipeline (SPEC §8).

    .venv/bin/python scripts/verify_pipeline.py          # uses / starts the server on :8787

1. Environment: espeak-ng dylib + model vocab load; engine sources are NFD.
2. Zero OOV: every phrase and minimal-pair word in drills/ maps to model vocab.
3. Native TTS through POST /api/score (all 8 phrases x 2 voices per language):
     pt-br: PER <= 0.15 and mean GOP >= -0.6
     cmn:   tone accuracy >= 85% (incl. the 3-3 sandhi phrase 你好) and PER <= 0.20
   Each voice is "calibrated" like a learner (its own neutral sentence), and the
   reference used for DTW is the *other* voice, so nothing is compared to itself.
4. Minimal pairs through POST /api/score-pair, matching and swapped TTS:
     卖 when 买 is intended, pau when pão is intended -> confused (margin < 0)
     matching 买 / pão -> margin > PASS_MARGIN
   plus a full table of every pair, and the calibrated thresholds in use.
5. Latency: warm /api/score on a ~3 s take, end-to-end < 400 ms.

Writes cache/verify/report.json; exit code 1 if any gate fails.
"""

from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
BASE = os.environ.get("PL_URL", "http://127.0.0.1:8787")
VOICES = ("female", "male")
OUT = ROOT / "cache" / "verify"
results = {"gates": {}, "details": {}}


def gate(name, ok, info=""):
    results["gates"][name] = {"ok": bool(ok), "info": info}
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}  {info}")


def ensure_server(cli: httpx.Client):
    try:
        cli.get(BASE + "/api/health", timeout=2)
        proc = None
    except httpx.ConnectError:
        print("starting server.py ...")
        log = open(OUT / "server.log", "w")
        proc = subprocess.Popen([sys.executable, str(ROOT / "server.py")], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
    for _ in range(240):
        try:
            if cli.get(BASE + "/api/health", timeout=2).json().get("ready"):
                return proc
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise SystemExit("server did not become ready")


def tts(cli, lang, text, voice):
    r = cli.post(BASE + "/api/tts", json={"lang": lang, "text": text, "voice": voice}, timeout=60)
    r.raise_for_status()
    d = r.json()
    return d, cli.get(BASE + d["audio_url"]).content


def voice_cal(cli, lang, voice):
    from engine.tts import CALIBRATION_TEXT

    _, wav = tts(cli, lang, CALIBRATION_TEXT[lang], voice)
    r = cli.post(BASE + "/api/calibrate", files={"audio": ("cal.wav", wav, "audio/wav")}, data={"store": "0"}, timeout=60)
    r.raise_for_status()
    return r.json()


def step_env():
    print("\n1. environment")
    from engine.vocab_map import _espeak, load_vocab

    be = _espeak()
    ph = be.phonemize(["pão"], strip=True)[0]
    gate("espeak-ng (pt-br) loads", bool(ph), f"pão -> {ph}")
    vocab = load_vocab()
    gate("model vocab loads", len(vocab) == 392, f"{len(vocab)} tokens")
    rule_files = [ROOT / "engine" / "variants.py", ROOT / "engine" / "vocab_map.py"]
    bad = [f.name for f in rule_files if unicodedata.normalize("NFD", f.read_text()) != f.read_text()]
    gate("IPA rule sources are NFD (literals match the NFD vocab)", not bad, ", ".join(bad))
    return vocab


def step_oov(vocab):
    print("\n2. OOV self-check")
    from engine import variants
    from engine.vocab_map import VocabMap, self_check

    drills = {"pt-br": json.loads((ROOT / "drills/pt_br_core.json").read_text()),
              "cmn": json.loads((ROOT / "drills/cmn_core.json").read_text())}
    r = self_check(drills, VocabMap(vocab), variants.for_language)
    gate("zero OOV across all drill phrases + minimal pairs", r["ok"], f"{r['n_items']} items, "
         f"{len(r['errors'])} errors, {len(r['decompositions'])} decompositions")
    for e in r["errors"]:
        print("     ", e)
    results["details"]["oov"] = r
    return drills


def step_native(cli, drills):
    print("\n3. native TTS as synthetic learner takes")
    for lang in ("pt-br", "cmn"):
        cal = {v: voice_cal(cli, lang, v) for v in VOICES}
        rows = []
        for p in drills[lang]["phrases"]:
            for v in VOICES:
                other = "male" if v == "female" else "female"
                tts(cli, lang, p["text"], other)  # make sure the cross-voice reference is cached
                _, wav = tts(cli, lang, p["text"], v)
                r = cli.post(BASE + "/api/score", files={"audio": ("t.wav", wav, "audio/wav")}, timeout=60, data={
                    "lang": lang, "text": p["text"], "voice": other, "source": "verify",
                    "baseline_hz": cal[v]["baseline_hz"], "pitch_span_st": cal[v]["pitch_span_st"]}).json()
                n_ph = len(r["phones"])
                graded = [u for u in r["units"] if lang == "cmn" and 5 not in u["tones_ok"] and u["tone_eval"]["status"] == "ok"]
                rows.append({"text": p["text"], "voice": v, "per": r["per"], "n_phones": n_ph, "mean_gop": r["mean_gop"],
                             "tone_ok": sum(bool(u["tone_eval"]["tone_ok"]) for u in graded), "tone_n": len(graded),
                             "flags": [f"{q['phone']}->{q['best_alt']}({q['gop']})" for q in r["phones"] if q["flag"] != "ok"],
                             "tone_misses": [f"{u['text']}T{u['tones_ok']}->T{u['tone_eval']['detected_tone']}"
                                             for u in graded if not u["tone_eval"]["tone_ok"]]})
        per = sum(r["per"] * r["n_phones"] for r in rows) / sum(r["n_phones"] for r in rows)
        gop = statistics.mean(r["mean_gop"] for r in rows)
        print(f"   {lang}: {len(rows)} takes")
        for r in rows:
            extra = f" tones {r['tone_ok']}/{r['tone_n']}" if lang == "cmn" else ""
            print(f"     [{r['voice'][0]}] {r['text'][:34]:34} PER {r['per']:.2f}  GOP {r['mean_gop']:+.2f}{extra}"
                  f"{'  ' + ' '.join(r['flags']) if r['flags'] else ''}{'  ' + ' '.join(r['tone_misses']) if r['tone_misses'] else ''}")
        if lang == "pt-br":
            gate("pt-br native PER <= 0.15", per <= 0.15, f"PER {per:.3f} (phone-weighted over {len(rows)} takes)")
            gate("pt-br native mean GOP >= -0.6", gop >= -0.6, f"mean GOP {gop:.3f}")
        else:
            tok = sum(r["tone_ok"] for r in rows)
            tn = sum(r["tone_n"] for r in rows)
            nh = [r for r in rows if r["text"].startswith("你好")]
            nh_ok = all(r["tone_ok"] == r["tone_n"] for r in nh)
            gate("cmn native tone accuracy >= 85%", tok / tn >= 0.85, f"{tok}/{tn} = {tok / tn:.3f} (reference = other voice)")
            gate("cmn 3-3 sandhi 你好 graded correctly (both voices)", nh_ok,
                 "; ".join(f"{r['voice']}: {r['tone_ok']}/{r['tone_n']}" for r in nh))
            gate("cmn native PER <= 0.20", per <= 0.20, f"PER {per:.3f}")
        results["details"][f"native_{lang}"] = {"rows": rows, "per": per, "mean_gop": gop, "voice_calibration": cal}


def step_pairs(cli, drills):
    print("\n4. blind minimal pairs (matching vs swapped native TTS)")
    from engine import minimal_pair as MP

    rows = []
    for lang in ("pt-br", "cmn"):
        cal = {v: voice_cal(cli, lang, v) for v in VOICES}
        for pr in drills[lang]["pairs"]:
            for v in VOICES:
                for said in ("a", "b"):
                    _, wav = tts(cli, lang, pr[said]["text"], v)
                    for intended in ("a", "b"):
                        r = cli.post(BASE + "/api/score-pair", files={"audio": ("t.wav", wav, "audio/wav")}, timeout=60, data={
                            "lang": lang, "text_a": pr["a"]["text"], "text_b": pr["b"]["text"], "intended": intended,
                            "source": "verify", "baseline_hz": cal[v]["baseline_hz"],
                            "pitch_span_st": cal[v]["pitch_span_st"]}).json()
                        rows.append({"lang": lang, "pair": f"{pr['a']['text']}/{pr['b']['text']}", "voice": v,
                                     "said": pr[said]["text"], "intended": pr[intended]["text"], "match": said == intended,
                                     "margin": r["margin"], "verdict": r["verdict"], "seg": r["components"]["seg_margin"],
                                     "tone": r["components"]["tone_margin"], "heard": r["recognized"]})

    def find(said, intended):
        return [r for r in rows if r["said"] == said and r["intended"] == intended]

    sw = find("卖", "买") + find("pau", "pão")
    gate("swapped 卖→买 and pau→pão are 'confused' (margin < 0)", all(r["margin"] < 0 for r in sw),
         ", ".join(f"{r['said']}→{r['intended']}[{r['voice'][0]}] {r['margin']:+.2f}" for r in sw))
    mt = find("买", "买") + find("pão", "pão")
    gate(f"matching 买 and pão pass (margin > {MP.PASS_MARGIN})", all(r["margin"] > MP.PASS_MARGIN for r in mt),
         ", ".join(f"{r['said']}[{r['voice'][0]}] {r['margin']:+.2f}" for r in mt))
    match = [r for r in rows if r["match"]]
    print(f"\n   calibrated: PASS_MARGIN = {MP.PASS_MARGIN} (per differing phone, nats), W_TONE = {MP.W_TONE}")
    print(f"   {'pair':14} {'voice':6} {'said':6}  margin(matching)  verdict    seg    tone   heard")
    for r in match:
        print(f"   {r['pair']:14} {r['voice']:6} {r['said']:6}  {r['margin']:+7.2f}          {r['verdict']:9} {r['seg']:+6.2f} {r['tone']:+6.2f}   [{r['heard']}]")
    for lang in ("pt-br", "cmn"):
        m = [r for r in match if r["lang"] == lang]
        print(f"   {lang}: matching takes heard as intended {sum(r['margin'] > 0 for r in m)}/{len(m)}, "
              f"clear pass {sum(r['verdict'] == 'pass' for r in m)}/{len(m)}")
    results["details"]["pairs"] = {"rows": rows, "pass_margin": MP.PASS_MARGIN, "w_tone": MP.W_TONE}


def step_latency(cli):
    print("\n5. latency")
    text = "Eu não sei falar português muito bem."
    _, wav = tts(cli, "pt-br", text, "male")
    from engine import audio as A

    x = A.decode(wav)
    import numpy as np

    if len(x) < 3 * A.SR:  # pad with room tone to a 3 s take, like a real hold-to-talk recording
        pad = (3 * A.SR - len(x)) // 2
        x = np.concatenate([np.zeros(pad, np.float32), x, np.zeros(3 * A.SR - len(x) - pad, np.float32)])
    x = x + (0.0005 * np.random.default_rng(0).standard_normal(len(x))).astype(np.float32)
    take = A.to_wav_bytes(x)
    ts, srv = [], []
    for _ in range(6):
        t0 = time.perf_counter()
        r = cli.post(BASE + "/api/score", files={"audio": ("t.wav", take, "audio/wav")},
                     data={"lang": "pt-br", "text": text, "source": "verify"}, timeout=60).json()
        ts.append((time.perf_counter() - t0) * 1000)
        srv.append(r["timing_ms"])
    warm = ts[1:]
    med = statistics.median(warm)
    gate("warm /api/score on a 3 s take < 400 ms end-to-end", med < 400,
         f"median {med:.0f} ms (min {min(warm):.0f}, max {max(warm):.0f}); server breakdown {srv[-1]}")
    results["details"]["latency_ms"] = {"end_to_end": [round(t) for t in ts], "server": srv}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    vocab = step_env()
    drills = step_oov(vocab)
    with httpx.Client() as cli:
        proc = ensure_server(cli)
        try:
            step_native(cli, drills)
            step_pairs(cli, drills)
            step_latency(cli)
        finally:
            if proc:
                proc.terminate()
    (OUT / "report.json").write_text(json.dumps(results, ensure_ascii=False, indent=1))
    failed = [k for k, v in results["gates"].items() if not v["ok"]]
    print(f"\n{len(results['gates']) - len(failed)}/{len(results['gates'])} gates passed"
          + (f"; FAILED: {', '.join(failed)}" if failed else "") + f"\nreport: {(OUT / 'report.json').relative_to(ROOT)}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
