# Pronunciation Loop v3 — Focus Stage, Humane Feedback & "Start Here" Onboarding Spec

## 1. Goal & Diagnosis

v2 (`8d30852`) proved that composable deck primitives + an Opus MCP coach (`push_deck_and_wait`) create a genuinely compelling loop. Playing through Portuguese and Mandarin surfaced three concrete UX friction points:

1. **Screen clutter (v1 workbench colliding with v2 player):** Right now 7 UI surfaces compete simultaneously—a permanent 280px sidebar with leftover v1 `Phrases` and `Pairs` tabs (confusing now that phrases and pairs are card types inside Decks), a crowded top toolbar, two separate `Coach` boxes (`#coach` on stage + `#coachBar` fixed at bottom), a separate keyboard/history box, and raw linguistics telemetry (`expected /w o | s. i. .../`, greedy IPA tokens, PER, GOP, Hz) dumped on every single take.
2. **Day-0 onboarding & calibration friction:** New users have no guided 2-minute ramp into `Hold Space` + `D` (`Ref → You`), and Mandarin pitch calibration currently asks a beginner to read 25 unannotated Chinese characters aloud (`我们今天下午三点...`) just to measure their vocal cords' baseline Hz!
3. **Mandarin Tone 3 mismatch (TTS vs. textbook myth):** Microsoft neural TTS (`XiaoxiaoNeural` / `YunxiNeural`) pronounces isolated Tone 3 (`马`) as a modern conversational **low tone** (`[-2.6 → -0.4 st]`, zero initial fall), *not* an exaggerated YouTube-teacher `214` fall-and-rise. When the coach or UI describes Tone 3 as "falling-rising," beginners feel gaslit when the audio doesn't dip-and-rise.

v3 is a **subtractive focus & clarity pass**—no database/SRS complexity, no changes to core `engine/*` scoring math, and all existing `verify_pipeline.py` + `verify_v2.py` gates continue passing.

---

## 2. Subtractive Layout: Single Centered Stage (`web/index.html`, `web/*.js`)

### 2.1 Declutter Chrome Into a Calm, Focused Stage
Replace the permanent 2-column grid with a **single centered column (`max-width: 700px`)** with generous whitespace and clear visual hierarchy:

1. **Minimal Top Bar:**
   - **Left:**
     - `☰ Decks` button — opens a clean slide-over drawer (or modal/sheet, closed by default once a deck is open; `Esc` or backdrop click closes) containing:
       - **Coach Rounds** (pushed live decks)
       - **Built-in Decks** (`Start Here` + Demo Decks)
       - A collapsed `<details>` section at the bottom: **"Free Practice Sandbox (Phrases & Minimal Pairs)"** housing the v1 standalone `Phrases` and `Pairs` lists for ad-hoc testing without cluttering primary navigation.
     - Language switcher pill (`🇧🇷 Português` | `🇨🇳 中文`).
   - **Right:**
     - Compact live mic-level indicator.
     - `⚙` Audio & Settings popover button containing:
       - Reference Voice (`Female` | `Male`)
       - Reference Speed (`Normal 1.0×` | `Slow 0.75×`)
       - Voice Pitch Calibration status (`✓ 132 Hz` or `Calibrate voice…`)
       - Theme toggle (`Auto` | `Light` | `Dark`).
2. **Unified Deck Header (slim, integrated above the card):**
   - Single compact row: Deck title + subtle style tag + interactive step dots (`1 2 3 4 5 ✓`) + `3 / 6` counter. Remove the redundant progress bar + pill duplication (the step dots themselves show green/amber/current progress).
3. **Eliminate Duplicate & Extra Boxes on Stage:**
   - **Merge `#coach` card note INTO the card:** When a card has `coaching_note`, render it as a subtle callout strip inside the top of `#card` instead of a separate floating `#coach` panel above `#card`.
   - **Remove the standalone `#keys` / `#history` bottom panel:** Put keycap hints directly on the interactive buttons (`▶ Listen [R]`, `● Hold to Speak [Space]`, `⇄ Ref → You [D]`, `Next [Enter]`), and add a tiny `?` shortcut cheat-sheet popover in the top bar for power-user keys.
   - **Hide `#ipa` on prompt cards by default:** On `teach`, `shadow`, and `speak_from_cue` cards, show clean target text (with ruby pinyin on `cmn`) and English gloss—do **not** show `/k ɛ ɾ ʊ | ũ ŋ .../` monospace IPA on the prompt card unless the user opens the acoustic inspector.
4. **Streamlined Bottom Coach Bar (`#coachBar`):**
   - Keep the single unified bottom bar, tightened vertically (`~76px` collapsed):
     - Shows coach connection dot + latest coach message (allowing 2 lines with clean expand on click instead of 1-line ellipsis cutoff) + `"Coach is building next round…"` spinner when thinking.
     - Quick-reply chips appear cleanly when waiting for steering (or on the Round Summary screen), not permanently eating vertical height when empty.
     - Single compact input (`/` to focus, `Esc` to blur; preserve v2's `isTyping()` hotkey guard).

---

## 3. Humane Speaking Results: Progressive Disclosure (`web/core.js`, `web/deck.js`)

When a take finishes on `shadow` or `speak_from_cue`, render **two layers** instead of dumping raw acoustics all at once:

### 3.1 Layer 1 — Default Learner View (Always Visible)
1. **Top Action & Verdict Row:**
   - Clear score badge (`88 · Great` in green, `71 · Close` in amber, `54 · Try again` in red; threshold aligned with card `pass_score`).
   - Prominent **`⇄ Compare Ref → You [D]`** button and **`▶ Your take [P]`** button right next to the score so self-listening is effortless.
2. **Clean Word / Character Tiles (No Raw IPA Sub-Chips by Default):**
   - Render each word (`pt-br`) or character+pinyin (`cmn`) as a clean, clickable tile colored `ok` / `warn` / `err`.
   - For `cmn`, show a human-readable tone label underneath when graded: e.g., `Tone 2 ✓` or `Tone 4 → aim Low T3` (use friendly names: `T1 high`, `T2 rising`, `T3 low`, `T4 falling`, `neutral`).
3. **Single Plain-English Coaching Focus Box:**
   - Automatically select the **#1 highest-impact issue** from the take (worst `tone_eval` miss or lowest-GOP `err`/`warn` phone) and display **one clear, human-English tip** (using the `hint` string from `engine/variants.py` or a friendly tone cue—rewrite any leftover `"Expected [x], heard something closer to [y]"` generic message to reference the word cleanly).
   - If everything passed (`n_flagged == 0` and no tone misses): *"Clean take—hit D to compare rhythm with the speaker, or Enter to continue."*
   - Clicking any word/character tile updates the focus box to explain that specific word/character (and, for `cmn`, highlights that syllable's pitch contour).
4. **Contextual Pitch Mini-Plot (Mandarin Only by Default):**
   - Show the pitch curve overlay by default **only** on Mandarin takes when at least one tone was `miss` or `close` (so pitch curves feel purposeful rather than noisy on Portuguese!).

### 3.2 Layer 2 — Collapsible `"Inspect IPA & Acoustics ▾"` Toggle
- A subtle `<details>` / toggle button (`store.get("showAcoustics", false)` persisted across cards so power users who want it open keep it open):
  - Per-phone IPA GOP chips (`p.phone → p.best_alt`, `GOP -3.4`)
  - Full SVG pitch contour across all units (for both `pt-br` and `cmn`)
  - `expected /.../` vs `heard [...]` raw CTC recognition line
  - Secondary metrics (`segmental`, `tone %`, `PER`, `mean GOP`, `baseline Hz`).

---

## 4. `calibrate` Card Type & Friendly English Pitch Calibration

### 4.1 Fix Calibration Sentence (`web/core.js`)
Voice pitch calibration only measures the speaker's comfortable fundamental frequency ($F_0$ median & span in Hz)—it is **language-independent**! Asking a Day-0 Mandarin learner to read 25 unannotated Hanzi aloud defeats calibration.
- Default the calibration prompt (both in the `⚙` calibration modal and in the new `calibrate` deck card) to a natural, varied-intonation **English** sentence:
  > *"Hey, good morning! I'm grabbing a cup of coffee before we head out, do you want anything from the shop?"*
- Include a small toggle `"Read in Portuguese / Mandarin instead"` (with ruby pinyin shown for Mandarin!) for intermediate learners who prefer target-language calibration.

### 4.2 Add `"calibrate"` to `CARD_TYPES` (`deck.py`, `web/deck.js`)
```json
{
  "type": "calibrate",
  "title": "Quick 4-second voice check",
  "note": "Read the English line below in your normal speaking voice so tone & pitch grading calibrates to your vocal range."
}
```
- **Behavior:**
  - If `S.cal` is already set, shows `"✓ Voice calibrated (${Math.round(S.cal.baseline_hz)} Hz)"` with `Next → [Enter]` immediately ready (`nextState -> "go"`), plus a `"Recalibrate (Hold Space)"` button if they want to redo it.
  - If uncalibrated, holding `Space` (or clicking the record button) records the sentence (`>= 2.0s` voiced speech) and posts to `/api/calibrate`, stores `S.cal`, shows their detected Hz range, and unlocks `Next → [Enter]` (with `"Skip for now"` always available so nobody gets stuck without a mic).

---

## 5. Playable "Start Here (2 min)" Onboarding Decks (`drills/demo_decks.json`)

Instead of a UI tooltip tour, add **two 5-card `"Start Here"` decks** at the top of `drills/demo_decks.json` (one for `pt-br`, one for `cmn`), and **auto-open `<lang>-start-here` on first visit** (when no pushed coach deck exists and `store.get("onboarded." + lang)` is unset):

1. **`cmn-start-here` — `"Start Here: Mandarin Tones & Controls (2 min)"` (`style_tag: "onboarding"`):**
   - **Card 1 (`calibrate`):** 4-second English voice pitch check.
   - **Card 2 (`teach`):** *"Tones aren't musical singing—they're pitch shapes"* — introduces `妈 (mā)` (Tone 1: high & steady) and `骂 (mà)` (Tone 4: sharp drop, like an emphatic English *"No!"*), plus an explicit note demystifying Tone 3 (`好 hǎo`): **"Pro tip: Textbooks call Tone 3 'falling-rising', which makes beginners over-act it. In real Mandarin (and native audio here), Tone 3 is mostly a Low Tone—just drop comfortably into the bottom of your voice."**
   - **Card 3 (`listen_pick`):** Audio-only ear check between `妈` (mother — high steady T1) and `骂` (scold — sharp falling T4).
   - **Card 4 (`shadow`):** `你好！` (`Hello!`) with `coaching_note` explaining two things in one rep: (1) Two Low T3s in a row bounce the first one up (`nǐ hǎo → ní hǎo`), and (2) **"Hold Space to speak, then press D right after to hear Native → You back-to-back."**
   - **Card 5 (`speak_from_cue`):** Hidden-text recall: *"Greet someone in Mandarin ('Hello!')"* → `你好！` → leads into the Round Summary explaining how to launch `claude` (`start`) for live adaptive rounds or pick another deck from `☰ Decks`.

2. **`pt-start-here` — `"Start Here: Brazilian Ear & Controls (2 min)"` (`style_tag: "onboarding"`):**
   - **Card 1 (`calibrate`):** Optional 4s voice check.
   - **Card 2 (`teach`):** Two signature Brazilian habits: `Bom dia!` (`d` before `i` sounds like English `j` — *"bom djia"*) and `pão` (`-ão` hums through your nose during the vowel; don't close into a Spanish/English `n`).
   - **Card 3 (`listen_pick`):** Audio-only ear check: `pão` (bread — nasal) vs `pau` (stick — oral).
   - **Card 4 (`shadow`):** `Bom dia, tudo bem?` — teaches `Hold Space` + pressing **`D` (`Ref → You`)** to compare rhythm and vowel quality.
   - **Card 5 (`speak_from_cue`):** Partner says *"Bom dia!"*; greet them back and ask *"how's it going?"* (`Bom dia, tudo bem?`) from memory.

---

## 6. Honest Tone 3 Guidance in `CLAUDE.md`

Update `CLAUDE.md` §5 & §6 with two explicit Mandarin coaching rules:
1. **Never teach Tone 3 to beginners as "falling-rising":** Teach Tone 3 as the **Low Tone** (drop into the low/creaky bottom of your speaking range; it only rebounds slightly at the very end when isolated or emphasized). Warn the learner that YouTube teachers exaggerate `214`, whereas real speech and our native reference TTS stay low.
2. **Avoid isolated 1-character Tone 3 TTS teaching rows when introducing tones:** Neural TTS clips bare 1-character Tone 3 words (`马`). When introducing the 4 tones in a `teach` card, either pair T1 vs T4 (`妈` / `骂`) first or use natural 2-syllable words (`妈妈`, `麻烦`, `马上`, `骂人`) where neural TTS prosody is full and unmistakable.

---

## 7. Verification (`scripts/verify_v3.py` + Existing Suites)

1. `scripts/verify_pipeline.py` (12/12 v1 gates) and `scripts/verify_v2.py` continue passing without regression.
2. Add/extend checks in `scripts/verify_v2.py` (or `scripts/verify_v3.py`):
   - Validate `calibrate` card type in `deck.validate()`.
   - Confirm `drills/demo_decks.json` now contains all 5 built-in decks (`pt-start-here`, `cmn-start-here` + the 3 v2 demo decks) with 0 OOVs and 0 `WEAK_PAIRS` warnings.
   - Smoke-check `GET /` serves the updated single-stage layout and all JS assets load cleanly.

---

## 8. Coach-Loop Fixes From the v2 Play-Test (implemented first, own commit)

Feedback from the session that drove the first live rounds, checked against the code, the saved takes and native audio:

1. **Finishing a deck always reaches the coach.** Reaching the round summary starts a server-side timer (`SUMMARY_GRACE_S` = 15 s): if no chip / Continue arrives, the deck is reported as `deck_completed` with `learner_message: "continue"` and `events[].auto: true`. Works with the tab closed. A chip tapped before the coach picks the report up rides along with it; a later chip arrives as a `learner_message`; *Play again* cancels the timer.
2. **Shaky tones are visible.** The engine already graded `match | close | miss`; `close` (accepted, contour leaning to another tone) now reaches the coach as `tone_shaky`, and every syllable carries the native reference's tone (`native_ok`). Tolerance is *not* tightened: native audio itself lands in `close` (你 in 你好, isolated 好). A sandhi miss (你好 / 很好 said low) is labelled "stayed low", not "heard T4".
3. **`focus` on `shadow` / `speak_from_cue`.** A word (pt-br) or character(s) (cmn) that must be right for the card to pass: no `err` phone, no tone `miss`. Checked against native audio (both voices) at push: if native fails it (e.g. *não* on the female voice), the push warns and the card falls back to score-only. Play-test case: “Quero um pão com manteiga” scored 95 with a denasalized *pão*; native “pau” read against it scores 96 and now fails the focus.
4. **Live status in `still_working`:** `live.on_card` + `live.since_last_check` (score, flags, tone misses, focus per card touched) and `idle_s`.
5. **Progress never goes backwards.** Cause: *Next* fired “complete (card i)” and “view (card i+1)” concurrently and both moved `current`. Now only `view` / `summary` / `reset` move it, the browser sends card events strictly in order, and navigation waits for a take that is still being scored (it was being credited to the next card).
6. **Idle rule:** after `IDLE_NUDGE_S` (300 s) without learner activity, the `still_working` instruction tells the coach to send one nudge and stop polling; the Coach Bar shows “Coach paused · say ‘resume’ in the terminal” and queues messages.

Also: **Ctrl+C shuts down cleanly** (SSE streams and long-polls end at once, the waiting coach gets `server_stopped`, background tasks are cancelled, exit in ~0.3 s instead of 2 s + two tracebacks). Gates: `scripts/verify_v3.py` §2–6.
