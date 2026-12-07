#!/usr/bin/env python3
"""v3 verification (SPEC_V3 §7-8): the coach-loop fixes from the v2 play-test, the v3 card
type / built-in decks / layout, and (unless --skip-v2) every v1 + v2 gate.

    .venv/bin/python scripts/verify_v3.py              # runs verify_v2.py (and v1) first (~3 min)
    .venv/bin/python scripts/verify_v3.py --skip-v2    # v3 checks only (~30 s)

PL_URL picks the server (default http://127.0.0.1:8787). All deck traffic uses the isolated
test channel; scored takes are tagged source="verify". Writes cache/verify/report_v3.json.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
BASE = os.environ.get("PL_URL", "http://127.0.0.1:8787")
OUT = ROOT / "cache" / "verify"
results: dict = {"gates": {}, "details": {}}

PADARIA = "Quero um pão com manteiga, por favor."


def gate(name, ok, info=""):
    results["gates"][name] = {"ok": bool(ok), "info": info}
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}  {info}")


def push(cli, cards, lang="pt-br", dry_run=False, **extra):
    body = {"lang": lang, "title": "verify v3", "style_tag": "verify", "cards": cards, "test": True, **extra}
    r = cli.post(f"{BASE}/api/deck/push", params={"dry_run": int(dry_run), "test": 1}, json=body, timeout=90)
    return r.status_code, r.json()


def ev(cli, deck_id, event, **kw):
    r = cli.post(f"{BASE}/api/deck/card-event", json={"deck_id": deck_id, "event": event, "test": True, **kw})
    r.raise_for_status()
    return r.json()


def wait(cli, timeout_s=0.3):
    return cli.get(f"{BASE}/api/session/wait", params={"timeout_s": timeout_s, "test": 1}, timeout=timeout_s + 15).json()


def respond(cli, deck_id, kind, message=""):
    return cli.post(f"{BASE}/api/session/respond", json={"deck_id": deck_id, "kind": kind, "message": message,
                                                         "test": True}).json()


def drain(cli):
    while wait(cli, 0)["status"] != "still_working":
        pass


def tts_wav(cli, lang, text, voice="female") -> bytes:
    d = cli.post(f"{BASE}/api/tts", json={"lang": lang, "text": text, "voice": voice}, timeout=60).json()
    return cli.get(BASE + d["audio_url"]).content


def score(cli, lang, expected, wav, voice="female", **fields) -> dict:
    data = {"lang": lang, "text": expected, "source": "verify", "voice": voice, **{k: str(v) for k, v in fields.items()}}
    r = cli.post(f"{BASE}/api/score", files={"audio": ("t.wav", wav, "audio/wav")}, data=data, timeout=60)
    r.raise_for_status()
    return r.json()


def step_v2(skip: bool):
    print("1. v1 + v2 suites (scripts/verify_v2.py)")
    if skip:
        print("   skipped (--skip-v2)")
        results["details"]["v2"] = "skipped"
        return
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "verify_v2.py")], cwd=ROOT, capture_output=True, text=True)
    rep = json.loads((OUT / "report_v2.json").read_text())
    g = rep["gates"]
    n_ok = sum(v["ok"] for v in g.values())
    for name, v in g.items():
        if not v["ok"]:
            print(f"     v2 FAIL: {name}  {v['info']}")
    gate("all v1 + v2 gates still pass", p.returncode == 0 and n_ok == len(g), f"{n_ok}/{len(g)}")


def step_focus(cli):
    print("2. focus: a card can require one word to be right (feedback #3)")
    code, r = push(cli, [{"type": "shadow", "text": PADARIA, "focus": "pão"},
                         {"type": "speak_from_cue", "cue": "say no thanks", "target_text": "Não, obrigado.", "focus": "Não"}],
                   dry_run=True)
    f0, f1 = (r["deck"]["cards"][k]["focus"] for k in (0, 1)) if code == 200 else ({}, {})
    gate("focus resolves to the word's unit", code == 200 and f0.get("units") == [2], f"{code} {f0}")
    gate("focus that native audio gets right keeps its gate", f0.get("gate") is True and all(f0.get("native", {}).values()),
         f"native={f0.get('native')}")
    gate("focus that native audio fails is not enforced, and the coach is warned",
         f1.get("gate") is False and any("Não" in w and "native" in w for w in r.get("warnings", [])),
         f"gate={f1.get('gate')} warnings={r.get('warnings')}")
    code, r = push(cli, [{"type": "shadow", "text": PADARIA, "focus": "pao"},
                         {"type": "shadow", "text": "你好，我要一杯冰咖啡。", "focus": "咖啡"}], dry_run=True)
    errs = (r.get("detail") or {}).get("errors", []) if code == 422 else []
    gate("focus not in the text is rejected (field 'focus')", code == 422 and any(e["field"] == "focus" for e in errs),
         f"{code} {errs}")
    code, r = push(cli, [{"type": "shadow", "text": "你好，我要一杯冰咖啡。", "focus": "咖啡"}], lang="cmn", dry_run=True)
    gate("cmn focus spans characters", code == 200 and r["deck"]["cards"][0]["focus"]["units"] == [7, 8],
         str(r["deck"]["cards"][0]["focus"]) if code == 200 else str(r))

    code, r = push(cli, [{"type": "shadow", "text": PADARIA, "focus": "pão", "pass_score": 78}])
    did = r["deck_id"]
    good = score(cli, "pt-br", PADARIA, tts_wav(cli, "pt-br", PADARIA), deck_id=did, card_index=0, card_type="shadow")
    bad_wav = tts_wav(cli, "pt-br", "Quero um pau com manteiga, por favor.")
    bad = score(cli, "pt-br", PADARIA, bad_wav, deck_id=did, card_index=0, card_type="shadow")
    results["details"]["focus_takes"] = {"native": [good["overall_score"], good.get("focus")],
                                         "pau_for_pao": [bad["overall_score"], bad.get("focus")]}
    gate("native take passes its focus", (good.get("focus") or {}).get("ok") is True,
         f"score {good['overall_score']} focus {good.get('focus')}")
    gate("'pau' for 'pão' fails the focus even when the sentence score is high",
         (bad.get("focus") or {}).get("ok") is False and bad["overall_score"] >= 70,
         f"score {bad['overall_score']} focus {bad.get('focus')}")
    drain(cli)


def step_tones(cli):
    print("3. tone grades: shaky ('close') and native comparison reach the coach (feedback #2)")
    text = "你好！你好吗？"
    wav = tts_wav(cli, "cmn", text, "female")
    cal = cli.post(f"{BASE}/api/calibrate", files={"audio": ("c.wav", tts_wav(cli, "cmn", "我们今天下午三点在学校门口见面，然后一起去图书馆看书。"),
                                                              "audio/wav")}, data={"store": "0"}).json()
    r = score(cli, "cmn", text, wav, baseline_hz=cal["baseline_hz"], pitch_span_st=cal["pitch_span_st"])
    units = [u for u in r["units"] if u.get("tone_eval") and u["tone_eval"]["status"] == "ok"]
    gate("every graded syllable carries the native reference's tone", all("ref_tone" in u for u in units),
         str([(u["text"], u.get("ref_tone")) for u in units]))
    latest = cli.get(f"{BASE}/api/session/latest", params={"limit": 1, "include_tests": 1}).json()
    a = (latest.get("attempts") or latest.get("latest") or [{}])[-1] if isinstance(latest, dict) else latest[-1]
    tones = a.get("tones", [])
    results["details"]["tone_rows"] = tones
    gate("coach summary grades tones match | close | miss, with native_ok",
         tones and all(t.get("grade") in ("match", "close", "miss") and "native_ok" in t for t in tones)
         and "tone_shaky" in a, json.dumps([(t["syllable"], t["grade"], t.get("native_ok")) for t in tones], ensure_ascii=False))


def step_progress(cli):
    print("4. progress never moves backwards (feedback #5)")
    code, r = push(cli, [{"type": "teach", "items": ["Bom dia!"]}, {"type": "teach", "items": ["Tudo bem?"]},
                         {"type": "teach", "items": ["Obrigado."]}])
    did = r["deck_id"]
    ev(cli, did, "view", card_index=2)
    p = ev(cli, did, "complete", card_index=1, status="passed", outcome={"plays": 1})["progress"]  # late 'complete' of card 2
    gate("a late 'complete' for the previous card doesn't drag 'current' back", p["current_card"] == 3, str(p))
    p = ev(cli, did, "attempt", card_index=0, outcome={"plays": 2})["progress"]
    gate("attempts don't move 'current' either", p["current_card"] == 3, str(p))
    drain(cli)


def step_complete(cli):
    print("5. reaching the summary reports the deck (feedback #1)")
    cards = [{"type": "teach", "items": ["Bom dia!"]}]
    _, r = push(cli, cards)
    did = r["deck_id"]
    drain(cli)
    ev(cli, did, "summary", grace_s=0.4)
    w = wait(cli, 5)
    gate("ignored summary -> deck_completed after the grace period ('continue', auto)",
         w["status"] == "deck_completed" and w["learner_message"] == "continue" and w["events"][0]["auto"],
         f"{w['status']} msg={w.get('learner_message')!r} events={w.get('events')}")
    rr = respond(cli, did, "deck_completed", "More speaking")
    w = wait(cli, 2)
    gate("a chip tapped after the report goes as a learner_message",
         rr.get("delivered_as") == "learner_message" and w["status"] == "learner_message"
         and w["learner_message"] == "More speaking", f"{rr} -> {w['status']} {w.get('learner_message')!r}")
    rr = respond(cli, did, "deck_completed", "continue")
    gate("a bare Continue after the report is a no-op", rr.get("already_completed") is True and wait(cli, 0.3)["status"]
         == "still_working", str(rr))

    _, r = push(cli, cards)
    did = r["deck_id"]
    ev(cli, did, "summary", grace_s=0.3)
    time.sleep(0.8)  # the auto report is queued but the coach hasn't picked it up yet
    respond(cli, did, "deck_completed", "Make it harder")
    w = wait(cli, 2)
    gate("a chip tapped before the coach picks up the report rides along with it",
         w["status"] == "deck_completed" and w["learner_message"] == "Make it harder" and len(w["events"]) == 1,
         f"{w['status']} {w.get('learner_message')!r} n_events={len(w.get('events', []))}")

    _, r = push(cli, cards)
    did = r["deck_id"]
    ev(cli, did, "summary", grace_s=1.0)
    respond(cli, did, "deck_completed", "Switch to Pimsleur style")
    w1 = wait(cli, 2)
    time.sleep(1.3)
    w2 = wait(cli, 0.3)
    gate("a chip within the grace period is the report, and no second report follows",
         w1["status"] == "deck_completed" and w1["learner_message"] == "Switch to Pimsleur style"
         and w2["status"] == "still_working", f"{w1['status']} then {w2['status']}")

    _, r = push(cli, cards)
    did = r["deck_id"]
    ev(cli, did, "summary", grace_s=0.4)
    ev(cli, did, "reset")
    time.sleep(0.8)
    gate("'Play again' cancels the pending report", wait(cli, 0.3)["status"] == "still_working")


def step_live(cli):
    print("6. still_working carries live status + idle time (feedback #4, #6)")
    _, r = push(cli, [{"type": "teach", "items": ["Bom dia!"]}, {"type": "shadow", "text": PADARIA, "focus": "pão"}])
    did = r["deck_id"]
    drain(cli)
    ev(cli, did, "view", card_index=1)
    take = {"score": 95, "flagged": ["pão: ɐ̃ʊ̃→aː (err)"], "tone_misses": [], "focus_ok": False}
    ev(cli, did, "attempt", card_index=1, outcome={"n_takes": 1, "best_score": 95, "pass_score": 78, "last_take": take,
                                                    "focus": {"text": "pão", "gate": True, "ok_takes": 0, "last_ok": False}})
    w = wait(cli, 0.3)
    live = w.get("live") or {}
    rows = live.get("since_last_check", [])
    gate("still_working reports the card the learner is on", (live.get("on_card") or {}).get("i") == 1, str(live.get("on_card")))
    gate("still_working reports takes since the last check (score, flags, focus)",
         len(rows) == 1 and rows[0]["last_take"]["focus_ok"] is False and rows[0]["focus"]["text"] == "pão", json.dumps(rows, ensure_ascii=False))
    gate("still_working reports idle_s", isinstance(w.get("idle_s"), int) and w["idle_s"] < 5, str(w.get("idle_s")))
    w = wait(cli, 0.3)
    gate("live rows are delivered once", (w.get("live") or {}).get("since_last_check") == [], str(w.get("live")))
    import server  # the idle rule itself, without waiting five minutes

    c = server.S.coach["test"]
    c.last_activity = time.time() - 400
    out = server.still_working("test")
    gate("after 5 idle minutes the instruction says: one nudge, then stop polling",
         "stop polling" in out["instruction"] and "resume" in out["instruction"], out["instruction"][:90])


def main():
    skip_v2 = "--skip-v2" in sys.argv
    OUT.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    with httpx.Client(timeout=30) as cli:
        h = cli.get(f"{BASE}/api/health").json()
        if not h.get("ready"):
            sys.exit(f"server at {BASE} is not ready")
        step_v2(skip_v2)
        step_focus(cli)
        step_tones(cli)
        step_progress(cli)
        step_complete(cli)
        step_live(cli)
    g = results["gates"]
    n_ok = sum(v["ok"] for v in g.values())
    results["elapsed_s"] = round(time.time() - t0, 1)
    (OUT / "report_v3.json").write_text(json.dumps(results, ensure_ascii=False, indent=1, default=str))
    print(f"\n{n_ok}/{len(g)} gates passed in {results['elapsed_s']} s -> cache/verify/report_v3.json")
    sys.exit(0 if n_ok == len(g) else 1)


if __name__ == "__main__":
    main()
