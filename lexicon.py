"""Learner state (Phase 1): the Lexicon, the learner profile and a practice log in one small
local SQLite file (data/learner.db), plus the Spine (curated starter clusters shipped in
spines/<lang>_starter.json) and the compact ~200-token Tutor briefing (`state()`).

Scheduling is deterministic Leitner (box 0 new, 1 shaky, 2 learning, 3 solid, 4 mastered):
- pass: box = min(box + 1, 4), next_due_at = now + [0, 1, 3, 7, 21][box] days
- miss: box = 1, next_due_at = now (due again this session / next session)
- exposure (teach card): insert with box 0, due now, if unseen
A pass on an item that isn't due yet (reviewed again later the same day) counts toward the
pass history but doesn't move the box, so one deck that repeats a phrase on four cards can't
jump it straight to "mastered".

Nothing here touches the acoustic model; every write is a sub-millisecond SQLite upsert.
"""

from __future__ import annotations

import collections
import json
import re
import sqlite3
import threading
import unicodedata
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

INTERVALS_D = (0, 1, 3, 7, 21)
BOX_NAMES = ("new", "shaky", "learning", "solid", "mastered")

SCHEMA = """
CREATE TABLE IF NOT EXISTS lexicon_items (
    lang TEXT NOT NULL, text TEXT NOT NULL,
    reading TEXT, gloss TEXT, cluster_id TEXT,
    seen_count INT DEFAULT 0, spoken_attempts INT DEFAULT 0, spoken_passes INT DEFAULT 0, listen_passes INT DEFAULT 0,
    last_score REAL, last_issue TEXT,
    box INT DEFAULT 0,
    last_seen_at TEXT, next_due_at TEXT,
    PRIMARY KEY (lang, text)
);
CREATE TABLE IF NOT EXISTS learner_profile (
    lang TEXT NOT NULL, key TEXT NOT NULL, value TEXT,
    PRIMARY KEY (lang, key)
);
CREATE TABLE IF NOT EXISTS practice_log (
    id INTEGER PRIMARY KEY, ts TEXT, lang TEXT, card_type TEXT, text TEXT, passed INT, score REAL, issue TEXT
);
CREATE INDEX IF NOT EXISTS practice_log_lang ON practice_log (lang, id);
CREATE TABLE IF NOT EXISTS learner_concepts (
    lang TEXT NOT NULL,
    concept_id TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT,
    sections_json TEXT,
    examples_json TEXT,
    seen_count INT DEFAULT 1,
    first_seen_at TEXT,
    last_seen_at TEXT,
    PRIMARY KEY (lang, concept_id)
);
"""
CONCEPTS_COVERED = 15


# --------------------------------------------------------------------------- text helpers


def _punct(ch: str) -> bool:
    return unicodedata.category(ch)[0] in "PZ" or ch.isspace()


def norm_text(text: str) -> str:
    """Lexicon key: NFC, trimmed of surrounding spaces/punctuation ("你好！" -> "你好")."""
    t = unicodedata.normalize("NFC", str(text or "")).strip()
    a, b = 0, len(t)
    while a < b and _punct(t[a]):
        a += 1
    while b > a and _punct(t[b - 1]):
        b -= 1
    return t[a:b]


def match_key(text: str) -> str:
    """Punctuation/space-free, lower-cased form used to find Spine items inside a phrase."""
    return "".join(ch for ch in unicodedata.normalize("NFC", str(text or "")).lower() if not _punct(ch))


def reading_from_ann(lang: str, ann: dict | None) -> str | None:
    """Spoken (post-sandhi) pinyin for a Mandarin annotation; None for Latin-script languages."""
    if lang != "cmn" or not ann or not ann.get("units"):
        return None
    return " ".join(u.get("surface") or u.get("pinyin") or "" for u in ann["units"]).strip() or None


_ZERO_OR_VOICED = ("y", "w", "m", "n", "l", "r", "a", "e", "o")


def issue_from_result(res: dict) -> str | None:
    """The single highest-impact problem in a scored take, as a short line for the Tutor
    ("T2 heard as T3 on 迭", "3-3 sandhi: rise 你", "ʂ→s on 是"). Follows the CLAUDE.md
    guardrails: shaky ("close") tones are accepted, syllables the native reference also misses
    are model blind spots, and a T4 with a voiced/zero initial right after a T3 (我要) heard as
    T2 is a known false alarm."""
    units = res.get("units") or []
    by_i = {u.get("i"): u for u in units}
    if res.get("lang") == "cmn":
        worst = None
        for u in units:
            te = u.get("tone_eval") or {}
            ok = u.get("tones_ok") or [5]
            if te.get("status") != "ok" or 5 in ok or te.get("grade") != "miss":
                continue
            if u.get("ref_tone") is not None and u["ref_tone"] not in ok:
                continue  # native reference off here too: blind spot, never coach it
            prev = by_i.get(u.get("i", 0) - 1)
            py = (u.get("pinyin") or "").lower()
            if (4 in ok and te.get("detected_tone") == 2 and prev and prev.get("citation_tone") == 3
                    and py.startswith(_ZERO_OR_VOICED)):
                continue  # 我要 / 你要 / 我也: known false T4->T2
            if worst is None or (te.get("p_ok") or 0) < (worst[1].get("p_ok") or 0):
                worst = (u, te)
        if worst:
            u, te = worst
            if u.get("citation_tone") == 3 and u.get("tone") == 2 and te.get("detected_tone") in (3, 4):
                return f"3-3 sandhi: rise {u['text']}"
            return f"T{'/'.join(map(str, u['tones_ok']))} heard as T{te.get('detected_tone')} on {u['text']}"
    errs = [p for p in res.get("phones") or [] if p.get("flag") == "err"]
    if errs:
        p = min(errs, key=lambda q: q.get("gop", 0))
        u = by_i.get(p.get("unit"))
        return f"{p.get('phone')}→{p.get('best_alt')} on {u['text'] if u else '?'}"
    return None


# --------------------------------------------------------------------------- spine


def load_spine(root: Path, lang: str) -> dict | None:
    p = Path(root) / "spines" / f"{'pt_br' if lang == 'pt-br' else lang}_starter.json"
    if not p.exists():
        return None
    spine = json.loads(p.read_text())
    for c in spine.get("clusters", []):
        for it in c.get("items", []):
            it["_key"] = match_key(it["text"])
    return spine


def spine_item(spine: dict | None, text: str) -> tuple[dict, dict] | None:
    k = match_key(text)
    for c in (spine or {}).get("clusters", []):
        for it in c["items"]:
            if it["_key"] == k:
                return c, it
    return None


def spine_hits(spine: dict | None, text: str) -> list[tuple[dict, dict]]:
    """Spine items contained in a practised phrase (我要一杯咖啡 -> 我要一杯…, 咖啡)."""
    k = match_key(text)
    if not k:
        return []
    return [(c, it) for c in (spine or {}).get("clusters", []) for it in c["items"]
            if it["_key"] and it["_key"] != k and it["_key"] in k]


# --------------------------------------------------------------------------- store


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now(now: datetime | None) -> datetime:
    return now if now is not None else datetime.now(timezone.utc)


def _local_date(iso: str | None) -> str | None:
    try:
        return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone().date().isoformat()
    except (TypeError, ValueError):
        return None


def _end_of_day(now: datetime) -> str:
    """Anything due before local midnight counts as 'due today' (day-granular review)."""
    local = now.astimezone()
    return _iso(local.replace(hour=23, minute=59, second=59, microsecond=0))


# ------------------------------------------------------------------ desk keepsake SVG (Tea Table)
# The Tutor may gift a small hand-drawn SVG for the right side of the Home Base desk. It's stored
# in learner_profile ("desk_doodle_svg") and injected into the page, so only plain geometry
# survives: a fixed element + attribute allowlist, rebuilt from a strict XML parse.
DESK_SVG_KEY = "desk_doodle_svg"
DESK_SVG_MAX = 8192
PROFILE_VALUE_MAX = 200
DESK_SVG_TAGS = {"svg", "g", "path", "circle", "ellipse", "rect", "line", "polyline", "polygon", "text", "tspan"}
DESK_SVG_DANGEROUS = {"script", "style", "foreignobject", "image", "iframe", "use", "a", "object", "embed", "set",
                      "audio", "video", "link", "meta", "handler", "listener"}
DESK_SVG_ATTRS = {"viewbox", "d", "x", "y", "cx", "cy", "r", "rx", "ry", "width", "height", "x1", "y1", "x2", "y2",
                  "points", "fill", "stroke", "stroke-width", "stroke-linecap", "stroke-linejoin", "stroke-dasharray",
                  "opacity", "fill-opacity", "stroke-opacity", "transform", "class", "font-size", "font-weight",
                  "font-family", "text-anchor", "dx", "dy"}
_SVG_ATTR_CASE = {"viewbox": "viewBox"}
_SVG_BAD_VALUE = re.compile(r"url\s*\(|javascript:|data:|expression\s*\(|[<>]|@import|\\", re.I)


def _local(name: str) -> str:
    return name.rsplit("}", 1)[-1].split(":")[-1].lower()


def check_desk_svg(raw) -> tuple[str | None, str | None]:
    """(clean svg, None) or (None, reason). Unknown harmless elements (defs, title, ...) are dropped
    with their children; anything scriptable, external or animated rejects the whole doodle."""
    if not isinstance(raw, str):
        return None, "desk_doodle_svg must be a string of inline SVG"
    s = raw.strip()
    if len(s.encode("utf-8")) > DESK_SVG_MAX:
        return None, f"desk_doodle_svg is {len(s.encode('utf-8'))} bytes; keep it under {DESK_SVG_MAX}"
    if not s.startswith("<svg") or not s.endswith("</svg>"):
        return None, "desk_doodle_svg must be a single <svg ...>...</svg> element"
    if re.search(r"<!|<\?", s):
        return None, "no DOCTYPE, entities, CDATA, comments or processing instructions in desk_doodle_svg"
    try:
        root = ET.fromstring(s)
    except ET.ParseError as e:
        return None, f"desk_doodle_svg is not well-formed XML: {e}"
    if _local(root.tag) != "svg":
        return None, "desk_doodle_svg root element must be <svg>"
    for el in root.iter():
        t = _local(el.tag)
        if t in DESK_SVG_DANGEROUS or t.startswith("animate"):
            return None, f"<{t}> is not allowed in desk_doodle_svg (plain shapes and text only)"

    def build(src, parent):
        tag = _local(src.tag)
        if tag not in DESK_SVG_TAGS:
            return None
        attrs = {}
        for k, v in src.attrib.items():
            name = _local(k)
            if name.startswith("on") or name not in DESK_SVG_ATTRS or _SVG_BAD_VALUE.search(v or ""):
                continue
            attrs[_SVG_ATTR_CASE.get(name, name)] = v.strip()[:2000]
        el = ET.Element(tag, attrs) if parent is None else ET.SubElement(parent, tag, attrs)
        if tag in ("text", "tspan") and src.text:
            el.text = src.text[:120]
        for ch in src:
            kid = build(ch, el)
            if kid is not None and tag in ("text", "tspan") and ch.tail:
                kid.tail = ch.tail[:120]
        return el

    out = build(root, None)
    out.set("xmlns", "http://www.w3.org/2000/svg")
    out.attrib.setdefault("viewBox", "0 0 120 120")
    if not len(out):
        return None, "desk_doodle_svg has no drawable shapes left after sanitizing"
    return ET.tostring(out, encoding="unicode"), None


def sanitize_desk_svg(raw: str) -> str | None:
    """Clean inline SVG for the desk keepsake slot, or None if it's malformed, oversized or unsafe."""
    return check_desk_svg(raw)[0]


class Lexicon:
    """One learner store. `path=None` keeps it in memory (verify scripts / PL_TEST=1)."""

    def __init__(self, path: str | Path | None):
        self.path = None if path is None else Path(path)
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(":memory:" if self.path is None else str(self.path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        with self.lock:
            self.db.executescript(SCHEMA)
            self.db.commit()

    # ------------------------------------------------------------------ writes

    def _get(self, lang: str, text: str):
        return self.db.execute("SELECT * FROM lexicon_items WHERE lang=? AND text=?", (lang, text)).fetchone()

    def _ensure(self, lang, text, reading, gloss, cluster_id, now: datetime, overwrite=False):
        row = self._get(lang, text)
        if row is None:
            self.db.execute(
                "INSERT INTO lexicon_items (lang, text, reading, gloss, cluster_id, seen_count, box, last_seen_at, "
                "next_due_at) VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?)",
                (lang, text, reading, gloss, cluster_id, _iso(now), _iso(now)))
            return self._get(lang, text), True
        upd = {}
        for k, v in (("reading", reading), ("gloss", gloss), ("cluster_id", cluster_id)):
            if v and (overwrite or not row[k]):
                upd[k] = v
        if upd:
            self.db.execute(f"UPDATE lexicon_items SET {', '.join(f'{k}=?' for k in upd)} WHERE lang=? AND text=?",
                            (*upd.values(), lang, text))
            row = self._get(lang, text)
        return row, False

    def expose(self, lang: str, text: str, reading=None, gloss=None, cluster_id=None, now=None, overwrite=False):
        """Seen (teach card / explicit Tutor save): insert as new + due now, or bump seen_count."""
        text, now = norm_text(text), _now(now)
        if not text:
            return None
        with self.lock:
            self._ensure(lang, text, reading, gloss, cluster_id, now, overwrite)
            self.db.execute("UPDATE lexicon_items SET seen_count = seen_count + 1, last_seen_at=? WHERE lang=? AND text=?",
                            (_iso(now), lang, text))
            self.db.commit()
            return self._row(self._get(lang, text), now)

    def review(self, lang: str, text: str, passed: bool, *, kind: str = "spoken", issue=None, score=None,
               reading=None, gloss=None, cluster_id=None, now=None):
        """One graded outcome for an item (a finished card): Leitner box + due date."""
        text, now = norm_text(text), _now(now)
        if not text:
            return None
        with self.lock:
            row, _ = self._ensure(lang, text, reading, gloss, cluster_id, now)
            box = row["box"] or 0
            if passed:
                due = (row["next_due_at"] or "") <= _end_of_day(now)
                if box == 0 or due:
                    box = min(box + 1, 4)
                    nxt = _iso(now + timedelta(days=INTERVALS_D[box]))
                else:
                    nxt = row["next_due_at"]
                self.db.execute(
                    "UPDATE lexicon_items SET box=?, next_due_at=?, last_issue=NULL, seen_count=seen_count+1, "
                    "listen_passes=listen_passes+?, last_seen_at=?, last_score=COALESCE(?, last_score) "
                    "WHERE lang=? AND text=?",
                    (box, nxt, int(kind == "listen"), _iso(now), score, lang, text))
            else:
                self.db.execute(
                    "UPDATE lexicon_items SET box=1, next_due_at=?, last_issue=?, seen_count=seen_count+1, "
                    "last_seen_at=?, last_score=COALESCE(?, last_score) WHERE lang=? AND text=?",
                    (_iso(now), issue or row["last_issue"] or f"missed ({kind})", _iso(now), score, lang, text))
            self.db.commit()
            return self._row(self._get(lang, text), now)

    def record_take(self, lang: str, text: str, passed: bool, score=None, issue=None, card_type="shadow",
                    reading=None, gloss=None, cluster_id=None, now=None):
        """One scored speaking take inside a deck card (box moves when the card finishes)."""
        text, now = norm_text(text), _now(now)
        if not text:
            return None
        with self.lock:
            self._ensure(lang, text, reading, gloss, cluster_id, now)
            self.db.execute(
                "UPDATE lexicon_items SET spoken_attempts=spoken_attempts+1, spoken_passes=spoken_passes+?, "
                "last_score=?, last_seen_at=?" + ("" if passed else ", last_issue=?") + " WHERE lang=? AND text=?",
                (int(passed), score, _iso(now), *(() if passed else (issue or "below the pass score",)), lang, text))
            self._log(lang, card_type, text, passed, score, issue, now)
            self.db.commit()
            return self._row(self._get(lang, text), now)

    def log(self, lang, card_type, text, passed, score=None, issue=None, now=None):
        with self.lock:
            self._log(lang, card_type, norm_text(text), passed, score, issue, _now(now))
            self.db.commit()

    def _log(self, lang, card_type, text, passed, score, issue, now):
        self.db.execute("INSERT INTO practice_log (ts, lang, card_type, text, passed, score, issue) VALUES (?,?,?,?,?,?,?)",
                        (_iso(now), lang, card_type, text, None if passed is None else int(bool(passed)), score, issue))
        self.db.execute("DELETE FROM practice_log WHERE id <= (SELECT MAX(id) FROM practice_log) - 5000")

    def set_profile(self, lang: str, profile: dict):
        with self.lock:
            for k, v in profile.items():
                k = str(k).strip()[:40]
                if not k:
                    continue
                if v is None or (isinstance(v, str) and not v.strip()):
                    self.db.execute("DELETE FROM learner_profile WHERE lang=? AND key=?", (lang, k))
                else:
                    cap = DESK_SVG_MAX if k == DESK_SVG_KEY else PROFILE_VALUE_MAX
                    self.db.execute("INSERT INTO learner_profile (lang, key, value) VALUES (?,?,?) "
                                    "ON CONFLICT(lang, key) DO UPDATE SET value=excluded.value",
                                    (lang, k, str(v).strip()[:cap]))
            self.db.commit()

    def save_concept(self, lang: str, concept_id: str, title: str, summary: str | None = None,
                     sections: list | None = None, examples: list | None = None, now=None) -> dict | None:
        """A concept the learner has been taught (an explain Card finished, or a Tutor note):
        insert, or refresh its content and bump seen_count. Examples keep {text, gloss?, tag?, reading?}."""
        concept_id, title, now = str(concept_id or "").strip()[:64], str(title or "").strip()[:120], _now(now)
        if not concept_id or not title:
            return None
        ex = [{k: x[k] for k in ("text", "gloss", "tag", "reading") if x.get(k)} for x in (examples or []) if x.get("text")]
        secs = [{k: x[k] for k in ("heading", "text") if x.get(k)} for x in (sections or []) if x.get("text")]
        with self.lock:
            self.db.execute(
                "INSERT INTO learner_concepts (lang, concept_id, title, summary, sections_json, examples_json, seen_count, "
                "first_seen_at, last_seen_at) VALUES (?,?,?,?,?,?,1,?,?) ON CONFLICT(lang, concept_id) DO UPDATE SET "
                "title=excluded.title, summary=COALESCE(excluded.summary, summary), "
                "sections_json=CASE WHEN excluded.sections_json='[]' THEN sections_json ELSE excluded.sections_json END, "
                "examples_json=CASE WHEN excluded.examples_json='[]' THEN examples_json ELSE excluded.examples_json END, "
                "seen_count=seen_count+1, last_seen_at=excluded.last_seen_at",
                (lang, concept_id, title, (summary or "").strip()[:220] or None, json.dumps(secs, ensure_ascii=False),
                 json.dumps(ex, ensure_ascii=False), _iso(now), _iso(now)))
            self.db.commit()
            row = self.db.execute("SELECT * FROM learner_concepts WHERE lang=? AND concept_id=?", (lang, concept_id)).fetchone()
        return self._concept(row)

    def reset(self):
        with self.lock:
            for t in ("lexicon_items", "learner_profile", "practice_log", "learner_concepts"):
                self.db.execute(f"DELETE FROM {t}")
            self.db.commit()

    # ------------------------------------------------------------------ capture (deck hooks)

    def capture(self, lang: str, text: str, outcome: str, *, kind: str = "spoken", ann=None, gloss=None,
                spine=None, issue=None, score=None, card_type=None, now=None) -> list[str]:
        """Auto-update after a deck card: the card's phrase plus every Spine item inside it.
        outcome: "pass" | "miss" | "expose". Spine items inside a missed phrase only count as
        seen (the miss may have been on another syllable). Returns the texts touched."""
        now = _now(now)
        main = norm_text(text)
        if not main:
            return []
        hit = spine_item(spine, main)
        reading = (hit[1].get("reading") if hit else None) or reading_from_ann(lang, ann)
        gloss = (hit[1].get("gloss") if hit else None) or gloss
        cid = hit[0]["id"] if hit else None
        if outcome == "expose":
            self.expose(lang, main, reading, gloss, cid, now)
        else:
            self.review(lang, main, outcome == "pass", kind=kind, issue=issue, score=score, reading=reading,
                        gloss=gloss, cluster_id=cid, now=now)
            if card_type in ("listen_pick", "chunk_build"):
                self.log(lang, card_type, main, outcome == "pass", score, issue, now)
        touched = [main]
        for c, it in spine_hits(spine, main):
            if outcome == "pass":
                self.review(lang, it["text"], True, kind=kind, reading=it.get("reading"), gloss=it.get("gloss"),
                            cluster_id=c["id"], now=now)
            else:
                self.expose(lang, it["text"], it.get("reading"), it.get("gloss"), c["id"], now)
            touched.append(norm_text(it["text"]))
        return touched

    # ------------------------------------------------------------------ reads

    def _row(self, r, now: datetime) -> dict:
        d = dict(r)
        eod = _end_of_day(now)
        d["due"] = (d["next_due_at"] or "") <= eod
        box = d["box"] or 0
        d["status"] = ("shaky" if box <= 1 and d["last_issue"] else "new" if box == 0
                       else "learning" if box <= 2 else BOX_NAMES[box])
        d["known"] = box >= 1 and not d["last_issue"]
        try:
            nd = datetime.strptime(d["next_due_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            d["due_in_days"] = max(0, (nd.astimezone().date() - now.astimezone().date()).days)
        except (TypeError, ValueError):
            d["due_in_days"] = 0
        return d

    def items(self, lang: str, now=None) -> list[dict]:
        now = _now(now)
        with self.lock:
            rows = self.db.execute("SELECT * FROM lexicon_items WHERE lang=? ORDER BY last_seen_at DESC", (lang,)).fetchall()
        return [self._row(r, now) for r in rows]

    @staticmethod
    def _concept(r) -> dict:
        d = dict(r)
        return {"id": d["concept_id"], "title": d["title"], "summary": d["summary"] or "",
                "sections": json.loads(d["sections_json"] or "[]"), "examples": json.loads(d["examples_json"] or "[]"),
                "seen_count": d["seen_count"], "first_seen_at": d["first_seen_at"], "last_seen_at": d["last_seen_at"]}

    def concepts(self, lang: str, limit: int | None = None) -> list[dict]:
        """Saved concept notes, newest first (full sections + examples, for the Notes tab)."""
        with self.lock:
            rows = self.db.execute("SELECT * FROM learner_concepts WHERE lang=? ORDER BY last_seen_at DESC, rowid DESC"
                                   + (" LIMIT ?" if limit else ""), (lang, *((limit,) if limit else ()))).fetchall()
        return [self._concept(r) for r in rows]

    def profile(self, lang: str, compact: bool = False) -> dict:
        """The learner profile. compact=True (anything the Tutor reads) swaps the desk keepsake's raw
        SVG for has_desk_doodle: true, so it never costs Tutor context."""
        with self.lock:
            rows = self.db.execute("SELECT key, value FROM learner_profile WHERE lang=?", (lang,)).fetchall()
        out = {r["key"]: r["value"] for r in rows}
        if compact and out.pop(DESK_SVG_KEY, None):
            out["has_desk_doodle"] = True
        return out

    def stats(self, lang: str, items=None, now=None) -> dict:
        items = self.items(lang, now) if items is None else items
        return {"total": len(items), "solid": sum(i["box"] >= 3 for i in items),
                "shaky": sum(i["status"] == "shaky" for i in items), "due_today": sum(i["due"] for i in items)}

    def recurring(self, lang: str, window: int = 60) -> list[str]:
        with self.lock:
            rows = self.db.execute("SELECT issue FROM practice_log WHERE lang=? ORDER BY id DESC LIMIT ?",
                                   (lang, window)).fetchall()
        c = collections.Counter(r["issue"] for r in rows if r["issue"])
        return [f"{k} (×{n})" for k, n in c.most_common() if n >= 2][:3]

    def spine_progress(self, lang: str, spine: dict | None, items=None, now=None) -> dict | None:
        if not spine:
            return None
        items = self.items(lang, now) if items is None else items
        by_key = {match_key(i["text"]): i for i in items}
        clusters, next_set = [], False
        for c in spine["clusters"]:
            rows = [(it, by_key.get(it["_key"])) for it in c["items"]]
            known = sum(1 for _, r in rows if r and r["known"])
            seen = sum(1 for _, r in rows if r)
            st = "done" if known == len(rows) else "todo"
            if st == "todo" and not next_set:
                st, next_set = "next", True
            clusters.append({"id": c["id"], "title": c["title"], "n": len(rows), "known": known, "seen": seen,
                             "status": st, "preview": [it["text"] for it in c["items"][:7]],
                             "unseen": [it["text"] for it, r in rows if not r],
                             "to_review": [it["text"] for it, r in rows if r and not r["known"]]})
        return {"id": spine["id"], "title": spine["title"], "lang": spine["lang"], "clusters": clusters,
                "n_items": sum(c["n"] for c in clusters), "n_known": sum(c["known"] for c in clusters)}

    def state(self, lang: str, spine: dict | None = None, now=None) -> dict:
        """Compact Tutor briefing (~200 tokens): who, how much, what's due, what's weak, what's next."""
        now = _now(now)
        items = self.items(lang, now)
        due = sorted((i for i in items if i["due"]),
                     key=lambda i: (i["status"] != "shaky", i["box"] == 0, i["next_due_at"] or ""))

        def row(i):
            r = {"text": i["text"]}
            for k, src in (("reading", "reading"), ("gloss", "gloss"), ("issue", "last_issue")):
                if i[src]:
                    r[k] = i[src]
            return r

        out = {"lang": lang, "profile": self.profile(lang, compact=True), "stats": self.stats(lang, items, now),
               "due_today": [row(i) for i in due[:6]],
               "known_solid": [i["text"] for i in items if i["box"] >= 3][:12],
               "recurring_weaknesses": self.recurring(lang),
               "concepts_covered": [{"id": c["id"], "title": c["title"], "summary": c["summary"],
                                     "last_seen": _local_date(c["last_seen_at"])}
                                    for c in self.concepts(lang, CONCEPTS_COVERED)]}
        sp = self.spine_progress(lang, spine, items, now)
        if sp:
            done = [c["id"] for c in sp["clusters"] if c["status"] == "done"]
            nxt = next((c for c in sp["clusters"] if c["status"] == "next"), None)
            out["spine"] = {"id": sp["id"], "completed_clusters": done,
                            "next_cluster": None if nxt is None else {
                                "id": nxt["id"], "title": nxt["title"], "progress": f"{nxt['known']}/{nxt['n']}",
                                **({"unseen": nxt["unseen"][:5]} if nxt["unseen"] else {"to_review": nxt["to_review"][:5]})}}
        return out
