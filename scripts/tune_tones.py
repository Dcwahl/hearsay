#!/usr/bin/env python3
"""Fit the Mandarin tone prototypes (engine/tone_model.json) on a held-out TTS corpus.

    .venv/bin/python scripts/tune_tones.py            # synthesize + extract + fit
    .venv/bin/python scripts/tune_tones.py --report   # just print stats of the last run

The corpus below shares no phrase and no minimal-pair character with drills/, so the
drill-based checks in verify_pipeline.py stay an honest held-out test.

For every syllable with one unambiguous surface tone (post-sandhi, neutral tones
excluded) we take the speaker-relative semitone curve over its rime (first 15%
trimmed), compute the contour features from engine/pitch.py and fit one diagonal
Gaussian per (tone, context) where context is "iso" (single-syllable utterance) or
"run" (connected speech). The fitted means are printed next to the spec's canonical
descriptions so they can be sanity-checked by eye.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from engine import pitch  # noqa: E402

SENTENCES = [
    "今天天气很好。", "我们一起去吃饭吧。", "他是我的好朋友。", "你叫什么名字？", "我喜欢喝茶。",
    "请问洗手间在哪里？", "这个多少钱？", "明天我要去北京。", "她每天早上跑步。", "我不知道怎么说。",
    "你会说中文吗？", "我们下午见。", "这本书非常有意思。", "他的妈妈是老师。", "我想喝一杯咖啡。",
    "飞机马上就要起飞了。", "春天的花很漂亮。", "请你再说一遍。", "我家有四口人。", "他昨天没有来上课。",
    "外面下雨了，带上雨伞。", "我们坐地铁去机场。", "这里的菜很好吃。", "你今年多大了？", "学习汉语很有意思。",
    "周末我常常去公园散步。", "我的手机没电了。", "医生说我需要休息。", "晚上我们一起看电影。", "她唱歌唱得很好听。",
    "我每天晚上十点睡觉。", "你想去哪儿旅游？", "这件衣服太贵了。", "我们班有二十个学生。", "他开车去上班。",
    "今天是星期三。", "我对音乐很感兴趣。", "她的中文说得非常流利。", "火车站离这儿远不远？", "我们明年一起去上海吧。",
    "请把窗户打开。", "这个问题很简单。", "我已经吃过早饭了。", "下个月我要搬家。", "他们正在开会。",
    "你能帮我一个忙吗？", "我觉得这部电影很好看。", "冬天北京很冷。", "我们去超市买东西。", "他每个周末都踢足球。",
    "这家饭馆的饺子特别好吃。", "我的生日是五月八号。", "孩子们在公园里玩。", "图书馆几点关门？", "我们应该多喝水。",
    "老师让我们写作文。", "你喜欢吃辣的吗？", "外边风很大。", "我昨天买了一本新书。", "他说话的声音很小。",
]
SINGLES = list("天花书家风山车灯飞开高心" "来鱼人茶学河门年钱红球南" "好水我狗草雨手口火米走老" "坐大是看字路病树地快饭夜")
# Five standard Mandarin voices (more speaker variety generalises better to learners),
# plus the two default drill voices at slow speed.
CONDITIONS = [("female", False), ("male", False), ("female", True), ("male", True),
              ("zh-CN-XiaoyiNeural", False), ("zh-CN-YunjianNeural", False), ("zh-CN-YunyangNeural", False)]
OUT = ROOT / "cache" / "tune"
MODEL_PATH = ROOT / "engine" / "tone_model.json"
FEATS = ["mean_st", "start_st", "end_st", "slope_st", "rise2_st", "min_st", "min_pos", "dip_st"]


async def collect():
    from engine.score import Engine

    eng = Engine(ROOT)
    sem = asyncio.Semaphore(8)
    texts = SENTENCES + SINGLES

    async def ref(text, voice, slow):
        async with sem:
            return await eng.reference("cmn", text, voice, slow)

    jobs = [ref(t, v, s) for t in texts for v, s in CONDITIONS]
    print(f"synthesizing/aligning {len(jobs)} references ...", file=sys.stderr)
    refs = await asyncio.gather(*jobs)
    spans = {}
    for v, _ in CONDITIONS:
        vb = await eng.tts.voice_baseline("cmn", v)
        spans[vb["voice"]] = vb.get("pitch_span_st")
    print("TTS voice pitch spans (st):", spans, file=sys.stderr)
    rows = []
    for r in refs:
        exp = eng.expected("cmn", r["text"])
        iso = len(exp.units) == 1
        curves = [pitch.norm_curve(np.array(u["curve"]), spans[r["voice"]]) if u.get("curve") else None for u in r["units"]]
        for k, u in enumerate(exp.units):
            if len(u.tones_ok) != 1 or u.tone == 5 or curves[k] is None:
                continue
            pc, nc, pt = pitch.neighbours(exp.units, curves, k)
            rows.append({"text": r["text"], "voice": r["voice"], "slow": r["slow"], "char": u.text, "tone": u.tone,
                         "prev": pt, "ctx": "iso" if iso else "run",
                         "vec": [round(float(v), 4) for v in pitch.tone_vector(curves[k], pc, nc, iso)],
                         **pitch.features(curves[k])})
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "tones.jsonl").write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in rows))
    return rows


def _gauss(X, reg):
    mu = X.mean(0)
    S = np.cov(X.T) + reg * np.eye(X.shape[1]) if len(X) > 1 else np.eye(X.shape[1])
    return {"n": len(X), "mean": mu.round(4).tolist(), "inv": np.linalg.inv(S).round(5).tolist(),
            "logdet": round(float(np.linalg.slogdet(S)[1]), 4)}


def fit(rows, reg=0.3, min_cell=12):
    model = {"version": 2, "iso": {"features": pitch.ISO_FEATS, "classes": {}},
             "run": {"features": "shape5 + rel3", "classes": {}}}
    for t in (1, 2, 3, 4):
        iso = np.array([r["vec"] for r in rows if r["ctx"] == "iso" and r["tone"] == t])
        model["iso"]["classes"][str(t)] = _gauss(iso, reg)
        run = [r for r in rows if r["ctx"] == "run" and r["tone"] == t]
        model["run"]["classes"][f"{t}|*"] = _gauss(np.array([r["vec"] for r in run]), reg)
        for prev in (0, 1, 2, 3, 4, 5):
            cell = np.array([r["vec"] for r in run if r["prev"] == prev])
            if len(cell) >= min_cell:
                model["run"]["classes"][f"{t}|{prev}"] = _gauss(cell, reg)
    return model


def report(rows, model):
    canon = {1: "high level (+2.5..+5 st, |slope|<1.8)", 2: "rising (slope>+2, late rise)",
             3: "low (<-1.5 st) / dipping", 4: "falling (slope<-2.5, starts>0)"}
    print(f"\n{len(rows)} syllables  ({sum(r['ctx'] == 'iso' for r in rows)} isolated)")
    feats = ["mean_st", "start_st", "end_st", "slope_st", "min_pos"]
    print(f"{'ctx':4} {'tone':4} {'n':>4}  " + " ".join(f"{f:>9}" for f in feats))
    for ctx in ("iso", "run"):
        for t in (1, 2, 3, 4):
            sel = [r for r in rows if r["ctx"] == ctx and r["tone"] == t]
            print(f"{ctx:4} T{t:<3} {len(sel):4d}  " + " ".join(f"{np.mean([r[f] for r in sel]):9.2f}" for f in feats)
                  + f"   spec: {canon[t]}")
    # leave-one-condition-out accuracy (train on 3 voice/speed conditions, test on the 4th)
    conds = sorted({(r["voice"], r["slow"]) for r in rows})
    for ctx in ("iso", "run"):
        hits = []
        for held in conds:
            tm = pitch.ToneModel(fit([r for r in rows if (r["voice"], r["slow"]) != held]))
            for r in rows:
                if (r["voice"], r["slow"]) == held and r["ctx"] == ctx:
                    hits.append(tm.classify(r["vec"], ctx == "iso", r["prev"])[0] == r["tone"])
        print(f"held-out-condition accuracy {ctx}: {np.mean(hits):.3f}  (n={len(hits)})")
    print("cells:", ", ".join(f"{k}:{v['n']}" for k, v in model["run"]["classes"].items()))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true")
    a = ap.parse_args()
    if a.report:
        rows = [json.loads(x) for x in (OUT / "tones.jsonl").read_text().splitlines()]
    else:
        rows = asyncio.run(collect())
    model = fit(rows)
    MODEL_PATH.write_text(json.dumps(model, indent=1))
    report(rows, model)
    print(f"\nwrote {MODEL_PATH.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
