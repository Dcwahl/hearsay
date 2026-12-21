#!/usr/bin/env python3
"""v2 verification (SPEC_V2 §6): v1 gates still pass, demo decks are clean, deck push /
long-poll / wakeup behave, and the MCP stdio bridge drives the loop end to end.

    .venv/bin/python scripts/verify_v2.py              # runs verify_pipeline.py first (~2-3 min)
    .venv/bin/python scripts/verify_v2.py --skip-v1    # v2 checks only (seconds)

All v2 traffic uses the server's isolated test channel (`test=1`): nothing appears in the
learner's browser or persisted session, and a gate checks exactly that.
Writes cache/verify/report_v2.json; exit code 1 if any gate fails.
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
BASE = os.environ.get("PL_URL", "http://127.0.0.1:8787")
OUT = ROOT / "cache" / "verify"
results: dict = {"gates": {}, "details": {}}
ALL_TYPES = ("teach", "listen_pick", "chunk_build", "shadow", "speak_from_cue", "minimal_pair", "custom_widget")
MCP_TOOLS = {"push_deck_and_wait", "wait_for_learner", "send_coach_message", "get_recent_attempts",
             "get_phoneme_weaknesses", "push_shadowing_drill", "push_minimal_pair",
             "get_learner_state", "save_learner_note", "debug_trace"}   # Phase 1 tools


def gate(name, ok, info=""):
    results["gates"][name] = {"ok": bool(ok), "info": info}
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}  {info}")


def ensure_server(cli: httpx.Client):
    from scripts.verify_pipeline import ensure_server as v1_ensure  # same start-or-reuse logic
    return v1_ensure(cli)


SEVEN = {
    "lang": "cmn", "title": "verify: every card type", "style_tag": "verify", "coach_intro": "verify intro",
    "quick_replies": ["continue"], "test": True,
    "cards": [
        {"type": "teach", "title": "t", "note": "n", "items": [{"speaker": "A", "text": "你好！", "gloss": "hi"},
                                                                {"speaker": "B", "text": "你好，我要一杯冰咖啡。"}]},
        {"type": "listen_pick", "audio_text": "买", "choices": [{"label": "买"}, {"label": "卖"}], "answer_index": 0},
        {"type": "chunk_build", "cue": "I'd like a cup of iced coffee.", "target_chunks": ["我要", "一杯", "冰咖啡"],
         "distractors": ["两杯"]},
        {"type": "shadow", "text": "我很好，谢谢。"},
        {"type": "speak_from_cue", "cue": "say hi", "target_text": "你好！", "hint": "你…",
         "partner_line": {"text": "你好！你要什么？"}},
        {"type": "minimal_pair", "word_a": "去", "word_b": "处", "target": "random", "reps": 2},
        {"type": "custom_widget", "title": "w", "height": 300,
         "html": "<!doctype html><html><head></head><body><button onclick=\"DeckBridge.complete({status:'passed'})\">done</button></body></html>"},
    ],
}


def step_v1(skip: bool):
    print("1. v1 pipeline (scripts/verify_pipeline.py)")
    if skip:
        print("   skipped (--skip-v1)")
        results["details"]["v1"] = "skipped"
        return
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "verify_pipeline.py")], cwd=ROOT,
                       capture_output=True, text=True)
    rep = json.loads((OUT / "report.json").read_text())
    g = rep["gates"]
    n_ok = sum(v["ok"] for v in g.values())
    for name, v in g.items():
        if not v["ok"]:
            print(f"     v1 FAIL: {name}  {v['info']}")
    gate("all v1 gates still pass", p.returncode == 0 and n_ok == len(g), f"{n_ok}/{len(g)}")
    results["details"]["v1"] = {"returncode": p.returncode, "gates": g}


def step_demo(cli):
    print("\n2. built-in demo decks")
    d = cli.get(BASE + "/api/decks").json()
    raw = json.loads((ROOT / "drills" / "demo_decks.json").read_text())
    rows, errors, n_text = [], {}, 0
    for deck in raw:
        r = cli.post(BASE + "/api/deck/push", params={"dry_run": 1, "test": 1}, json=deck)
        if r.status_code != 200:
            errors[deck["id"]] = r.json()["detail"]["errors"]
            continue
        clean = r.json()["deck"]
        types = [c["type"] for c in clean["cards"]]
        n_text += sum(len(c["items"]) if c["type"] == "teach" else 2 if c["type"] == "minimal_pair" else
                      2 if c["type"] == "speak_from_cue" and c.get("partner_line") else 1
                      for c in clean["cards"] if c["type"] != "custom_widget")
        rows.append({"id": deck["id"], "lang": deck["lang"], "cards": len(types), "types": types,
                     "warnings": r.json()["warnings"]})
        print(f"   {deck['id']:18} {deck['lang']:5} {len(types)} cards: {', '.join(types)}")
    gate("3 demo decks load with 0 OOV / schema errors", len(rows) == 3 and not errors and not d["demo_errors"]
         and len(d["demo"]) == 3, f"{len(rows)} ok, {sum(len(v) for v in errors.values())} errors, "
         f"{n_text} spoken texts validated")
    gate("demo decks avoid known-unreliable minimal pairs", all(not r["warnings"] for r in rows),
         "; ".join(w for r in rows for w in r["warnings"]) or "no warnings")
    results["details"]["demo"] = {"rows": rows, "errors": errors}


def step_push(cli):
    print("\n3. push a 7-card deck with every card type, and rejections")
    t = time.perf_counter()
    r = cli.post(BASE + "/api/deck/push", json=SEVEN)
    ms = (time.perf_counter() - t) * 1000
    body = r.json()
    ok = r.status_code == 200 and body.get("n_cards") == 7
    gate("7-card deck with all 7 types accepted", ok, f"HTTP {r.status_code}, {body.get('n_cards')} cards, "
         f"validate {body.get('validate_ms')} ms, round trip {ms:.0f} ms")
    deck = next(x for x in cli.get(BASE + "/api/decks", params={"include_tests": 1}).json()["pushed"]
                if x["id"] == body.get("deck_id"))
    cb = deck["cards"][2]
    chunk_py = [" ".join(u["surface"] for u in ch) for ch in cb["chunk_ann"]["target"]]
    teach_sandhi = [u["sandhi"] for u in deck["cards"][0]["items"][1]["ann"]["units"] if u["sandhi"]]
    gate("cmn text annotated server-side (ruby, post-sandhi tones, IPA)",
         chunk_py == ["wǒ yào", "yì bēi", "bīng kā fēi"] and len(teach_sandhi) == 2 and deck["cards"][3]["ann"]["ipa"],
         f"chunks {chunk_py}; 你好…一杯 sandhi notes {len(teach_sandhi)}")
    results["details"]["push"] = {"response": body, "chunk_pinyin": chunk_py, "sandhi": teach_sandhi}

    bad_cases = {
        "OOV hanzi (嗯: no model-vocab final)": {"type": "shadow", "text": "我嗯好"},
        "latin inside cmn text": {"type": "speak_from_cue", "cue": "c", "target_text": "我要coffee"},
        "empty string": {"type": "teach", "items": [{"text": "  "}]},
        "answer_index out of range": {"type": "listen_pick", "audio_text": "买", "choices": ["买", "卖"], "answer_index": 5},
        "unknown card type": {"type": "flashcard"},
    }
    before = len(cli.get(BASE + "/api/decks", params={"include_tests": 1}).json()["pushed"])
    rows = []
    for name, card in bad_cases.items():
        deck_in = {**SEVEN, "cards": [SEVEN["cards"][3], card]}
        r = cli.post(BASE + "/api/deck/push", json=deck_in)
        errs = r.json().get("detail", {}).get("errors", []) if r.status_code == 422 else []
        pin = errs and all(e["card_index"] == 1 for e in errs) and any("text" in e or e["field"] == "type" for e in errs)
        rows.append({"case": name, "status": r.status_code, "errors": errs, "ok": r.status_code == 422 and bool(pin)})
        print(f"   {name:38} HTTP {r.status_code}  {errs[0]['field'] if errs else ''}: {errs[0]['error'][:70] if errs else ''}")
    after = len(cli.get(BASE + "/api/decks", params={"include_tests": 1}).json()["pushed"])
    gate("bad decks rejected with 422 naming card index + offending text", all(x["ok"] for x in rows) and before == after,
         f"{sum(x['ok'] for x in rows)}/{len(rows)} cases, nothing stored")
    results["details"]["rejections"] = rows
    return body.get("deck_id")


def step_wait(cli, deck_id):
    print("\n4. long-poll: still_working timeout and wakeup latency")
    t = time.perf_counter()
    r = cli.get(BASE + "/api/session/wait", params={"timeout_s": 0.3, "test": 1}).json()
    el = time.perf_counter() - t
    gate("wait(timeout_s=0.3) returns still_working on time", r["status"] == "still_working" and 0.28 <= el < 1.0
         and "instruction" in r and r.get("progress", {}).get("total_cards") == 7, f"{el * 1000:.0f} ms, progress {r.get('progress')}")

    for _ in range(120):  # measure the wakeup itself, not contention with start-up reference pre-warming
        if not cli.get(BASE + "/api/health").json().get("prewarming"):
            break
        time.sleep(0.5)
    lat = []
    for k in range(15):
        box = {}

        def waiter():
            box["r"] = httpx.get(BASE + "/api/session/wait", params={"timeout_s": 10, "test": 1}, timeout=20).json()
            box["t"] = time.perf_counter()

        th = threading.Thread(target=waiter)
        th.start()
        time.sleep(0.3 + (k % 5) * 0.1)
        t0 = time.perf_counter()
        cli.post(BASE + "/api/session/respond", json={"kind": "learner_message", "message": f"ping {k}", "test": True})
        th.join()
        lat.append((box["t"] - t0) * 1000)
        assert box["r"]["learner_message"] == f"ping {k}", box["r"]
    s = sorted(lat)
    p90 = s[int(0.9 * (len(s) - 1))]
    gate("respond wakes a waiting coach in < 100 ms (median and p90)", statistics.median(lat) < 100 and p90 < 100,
         f"median {statistics.median(lat):.1f} ms, p90 {p90:.1f} ms, max {max(lat):.1f} ms over {len(lat)} wakeups")

    # learner finishes the deck: card telemetry + steering chip reach the coach
    cli.post(BASE + "/api/deck/card-event", json={"deck_id": deck_id, "card_index": 1, "event": "complete", "test": True,
                                                  "status": "struggled", "outcome": {"correct": False, "chosen_index": 1, "replays": 2}})
    cli.post(BASE + "/api/session/respond", json={"kind": "deck_completed", "message": "More speaking", "deck_id": deck_id, "test": True})
    r = cli.get(BASE + "/api/session/wait", params={"timeout_s": 2, "test": 1}).json()
    row = r.get("card_results", [{}, {}])[1]
    gate("deck_completed delivers per-card results + steering message",
         r["status"] == "deck_completed" and r["learner_message"] == "More speaking" and row.get("status") == "struggled"
         and row.get("replays") == 2 and len(r["card_results"]) == 7, f"card 1: {row}")
    cli.post(BASE + "/api/session/coach-message", json={"text": "verify coach note", "quick_replies": ["ok"], "test": True})
    msgs = cli.get(BASE + "/api/decks", params={"include_tests": 1}).json()["coach_messages"]
    gate("send_coach_message lands in the Coach Bar feed", msgs and msgs[-1]["text"] == "verify coach note"
         and msgs[-1]["quick_replies"] == ["ok"])
    results["details"]["wait"] = {"wakeup_ms": lat, "deck_completed": r}


async def _mcp_session():
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(command=sys.executable, args=[str(ROOT / "mcp_server.py")],
                                   env={**os.environ, "PL_TEST": "1", "PL_URL": BASE}, cwd=str(ROOT))
    out = {}
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as s:
            await s.initialize()
            out["tools"] = sorted(t.name for t in (await s.list_tools()).tools)

            def payload(res):
                return json.loads(res.content[0].text)

            small = [{"type": "listen_pick", "audio_text": "买", "choices": ["买", "卖"], "answer_index": 0},
                     {"type": "shadow", "text": "你好！"}]
            t = time.perf_counter()
            out["push"] = payload(await s.call_tool("push_deck_and_wait", {
                "lang": "cmn", "title": "verify via MCP", "cards": small, "timeout_s": 0.5}))
            out["push_s"] = time.perf_counter() - t
            out["bad"] = payload(await s.call_tool("push_deck_and_wait", {
                "lang": "cmn", "title": "bad", "cards": [{"type": "shadow", "text": "hello"}], "timeout_s": 0.5}))

            async def nudge():
                await asyncio.sleep(0.6)
                await asyncio.to_thread(httpx.post, BASE + "/api/session/respond",
                                        json={"kind": "learner_message", "message": "via mcp", "test": True})

            t = time.perf_counter()
            res, _ = await asyncio.gather(s.call_tool("wait_for_learner", {"timeout_s": 10}), nudge())
            out["wait"] = payload(res)
            out["wait_s"] = time.perf_counter() - t
            out["msg"] = payload(await s.call_tool("send_coach_message", {"text": "hi from verify", "wait": False}))
    return out


def step_mcp():
    print("\n5. MCP stdio bridge (PL_TEST=1)")
    out = asyncio.run(_mcp_session())
    gate("MCP exposes the 3 v2 + 4 v1 + 3 Phase 1 tools", set(out["tools"]) == MCP_TOOLS, ", ".join(out["tools"]))
    p = out["push"]
    gate("push_deck_and_wait pushes then long-polls (still_working)", p.get("status") == "still_working"
         and p.get("pushed", {}).get("n_cards") == 2, f"{out['push_s']:.2f} s, deck {p.get('pushed', {}).get('deck_id')}")
    b = out["bad"]
    gate("bad deck via MCP returns the full error list (no truncation)", b.get("error") == "HTTP 422"
         and b["detail"]["errors"][0]["card_index"] == 0, b.get("detail", {}).get("errors", [{}])[0].get("error", "")[:80])
    w = out["wait"]
    gate("wait_for_learner wakes on a Coach Bar message", w.get("status") == "learner_message"
         and w.get("learner_message") == "via mcp" and out["wait_s"] < 2.0, f"{out['wait_s']:.2f} s")
    results["details"]["mcp"] = out


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    skip_v1 = "--skip-v1" in sys.argv
    step_v1(skip_v1)
    cli = httpx.Client(timeout=60)
    proc = ensure_server(cli)
    real_before = cli.get(BASE + "/api/decks").json()
    try:
        step_demo(cli)
        deck_id = step_push(cli)
        step_wait(cli, deck_id)
        step_mcp()
        print("\n6. isolation + assets")
        real_after = cli.get(BASE + "/api/decks").json()
        same = ([d["id"] for d in real_before["pushed"]] == [d["id"] for d in real_after["pushed"]]
                and len(real_before["coach_messages"]) == len(real_after["coach_messages"]))
        gate("test traffic never reaches the learner's browser session", same,
             f"real decks {len(real_after['pushed'])}, real messages {len(real_after['coach_messages'])} (unchanged)")
        assets = {p: cli.get(BASE + p).status_code for p in
                  ("/", "/web/core.js", "/web/deck.js", "/web/lexicon.js", "/web/coach.js", "/web/main.js")}
        gate("UI assets served", all(v == 200 for v in assets.values()), str(assets))
    finally:
        if proc:
            proc.terminate()
    (OUT / "report_v2.json").write_text(json.dumps(results, ensure_ascii=False, indent=1, default=str))
    g = results["gates"]
    n_ok = sum(v["ok"] for v in g.values())
    print(f"\n{n_ok}/{len(g)} gates passed -> cache/verify/report_v2.json")
    sys.exit(0 if n_ok == len(g) else 1)


if __name__ == "__main__":
    main()
