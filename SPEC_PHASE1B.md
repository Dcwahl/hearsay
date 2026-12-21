# SPEC — Phase 1B: `explain` Card + Saved Notes, Novice Pacing, and Global Playback Speed

> **Visual reference:** [design/workbench.html](design/workbench.html) (Card 6 `type: "explain"`, Stage header global speed pill, and Lexicon `Words | Notes` tabs).
> **Scope:** Small, high-impact follow-up on `phase1-foundation` from live Day-1 play-testing. Keep `engine/*` untouched and keep `verify_pipeline.py`, `verify_v2.py`, and `verify_phase1.py` 100% passing.

---

## 1. New Card Primitive: `explain` (Mini-Lesson Index Card, Auto-Saved to Lexicon Notes)

Give the Tutor a dedicated, clean Card for short conceptual explanations (tones, pinyin sounds, sandhi, grammar patterns) with clickable target-language audio examples—automatically archived so both the learner and the Tutor know what has already been taught.

### 1.1 Schema (`deck.py`)
Add `"explain"` to `CARD_TYPES`:

```json
{
  "type": "explain",
  "concept_id": "cmn-4-tones",
  "title": "The 4 Mandarin Tones",
  "summary": "High flat (1), rising (2), low (3 — stay low in real speech), sharp drop (4).",
  "sections": [
    {
      "heading": "Pitch changes the word, not just the mood",
      "text": "Every syllable carries a pitch shape: **Tone 1** high & flat, **Tone 2** rising like “huh?”, **Tone 3** low at the floor of your voice, and **Tone 4** a sharp drop."
    },
    {
      "heading": "Real-life Tone 3",
      "text": "Drop low and stay low—don’t force the textbook dip-and-rise inside normal phrases."
    }
  ],
  "examples": [
    { "text": "咖啡", "gloss": "coffee (high & flat)", "tag": "T1+T1" },
    { "text": "中国", "gloss": "China (flat → rise)", "tag": "T1+T2" },
    { "text": "你好", "gloss": "hello (rise → low)", "tag": "T2+T3" },
    { "text": "谢谢", "gloss": "thanks (sharp drop)", "tag": "T4+0" }
  ],
  "cta_label": "Got it →"
}
```

**Validation rules (`deck.py`):**
- `title`: required non-empty string (`<= 120` chars).
- `concept_id`: optional slug string; if omitted, auto-derive a clean slug from `title` (e.g. `cmn-the-4-mandarin-tones`).
- `summary`: optional 1-sentence string (`<= 220` chars); if omitted, default to the first sentence of `sections[0].text`.
- `sections`: 1–4 objects `{ heading?: str, text: str }` (keep total text concise; reject `> 1600` chars so the Tutor can't dump a textbook chapter onto one Card). Render safe plain text with lightweight `**bold**` / `*italic*` inline formatting (escaped HTML, zero raw HTML injection).
- `examples`: optional list of 0–6 objects `{ text, gloss?, tag? }`. Every `examples[k].text` is validated + annotated (`ann` with `reading`/pinyin for `cmn`, omitted cleanly for Latin scripts) and included in the deck's TTS pre-warm list just like `teach`.
- `cta_label`: optional string, defaults to `"Got it →"`.
- Keyboard on Stage: `1`–`6` plays `examples[0..5]`, `Enter` advances (`passed` / acknowledged).

### 1.2 Persistence (`lexicon.py`, `server.py`, `mcp_server.py`)
Add one small table to `SCHEMA` in `lexicon.py`:

```sql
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
```

- **Auto-capture:** Whenever an `explain` Card finishes (or is pushed and viewed/completed), upsert `(lang, concept_id, title, summary, sections_json, examples_json)` into `learner_concepts` (incrementing `seen_count` and updating `last_seen_at`).
- **Expose in `GET /api/lexicon?lang=...`:** Add `"concepts": [...]` (newest first, including full `sections` and `examples` with `reading` so the Lexicon Drawer can render and play them!).
- **Expose in `GET /api/learner/state?lang=...` (and `get_learner_state`):** Add compact `"concepts_covered"` (last 15 concepts):
  ```json
  "concepts_covered": [
    { "id": "cmn-4-tones", "title": "The 4 Mandarin Tones", "summary": "...", "last_seen": "2026-12-19" }
  ]
  ```
- Also allow `save_learner_note` / `POST /api/lexicon/upsert` to optionally accept `concepts: [...]` in case the Tutor wants to save a note directly from a Tutor Bar Q&A exchange.

### 1.3 Lexicon Drawer `Words | Notes` Tabs (`web/lexicon.js`, `web/index.html`)
Match the `Words (N) | Notes (M)` segmented toggle in `design/workbench.html`:
- **`Words` tab:** existing Lexicon stats + word/chunk list.
- **`Notes` tab:** list of saved `concepts` (`title`, date pill, `summary`). Clicking a note expands its full `sections` and clickable audio `examples` (playing via the shared `playText` helper at the current global playback speed!).

---

## 2. Global Stateful Playback Speed (`0.75× · 1× · 1.2×`)

Replace the ambiguous one-shot `0.75×` buttons inside Cards (`teach`, `listen_pick`) and the boolean `S.slow` setting with **one persistent global playback speed state**:

### 2.1 State & Controls (`web/core.js`, `web/index.html`, `web/deck.js`)
- Replace `S.slow` with `S.speed` (`0.75`, `1`, `1.2`, persisted in `localStorage` under `"speed"`, migrating any legacy `"slow": true` to `0.75`).
- **Stage Header Speed Pill:** Place a compact tactile button right next to `Lexicon (N)` and `☾` in the Stage header (see `design/workbench.html` Section 2):
  - `1×`: neutral `.btn-sm`
  - `0.75×`: latched warm marigold (`.btn-speed-slow`)
  - `1.2×`: latched cobalt (`.btn-speed-fast`, white text on hover too!)
  - Clicking it (or pressing `S` anywhere outside a text input) cycles `1× → 0.75× → 1.2× → 1×`, updates the header pill + `⚙` settings segment immediately, and logs a `speed_change` event to `trace()`.
- **Settings `⚙` Popover:** Update `#speedSeg` to offer all three speeds (`0.75×`, `1×`, `1.2×`), synced bi-directionally with the header pill.
- **Remove duplicate per-card `0.75×` buttons:** Remove `#slowBtn` from `teach` and `#lpSlow` from `listen_pick`. Every audio button (`▶ Listen`, `▶ Play audio`, `▶ Model → You`, clickable `explain` examples, `input_choice` previews, Lexicon drawer replays) automatically uses `S.speed`!

### 2.2 Audio Playback Behavior (`web/core.js`)
- `S.speed === 0.75`: request/play the natural slow `edge-tts` take (`slow: true`, `audio.playbackRate = 1.0`) so slowed Mandarin tones remain super clear and artifact-free.
- `S.speed === 1`: normal `edge-tts` take (`slow: false`, `audio.playbackRate = 1.0`).
- `S.speed === 1.2`: normal `edge-tts` take (`slow: false`) played with `audio.preservesPitch = true` (and `webkitPreservesPitch = true`) + `audio.playbackRate = 1.2`—instant, zero extra TTS cache files, pitch-accurate!
- Respect `listen_pick.slow_allowed === false`: if a Card explicitly sets `slow_allowed: false` while `S.speed < 1`, play that Card's prompt at `1.0×` and show a quiet `"Normal speed"` note in the audio well rather than silently overriding the user's global setting.
- Keep `slow` field in `/api/score` / telemetry derived cleanly as `S.speed < 1` so existing backend logging stays compatible.

---

## 3. Level Calibration & Gentle Novice Pacing (`skills/`, `CLAUDE.md`)

Fix the "Day 1 was way too hard / skipped explaining tones" issue directly in our Skills and Tutor instructions:

### 3.1 `skills/onboard/SKILL.md`
- **Step 1 (Name + Experience Level in ONE `input_choice` Card):**
  - `input`: `{ "label": "Your first name", "placeholder": "e.g. Diego" }`
  - `choices`:
    - `novice`: `"Brand new"` — `"Start from scratch (explain tones & basics first)"`
    - `beginner`: `"A little experience"` — `"I know basic pinyin/tones and a few phrases"`
    - `intermediate`: `"Can handle simple phrases"` — `"Skip the intro, jump into real practice"`
- **Step 2 & 3:** Same two Chinese name choices (`迭戈` / `笛歌`) → `save_learner_note` saving `profile: { name, level, target_name, target_name_reading }`.
- **Step 4 (Branch cleanly by `level`):**
  - **If `level == "novice"` (and `"cmn-4-tones"` not in `concepts_covered`):**
    1. **`explain` (`concept_id: "cmn-4-tones"`):** 30-second intro to the 4 tones (+ Tone 3 = low tone) with 4 clickable 2-syllable audio examples (`咖啡`, `中国`, `你好`, `谢谢`).
    2. **`listen_pick`:** Gentle ear warm-up contrasting two distinct phrases (`你好` vs `谢谢`, or `你好，迭戈` vs `我叫迭戈`).
    3. **`shadow` (2 syllables only!):** `你好` (`pass_score: 65`) with a warm, simple cue.
    4. **`shadow` (3–4 syllables):** `我叫迭戈。` (`pass_score: 68`).
    - *Do NOT* jump straight to a 6-syllable `speak_from_cue` (`你好，我叫迭戈。`) on Round 1 for a `novice`; save combining both halves for Round 2 once the pieces feel easy!
  - **If `level == "beginner"` or `"intermediate"`:** Skip the Tone-101 `explain` Card and go straight into the 3-card name warm-up (`teach` → `listen_pick` → `speak_from_cue` for `你好，我叫迭戈。`).

### 3.2 `skills/daily-loop/SKILL.md` & `CLAUDE.md`
Add an explicit **Pacing & Scaffolding Rules** section:
- **Check `profile.level` and `concepts_covered` before designing any deck.**
- **Explain before testing:** Whenever introducing a brand-new foundational concept (e.g., tones, `3-3` sandhi, `吗` yes/no questions, `不` negation, measure word `一杯`), open the deck with **one short `explain` Card** (`concept_id` set) if it isn't already in `concepts_covered`. Never re-explain a concept already in `concepts_covered` unless the learner asks.
- **Novice pacing (`level == "novice"` or `< 15` solid words):**
  - Max **1 new concept** or **2–3 new chunks** per deck.
  - Prefer **2–4 syllable** speaking targets (`你好`, `谢谢`, `我要茶`, `一杯咖啡`) and use `shadow` (text visible) before `speak_from_cue` (recall from memory).
  - Ramp to 5–7 syllable sentences gradually once the building-block chunks are in `known_solid`.
- **Beginner / Intermediate pacing:** Shorter `teach`, faster jump into `chunk_build` and `speak_from_cue` with `partner_line`.

---

## 4. Verification Updates (`scripts/verify_phase1.py`)

Extend `scripts/verify_phase1.py` (while keeping `verify_pipeline.py` and `verify_v2.py` 100% passing) to verify:
1. `explain` Card validation (`sections`, annotated `examples` with TTS pre-warm list, rejects oversized `>1600` char body).
2. Completing an `explain` Card persists to `learner_concepts` (isolated test DB under `PL_TEST=1`), appears in `GET /api/lexicon` (`concepts`), and appears in compact `GET /api/learner/state` (`concepts_covered`).
3. Global speed controls (`0.75×`, `1×`, `1.2×`) are present in `web/index.html` / `web/core.js` and legacy per-card `#slowBtn` / `#lpSlow` buttons are removed.
4. `skills/onboard/SKILL.md` includes level calibration (`novice`/`beginner`/`intermediate`) and the `explain` Card for novices before speaking.
