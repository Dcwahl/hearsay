# SPEC — Phase 1: Paper Press Stage, Learner State (`Lexicon` + `Spine`) & First Skills

> **Read first:** [CHARTER.md](CHARTER.md) (product thesis, 5 canonical terms, anti-goals) and [design/workbench.html](design/workbench.html) (exact visual contract for Paper Press Light + Dark).

## 0. Scope & Guardrails

**What this phase delivers (Mandarin-first, built cleanly on `phase1-foundation`):**
1. **Paper Press Stage UI overhaul:** Replace the cluttered multi-tab test-bench frontend with a clean, single-column **Stage** + **Tutor Bar** + **Lexicon & Spine Drawer** matching `design/workbench.html` verbatim (Light + Dark).
2. **Learner State (`Lexicon` + `Spine`):** Deterministic local SQLite persistence (`data/learner.db`, gitignored) auto-updated when Cards finish, a curated starter Mandarin Spine (`spines/cmn_starter.json`), and compact MCP tools (`get_learner_state`, `save_learner_note`).
3. **Clean `input_choice` Card primitive:** First-class Paper Press Card for text input + selectable options (so bespoke onboarding like `"What's your name?" → 迭戈 / 笛歌` doesn't need brittle raw HTML iframes).
4. **First two Skills (`skills/onboard/SKILL.md` and `skills/daily-loop/SKILL.md`)** + updated `CLAUDE.md`.

**Explicitly OUT OF SCOPE for Phase 1 (do NOT add):**
- **No Whisper / local STT and no live `converse` Card** (Card 6 in `design/workbench.html` is a Phase 2 preview only; do not add new ML models or dependencies).
- **Do not touch `engine/*`** (acoustic scoring, `variants.py`, `vocab_map.py`, and `scripts/verify_pipeline.py` must remain unchanged and 100% green).
- **No gamification** (streaks, XP, hearts, confetti) and **no dev telemetry** (`ms` latency, raw `Hz`, `skill://` paths, or IPA dumps) visible in the default UI.
- **Do not modify or delete existing `CARD_TYPES`** (`teach`, `listen_pick`, `chunk_build`, `shadow`, `speak_from_cue`, `minimal_pair`, `custom_widget`) so `scripts/verify_v2.py` stays backward-compatible and green.

---

## 1. Visual Contract & Frontend Overhaul (`web/`)

Match the CSS tokens, typography, borders, shadows, and card anatomy in **`design/workbench.html`** verbatim.

### 1.1 Theme & Tokens (`web/theme.css` or `<style>` in `web/index.html`)
- Use the exact **Paper Press Light + Dark** custom properties from `design/workbench.html` (`--bg`, `--surface`, `--surface-sub`, `--ink`, `--muted`, `--border-ink`, `--accent`, `--cobalt`, `--cobalt-hover`, `--ok-*`, `--warn-*`, `--shadow-card`, `--shadow-btn`, `--shadow-xs`).
- **Default mode:** `light` (warm cream `#F5F1E6`, `Avenir Next` weight `500` base + `PingFang SC` bold Hanzi), with a header toggle (`☾` / `☀`) persisted in `localStorage`.
- **Hover contrast rule:** `.btn-primary:hover` uses `--accent-hover` and `.btn-cobalt:hover` uses `--cobalt-hover` with `--cobalt-ink` (`#FFFFFF`) so button text is always high-contrast on hover.
- **Physical button press:** Active state translates `translateY(2px)` with `box-shadow: 0 1px 0 var(--shadow-ink)`.

### 1.2 Single-Column Stage Shell
- Remove the legacy top-level navigation tabs (`Practice`, `Phrases`, `Minimal pairs`, `History`, `Keys`) from the default UI. (Keep backend `/api/score`, `/api/phrases`, etc. working so `verify_pipeline.py` and `verify_v2.py` continue to pass.)
- Layout:
  - **Top bar (max-width `760px` centered):** `语` mark + current session/deck title on the left; progress pill dots + **`Lexicon (N)`** button + **Light/Dark** toggle + compact `⚙` settings popover (language switcher `cmn` / `pt-br`, voice gender, playback speed, optional **"Dev mode"** toggle) on the right.
  - **Stage Center (`max-width: 640px` centered):** Renders **one active Card** at a time. When no Tutor deck is active yet, shows a crisp Paper Press welcome Card with two buttons: **"Start Mandarin Intro"** (loads a starter demo deck) or **"Waiting for Tutor…"** hint showing the MCP status cleanly.
  - **Bottom Tutor Bar (`max-width: 640px` centered):** Single tactile input bar (`Ask your Tutor anything…`) + `↵` button, plus subtle quick-reply chips directly above it only when the Tutor sends `quick_replies` or a short coaching message.

### 1.3 Progressive Disclosure on Speaking Cards (`shadow`, `speak_from_cue`, `minimal_pair`)
- **Default post-recording view (clean, human):**
  - Syllable tiles (`cmn`: Pinyin above Hanzi + tone underline bar) or word tiles (`pt-br`: word only, no empty Pinyin row!) styled as green solid (`--ok-tile`) vs. warm marigold adjust (`--warn-bg` + `--shadow-warn`).
  - Verdict badge (`5 of 6 solid` or `Try again`) — never raw `%` or GOP numbers in the main pill.
  - One plain-English coaching note (`coach-note` box).
  - Action row: **`▶ Model → You`** (plays native TTS then learner's take back-to-back; `D` shortcut), **`Hold Space to retry`** (vermilion primary button, switches to active listening strip while Space is held), **`Next →`** (cobalt button).
  - Footer link: **`Inspect acoustics ▾`** (collapsed by default).
- **Expanded `Inspect acoustics` drawer (only when clicked):**
  - Pitch contour SVG (Ref vs. You) for `cmn`, plus per-syllable / per-phoneme IPA & GOP breakdown.
  - Latency (`ms`) is ONLY shown if the user explicitly enabled **Dev mode** inside `⚙`.

### 1.4 Language-Agnostic Rendering (`{ text, reading?, gloss? }`)
- All Card renderers must treat `reading` (Pinyin) as optional:
  - When `lang === "cmn"`, render ruby Pinyin above Hanzi cleanly.
  - When `lang === "pt-br"` (or `reading` is absent), omit the reading element completely—zero empty vertical gap.

### 1.5 Lexicon & Spine Drawer (Slide-Over / Modal)
- Clicking **`Lexicon (N)`** in the Stage header opens a clean Paper Press drawer/modal fetched from `GET /api/lexicon?lang=<active_lang>` showing:
  - **Your Lexicon:** 3 summary stat boxes (`Words / Chunks`, `Solid`, `Due today`) + scrollable list of tracked items with `Solid` / `Shaky` / `Due today` pills.
  - **Spine (`Mandarin Survival`):** Unlocked list of clusters with progress pills (`✓ 8/8`, `Next · 4/10`, `0/12`). Clicking a cluster posts a quick steering message to the Tutor Bar (e.g., *"Let's practice Ordering Food & Drinks next"*).

---

## 2. New Card Primitive: `input_choice` (`deck.py` + `web/deck.js`)

Add `"input_choice"` to `CARD_TYPES` in `deck.py` (keeping all 7 existing types untouched) so onboarding and personalization flows work natively in Paper Press without raw `custom_widget` iframes:

```json
{
  "type": "input_choice",
  "prompt": "Pick your Chinese name",
  "coaching_note": "Tap either card to hear it aloud.",
  "input": {
    "placeholder": "Type your name…",
    "default": "Diego",
    "label": "Your name"
  },
  "choices": [
    {
      "id": "diege",
      "text": "迭戈",
      "reading": "Dié · gē",
      "description": "Standard transliteration used across Chinese media.",
      "speak_text": "迭戈"
    },
    {
      "id": "dige",
      "text": "笛歌",
      "reading": "Dí · gē",
      "description": "Poetic match: “flute” + “song” — warm & memorable.",
      "speak_text": "笛歌"
    }
  ],
  "submit_label": "Continue →"
}
```

**Rules:**
- Either `input` (text entry only, e.g., `"What's your name?"`), `choices` (2–4 selectable cards), or both may be provided.
- If a choice has `speak_text`, validate & pre-warm TTS for it (same as `teach`) and clicking a choice card plays its audio + highlights it as selected.
- Completing the card reports `{ input_value?, selected_id?, selected_text? }` in the card result returned by `push_deck_and_wait` / `wait_for_learner`.

---

## 3. Learner State: `lexicon.py` + `spines/cmn_starter.json`

### 3.1 SQLite Store (`lexicon.py` → `data/learner.db`)
Add `data/` to `.gitignore`. Keep the schema dead-simple (3 small tables):
1. `lexicon_items`:
   - `lang TEXT`, `text TEXT` (PRIMARY KEY `(lang, text)`)
   - `reading TEXT`, `gloss TEXT`, `cluster_id TEXT`
   - `seen_count INT`, `spoken_attempts INT`, `spoken_passes INT`, `listen_passes INT`
   - `last_score REAL`, `last_issue TEXT` (e.g., `"T2 flat on 迭"`)
   - `box INT` (`0 = new`, `1 = shaky`, `2 = learning`, `3 = solid`, `4 = mastered`)
   - `last_seen_at TEXT`, `next_due_at TEXT`
2. `learner_profile`:
   - `lang TEXT`, `key TEXT`, `value TEXT` (PRIMARY KEY `(lang, key)`) — e.g. `("cmn", "name", "Diego")`, `("cmn", "target_name", "迭戈")`, `("cmn", "target_name_reading", "diégē")`.
3. `practice_log`:
   - `id INTEGER PRIMARY KEY`, `ts TEXT`, `lang TEXT`, `card_type TEXT`, `text TEXT`, `passed INT`, `score REAL`, `issue TEXT`.

**Simple deterministic scheduling (Leitner intervals):**
- Pass (`passed=True`): `box = min(box + 1, 4)`; `next_due_at = now + [0d, 1d, 3d, 7d, 21d][box]`.
- Miss (`passed=False`): `box = 1` (`shaky`); `next_due_at = now` (due immediately / next session).
- Exposure-only (`teach` card): if unseen, insert with `box = 0`, `seen_count = 1`, `next_due_at = now`.

**Automatic capture hook (`server.py`):**
- Whenever a speaking take is scored inside a deck card (`/api/score` with deck context) OR a deck card completes (`listen_pick`, `chunk_build`, `teach`), automatically upsert the card's target phrase (and any matching Spine items contained in it!) into `lexicon.py`.
- Keep `/api/score` fast (`<150ms`)—SQLite upsert takes `<1ms`; do not block audio scoring if anything fails.
- Isolate test runs: when `PL_TEST=1` / `test=True`, route lexicon writes to an in-memory or temp DB so `verify_*.py` never pollutes the real learner's `data/learner.db`.

### 3.2 Curated Starter Spine (`spines/cmn_starter.json`)
Create **`spines/cmn_starter.json`** with **8 practical beginner Mandarin clusters (~100–120 high-frequency HSK-1 / Survival items)**, focused on 2–4 character words & reusable chunks (never isolated single-character `马`-style tone traps):
1. `greetings` — Greetings & Introductions (`你好`, `我叫…`, `认识你很高兴`, `谢谢`, `不客气`, `再见`, `不好意思`, `没关系`)
2. `drinks_food` — Ordering Food & Drinks (`我要一杯…`, `咖啡`, `热茶`, `冰水`, `菜单`, `好吃`, `买单`, `不要太辣`, `再来一杯`)
3. `numbers_prices` — Numbers & Prices (`一到十`, `多少钱`, `二十块`, `太贵了`, `便宜一点`, `两个`, `一共`)
4. `basics_people` — Who, What & Where (`我是美国人`, `你是哪国人`, `这是什么`, `那个`, `很好`, `听不懂`, `请再说一遍`, `慢一点`)
5. `getting_around` — Getting Around (`请问`, `在哪里`, `地铁站`, `去机场`, `左边`, `右边`, `一直走`, `很近`, `很远`)
6. `time_plans` — Time & Today (`现在几点`, `今天`, `明天`, `早上`, `晚上`, `有空吗`, `等一下`)
7. `wants_likes` — Wants, Likes & Everyday Verbs (`喜欢`, `想要`, `去吃饭`, `喝咖啡`, `学中文`, `工作`, `休息`)
8. `tone_pairs` — Essential 2-Syllable Tone Pairs (`中国`, `老师`, `电脑`, `问题`, `准备`, `时间`, `明白`, `电话`)

Each item has `{ "text": "我要一杯咖啡", "reading": "wǒ yào yì bēi kāfēi", "gloss": "I want a cup of coffee", "words": ["我", "要", "一杯", "咖啡"] }`.
- Every `text` in `spines/cmn_starter.json` MUST be valid Hanzi-only (no Latin/digits, passes `deck.py` validation).

### 3.3 HTTP Endpoints & MCP Tools (`server.py`, `mcp_server.py`)
- `GET /api/lexicon?lang=cmn` → returns `{ lang, stats, profile, items, spine }` (used by the browser Lexicon Drawer).
- `GET /api/learner/state?lang=cmn` → returns the compact ~200-token Tutor briefing:
  ```json
  {
    "lang": "cmn",
    "profile": { "name": "Diego", "target_name": "迭戈", "target_name_reading": "diégē" },
    "stats": { "total": 18, "solid": 10, "shaky": 4, "due_today": 4 },
    "due_today": [{ "text": "我要一杯", "reading": "wǒ yào yì bēi", "gloss": "I want a cup of", "issue": "T4 on 要" }],
    "known_solid": ["你好", "谢谢", "咖啡", "热茶"],
    "recurring_weaknesses": ["T2 rising flat on 迭"],
    "spine": {
      "id": "cmn_starter",
      "completed_clusters": ["greetings"],
      "next_cluster": { "id": "drinks_food", "title": "Ordering Food & Drinks", "unseen": ["冰水", "菜单", "买单"] }
    }
  }
  ```
- `POST /api/lexicon/upsert` → accepts `{ lang, profile?, items? }` for explicit Tutor saves (e.g. saving the learner's chosen Chinese name).
- Expose two new MCP tools in `mcp_server.py`:
  1. **`get_learner_state(lang: str = "cmn") -> dict`** — calls `GET /api/learner/state`.
  2. **`save_learner_note(lang: str, profile: dict | None = None, items: list[dict] | None = None) -> dict`** — calls `POST /api/lexicon/upsert`.

---

## 4. Skills & `CLAUDE.md`

Create two concise, high-craft Skill files (and ensure `CLAUDE.md` stays short, mechanical, and points to them):

1. **`skills/onboard/SKILL.md` (First-Time Mandarin Welcome):**
   - Step 1: Call `get_learner_state("cmn")`. If `profile.name` is missing, push a 1-card `input_choice` asking `"What's your name?"` (text input).
   - Step 2: Craft **2 culturally natural Chinese name options** (one standard transliteration like `迭戈 Diégē`, one warm poetic match like `笛歌 Dígē`) and push an `input_choice` Card so the learner can hear both and pick one.
   - Step 3: Call `save_learner_note` to store `name` + chosen `target_name` + add it to the Lexicon.
   - Step 4: Push a short 3-card warm-up deck: `teach` (`你好，迭戈。` + `我叫迭戈。`), `listen_pick` (hear greeting vs. intro), and `speak` (`你好，我叫迭戈。`), using honest Low-Tone (`21`) coaching for Tone 3.

2. **`skills/daily-loop/SKILL.md` (10-Minute Daily Mandarin Loop):**
   - Step 1: Call `get_learner_state("cmn")`.
   - Step 2: Pick **2–3 `due_today` / `shaky` items** from the Lexicon + **2–3 fresh chunks** from `spine.next_cluster` (or whatever topic the learner asked for in the Tutor Bar).
   - Step 3: Push a tight **5–6 Card** deck blending `teach` → `listen_pick` (2-syllable tone-pair contrast) → `chunk_build` → `shadow` / `speak_from_cue`.
   - Step 4: Debrief in 2 plain-English sentences via the Tutor Bar and offer 2–3 short steering quick replies.

3. **Update `CLAUDE.md`:**
   - Adopt the 5 canonical terms (**Stage · Tutor · Card · Lexicon · Spine**).
   - Always call `get_learner_state(lang)` at session start.
   - Teach Mandarin Tone 3 honestly as a **Low Tone** (`21`) in connected speech, and never push isolated 1-character `马` TTS rows.
   - Reference `skills/onboard/SKILL.md` and `skills/daily-loop/SKILL.md`.

---

## 5. Verification Gates (`scripts/verify_phase1.py`)

Before reporting done, all three scripts MUST pass cleanly:
1. `.venv/bin/python scripts/verify_pipeline.py` (existing acoustic gates — untouched, 100% pass).
2. `.venv/bin/python scripts/verify_v2.py` (existing deck + MCP long-poll gates — 100% pass).
3. `.venv/bin/python scripts/verify_phase1.py` (new):
   - Validates every item in `spines/cmn_starter.json` against `deck.py` / annotator (zero invalid chars or OOV failures).
   - Verifies `input_choice` card validation + TTS pre-warm list + completion telemetry round-trip.
   - Verifies `lexicon.py` auto-updates on pass/miss (Leitner box progression + `due_today` calculation) using isolated test storage (`PL_TEST=1`), and verifies `get_learner_state` returns the expected compact schema including `spine.next_cluster`.
   - Verifies `save_learner_note` persists `profile.target_name` and surfaces it in `get_learner_state`.
   - Verifies `GET /` serves the Paper Press Light/Dark tokens (`#F5F1E6`, `#1B1916`, `#F54E00`, `#1D4ED8`), removes legacy `Practice`/`Phrases`/`History`/`Keys` top tabs from default navigation, and does not render latency `ms` telemetry in default Stage cards.
