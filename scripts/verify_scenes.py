#!/usr/bin/env python3
"""Scene Card verification: neutral-tone pinyin, the finished stories, and the full Tutor round trip
(push, mid-story question, finish, Lexicon).

    .venv/bin/python scripts/verify_scenes.py

Uses a running server on PL_URL (default 127.0.0.1:8787) or starts one. All traffic uses the isolated
test channel, so the learner's Lexicon and browser are never touched. Exit code 1 if any gate fails.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["PL_TEST"] = "1"
import mcp_server as mcp  # noqa: E402
import scene  # noqa: E402
from engine import tts  # noqa: E402
from engine.vocab_map import NEUTRAL_WORDS, mandarin_units  # noqa: E402

BASE = os.environ.get("PL_URL", "http://127.0.0.1:8787")
STORIES = ("soup", "first-class", "row-14")
WORDS = ("你好 我叫 再见 谢谢 老师 姐姐 汤 糖 鸡蛋 好吃 很好 卖 去 吃 银行 飞机 迭戈").split()
gates: list[bool] = []


def gate(name, ok, info=""):
    gates.append(bool(ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}  {info}")


def readings(text):
    return " ".join(u.pinyin for u in mandarin_units(text)[0])


def step_pinyin():
    want = {"谢谢": "xiè xie", "姐姐": "jiě jie", "我的朋友": "wǒ de péng you", "不认识": "bù rèn shi", "对不起": "duì bu qǐ",
            "多少钱": "duō shao qián", "东西南北": "dōng xī nán běi", "大学生": "dà xué shēng", "银行": "yín háng"}
    got = {w: readings(w) for w in want}
    gate("neutral second syllables read as spoken; look-alikes keep their tone", got == want,
         str({w: got[w] for w in want if got[w] != want[w]} or f"{len(want)} words"))
    bad = [w for w, k in NEUTRAL_WORDS.items() if (u := mandarin_units(w)[0])[k].tone != 5 or u[k].tones_ok != [5]]
    gate("every listed word's neutral syllable is accepted ungraded", not bad, f"{len(NEUTRAL_WORDS)} words {bad}")
    u = mandarin_units("姐姐")[0]
    gate("no false 3-3 sandhi before a neutral syllable", u[0].tone == 3, f"姐姐 -> T{u[0].tone}+T{u[1].tone}")


def push(cards):
    return mcp.push_deck_and_wait("cmn", "verify scene", cards, timeout_s=0)


def problems(res):
    return (res.get("detail") or {}).get("errors") or []


def step_round(cli):
    def event(**kw):
        return cli.post(BASE + "/api/deck/card-event", json={"test": True, "deck_id": did, "card_index": 0, **kw})

    soup = {"type": "scene", "file": "design/scenes/soup.json"}
    gate("every cast voice has a TTS voice", all(v in tts.VOICES["cmn"] for v in scene.VOICES["cmn"]))
    gate("a missing file is a readable error", "can't read the scene file" in str(push([{**soup, "file": "nope.json"}])))
    mcp.save_learner_note("cmn", items=[{"text": w} for w in WORDS])
    e = problems(push([soup, {"type": "teach", "items": ["你好"]}]))
    gate("a scene must be the only card", [x["field"] for x in e] == ["cards"], str(e))
    raw = scene.load(ROOT / "design/scenes/soup.json")
    raw["beats"].append({"beat": "line", "who": "you", "text": "我要咖啡。"})
    e = problems(push([{**raw, "type": "scene"}]))
    gate("a word the learner hasn't met is named", len(e) == 1 and "咖啡" in e[0].get("text", ""), str(e))
    e = problems(push([{"type": "scene", "cast": [1]}]))
    gate("a malformed scene is a 422, not a crash", bool(e), str(e)[:90])

    res = push([soup])
    did = res.get("deck_id")
    gate("a finished story pushes clean", bool(did) and not res["pushed"]["warnings"], str(res.get("detail") or did))
    if not did:
        return
    deck = next(d for d in cli.get(BASE + "/api/decks", params={"include_tests": 1}).json()["pushed"] if d["id"] == did)
    c = deck["cards"][0]
    build = next(b for b in c["beats"] if b["beat"] == "build")
    asks = [b for b in c["beats"] if b["beat"] == "choice" and any(o.get("answer") for o in b["options"])]
    gate("answers, readings and glosses reach the page", bool(asks) and c["new_words"][0]["words"][0]["reading"]
         and c["picture"]["svg"].startswith("<svg") and deck["quick_replies"][0] == "Another story")

    story = {"beat": 14, "of": len(c["beats"]), "picks": [], "builds": [], "now": {"ask": asks[0]["prompt"]},
             "recent": [{"who": "x", "text": "姐姐卖汤。", "hidden": True}]}
    event(event="view")
    event(event="attempt", outcome={"story": story, "trail": [0, 1]})
    cli.post(BASE + "/api/session/respond", json={"test": True, "kind": "learner_message", "message": "who has it?",
                                                  "deck_id": did, "card_index": 0})
    r = mcp.wait_for_learner(2)
    row = r["card_results"][0]
    gate("a mid-story question carries the open question and hidden lines, plus the nudge-first rule",
         row["story"]["now"] and row["story"]["recent"][0]["hidden"] and "trail" not in row and "nudge first" in r["instruction"])

    def words():
        return {i["text"]: i for i in cli.get(BASE + "/api/lexicon", params={"lang": "cmn", "test": 1}).json()["items"]}
    before = words()
    done = {"story": {**story, "done": True, "picks": [{"ask": "?", "picked": "no", "right": False}],
                      "builds": [{"answer": build["answer"], "tries": 1}]}, "trail": [0]}
    event(event="complete", status="passed", outcome=done)
    after = words()
    gate("finishing adds the new words and the sentence built first try",
         all(w["text"] in after and w["text"] not in before for w in c["new_words"]) and after.get(build["answer"], {}).get("box") == 1,
         str(sorted(set(after) - set(before))))
    gate("a wrong pick never counts against a word", not [t for t, i in after.items() if i["last_issue"]])
    for s in STORIES[1:]:  # each story may use the words before it
        d = scene.load(ROOT / f"design/scenes/{s}.json")
        r = cli.post(BASE + "/api/deck/push", params={"dry_run": 1}, json={
            "test": True, "lang": "cmn", "title": s, "cards": [{**d, "type": "scene"}]}).json()
        gate(f"{s} is playable after the ones before it", r.get("ok"), str(r.get("detail") or r.get("warnings")))
        mcp.save_learner_note("cmn", items=[{"text": w["text"], "gloss": w["gloss"]} for w in d["new_words"]])


def main():
    from scripts.verify_pipeline import ensure_server
    cli = httpx.Client(timeout=60)
    proc = ensure_server(cli)
    try:
        real = cli.get(BASE + "/api/lexicon", params={"lang": "cmn"}).json()["stats"]
        step_pinyin()
        step_round(cli)
        gate("the learner's own Lexicon is untouched", cli.get(BASE + "/api/lexicon", params={"lang": "cmn"}).json()["stats"] == real)
    finally:
        if proc:
            proc.terminate()
    print(f"\n{sum(gates)}/{len(gates)} gates passed")
    return 0 if all(gates) else 1


if __name__ == "__main__":
    t = time.perf_counter()
    code = main()
    print(f"({time.perf_counter() - t:.1f} s)")
    sys.exit(code)
