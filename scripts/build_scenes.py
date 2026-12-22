"""Validate design/scenes/*.json and bundle them (audio, app styles) for the standalone player.

    .venv/bin/python scripts/build_scenes.py            # validate + build design/scenes/bundle.js
    .venv/bin/python scripts/build_scenes.py --check    # validate only
    .venv/bin/python scripts/build_scenes.py --check path/to/scene.json   # validate one draft
    .venv/bin/python scripts/build_scenes.py --only a.json b.json --out bundle.js   # bundle other scenes

Vocabulary is checked against the real Lexicon (read-only); each scene may also use the new words
of the scenes before it. Lines containing the learner's chosen name are only ever taken from the
local TTS cache, never sent to the TTS service.
"""

import argparse
import asyncio
import base64
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["PL_TEST"] = "1"  # importing server must not open the learner's store

import lexicon  # noqa: E402
import scene  # noqa: E402
import server  # noqa: E402
from engine import tts, vocab_map  # noqa: E402

DIR = ROOT / "design" / "scenes"
ORDER = ("soup", "first-class", "row-14")
LANG = "cmn"


def learner() -> tuple[set[str], str]:
    db = ROOT / "data" / "learner.db"
    if not db.exists():
        return set(), ""
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    known = {t for (t,) in con.execute("select text from lexicon_items where lang=?", (LANG,))}
    name = con.execute("select value from learner_profile where lang=? and key='target_name'", (LANG,)).fetchone()
    con.close()
    return known, (name or ("",))[0] or ""


def load(path: Path) -> dict:
    raw = json.loads(path.read_text())
    pic = raw.get("picture")
    if isinstance(pic, dict) and str(pic.get("svg", "")).startswith("@"):
        pic["svg"] = (path.parent / pic["svg"][1:]).read_text().strip()
    return raw


async def audio(cache: tts.TTSCache, want: set[tuple[str, str]], name: str) -> dict[str, Path]:
    gate, out, missing = asyncio.Semaphore(6), {}, []

    async def one(text, v):
        real = scene.VOICES[LANG][v]
        if name and name in text:
            forms = (text, text.rstrip("。！？"), text.rstrip("。！？") + "。")
            hit = next((h for f in forms if (h := cache.cached(LANG, f, real))), None)
            if not hit:
                missing.append(f"{v}|{text}")
                return
        else:
            async with gate:
                hit = await cache.get(LANG, text, real)
        out[f"{v}|{text}"] = cache.paths(hit["key"])[0]
    await asyncio.gather(*(one(*w) for w in sorted(want)))
    if missing:
        print("  not in the local cache (skipped):", ", ".join(sorted(missing)))
    return out


def m4a(wav: Path) -> str:
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "a.m4a"
        subprocess.run(["afconvert", "-f", "m4af", "-d", "aac", "-b", "32000", str(wav), str(out)], check=True)
        return "data:audio/mp4;base64," + base64.b64encode(out.read_bytes()).decode()


def main() -> int:
    vmap = vocab_map.VocabMap(vocab_map.load_vocab())
    eng = SimpleNamespace(expected=lambda _lang, t: vocab_map.expected_cmn(t, vmap))
    known, name = learner()
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", nargs="?", const="")
    ap.add_argument("--only", nargs="+", type=Path)
    ap.add_argument("--out", type=Path, default=DIR / "bundle.js")
    args = ap.parse_args()
    todo = args.only or ([Path(args.check)] if args.check else None)
    if todo:  # drafts may also use the words the finished scenes taught
        known |= {w["text"] for s in ORDER for w in load(DIR / f"{s}.json")["new_words"]}
    glossary = json.loads((ROOT / "spines" / "cmn_glossary.json").read_text())
    scenes, bad = [], 0
    for path in todo or [DIR / f"{s}.json" for s in ORDER]:
        sid = path.parent.name if path.name == "scene.json" else path.stem
        try:
            raw = load(path)
        except (OSError, ValueError) as e:
            print(f"{sid}: can't read it: {e}")
            return 1
        clean, errors, warnings = scene.validate(raw, LANG, lambda la, t: server.annotate(eng, la, t), glossary,
                                                 known, lexicon.check_desk_svg)
        print(f"{sid}: {len(clean['beats'])} beats, {len(errors)} errors, {len(warnings)} warnings")
        for e in errors:
            print("  ERROR", json.dumps(e, ensure_ascii=False))
        for w in warnings:
            print("  warning:", w)
        bad += len(errors)
        if not todo:
            known |= {w["text"] for w in clean["new_words"]}
        scenes.append({"id": sid, **clean})
    if bad or args.check is not None:
        return 1 if bad else 0
    paths = asyncio.run(audio(tts.TTSCache(ROOT / "cache"), set().union(*map(scene.clips, scenes)), name))
    with ThreadPoolExecutor(6) as ex:
        data = dict(zip(paths, ex.map(m4a, paths.values())))
    css = re.search(r"<style>(.*?)</style>", (ROOT / "web" / "index.html").read_text(), re.S).group(1)
    js = "\n".join(f"window.{k} = {json.dumps(v, ensure_ascii=False)};" for k, v in
                   (("APP_CSS", css), ("SCENES", scenes), ("SCENE_CLIPS", data)))
    args.out.write_text(js + "\n")
    print(f"{len(data)} clips, {args.out.name} {len(js) // 1024} KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
