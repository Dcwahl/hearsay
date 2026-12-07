# Pronunciation Loop v2 — Composable Deck Primitives & Zero-Alt-Tab Coach Spec

## 1. Goal & Why v2 Exists

v1 proved the local acoustic + tone grader (`wav2vec2` substitution GOP + `parselmouth` $F_0$ + blind minimal pairs at ~150ms latency). Playing with v1 exposed two product bottlenecks:

1. **Form rigidity:** Only 2 card types (`shadow` and `pair`), both pure repetition with zero input, ear-training, or memory-recall scaffolding. We don't want to lock into one rigid pedagogy yet—we want a **composable Lego kit of UI primitives** so the LLM can try radically different lesson forms (Duolingo-paced arcs, Pimsleur audio-only recall, mini-dialogues, phonetic bootcamps, or experimental custom widgets) on the fly.
2. **The "Alt-Tab Tax":** Bouncing between browser and terminal after every single card kills flow. Instead of embedding a full `xterm.js` PTY (which creates keyboard-focus collisions with `Hold Space` / `R` / `D` shortcuts), we will put a **Coach Bar / Drawer directly inside the browser UI** paired with a **timeout-safe long-poll MCP loop**, so you start `claude` once, ignore the terminal, and do the entire session inside `http://127.0.0.1:8787`.

---

## 2. Non-Breaking Evolution Over v1

Keep all v1 `engine/*` modules and existing `/api/score`, `/api/score-pair`, `/api/tts`, `/api/calibrate`, and standalone `Phrases` / `Minimal Pairs` browsing intact (`scripts/verify_pipeline.py` must continue passing 12/12 gates). Build v2 by extending:
- `server.py` (deck state, coach feed, pre-validation & TTS pre-warming, long-poll `/api/session/wait`)
- `mcp_server.py` (`push_deck`, `wait_for_learner`, `send_coach_message`, plus keeping v1 tools working)
- `web/index.html` (Deck runner, 6 card renderers + sandboxed `custom_widget`, progress dots, Deck Summary screen, and in-browser Coach Bar)
- `drills/demo_decks.json` (3 built-in playable demo decks so every primitive and lesson style can be experienced immediately in the browser even *without* starting an LLM session)
- `CLAUDE.md` & `scripts/verify_v2.py`

---

## 3. Deck & Card Schema

A **Deck** pushed via `POST /api/deck/push` (or loaded from `drills/demo_decks.json`) has the shape:

```json
{
  "id": "optional-id",
  "lang": "pt-br",
  "title": "Padaria Morning — Nasal -ão & Ordering",
  "style_tag": "duolingo-mix",
  "coach_intro": "Let's tune your ear to pão vs pau first, then order from memory.",
  "quick_replies": ["Good pace — continue", "More speaking", "Drill what I missed", "Switch to Pimsleur style"],
  "cards": [ ... ]
}
```

### 3.1 The 6 Core Card Primitives (+ 1 Escape Hatch)

Every card object has `"type"` and optional `"id"`, `"coaching_note"`. All target-language text in `cmn` is automatically annotated server-side with `annotate()` (ruby pinyin, surface post-sandhi tones, expected IPA) before reaching the client.

#### 1. `teach` — Zero-Pressure Exposure / Mini-Dialogue
Introduce 1–4 words/chunks or a short A/B exchange *before* testing.
```json
{
  "type": "teach",
  "title": "Two survival chunks at the counter",
  "note": "In Brazilian Portuguese, -ão hums through your nose the whole time—never close into a hard 'n'.",
  "items": [
    {"speaker": "Atendente", "text": "Bom dia! O que vai ser?", "gloss": "Good morning! What'll it be?"},
    {"speaker": "Você", "text": "Quero um pão na chapa, por favor.", "gloss": "I'd like griddled buttered bread, please.", "literal": "want a bread on-the grill, by favor"}
  ]
}
```
- **UI & Shortcuts:** Each row has a `▶` play button (`1`–`4` keys play item `1..4`; `R` plays all items sequentially). Optional `Hold Space` on the selected item lets the learner casually test-say it (showing inline score) without blocking progression. `Enter` advances (`Got it →`).

#### 2. `listen_pick` — Ear-First Discrimination (Transcript Hidden Until Answered!)
Train the ear to hear fast connected speech, tones, or nasal contrasts *before* speaking.
```json
{
  "type": "listen_pick",
  "prompt": "Which word did the speaker just say?",
  "audio_text": "pão",
  "slow_allowed": true,
  "choices": [
    {"label": "pão", "sublabel": "bread (nasal [ɐ̃w̃])"},
    {"label": "pau", "sublabel": "stick (oral [aw])"}
  ],
  "answer_index": 0,
  "explanation": "Notice the nasal resonance starting right at the 'a'—not an oral 'pow'."
}
```
- **UI & Shortcuts:** Auto-plays `audio_text` on card mount (`R` replays normal, `S` plays slow `-25%` if `slow_allowed`). **Do NOT show `audio_text` or pinyin/IPA before the learner picks!** Keys `1`–`4` (or click) select a choice → immediately locks answer, shows green/red feedback, reveals full annotated `audio_text` + `explanation` + replay buttons, and records `{correct: bool, chosen_index, replays}` in card telemetry. `Enter` advances.

#### 3. `chunk_build` — Fast Target-Language Assembly (No English Word-Tile Busywork)
Lock in phrasing, word order, Portuguese contractions, or Mandarin measure words/particles quickly.
```json
{
  "type": "chunk_build",
  "cue": "I'd like a coffee with milk, please.",
  "audio_prompt": false,
  "target_chunks": ["Eu queria", "um café", "com leite,", "por favor."],
  "distractors": ["não", "sem"]
}
```
- **UI & Shortcuts:** Displays `cue` (and plays full TTS first only if `audio_prompt: true`, for dictation-assembly drills!). Renders shuffled bank (`target_chunks + distractors`) with `1`–`9` number badges. Clicking or pressing `1`–`9` moves a chunk to the answer tray; `Backspace` pops the last chunk. Checking (`Enter` or auto-check when tray length == `len(target_chunks)`):
  - If right: turns green, **auto-plays native TTS of the assembled sentence**, records `{correct_first_try: bool, wrong_checks: int}`, `Enter` advances.
  - If wrong: shakes/highlights first mismatched slot and lets learner fix it.

#### 4. `shadow` — Guided Speaking (Target Visible)
```json
{
  "type": "shadow",
  "text": "Quero um pão na chapa, por favor.",
  "gloss": "I'd like griddled buttered bread, please.",
  "pass_score": 78
}
```
- **UI & Shortcuts:** Uses the full v1 acoustic + pitch diagnostic view (`R` reference, `Hold Space` record, `P` self, `D` Ref→You, clickable phoneme GOP chips, SVG pitch/tone overlay). Learner can do as many takes as they want; `Enter` (`Next →`) unlocks after at least 1 take (styled primary green once `best_score >= pass_score`, or subtle `"Continue anyway →"` if below so the learner is never soft-locked). Telemetry records all takes (`n_takes`, `first_score`, `best_score`, `flagged`, `tone_misses`).

#### 5. `speak_from_cue` — Hidden-Text Recall + Pronunciation ("Pimsleur / Roleplay Card")
Bridges *reading aloud* vs. *actually speaking from memory*.
```json
{
  "type": "speak_from_cue",
  "partner_line": {"text": "Bom dia! O que vai ser?", "gloss": "Good morning! What'll it be?"},
  "cue": "Ask for one bread with butter, please.",
  "hint": "Starts with: Quero um...",
  "target_text": "Quero um pão com manteiga, por favor.",
  "pass_score": 75
}
```
- **UI & Shortcuts:**
  - On mount: if `partner_line` exists, renders it at top and auto-plays partner TTS (`Q` replays partner line).
  - Shows `cue` prominently. **`target_text`, pinyin, IPA, and `R` reference audio are blurred/hidden before the first recording!**
  - Pressing `H` reveals `hint` (and pressing `H` a second time reveals `target_text` + `R` audio if completely blanking, logging `peeked: true` in telemetry so the LLM knows recall failed even if pronunciation passed!).
  - Learner **holds `Space` and speaks from memory** → posts WAV against `target_text` to `/api/score` → **immediately unblurs `target_text`, pinyin/IPA, enables `R` / `D` comparison, and renders full phoneme/tone diff!** Learner can re-record (`Hold Space`) to clean up pronunciation, then `Enter` to advance.

#### 6. `minimal_pair` — Blind Acoustic Contrast Tug-of-War
```json
{
  "type": "minimal_pair",
  "word_a": "买", "gloss_a": "mǎi — buy",
  "word_b": "卖", "gloss_b": "mài — sell",
  "target": "random",
  "reps": 2
}
```
- **UI & Shortcuts:** Reuses v1 Engine C `/api/score-pair` UI inside the deck flow. When `reps > 1` (default `2`), tracks a mini `0 / 2 clear passes` counter (`T` or auto-advances target after each pass) before lighting up `Enter` (`Next →`), with `"Skip →"` available after ≥1 attempt.

#### 7. `custom_widget` — Experimental Form Escape Hatch (Sandboxed Iframe)
Lets the LLM invent brand-new interactive exercises on the fly without editing app source code.
```json
{
  "type": "custom_widget",
  "title": "Tone Contour Sketcher",
  "height": 420,
  "html": "<!doctype html>..."
}
```
- **UI & Security:** Rendered inside `<iframe sandbox="allow-scripts" srcdoc="...">` (no `allow-same-origin`). Inject a small `<script>` prelude before `html` exposing `window.DeckBridge` via `window.parent.postMessage`:
  - `DeckBridge.playTTS(text, {slow})` → parent plays `/api/tts` for deck `lang`.
  - `DeckBridge.scoreAudio(expectedText)` → triggers parent mic or prompt, resolves with `/api/score` JSON.
  - `DeckBridge.complete(summaryObj)` → marks card complete with `summaryObj` stored in card telemetry and unlocks/advances `Next →`.

---

## 4. In-Browser Coach Bar & Zero-Alt-Tab Protocol

### 4.1 Browser UI Additions (`web/index.html`)
1. **Left Sidebar Modes:** `Decks` | `Phrases` | `Pairs`.
   - Under `Decks`, list **Pushed Coach Decks** at the top (with `"LIVE"` badge) followed by the **3 Built-in Demo Decks** from `drills/demo_decks.json`.
2. **Deck Stage Header & Summary:**
   - Progress bar (`Card 3 of 7`) with clickable step pills (green = passed, amber = struggled/peeked, grey = upcoming) + deck `title` and `style_tag` badge.
   - After completing the final card, show a crisp **Round Summary Card**: overall accuracy/speaking average, chunks practiced, flagged sounds/tones, and **one-click continuation controls**:
     - Primary button: **`Continue Round (Enter)`** (sends `{event: "deck_completed", message: "continue"}` to `/api/session/respond`).
     - Quick-steer chips (from deck's `quick_replies` or defaults): clicking any chip immediately submits that steering request to the waiting coach.
3. **Persistent Coach Bar / Collapsible Drawer:**
   - Visible across all Deck cards (compact banner + expandable history of `coach` and `learner` messages, plus a `"Coach is building next round…"` spinner whenever `coach_thinking` SSE state is true).
   - Contains a text input (`placeholder="Tell coach to adjust style, difficulty, topic, or ask a question..."`) + `Send` button.
   - **CRITICAL KEYBOARD GUARD:** Whenever `document.activeElement` is an `<input>`, `<textarea>`, or `[contenteditable]`, **disable ALL global hotkeys (`Space`, `R`, `P`, `D`, `S`, `H`, `T`, `1`–`9`, `←`/`→`)** so typing spaces and letters works normally! Pressing `Escape` blurs the input so `Hold Space` works again. Submitting a message mid-deck immediately wakes `wait_for_learner` with `{event: "learner_message", current_card_index, ...}` so the learner can interrupt or steer at any moment without finishing all cards first.

### 4.2 Server Endpoints (`server.py`)
- `GET /api/decks` → returns built-in demo decks (`drills/demo_decks.json`) + pushed session decks + `coach_messages` + `coach_thinking`.
- `POST /api/deck/push` → validates every card schema and validates every target-language string (`teach.items[].text`, `listen_pick.audio_text`, `chunk_build.target_chunks`, `shadow.text`, `speak_from_cue.target_text` & `partner_line.text`, `minimal_pair.word_a`/`word_b`) through `VocabMap` (returning HTTP `422` with exact card index + offending text on OOV/empty strings). Annotates texts, appends coach `coach_intro` to `S.coach_messages`, sets `S.coach_thinking = False`, clears pending wakeup queue, kicks off background `edge-tts` pre-warming for all texts in the deck, and broadcasts SSE `deck`.
- `POST /api/deck/card-event` → browser posts `{deck_id, card_index, card_type, outcome}` as each card is completed/attempted so `S.active_deck["results"]` always has live per-card progress even mid-deck.
- `POST /api/session/respond` → browser posts `{kind: "deck_completed" | "learner_message", message?: str, deck_id?: str}`. Appends `message` (if non-empty) to `S.coach_messages`, sets `S.coach_thinking = True` (if an MCP waiter is connected or arrives within 2s), broadcasts SSE `coach_state`, and resolves `S.wait_event`.
- `POST /api/session/coach-message` → `{text, quick_replies?, thinking?: false}` appends a standalone coach answer/note to `S.coach_messages` and broadcasts SSE `coach_message` (for when the learner asks a quick question mid-deck and the coach replies without replacing the active deck).
- `GET /api/session/wait?timeout_s=40` → **Timeout-safe long-poll for MCP:**
  - If a respond event is already queued or arrives within `timeout_s` (default `40s`, safely under Claude Code's 60s stdio MCP tool timeout!): returns `{status: "deck_completed" | "learner_message", learner_message, deck_id, progress, card_results, recent_weaknesses}`.
  - If `timeout_s` expires with no submission: sets `S.coach_thinking = False` and returns:
    ```json
    {
      "status": "still_working",
      "deck_id": "...",
      "progress": {"current_card": 3, "total_cards": 7, "completed_cards": 2},
      "instruction": "The learner is still actively working through the deck in the browser. Call wait_for_learner() again immediately with NO chat output to keep waiting."
    }
    ```

### 4.3 MCP Tools (`mcp_server.py`)
Keep existing 4 v1 tools for backwards compatibility, and add 3 primary v2 tools:
1. **`push_deck_and_wait(lang, title, cards, coach_intro="", style_tag="mixed", quick_replies=None, timeout_s=40)`**
   - Posts deck to `/api/deck/push`, then immediately calls `/api/session/wait?timeout_s=40` and returns the result. (Single-call ergonomic loop for Claude!)
2. **`wait_for_learner(timeout_s=40)`**
   - Calls `/api/session/wait` (used whenever `push_deck_and_wait` returned `status == "still_working"`, or after `send_coach_message`).
3. **`send_coach_message(text, quick_replies=None, wait=True, timeout_s=40)`**
   - Posts a message straight into the browser's Coach Bar (e.g. answering a learner's question mid-deck without wiping out their deck) and optionally resumes waiting.

---

## 5. Three Built-In Demo Decks (`drills/demo_decks.json`)

Ship 3 polished, immediately playable demo decks (6–7 cards each) so the user can test-drive different pedagogical forms in `localhost:8787` right away:
1. **`pt-demo-padaria` (`pt-br`, `"Duolingo-Plus Mix"`):** Ordering *pão na chapa* & *café com leite* — mixes `teach` → `listen_pick` (*pão* vs *pau*) → `chunk_build` → `shadow` → `minimal_pair` (*vela* / *bela*) → `speak_from_cue` (waiter asks *"O que vai ser?"*, answer from memory).
2. **`cmn-demo-cafe` (`cmn`, `"Ear-First Mandarin"`):** Saying hello & ordering iced coffee (*你好，我要一杯冰咖啡*) — `teach` (with 3-3 sandhi note) → `listen_pick` (hearing *买* vs *卖* audio-only) → `chunk_build` (`我要 / 一杯 / 冰咖啡`) → `minimal_pair` (*西* vs *诗*) → `shadow` → `speak_from_cue`.
3. **`pt-demo-pimsleur` (`pt-br`, `"Pimsleur Audio-Recall"`):** 5-card pure ear + hidden-text speaking chain (`listen_pick` + chained `speak_from_cue` turns with `partner_line` audio) demonstrating how the exact same primitives create an eyes-free recall workout.

---

## 6. Updated `CLAUDE.md` & Verification (`scripts/verify_v2.py`)

1. **Update `CLAUDE.md`:**
   - Instruct Claude to drive sessions via `push_deck_and_wait` + `wait_for_learner` (silently looping on `status == "still_working"` with zero terminal chatter so the user never has to touch the terminal after typing `"start"`!).
   - Encourage **experimenting with form**: offer to switch styles (`Duolingo-mix`, `Pimsleur recall`, `Dialogue roleplay`, `Phonetic surgery`, or `custom_widget` experiments) based on the learner's in-browser feedback chips/messages.
2. **Automated Verification (`scripts/verify_v2.py`):**
   - Run `scripts/verify_pipeline.py` (confirm all 12 v1 gates still pass).
   - Validate all 3 demo decks in `drills/demo_decks.json` load with 0 OOVs.
   - Test pushing a 7-card deck containing all 7 card types (`teach`, `listen_pick`, `chunk_build`, `shadow`, `speak_from_cue`, `minimal_pair`, `custom_widget`) to `/api/deck/push`, verify `422` rejection on bad/OOV input, verify `still_working` response on short `timeout_s=0.3`, and verify immediate wakeup `<100ms` when `/api/session/respond` is posted.
