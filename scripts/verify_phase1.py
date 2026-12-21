#!/usr/bin/env python3
"""Phase 1 verification (SPEC_PHASE1 §5 + SPEC_PHASE1B §4): starter Spine validity, the input_choice
card, the Leitner Lexicon + learner-state MCP tools, the Paper Press Stage UI, the debug tooling,
Phase 1B: the explain card + saved concept Notes, the global playback speed, and level-aware onboarding,
and Phase 1C (SPEC_PHASE1C §5): Home Base / Paper Trail views, the speed cycle order, the desk keepsake
SVG sanitizer, stale deck_completed isolation and audio playback counting as learner activity.

    .venv/bin/python scripts/verify_phase1.py

Uses an already-running server on PL_URL (default 127.0.0.1:8787) or starts one. All server
traffic uses the isolated test channel (`test=1`, MCP bridge with PL_TEST=1): the learner's real
Lexicon (data/learner.db) and browser session are never touched — a gate checks that.
Writes cache/verify/report_phase1.json; exit code 1 if any gate fails.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import lexicon as lexlib  # noqa: E402

BASE = os.environ.get("PL_URL", "http://127.0.0.1:8787")
OUT = ROOT / "cache" / "verify"
results: dict = {"gates": {}, "details": {}}
HANZI = re.compile(r"[㐀-鿿]")
SPINE_PUNCT = set("，。！？、…")


def gate(name, ok, info=""):
    results["gates"][name] = {"ok": bool(ok), "info": info}
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}  {info}")


def ensure_server(cli: httpx.Client):
    from scripts.verify_pipeline import ensure_server as v1_ensure  # same start-or-reuse logic
    return v1_ensure(cli)


# ---------------------------------------------------------------------------------------- 1. Spine
def step_spine(cli):
    print("1. starter Spine (spines/cmn_starter.json)")
    path = ROOT / "spines" / "cmn_starter.json"
    sp = json.loads(path.read_text())
    items = [(c["id"], it) for c in sp["clusters"] for it in c["items"]]
    texts = [it["text"] for _, it in items]
    problems = []
    for cid, it in items:
        t = it["text"]
        if not t or any(not (HANZI.match(ch) or ch in SPINE_PUNCT) for ch in t):
            problems.append(f"{cid}: {t!r} is not hanzi-only")
        for k in ("reading", "gloss"):
            if not isinstance(it.get(k), str) or not it[k].strip():
                problems.append(f"{cid}: {t!r} missing {k}")
    dups = sorted({t for t in texts if texts.count(t) > 1})
    gate("Spine shape: 8 clusters, 100-120 hanzi-only items with reading + gloss, no duplicates",
         sp.get("lang") == "cmn" and len(sp["clusters"]) == 8 and 100 <= len(items) <= 120 and not problems and not dups,
         f"{len(sp['clusters'])} clusters, {len(items)} items" + (f"; {problems[:3]}" if problems else "")
         + (f"; dups {dups}" if dups else ""))

    # Every item through deck.py validation + the annotator (OOV / invalid chars fail the dry-run push).
    anns, errors = {}, []
    for k in range(0, len(texts), 80):
        chunk = texts[k:k + 80]
        cards = [{"type": "teach", "items": chunk[j:j + 4]} for j in range(0, len(chunk), 4)]
        r = cli.post(BASE + "/api/deck/push", params={"dry_run": 1, "test": 1},
                     json={"lang": "cmn", "title": "verify spine", "cards": cards, "test": True}, timeout=180)
        if r.status_code != 200:
            errors += r.json()["detail"]["errors"]
            continue
        for c in r.json()["deck"]["cards"]:
            for it in c["items"]:
                anns[it["text"]] = it.get("ann") or {}
    short = [t for t in texts if t in anns and len(anns[t].get("units") or []) != len(HANZI.findall(t))]
    gate("every Spine item validates in deck.py + annotator (0 invalid chars / OOV)",
         not errors and len(anns) == len(set(texts)) and not short,
         f"{len(anns)}/{len(set(texts))} annotated" + (f"; errors {errors[:2]}" if errors else "")
         + (f"; unit-count mismatch {short[:4]}" if short else ""))

    lex = lexlib.Lexicon(None)
    loaded = lexlib.load_spine(ROOT, "cmn")
    st = lex.state("cmn", loaded)
    nc = (st.get("spine") or {}).get("next_cluster") or {}
    gate("load_spine + empty Lexicon -> next_cluster is the first cluster",
         nc.get("id") == sp["clusters"][0]["id"] and len(nc.get("unseen") or []) == 5, f"next {nc.get('id')}: {nc.get('unseen')}")
    results["details"]["spine"] = {"n_items": len(items), "clusters": [(c["id"], len(c["items"])) for c in sp["clusters"]]}


# --------------------------------------------------------------------------------- 2. input_choice
IC_DECK = {
    "lang": "cmn", "title": "verify: input_choice", "style_tag": "onboard", "test": True,
    "cards": [
        {"type": "input_choice", "prompt": "What's your name?", "input": {"placeholder": "e.g. Diego"},
         "submit_label": "Continue →"},
        {"type": "input_choice", "prompt": "Pick your Chinese name", "submit_label": "I'm {choice} →",
         "choices": [{"id": "dige", "text": "迪戈", "description": "sounds closest", "speak_text": "我叫迪戈。"},
                     {"id": "dage", "text": "大哥", "description": "big brother"}]},
        {"type": "shadow", "text": "我叫迪戈。"},
    ],
}
IC_BAD = {
    "lang": "cmn", "title": "verify: bad input_choice", "test": True,
    "cards": [
        {"type": "input_choice", "prompt": "nothing to answer"},                                   # no input, no choices
        {"type": "input_choice", "prompt": "one choice", "choices": [{"text": "迪戈"}]},            # < 2 choices
        {"type": "input_choice", "prompt": "dup ids", "choices": [{"id": "a", "text": "迪戈"}, {"id": "a", "text": "大哥"}]},
        {"type": "input_choice", "prompt": "latin speak", "choices": [{"text": "迪戈", "speak_text": "Diego"},
                                                                       {"text": "大哥", "speak_text": "大哥"}]},
    ],
}


def step_input_choice(cli):
    import deck as decklib
    print("\n2. input_choice card")
    r = cli.post(BASE + "/api/deck/push", params={"dry_run": 1, "test": 1}, json=IC_DECK, timeout=60)
    ok = r.status_code == 200
    clean = r.json()["deck"] if ok else {}
    c0, c1 = (clean.get("cards") or [{}, {}])[:2]
    ch = c1.get("choices") or []
    gate("valid input_choice deck accepted (readings from the choice text; hanzi text doubles as speak_text)",
         ok and c0.get("input") is not None and c0.get("choices") == [] and len(ch) == 2
         and [x.get("reading") for x in ch] == ["dí gē", "dà gē"] and [x.get("speak_text") for x in ch] == ["我叫迪戈。", "大哥"],
         f"choices {[(x.get('id'), x.get('reading')) for x in ch]}" if ok else r.text[:200])

    r = cli.post(BASE + "/api/deck/push", params={"dry_run": 1, "test": 1}, json=IC_BAD, timeout=60)
    errs = r.json().get("detail", {}).get("errors", []) if r.status_code == 422 else []
    bad_cards = sorted({e.get("card_index") for e in errs})
    gate("malformed input_choice cards rejected, all problems reported at once",
         r.status_code == 422 and bad_cards == [0, 1, 2, 3], f"HTTP {r.status_code}, cards {bad_cards}, {len(errs)} errors")

    tts = decklib.tts_texts(clean) if ok else []
    gate("TTS pre-warm list includes every input_choice speak_text",
         ("我叫迪戈。", "main", False) in tts and ("大哥", "main", False) in tts, str([t for t, _, _ in tts]))

    # Round trip: push for real (test channel), complete the cards with browser-shaped outcomes,
    # report the deck, and read card_results back the way the Tutor's wait does.
    r = cli.post(BASE + "/api/deck/push", params={"test": 1}, json=IC_DECK, timeout=60)
    did = r.json().get("deck_id") or r.json().get("id") if r.status_code == 200 else None
    if did is None and r.status_code == 200:
        did = (r.json().get("deck") or {}).get("id")
    ev = lambda **b: cli.post(BASE + "/api/deck/card-event", json={"deck_id": did, "test": True, **b}, timeout=20)
    cli.get(BASE + "/api/session/wait", params={"timeout_s": 0, "test": 1}, timeout=20)   # drain anything queued
    ev(event="view", card_index=0, card_type="input_choice")
    ev(event="complete", card_index=0, card_type="input_choice", status="passed", outcome={"input_value": "Diego"})
    ev(event="complete", card_index=1, card_type="input_choice", status="passed",
       outcome={"selected_id": "dige", "selected_text": "迪戈"})
    ev(event="summary")
    cli.post(BASE + "/api/session/respond", json={"kind": "deck_completed", "deck_id": did, "message": "continue", "test": True})
    w = {}
    for _ in range(6):
        w = cli.get(BASE + "/api/session/wait", params={"timeout_s": 5, "test": 1}, timeout=30).json()
        if w.get("status") == "deck_completed":
            break
    rows = w.get("card_results") or []
    r0 = rows[0] if rows else {}
    r1 = rows[1] if len(rows) > 1 else {}
    gate("input_choice telemetry round-trips into card_results (input_value / selected_id / selected_text)",
         w.get("status") == "deck_completed" and r0.get("input_value") == "Diego" and r1.get("selected_id") == "dige"
         and r1.get("selected_text") == "迪戈" and r0.get("type") == "input_choice",
         f"{w.get('status')}: {json.dumps(rows[:2], ensure_ascii=False)[:220]}")
    results["details"]["input_choice"] = {"deck_id": did, "card_results": rows}


# ------------------------------------------------------------------------------- 3. Leitner Lexicon
def step_leitner():
    print("\n3. lexicon.py Leitner scheduling (in-memory store, injected clock)")
    L = lexlib.Lexicon(None)
    t0 = datetime(2026, 3, 2, 10, 0).astimezone()
    day = lambda n, h=10: (t0 + timedelta(days=n)).replace(hour=h)
    boxes = []
    a = L.review("cmn", "咖啡", True, now=day(0)); boxes.append(a["box"])                  # new -> 1 (due +1d)
    b = L.review("cmn", "咖啡", True, now=day(0, 11)); boxes.append(b["box"])               # same day, not due -> stays 1
    st_day1 = L.stats("cmn", now=day(1))
    c = L.review("cmn", "咖啡", True, now=day(1)); boxes.append(c["box"])                  # due -> 2 (+3d)
    d = L.review("cmn", "咖啡", True, now=day(4)); boxes.append(d["box"])                  # due -> 3 solid (+7d)
    e = L.review("cmn", "咖啡", True, now=day(11)); boxes.append(e["box"])                 # due -> 4 mastered (+21d)
    gate("pass on a due item climbs the boxes 1→2→3→4; a not-yet-due pass doesn't move it",
         boxes == [1, 1, 2, 3, 4] and e["status"] == "mastered" and d["status"] == "solid",
         f"boxes {boxes}, statuses {a['status']}/{d['status']}/{e['status']}")
    gate("due_today counts an item once its interval elapses (end of local day)",
         L.stats("cmn", now=day(0))["due_today"] == 0 and st_day1["due_today"] == 1
         and L.stats("cmn", now=day(32))["due_today"] == 1 and L.stats("cmn", now=day(20))["due_today"] == 0,
         f"day0 {L.stats('cmn', now=day(0))['due_today']}, day1 {st_day1['due_today']}, day20 "
         f"{L.stats('cmn', now=day(20))['due_today']}, day32 {L.stats('cmn', now=day(32))['due_today']}")
    m = L.review("cmn", "咖啡", False, issue="T1 heard as T2 on 咖", now=day(12))
    st = L.stats("cmn", now=day(12))
    gate("a miss drops to box 1 (shaky), records the issue and makes it due today",
         m["box"] == 1 and m["status"] == "shaky" and m["last_issue"] == "T1 heard as T2 on 咖" and m["due"] and st["shaky"] == 1,
         f"box {m['box']}, {m['status']}, issue {m['last_issue']!r}, due_today {st['due_today']}")

    # Auto-capture: a pass on a phrase also credits the Spine items it contains; a miss only exposes them.
    spine = lexlib.load_spine(ROOT, "cmn")
    L.capture("cmn", "你好，我要一杯冰咖啡。", "pass", kind="spoken", spine=spine, now=day(12))
    L.capture("cmn", "谢谢，再见！", "miss", kind="spoken", spine=spine, issue="T4 heard as T2 on 谢", now=day(12))
    L.capture("cmn", "大杯还是小杯？", "expose", kind="teach", spine=spine, now=day(12))
    items = {it["text"]: it for it in L.items("cmn", now=day(12))}
    hits = [t for t in ("你好", "我要") if t in items and items[t]["box"] >= 1]
    gate("capture(): the phrase + contained Spine chunks are tracked (pass credits, miss exposes, teach exposes)",
         "你好，我要一杯冰咖啡" in items and hits and items.get("谢谢，再见", {}).get("status") == "shaky"
         and items.get("大杯还是小杯", {}).get("box") == 0,
         f"{len(items)} items; credited {hits}; 谢谢，再见 {items.get('谢谢，再见', {}).get('status')}")

    L.set_profile("cmn", {"name": "Diego", "target_name": "迪戈", "level": "beginner"})
    s = L.state("cmn", spine, now=day(12))
    keys = {"lang", "profile", "stats", "due_today", "known_solid", "recurring_weaknesses", "spine"}
    nc = (s.get("spine") or {}).get("next_cluster") or {}
    size = len(json.dumps(s, ensure_ascii=False))
    gate("state(): compact schema with shaky items first and spine.next_cluster",
         keys <= set(s) and s["profile"].get("target_name") == "迪戈" and s["due_today"]
         and "issue" in s["due_today"][0] and nc.get("id") and nc.get("title") and "progress" in nc and size < 2500,
         f"{size} chars; due {[d['text'] for d in s['due_today']]}; next {nc.get('id')} {nc.get('progress')}")
    results["details"]["leitner_state"] = s


# --------------------------------------------------------------------------------- 4. MCP tools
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

            out["state0"] = payload(await s.call_tool("get_learner_state", {"lang": "cmn"}))
            out["save"] = payload(await s.call_tool("save_learner_note", {
                "lang": "cmn", "profile": {"name": "Diego", "target_name": "迪戈", "target_name_reading": "Dí gē"},
                "items": [{"text": "迪戈", "gloss": "my Chinese name"}]}))
            out["bad"] = payload(await s.call_tool("save_learner_note", {"lang": "cmn", "items": [{"text": "Diego"}]}))
            out["state1"] = payload(await s.call_tool("get_learner_state", {"lang": "cmn"}))
            await asyncio.to_thread(httpx.post, BASE + "/api/debug/trace", json={
                "test": True, "events": [{"kind": "play_start", "t_ms": k, "play_id": k} for k in range(1, 61)],
                "state": {"view": "card", "card_type": "teach"}})
            out["debug"] = payload(await s.call_tool("debug_trace", {}))
    return out


def step_mcp(cli, real_before):
    print("\n4. learner-state MCP tools (PL_TEST=1) + auto-capture through the server")
    cli.post(BASE + "/api/lexicon/reset", json={"test": True}).raise_for_status()
    out = asyncio.run(_mcp_session())
    gate("MCP exposes get_learner_state + save_learner_note",
         {"get_learner_state", "save_learner_note"} <= set(out["tools"]), ", ".join(out["tools"]))
    s0, s1 = out["state0"], out["state1"]
    keys = {"lang", "profile", "stats", "due_today", "known_solid", "recurring_weaknesses", "spine"}
    nc = (s0.get("spine") or {}).get("next_cluster") or {}
    gate("get_learner_state returns the compact schema incl. spine.next_cluster",
         keys <= set(s0) and nc.get("id") == "greetings" and len(json.dumps(s0, ensure_ascii=False)) < 2500,
         f"keys {sorted(s0)}; next {nc.get('id')}")
    gate("save_learner_note persists profile.target_name and surfaces it in get_learner_state",
         out["save"].get("ok") and s1.get("profile", {}).get("target_name") == "迪戈"
         and s1["stats"]["total"] >= 1 and (out["save"]["items"] or [{}])[0].get("reading"),
         f"profile {s1.get('profile')}; saved {out['save'].get('items')}")
    gate("save_learner_note rejects Latin text for cmn (nothing saved)",
         out["bad"].get("error") == "HTTP 422", str(out["bad"])[:120])

    # Auto-capture hook: finishing cards in a pushed deck (test channel) updates the test Lexicon.
    deck = {"lang": "cmn", "title": "verify: auto-capture", "test": True, "cards": [
        {"type": "teach", "items": [{"text": "大杯还是小杯？", "gloss": "large or small?"}]},
        {"type": "shadow", "text": "我要一杯冰咖啡。"},
        {"type": "listen_pick", "audio_text": "谢谢", "choices": [{"label": "谢谢"}, {"label": "姐姐"}], "answer_index": 0}]}
    r = cli.post(BASE + "/api/deck/push", params={"test": 1}, json=deck, timeout=60).json()
    did = r.get("deck_id") or (r.get("deck") or {}).get("id")
    ev = lambda **b: cli.post(BASE + "/api/deck/card-event", json={"deck_id": did, "test": True, **b}, timeout=20)
    ev(event="complete", card_index=0, card_type="teach", status="passed", outcome={"plays": 1})
    ev(event="complete", card_index=1, card_type="shadow", status="passed",
       outcome={"n_takes": 1, "best_score": 91, "passed_take": True, "tone_misses": []})
    ev(event="complete", card_index=2, card_type="listen_pick", status="struggled", outcome={"correct": False, "chosen_index": 1})
    lx = cli.get(BASE + "/api/lexicon", params={"lang": "cmn", "test": 1}).json()
    by = {it["text"]: it for it in lx["items"]}
    gate("card completions auto-capture into the (test) Lexicon: teach→seen, pass→box 1, miss→shaky",
         by.get("大杯还是小杯", {}).get("box") == 0 and by.get("我要一杯冰咖啡", {}).get("box") == 1
         and by.get("谢谢", {}).get("status") == "shaky",
         f"{[(t, it['box'], it['status']) for t, it in by.items()]}")
    real_after = cli.get(BASE + "/api/lexicon", params={"lang": "cmn"}).json()
    gate("test traffic never reaches the learner's real Lexicon",
         real_after["stats"] == real_before["stats"] and real_after["profile"] == real_before["profile"],
         f"real stats {real_after['stats']}")
    cli.post(BASE + "/api/lexicon/reset", json={"test": True})
    forbidden = cli.post(BASE + "/api/lexicon/reset", json={})
    gate("the real Lexicon can't be reset over HTTP", forbidden.status_code == 403, f"HTTP {forbidden.status_code}")
    dbg = out["debug"]
    tr, st = dbg.get("trace", {}), dbg.get("state", {})
    gate("MCP debug_trace returns state + the newest 40 trace events by default",
         len(tr.get("events", [])) == 40 and tr["events"][-1]["play_id"] == 60 and st.get("browser", {}).get("state", {}).get("card_type") == "teach"
         and {"server", "tutor", "browser"} <= set(st),
         f"{len(tr.get('events', []))} events, last play_id {tr.get('events', [{}])[-1].get('play_id')}, state keys {sorted(st)}")
    results["details"]["mcp"] = {k: v for k, v in out.items() if k != "debug"}


# ---------------------------------------------------------------------- 7. explain card + Notes (1B)
TONES_EXPLAIN = {
    "type": "explain", "title": "The 4 Mandarin Tones",
    "sections": [
        {"heading": "Pitch changes the word, not just the mood",
         "text": "Every syllable carries a pitch shape: **Tone 1** high & flat, **Tone 2** rising, **Tone 3** low, "
                 "and **Tone 4** a sharp drop. Tap the pairs below."},
        {"heading": "Real-life Tone 3", "text": "Drop low and stay low."}],
    "examples": [{"text": "咖啡", "gloss": "coffee", "tag": "T1+T1"}, {"text": "中国", "gloss": "China", "tag": "T1+T2"},
                 {"text": "你好", "gloss": "hello", "tag": "T2+T3"}, {"text": "谢谢", "gloss": "thanks", "tag": "T4+0"}]}
EXPLAIN_DECK = {"lang": "cmn", "title": "verify: explain", "style_tag": "onboard", "test": True, "cards": [
    TONES_EXPLAIN,
    {**TONES_EXPLAIN, "concept_id": "cmn-3-3-sandhi", "title": "Tone 3 + Tone 3", "summary": "Two low tones: the first one rises.",
     "sections": [{"text": "Two Tone 3s in a row turn the first into a rising tone: *nǐ hǎo* → *ní hǎo*."}],
     "examples": [{"text": "你好"}, {"text": "很好"}], "cta_label": "Makes sense →"}]}
EXPLAIN_BAD = {"lang": "cmn", "title": "verify: bad explain", "test": True, "cards": [
    {"type": "explain", "title": "Too long", "sections": [{"text": "声调 " * 10 + "x" * 1600}]},          # > 1600 chars
    {"type": "explain", "sections": [{"text": "No title here."}]},                                       # no title
    {"type": "explain", "title": "No sections", "sections": []},                                         # 0 sections
    {"type": "explain", "title": "Bad examples", "sections": [{"text": "ok"}],
     "examples": [{"text": "ni hao"}]},                                                                   # Latin cmn example
    {"type": "explain", "title": "Too many", "sections": [{"text": "ok"}], "examples": ["你好"] * 7}]}   # > 6 examples


def step_explain(cli, real_before):
    import deck as decklib
    print("\n7. explain card + saved concept Notes (SPEC_PHASE1B §1)")
    cli.post(BASE + "/api/lexicon/reset", json={"test": True}).raise_for_status()
    r = cli.post(BASE + "/api/deck/push", params={"dry_run": 1, "test": 1}, json=EXPLAIN_DECK, timeout=60)
    ok = r.status_code == 200
    cards = r.json()["deck"]["cards"] if ok else [{}, {}]
    c0, c1 = cards[0], cards[1]
    ex = c0.get("examples") or []
    readings = [" ".join(u.get("surface") or u.get("pinyin") for u in (x.get("ann") or {}).get("units", [])) for x in ex]
    gate("explain card validates: concept_id slug + summary default + annotated examples + default CTA",
         ok and c0.get("concept_id") == "cmn-the-4-mandarin-tones" and c1.get("concept_id") == "cmn-3-3-sandhi"
         and c0.get("summary", "").startswith("Every syllable carries a pitch shape") and "**" not in c0.get("summary", "")
         and len(c0.get("sections", [])) == 2 and len(ex) == 4 and all(readings) and readings[0] == "kā fēi"
         and c0.get("cta_label") == "Got it →" and c1.get("cta_label") == "Makes sense →",
         f"ids {c0.get('concept_id')}, {c1.get('concept_id')}; summary {c0.get('summary', '')[:50]!r}; readings {readings}"
         if ok else r.text[:200])
    tts = decklib.tts_texts(r.json()["deck"]) if ok else []
    gate("TTS pre-warm list includes every explain example",
         all((t, "main", False) in tts for t in ("咖啡", "中国", "你好", "谢谢", "很好")), str([t for t, _, _ in tts]))
    r = cli.post(BASE + "/api/deck/push", params={"dry_run": 1, "test": 1}, json=EXPLAIN_BAD, timeout=60)
    errs = r.json().get("detail", {}).get("errors", []) if r.status_code == 422 else []
    by = {e.get("card_index"): e for e in errs}
    gate("malformed explain cards rejected at once (>1600-char body, no title, 0 sections, Latin example, 7 examples)",
         r.status_code == 422 and sorted(by) == [0, 1, 2, 3, 4] and "1600" in by[0]["error"]
         and any(e.get("field") == "examples[0].text" for e in errs),
         f"HTTP {r.status_code}, cards {sorted(by)}: {[e['field'] for e in errs]}")

    # Round trip on the test channel: finishing the card saves the concept; finishing it again bumps seen_count.
    def run_deck():
        r = cli.post(BASE + "/api/deck/push", params={"test": 1}, json=EXPLAIN_DECK, timeout=60).json()
        did = r.get("deck_id")
        ev = lambda **b: cli.post(BASE + "/api/deck/card-event", json={"deck_id": did, "test": True, **b}, timeout=20)
        ev(event="view", card_index=0, card_type="explain")
        ev(event="complete", card_index=0, card_type="explain", status="passed",
           outcome={"concept_id": "cmn-the-4-mandarin-tones", "examples_played": 2})
        ev(event="complete", card_index=1, card_type="explain", status="skipped", outcome={"skipped": True})
        return did
    run_deck()
    lx = cli.get(BASE + "/api/lexicon", params={"lang": "cmn", "test": 1}).json()
    cons = {c["id"]: c for c in lx.get("concepts", [])}
    t4 = cons.get("cmn-the-4-mandarin-tones", {})
    gate("finishing an explain card saves it to learner_concepts → GET /api/lexicon concepts (sections + example readings)",
         list(cons) == ["cmn-the-4-mandarin-tones"] and len(t4.get("sections", [])) == 2
         and [x.get("reading") for x in t4.get("examples", [])][:1] == ["kā fēi"] and t4.get("seen_count") == 1
         and lx["stats"]["total"] == 0,
         f"concepts {list(cons)} (a skipped explain card isn't saved; examples aren't Lexicon words: total {lx['stats']['total']})")
    st = cli.get(BASE + "/api/learner/state", params={"lang": "cmn", "test": 1}).json()
    cc = st.get("concepts_covered") or []
    gate("GET /api/learner/state carries compact concepts_covered {id, title, summary, last_seen}",
         len(cc) == 1 and set(cc[0]) == {"id", "title", "summary", "last_seen"} and cc[0]["id"] == "cmn-the-4-mandarin-tones"
         and re.fullmatch(r"\d{4}-\d{2}-\d{2}", cc[0]["last_seen"] or ""), json.dumps(cc, ensure_ascii=False)[:200])
    run_deck()
    up = cli.post(BASE + "/api/lexicon/upsert", json={"lang": "cmn", "test": True, "concepts": [
        {"concept_id": "cmn-ma-questions", "title": "Yes/no questions with 吗", "summary": "Add 吗 to the end of a statement.",
         "examples": [{"text": "你好吗？", "gloss": "how are you?"}]}]})
    bad = cli.post(BASE + "/api/lexicon/upsert", json={"lang": "cmn", "test": True, "concepts": [
        {"title": "", "sections": [{"text": "x"}]}]})
    lx = cli.get(BASE + "/api/lexicon", params={"lang": "cmn", "test": 1}).json()
    order = [c["id"] for c in lx.get("concepts", [])]
    seen = {c["id"]: c["seen_count"] for c in lx.get("concepts", [])}
    gate("re-finishing bumps seen_count; save_learner_note(concepts=…) saves a Tutor note, rejects a bad one; newest first",
         up.status_code == 200 and bad.status_code == 422 and order == ["cmn-ma-questions", "cmn-the-4-mandarin-tones"]
         and seen.get("cmn-the-4-mandarin-tones") == 2
         and (lx["concepts"][0]["examples"] or [{}])[0].get("reading") == "ní hǎo ma",
         f"order {order}, seen {seen}, upsert {up.status_code}/{bad.status_code}, "
         f"reading {(lx['concepts'][0]['examples'] or [{}])[0].get('reading') if lx.get('concepts') else None}")
    real_after = cli.get(BASE + "/api/lexicon", params={"lang": "cmn"}).json()
    gate("explain test traffic never reaches the learner's real Notes",
         real_after.get("concepts") == real_before.get("concepts", real_after.get("concepts")),
         f"real notes {len(real_after.get('concepts') or [])}")
    cli.post(BASE + "/api/lexicon/reset", json={"test": True})


# ------------------------------------------------------------- 8. global playback speed + skills (1B)
def step_speed_skills(cli):
    print("\n8. global playback speed + level-aware onboarding (SPEC_PHASE1B §2-3)")
    html = cli.get(BASE + "/").text
    get = lambda f: cli.get(BASE + f"/web/{f}").text
    core, deckjs, mainjs, lexjs = get("core.js"), get("deck.js"), get("main.js"), get("lexicon.js")
    seg = re.search(r'id="speedSeg">(.*?)</div>', html, re.S)
    vals = re.findall(r'data-v="([\d.]+)"', seg.group(1)) if seg else None
    gate("one global speed control: header pill + ⚙ segment with 0.75× · 1× · 1.2×",
         'id="speedBtn"' in html and vals == ["0.75", "1", "1.2"] and ".btn-speed-slow" in html and ".btn-speed-fast" in html,
         f"speedSeg {vals}")
    gate("core.js: S.speed persisted under 'speed' (legacy slow → 0.75); 1.2× = normal take + playbackRate + preservesPitch",
         "const SPEEDS = [1, 1.2, 0.75]" in core and 'store.get("speed"' in core and 'store.get("slow", false) === true ? 0.75' in core
         and "preservesPitch = true" in core and "webkitPreservesPitch = true" in core and "playbackRate = rate" in core
         and "slow: v < 1, rate: v > 1 ? v : 1" in core and 'fd.append("slow", S.speed < 1' in core)
    legacy = [n for n in ("slowBtn", "lpSlow", "S.slow", "0.75× Slower") if n in deckjs + core + mainjs + html]
    gate("per-card 0.75× buttons (#slowBtn, #lpSlow) and S.slow are gone", not legacy, f"still present: {legacy}" if legacy else "")
    gate("S cycles speed outside text fields (after the typing guard, on the Stage) and logs speed_change",
         re.search(r'if \(isTyping\(\) \|\| e\.metaKey.*?return;.*?key === "s"\) \{ e\.preventDefault\(\); '
                   r'(?:if \(App\.mode === "stage"\) )?cycleSpeed', mainjs, re.S) is not None
         and 'trace("speed_change"' in mainjs)
    gate("listen_pick slow_allowed:false plays at 1× under 0.75× with a quiet 'Normal speed' note",
         "c.slow_allowed === false && S.speed < 1" in deckjs and "Normal speed" in deckjs and "{ speed: 1 }" in deckjs)
    gate("deck.js implements the explain card (examples on 1-6, saved-to-Notes pill); drawer has Words | Notes tabs",
         re.search(r"\bexplain: \{", deckjs) is not None and "examples_played" in deckjs and "Saves to Lexicon → Notes" in deckjs
         and 'data-tab="notes"' in lexjs and "d.concepts" in lexjs and "exampleGrid(n.examples" in lexjs)
    onboard = (ROOT / "skills" / "onboard" / "SKILL.md").read_text()
    daily = (ROOT / "skills" / "daily-loop" / "SKILL.md").read_text()
    claude = (ROOT / "CLAUDE.md").read_text()
    nov = onboard.split('### `level == "novice"`', 1)[-1].split("### ", 1)[0]
    ix = lambda t: nov.find(t) if t in nov else 10 ** 6
    gate("onboard skill: name + level (novice/beginner/intermediate) in one Card; novices get explain before speaking",
         all(f'"id": "{k}"' in onboard for k in ("novice", "beginner", "intermediate")) and '"level": "novice"' in onboard
         and ix('"type": "explain"') < ix("**`shadow`**") < ix("`我叫迭戈。`, `pass_score` 68") and '"concept_id": "cmn-4-tones"' in nov
         and "Do **NOT** jump straight" in nov)
    gate("daily-loop skill + CLAUDE.md: Pacing & Scaffolding rules (level, concepts_covered, explain before testing)",
         all("Pacing & Scaffolding" in t and "concepts_covered" in t and "explain" in t for t in (daily, claude))
         and "| `explain` |" in claude)


# ------------------------------------------------------------------- 9. Phase 1C (SPEC_PHASE1C §5)
DESK_OK = ('<svg viewBox="0 0 120 120" xmlns="http://www.w3.org/2000/svg"><g class="steam">'
           '<circle cx="60" cy="70" r="30" fill="var(--ok-tile)" stroke="var(--border-ink)" stroke-width="2"/>'
           '<path d="M45 40 C40 30, 50 24, 45 14" stroke="var(--accent)" stroke-width="2.5" stroke-linecap="round"/></g>'
           '<text x="60" y="112" text-anchor="middle" font-size="12" fill="var(--ink)">珍珠奶茶</text></svg>')


def _push(cli, title, cards):
    r = cli.post(BASE + "/api/deck/push", params={"test": 1},
                 json={"lang": "cmn", "title": title, "cards": cards, "test": True}, timeout=120)
    r.raise_for_status()
    return r.json()["deck_id"]


def _idle(cli):
    return cli.get(BASE + "/api/debug/state", params={"test": 1}).json()["tutor"]["idle_s"]


def step_phase1c(cli, real_before):
    print("\n9. Phase 1C: Home Base + Paper Trail, speed order, desk keepsake, Tutor reliability")
    html = cli.get(BASE + "/").text
    get = lambda f: cli.get(BASE + f"/web/{f}").text
    core, deckjs, mainjs, homejs = get("core.js"), get("deck.js"), get("main.js"), get("home.js")

    # speed cycle 1x -> 1.2x -> 0.75x, pill only on the Stage
    hide_sel = ""
    for m in re.finditer(r"([^{}]+)\{\s*display:\s*none;?\s*\}", html):
        if "#speedBtn" in m.group(1):
            hide_sel = m.group(1)
    gate("SPEEDS cycles 1× → 1.2× → 0.75×; #speedBtn (and dots, Lexicon) hidden on view-home / view-trail",
         "const SPEEDS = [1, 1.2, 0.75]" in core and "body.view-home #speedBtn" in hide_sel and "body.view-trail #speedBtn" in hide_sel
         and "body.view-home #dots" in hide_sel and "body.view-home #lexBtn" in hide_sel and 'id="speedSeg"' in html,
         " ".join(hide_sel.split()).split("*/")[-1][:120])

    # Home Base + Trail containers render in GET /
    gate("GET / renders Home Base + Paper Trail containers (body.view-home, #homeView, #trailView, header Tutor status)",
         '<body class="view-home">' in html and 'id="homeView"' in html and 'id="trailView"' in html and 'id="tutorStatus"' in html
         and '<script src="/web/home.js">' in html and html.index("/web/home.js") < html.index("/web/main.js"))
    copy = ("Take a breath.", "Let’s get your", "desk set up—about 2 minutes.", "▶ Start 2-minute intro", "▶ Sit down &amp; practice",
            "Open notebook", "Pick up where you left off, or flip through your notebook.", "Start my first ${LANG_NAME[S.lang]} onboarding session",
            "Start today's session", "Preparing your desk…", "Resume round", "Tap any stop to practice · nothing is locked", "← Back to desk",
            "Let's practice ${title} next", "here-flag", "stroke-dasharray", "desk_doodle_svg", "Or tell your Tutor what you feel like doing…")
    miss = [c for c in copy if c not in homejs]
    gate("home.js: Tea Table desk (notebook, name stamp, keepsake slot, caption), Day-1 vs returning copy, Trail stops",
         not miss and "deskNotebook" in homejs and "target_name ? [...prof.target_name][0]" in homejs and "TEACUP" in homejs
         and "ESPRESSO" in homejs and 'data-x="292" data-y="70"' in homejs and "due · ${st.solid} solid" in homejs,
         f"missing {miss}" if miss else "")
    gate("summary Card has Back to desk → Home Base with a real-delta closure line; pushed rounds wait on the desk",
         'id="deskBtn"' in deckjs and "Home.closureText(d, st)" in deckjs and "✓ Round complete — " in homejs
         and "Home.arrived(deck)" in mainjs and 'App.mode === "stage"' in mainjs)

    # desk keepsake sanitizer (unit) ...
    ok = lexlib.sanitize_desk_svg(DESK_OK)
    script = lexlib.sanitize_desk_svg('<svg viewBox="0 0 120 120"><script>alert(1)</script><rect width="9" height="9"/></svg>')
    onload = lexlib.sanitize_desk_svg('<svg viewBox="0 0 120 120" onload="alert(1)"><rect width="9" height="9" onclick="x()"/></svg>')
    href = lexlib.sanitize_desk_svg('<svg viewBox="0 0 120 120"><rect width="9" height="9" href="https://evil.example/x" '
                                    'fill="url(https://evil.example/p)"/><circle r="4" xlink:href="https://evil.example" '
                                    'xmlns:xlink="http://www.w3.org/1999/xlink"/></svg>')
    use = lexlib.sanitize_desk_svg('<svg><use href="https://evil.example/s.svg#a"/></svg>')
    big = lexlib.sanitize_desk_svg('<svg viewBox="0 0 120 120">' + '<rect width="1" height="1"/>' * 400 + "</svg>")
    bad = [lexlib.sanitize_desk_svg(x) for x in ("<svg><rect", "<div>hi</div>", '<!DOCTYPE svg><svg><rect/></svg>',
                                                  "<svg><foreignObject><p>x</p></foreignObject></svg>", "<svg><animate/></svg>")]
    gate("sanitize_desk_svg keeps Paper Press shapes; rejects <script>/<use>/oversized/malformed; strips on* + href + url()",
         ok is not None and "珍珠奶茶" in ok and "var(--ok-tile)" in ok and 'class="steam"' in ok
         and script is None and use is None and big is None and all(b is None for b in bad)
         and onload is not None and "onload" not in onload and "onclick" not in onload
         and href is not None and "href" not in href and "evil" not in href and "url(" not in href,
         f"ok {len(ok or '')} B, on*-stripped {onload}, href-stripped {href}")

    # ... and over HTTP: saved for the browser desk, never dumped into the Tutor briefing
    up = cli.post(BASE + "/api/lexicon/upsert", json={"lang": "cmn", "test": True, "profile": {"desk_doodle_svg": DESK_OK}})
    lexd = cli.get(BASE + "/api/lexicon", params={"lang": "cmn", "test": 1}).json()
    stt = cli.get(BASE + "/api/learner/state", params={"lang": "cmn", "test": 1}).json()
    rej = cli.post(BASE + "/api/lexicon/upsert", json={"lang": "cmn", "test": True,
                                                       "profile": {"desk_doodle_svg": '<svg><script>alert(1)</script></svg>'}})
    after_rej = cli.get(BASE + "/api/lexicon", params={"lang": "cmn", "test": 1}).json()["profile"].get("desk_doodle_svg")
    clr = cli.post(BASE + "/api/lexicon/upsert", json={"lang": "cmn", "test": True, "profile": {"desk_doodle_svg": ""}})
    after_clr = cli.get(BASE + "/api/lexicon", params={"lang": "cmn", "test": 1}).json()["profile"]
    st_json = json.dumps(stt, ensure_ascii=False)
    gate("desk_doodle_svg: saved via upsert, served by /api/lexicon, has_desk_doodle (no raw SVG) in learner state; 400 on unsafe; '' clears",
         up.status_code == 200 and "<svg" not in json.dumps(up.json()) and "珍珠奶茶" in (lexd["profile"].get("desk_doodle_svg") or "")
         and stt["profile"].get("has_desk_doodle") is True and "<svg" not in st_json and "desk_doodle_svg" not in st_json
         and rej.status_code == 400 and "script" in rej.json().get("detail", "") and after_rej == lexd["profile"]["desk_doodle_svg"]
         and clr.status_code == 200 and "desk_doodle_svg" not in after_clr,
         f"upsert {up.status_code}, unsafe {rej.status_code}, clear {clr.status_code}, briefing profile {stt['profile']}")

    # stale deck_completed never reaches the next deck's wait
    a = _push(cli, "verify stale A", [{"type": "teach", "items": [{"text": "你好", "gloss": "hello"}]}])
    cli.post(BASE + "/api/deck/card-event", json={"test": True, "deck_id": a, "event": "summary", "grace_s": 0.6})
    b = _push(cli, "verify stale B", [{"type": "teach", "items": [{"text": "谢谢", "gloss": "thanks"}]}])
    late = cli.post(BASE + "/api/session/respond", json={"test": True, "kind": "deck_completed", "deck_id": a}).json()
    time.sleep(1.0)   # deck A's 15-s auto-report (shortened) fires after B was pushed
    w1 = cli.get(BASE + "/api/session/wait", params={"test": 1, "timeout_s": 1}, timeout=10).json()
    cli.post(BASE + "/api/deck/card-event", json={"test": True, "deck_id": b, "event": "summary", "grace_s": 0.2})
    w2 = cli.get(BASE + "/api/session/wait", params={"test": 1, "timeout_s": 3}, timeout=10).json()
    gate("deck B pushed right after deck A's completion: B's wait never gets A's stale deck_completed",
         late.get("stale") is True and late.get("queued") is False and w1["status"] == "still_working" and w1.get("deck_id") == b
         and w2["status"] == "deck_completed" and w2.get("deck_id") == b,
         f"late respond {late.get('stale')}, wait#1 {w1['status']} ({w1.get('deck_id')}), wait#2 {w2['status']} ({w2.get('deck_id')})")

    # audio playback / interaction traces count as learner activity
    time.sleep(2.2)
    i0 = _idle(cli)
    cli.post(BASE + "/api/tts", json={"lang": "cmn", "text": "你好", "ui": 1, "test": True, "voice": "female"}, timeout=60)
    i1 = _idle(cli)
    time.sleep(2.2)
    i2 = _idle(cli)
    cli.post(BASE + "/api/debug/trace", json={"test": True, "events": [{"kind": "audio_play", "t_ms": 1}]})
    i3 = _idle(cli)
    time.sleep(1.2)
    cli.post(BASE + "/api/debug/trace", json={"test": True, "events": [{"kind": "page_hide", "t_ms": 2}]})
    i4 = _idle(cli)
    gate("POST /api/tts with ui=1 and learner trace events (audio_play …) reset the Tutor's idle_s; passive traces don't",
         i0 >= 2 and i1 < 1 and i2 >= 2 and i3 < 1 and i4 >= 1, f"idle {i0} → tts {i1}; {i2} → trace {i3}; page_hide {i4}")

    # self-practice round when no Tutor is connected
    loc = cli.post(BASE + "/api/deck/local", json={"lang": "cmn", "test": True, "cluster_id": "drinks_food"}, timeout=120)
    lj = loc.json() if loc.status_code == 200 else {}
    types = [c["type"] for c in lj.get("deck", {}).get("cards", [])]
    nothing = cli.post(BASE + "/api/deck/local", json={"lang": "pt-br", "test": True}, timeout=30)
    gate("offline: /api/deck/local builds a validated self-practice round from a Spine cluster (404 when nothing to practice)",
         loc.status_code == 200 and lj["deck"].get("self_practice") and "shadow" in types and "listen_pick" in types
         and all(not re.search(r"[A-Za-z0-9]", c.get("text", "")) for c in lj["deck"]["cards"] if c["type"] == "shadow")
         and nothing.status_code == 404, f"{loc.status_code} {types}; pt-br empty → {nothing.status_code}")

    mcp_src = (ROOT / "mcp_server.py").read_text()
    claude = (ROOT / "CLAUDE.md").read_text()
    gate("docs: explain examples[].tag is for short tone/grammar tags (reading is auto post-sandhi pinyin); desk keepsake SVG documented",
         all("post-sandhi" in t and "desk_doodle_svg" in t and "T3+T3" in t for t in (mcp_src, claude)))
    real_after = cli.get(BASE + "/api/lexicon", params={"lang": "cmn"}).json()
    gate("Phase 1C checks left the real Lexicon / profile untouched",
         real_after["stats"] == real_before["stats"] and real_after["profile"] == real_before["profile"])


# ------------------------------------------------------------------------------- 6. debug tooling
def step_debug(cli):
    print("\n6. dev tracing (test channel) + auto-reload")
    real0 = cli.get(BASE + "/api/debug/trace", params={"limit": 1}).json()["last_seq"]
    t0 = cli.get(BASE + "/api/debug/trace", params={"test": 1, "limit": 1}).json()["last_seq"]
    evs = [{"kind": "play_start" if k % 2 else "play_end", "t_ms": 1000 + k, "play_id": k // 2 + 1} for k in range(2100)]
    cli.post(BASE + "/api/debug/trace", json={"test": True, "events": evs[:500], "state": {"view": "card", "card_index": 2}})
    for k in range(500, 2100, 500):
        cli.post(BASE + "/api/debug/trace", json={"test": True, "events": evs[k:k + 500]})
    d = cli.get(BASE + "/api/debug/trace", params={"test": 1}).json()
    gate("trace ring buffer caps at 2000 events, default slice is the newest 40, with monotonic seq",
         d["buffer"] == 2000 and d["buffer_max"] == 2000 and len(d["events"]) == 40 and d["last_seq"] == t0 + 2100
         and [e["seq"] for e in d["events"]] == list(range(t0 + 2061, t0 + 2101)) and d["events"][-1]["t_ms"] == 3099,
         f"buffer {d['buffer']}, dropped {d['dropped']}, slice {len(d['events'])}, last_seq {d['last_seq']}")
    f = cli.get(BASE + "/api/debug/trace", params={"test": 1, "kind": "play_end", "since": t0 + 2090, "limit": 100}).json()
    gate("trace filters by kind and since", [e["seq"] for e in f["events"]] == [t0 + 2091, t0 + 2093, t0 + 2095, t0 + 2097, t0 + 2099],
         str([e["seq"] - t0 for e in f["events"]]))
    st = cli.get(BASE + "/api/debug/state", params={"test": 1}).json()
    gate("/api/debug/state: server view, Tutor attachment, browser snapshot + age",
         {"active_deck", "current_card", "card_type", "sse_listeners"} <= set(st["server"])
         and {"attached", "waiting", "queued_events"} <= set(st["tutor"])
         and st["browser"]["state"] == {"view": "card", "card_index": 2} and st["browser"]["age_s"] is not None, json.dumps(st)[:200])
    real1 = cli.get(BASE + "/api/debug/trace", params={"limit": 1}).json()["last_seq"]
    gate("test traces never land in the real trace buffer", real1 == real0, f"real last_seq {real0} -> {real1}")

    core = cli.get(BASE + "/web/core.js").text
    mainjs = cli.get(BASE + "/web/main.js").text
    posts = set(re.findall(r'(?:fetch|sendBeacon)\("([^"]+)"', core))
    kd = mainjs[mainjs.index('document.addEventListener("keydown"'):]
    kd = kd[:kd.index("\n});")]
    typing_guard = kd.index("if (isTyping()")
    key_traces = [m.start() for m in re.finditer(r'trace\("action", \{ via: "key"', kd)]
    gate("trace stays local and only logs shortcuts (no typed letters)",
         posts == {"/api/debug/trace"} and key_traces and all(i > typing_guard for i in key_traces[1:])
         and 'key: "Escape"' in kd[:typing_guard],
         f"trace posts to {sorted(posts)}; {len(key_traces)} key trace sites, all but Escape after the typing guard")
    gate("audio events carry monotonic t_ms + incrementing play_id; errors flush immediately",
         "play_id: id" in core and "++playId" in core and "t_ms: Math.round(performance.now())" in core
         and re.search(r'addEventListener\("error".*?\}, true\)\);', core, re.S) is not None)
    gate("auto-reload is Dev-mode only and waits out recording / scoring",
         'addEventListener("reload"' in mainjs and "if (!S.dev) return;" in mainjs and "while (A.recording || S.busy" in mainjs)

    # The web/ watcher, end to end — only when no browser is connected, so a learner's open page
    # (in Dev mode) never reloads because verify ran.
    if st["server"]["sse_listeners"] == 0 and cli.get(BASE + "/api/debug/state").json()["server"]["sse_listeners"] == 0:
        import threading
        got = {}

        def listen():
            try:
                with httpx.stream("GET", BASE + "/api/events", timeout=8) as r:
                    for line in r.iter_lines():
                        if line == "event: reload":
                            got["t"] = time.perf_counter()
                            return
            except httpx.HTTPError:
                pass
        th = threading.Thread(target=listen, daemon=True)
        th.start()
        time.sleep(0.8)
        probe = ROOT / "web" / "_verify_probe.txt"
        t = time.perf_counter()
        probe.write_text("verify")
        th.join(6)
        probe.unlink(missing_ok=True)
        gate("editing a web/ file broadcasts an SSE reload within ~1 s", "t" in got and got["t"] - t < 1.5,
             f"{(got.get('t', t + 99) - t) * 1000:.0f} ms" if "t" in got else "no reload event")
        time.sleep(0.7)   # let the watcher see the probe disappear
    else:
        print("   (web/ watcher end-to-end check skipped: a browser is connected)")


# ----------------------------------------------------------------------------------- 5. Stage UI
LEGACY_TABS = ("Practice", "Phrases", "Minimal pairs", "History", "Keys")


def step_ui(cli):
    print("\n5. Paper Press Stage UI")
    html = cli.get(BASE + "/").text
    tokens = ("#F5F1E6", "#1B1916", "#F54E00", "#1D4ED8")
    missing = [t for t in tokens if t.lower() not in html.lower()]
    gate("GET / serves the Paper Press Light + Dark tokens", not missing and '[data-theme="dark"]' in html,
         "missing " + ", ".join(missing) if missing else ", ".join(tokens))
    found = [t for t in LEGACY_TABS if re.search(r">\s*" + re.escape(t) + r"\s*<", html)]
    tabs = re.findall(r'role="tab"|class="[^"]*\btabs?\b', html)
    gate("no legacy Practice / Phrases / Minimal pairs / History / Keys tabs",
         not found and not tabs, f"legacy labels {found}, tab elements {len(tabs)}")
    shell = all(s in html for s in ('id="stage"', 'id="tForm"', 'id="lexBtn"', 'id="themeBtn"', 'id="setPop"',
                                    "Ask your Tutor anything", 'id="drawer"'))
    gate("Stage shell: top bar (Lexicon, theme, ⚙), single Stage, Tutor bar, Lexicon drawer", shell)

    scripts = re.findall(r'<script src="(/web/[^"]+)"', html)
    js = {p: cli.get(BASE + p) for p in scripts}
    gate("UI scripts served", scripts and all(r.status_code == 200 for r in js.values()) and "/web/practice.js" not in scripts,
         ", ".join(f"{p} {r.status_code}" for p, r in js.items()))
    leaks = []
    for p, r in js.items():
        for n, line in enumerate(r.text.splitlines(), 1):
            if "timing_ms" in line and "S.dev" not in line and "trace(" not in line:   # traced, not rendered
                leaks.append(f"{p}:{n}")
            if re.search(r"\$\{[^}]*\}\s*ms\b", line) and "S.dev" not in line:
                leaks.append(f"{p}:{n}")
    gate("latency (ms) is only rendered behind Dev mode", not leaks and "devLatency" in js["/web/core.js"].text,
         f"ungated: {leaks}" if leaks else "every timing_ms / '… ms' render is S.dev-gated")
    deckjs = js.get("/web/deck.js")
    gate("deck.js implements all 9 Card types incl. input_choice + explain",
         deckjs is not None and all(re.search(rf"\b{t}: \{{", deckjs.text) for t in
                                    ("teach", "listen_pick", "chunk_build", "shadow", "speak_from_cue", "minimal_pair",
                                     "custom_widget", "input_choice", "explain")))
    core = js["/web/core.js"].text
    gate("Inspect acoustics drawer is collapsed by default (not persisted across loads)",
         "Inspect acoustics" in core and "inspectOpen: false" in core and 'store.get("inspectOpen"' not in core
         and 'class="inspect-panel${S.inspectOpen ? " open" : ""}"' in core, "")


def step_qol(cli):
    print("\n10. QOL polish: listen_pick compare, word hover glosses, minimal_pair clarity, offline continue, stuck Tutor ask")
    import deck as decklib  # local import to validate latest deck.py directly

    def fake_ann(lang, text):
        hanzi = HANZI.findall(text)
        return {"ipa": "a", "words": [{"i": k, "text": ch} for k, ch in enumerate(hanzi)],
                "units": [{"text": ch, "pinyin": "a", "surface": "a", "tone": 1} for ch in hanzi]}

    # 1. listen_pick speak_text auto-fill (hanzi labels + explicit pinyin override + winning fallback) + tts_texts prewarm
    d, _ = decklib.validate({
        "lang": "cmn", "title": "verify qol", "cards": [
            {"type": "listen_pick", "audio_text": "汤", "answer_index": 0,
             "choices": [{"label": "tāng"}, {"label": "táng", "speak_text": "糖"}]},
            {"type": "listen_pick", "audio_text": "买东西", "answer_index": 0,
             "choices": [{"label": "买东西"}, {"label": "卖东西"}]},
            {"type": "shadow", "text": "我要一杯咖啡", "gloss": "I want a cup of coffee",
             "word_glosses": {"咖啡": "espresso"}},
        ]}, fake_ann)
    lp0, lp1 = d["cards"][0]["choices"], d["cards"][1]["choices"]
    tts = {t for t, _, _ in decklib.tts_texts(d)}
    gate("listen_pick: speak_text auto-fills for hanzi labels & answer_index, validates explicit speak_text, pre-warms TTS",
         lp0[0]["speak_text"] == "汤" and lp0[1]["speak_text"] == "糖"
         and lp1[0]["speak_text"] == "买东西" and lp1[1]["speak_text"] == "卖东西"
         and {"汤", "糖", "买东西", "卖东西"}.issubset(tts),
         f"choices0={[x['speak_text'] for x in lp0]}, choices1={[x['speak_text'] for x in lp1]}")

    # 2. word-level gloss spans via greedy longest-match + bundled glossary + per-card override
    gloss = json.loads((ROOT / "spines" / "cmn_glossary.json").read_text())
    decklib.attach_word_glosses(d, gloss)
    spans = d["cards"][2].get("gloss_spans") or []
    got = [(s["text"], s["start"], s["end"], s["gloss"]) for s in spans]
    gate("shadow word-level hover glosses: greedy longest-match from glossary + per-card override",
         len(gloss) >= 150 and ("一杯", 2, 3, "one cup of") in got and ("咖啡", 4, 5, "espresso") in got,
         f"{len(gloss)} glossary entries; spans={got}")

    # 3. Frontend QOL wiring served over HTTP
    deckjs = cli.get(BASE + "/web/deck.js").text
    corejs = cli.get(BASE + "/web/core.js").text
    gate("frontend QOL: post-answer listen_pick compare, balanced minimal_pair + inline tug bar, hover word tiles, offline Next round, stuck Tutor ask",
         "Compare (yours → right)" in deckjs and "playChoice(cs" in deckjs
         and "cs.queue = Array.from" in deckjs and "pair-meter" in deckjs
         and "bindWordTiles(" in corejs and "word-tip" in corejs
         and "nextLocal()" in deckjs and "stuckBtn" in deckjs, "")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    cli = httpx.Client(timeout=60)
    proc = ensure_server(cli)
    try:
        real_before = cli.get(BASE + "/api/lexicon", params={"lang": "cmn"}).json()
        step_spine(cli)
        step_input_choice(cli)
        step_leitner()
        step_mcp(cli, real_before)
        step_ui(cli)
        step_debug(cli)
        step_explain(cli, real_before)
        step_speed_skills(cli)
        step_phase1c(cli, real_before)
        step_qol(cli)
    finally:
        if proc:
            proc.terminate()
    (OUT / "report_phase1.json").write_text(json.dumps(results, ensure_ascii=False, indent=1, default=str))
    g = results["gates"]
    n_ok = sum(v["ok"] for v in g.values())
    print(f"\n{n_ok}/{len(g)} gates passed -> cache/verify/report_phase1.json")
    sys.exit(0 if n_ok == len(g) else 1)


if __name__ == "__main__":
    t = time.perf_counter()
    try:
        main()
    finally:
        print(f"({time.perf_counter() - t:.1f} s)")
