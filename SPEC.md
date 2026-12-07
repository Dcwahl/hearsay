# Pronunciation Loop Spike — Technical Spec

## 1. Purpose & Scope

Build a fast, local-first prototype to validate **real-time pronunciation and speaking grading** for **Mandarin Chinese (`cmn`)** and **Brazilian Portuguese (`pt-br`)** at ~$0 marginal cost.

This builds directly on the findings from `../lang-learning-experiments` (which proved CTC phoneme recognition + substitution Goodness-of-Pronunciation via `facebook/wav2vec2-xlsr-53-espeak-cv-ft` separates native, mild, and strong accents on batch Spanish WAVs), while solving the three things that offline script couldn't do:

1. **Interactive sub-second feedback loop** (resident model server + browser hold-Space-to-record + native reference TTS).
2. **Pitch / Tone ($F_0$) scoring & visual overlay** (essential for Mandarin tones, which segmental `wav2vec2` ignores, and helpful for Portuguese stress/prosody).
3. **Blind Minimal-Pair discrimination** (testing whether you can make an unprimed acoustic scorer distinguish *pão* vs. *pau* or *mǎi* vs. *mài* with zero sentence context).
4. **Thin MCP bridge** so a $20/mo LLM client (Claude Code, Claude Desktop, `agy`) can optionally inspect attempts and drive adaptive articulatory coaching without paying per-token API bills or adding LLM latency into the core record→score loop.

### Explicit Non-Goals (Out of Scope for v0)
- Spaced repetition (FSRS), user accounts, streaks, full curriculum, or grammar lessons.
- Cloud speech APIs or paid TTS APIs. Everything runs locally (plus free `edge-tts` cached on disk).
- Multi-turn open-ended conversation grading (focus strictly on **Target Phrase Shadowing** and **Blind Minimal Pairs**).

---

## 2. Key Architectural Decisions & Guardrails

### 2.1 Keep the ML Server Resident; Keep MCP Thin
- Cold-loading `torch` + `transformers` (`wav2vec2-xlsr-53-espeak-cv-ft`, ~1.2 GB) takes ~5–7 seconds. **Never load the model per CLI/MCP call.**
- Run a single persistent Python HTTP server (`server.py` on `http://127.0.0.1:8787`, FastAPI/uvicorn or stdlib `ThreadingHTTPServer`) that loads the acoustic model once at startup on CPU (`torch.set_num_threads` tuned cleanly; short 2–4s clips run in ~150–250ms on CPU and avoid any MPS/CTC issues).
- `mcp_server.py` is a **stateless stdio MCP wrapper** (~120 LOC) that calls `http://127.0.0.1:8787/api/...` over HTTP. This guarantees:
  1. You can test the full pronunciation UI standalone in a browser with `<250ms` turnaround and zero LLM wait.
  2. When Claude/Gemini attaches via MCP, it shares the exact same live browser state and warm model.

### 2.2 Reuse Existing Machine Assets Where Practical
- Homebrew `espeak-ng` dylib is installed at `/opt/homebrew/lib/libespeak-ng.dylib` (set `PHONEMIZER_ESPEAK_LIBRARY` default if unset, matching `../lang-learning-experiments/analysis/score.py`).
- Reference `../lang-learning-experiments/analysis/score.py` and `variants.py` for the proven CTC substitution-GOP math, **do not modify files inside `../lang-learning-experiments`**. Create a clean `.venv` (or `uv` project) inside `pronunciation-loop/`.

### 2.3 Critical Linguistic & Model Pitfalls to Handle Up Front
1. **Out-of-Vocabulary `espeak` Tokens Will Crash Naive Lookup:**
   In `../lang-learning-experiments/analysis/score.py`, `[scorer.vocab[p] for p in ref]` assumes every `espeak-ng` token exists in `wav2vec2-xlsr-53-espeak-cv-ft`'s 392-token vocab. For `pt-br` and `cmn`, `espeak-ng` can emit stress/tone suffixes, length marks (`ː`), tie bars, or composite nasal symbols not present verbatim in `scorer.vocab`.
   - **Requirement:** Build `vocab_map.py` + a startup self-check across all seed prompts. Canonicalize/decompose any OOV `espeak` phone to valid `scorer.vocab` tokens before CTC scoring, and strip tone numbers for segmental CTC scoring.
2. **Mandarin Phonemes & Tone Sandhi (`pypinyin` > `espeak` for Tones):**
   - Segmental `wav2vec2-xlsr-53-espeak-cv-ft` has **no reliable tone awareness**.
   - Use **`pypinyin`** (`Style.TONE3`, with `neutral_tone_with_five=True`) as the ground-truth syllable + surface-tone sequence for Mandarin—importantly, enable `pypinyin`'s built-in **tone sandhi** (e.g., `你好 nǐ hǎo` surfaces as `ni2 hao3`, NOT `ni3 hao3`; `不 bù` before Tone 4 becomes `bu2`; `一 yī` sandhi). Penalizing a learner for speaking correct Mandarin sandhi would make the tool unusable!
   - Map each Mandarin pinyin initial + final to the exact IPA tokens present in `wav2vec2-xlsr-53-espeak-cv-ft` (verified via startup script against `scorer.vocab`).
3. **Speaker-Independent Pitch Normalization:**
   - Never compare raw Hz between reference TTS (e.g., 220 Hz female voice) and user mic (e.g., 115 Hz male voice).
   - Convert voiced $F_0$ to **semitones relative to utterance/speaker median** (`st = 12 * log2(f0 / median_f0)`), with optional rolling speaker pitch-range tracking (`p10`–`p90` across valid takes in the session) so Tone 1 (high level) and Tone 3 (low) stay calibrated even on single-syllable words where utterance median alone collapses flat tones!
   - **Single-syllable trap:** If a user says a single Tone 1 syllable (`mā`), `f0 / utterance_median` is `0` semitones—identical to a flat mid/low tone! Solve this with a **5-second voice calibration step** on first launch (user reads one neutral English/target sentence to establish their comfortable `baseline_median_hz` and `pitch_span_st`), falling back to utterance median only if uncalibrated.

---

## 3. Directory & File Layout

```text
pronunciation-loop/
├── SPEC.md
├── pyproject.toml              # Dependencies: torch, transformers, phonemizer, scipy, numpy,
│                               # praat-parselmouth, pypinyin, edge-tts, fastapi, uvicorn, mcp
├── engine/
│   ├── __init__.py
│   ├── acoustic.py             # Resident wav2vec2 CTC scorer, Viterbi alignment, substitution GOP
│   ├── vocab_map.py            # Safe mapping from pt-br espeak & cmn pinyin -> model IPA vocab
│   ├── variants.py             # Dialect rulesets: BrazilianPortuguese, MandarinStandard
│   ├── pitch.py                # parselmouth F0 extraction, semitone norm, DTW & Mandarin tone scorer
│   ├── tts.py                  # edge-tts generator + local 16kHz mono WAV disk cache + F0 cache
│   └── minimal_pair.py         # Blind minimal-pair log-likelihood discriminator (Engine C)
├── drills/
│   ├── pt_br_core.json         # Shadowing phrases + minimal pairs targeting nasal vowels, open/closed e/o, r/rr, lh/nh, ti/di
│   └── cmn_core.json           # Shadowing phrases + minimal pairs targeting Tone pairs, sandhi, retroflex zh/ch/sh/r vs j/q/x vs z/c/s, ü
├── web/
│   └── index.html              # Single-file zero-build UI (WebAudio 16kHz WAV capture, Hold-Space PTT, SVG pitch + phoneme diff)
├── cache/                      # Gitignored: cached reference TTS WAVs + precomputed reference scores/F0
├── recordings/                 # Gitignored: saved user takes + JSON score logs for inspection
├── server.py                   # Persistent HTTP + WebSocket/SSE server on 127.0.0.1:8787
├── mcp_server.py               # Thin stdio MCP server wrapping http://127.0.0.1:8787/api/*
└── scripts/
    └── verify_pipeline.py      # Automated sanity test: synthesizes TTS for both languages, scores TTS as "native", checks 0 OOVs
```

---

## 4. Detailed Scoring Pipeline (`engine/`)

### 4.1 Reference Audio (`engine/tts.py`)
- Voices:
  - `pt-br`: `pt-BR-AntonioNeural` (male) and `pt-BR-FranciscaNeural` (female), selectable in UI, plus slow speed (`-25%`) option.
  - `cmn`: `zh-CN-YunxiNeural` (male) and `zh-CN-XiaoxiaoNeural` (female), plus slow speed (`-25%`).
- `edge-tts` outputs MP3/WebM; decode to **16 kHz, 16-bit mono PCM `.wav`** (via `ffmpeg` or `miniaudio`/`soundfile`—check `which ffmpeg` or include `miniaudio` in `pyproject.toml` so there's zero external binary fragility).
- Precompute and cache the reference audio's **Viterbi syllable/word spans** and **normalized $F_0$ curve** alongside the WAV in `cache/`.

### 4.2 Engine A: Segmental GOP + CTC Viterbi Alignment (`engine/acoustic.py`)
Given `16kHz` float32 audio (trimmed of leading/trailing silence > 250ms so silence doesn't skew visuals, keeping 100ms padding):
1. **Forward pass:** `logp = model(audio).logits[0].log_softmax(-1)` of shape `(T, V)` (`20ms` per frame).
2. **Free phoneme recognition:** Greedy CTC decode `hyp` for diagnostic display (`"what raw IPA the model heard"`).
3. **Substitution GOP:** Same vectorized CTC loss batching as `../lang-learning-experiments/analysis/score.py`:
   - `gop_i = good_ll - max(good_ll, best_unacceptable_alt_ll)`
   - Flag phone `i` as:
     - `ok` (`gop >= -1.0`)
     - `warn` (`-2.5 <= gop < -1.0`)
     - `err` (`gop < -2.5`), reporting `best_alt` (e.g., `ɐ̃ → a`, `ɕ → ʃ`, `ɾ → ɹ`) and a short human-readable hint key.
   - *Note:* Always move `logp` to CPU before calling `F.ctc_loss` (PyTorch MPS does not reliably implement `ctc_loss` for all shapes, and CPU `ctc_loss` for `L < 50` takes `<8ms`).
4. **CTC Viterbi Forced Alignment:**
   - Run standard CTC Viterbi trellis over `(T, 2*L + 1)` (blanks interleaved with expected phone tokens) to obtain `[start_frame, end_frame]` (`* 20ms`) for every expected phoneme, and roll up to **per-word** (PT-BR) or **per-syllable** (Mandarin) `[start_ms, end_ms]` spans, plus specifically the **voiced rime span** (vowel + nasal coda) of each Mandarin syllable for Engine B.

### 4.3 Dialect Rulesets (`engine/variants.py`)
- **`BrazilianPortuguese` (`pt-br`)**:
  - *Acceptable (0 penalty):*
    - Dental palatalization before `[i, ɪ, j]`: `t ↔ tʃ`, `d ↔ dʒ` (e.g. *bom dia*, *noite*).
    - Post-stressed / word-final vowel raising: `e ↔ i`, `o ↔ u`.
    - Coda `l` vocalization: `l ↔ w` / `ʊ` (e.g. *Brasil*, *alto*).
    - Strong-R allophones: `{ʁ, x, h, χ, ħ}` interchangeable in initial / `rr` / coda positions.
    - Coda `s` palatalization (Carioca/regional): `s ↔ ʃ`, `z ↔ ʒ` in syllable coda.
  - *Strictly graded (NOT acceptable):*
    - Dropping nasalization on nasal vowels/diphthongs (`ɐ̃ → a/ɐ`, `ẽ → e/ɛ`, `õ → o/ɔ`, `ɐ̃w̃ → aw`).
    - English retroflex `ɹ` for Portuguese tap `ɾ` (*caro*, *prato*).
    - Swapping stressed open vs. closed mid vowels (`ɛ ↔ e`, `ɔ ↔ o`, e.g., *avó* vs *avô*).
    - Hard `[l]` + `[h]` or English `[l]` instead of palatal `ʎ` (*filho*) and `ɲ` (*vinho*).
- **`MandarinStandard` (`cmn`)**:
  - *Acceptable:*
    - `ə` / `ɤ` / `e` allophony in finals depending on `wav2vec2` IPA representation.
    - Optional兒化 (`ɚ`) variants if present, unreleased stops/neutral-tone vowel reduction on Tone 5 syllables.
  - *Strictly graded:*
    - Retroflex `{ʈʂ, ʈʂʰ, ʂ, ʐ}` vs. alveolo-palatal `{tɕ, tɕʰ, ɕ}` vs. alveolar `{ts, tsʰ, s}` vs. English `{tʃ, dʒ, ʃ, ɹ}`.
    - Aspiration contrasts (`p` vs `pʰ`, `t` vs `tʰ`, `k` vs `kʰ`, `ts` vs `tsʰ`, `tɕ` vs `tɕʰ`, `ʈʂ` vs `ʈʂʰ`).
    - Front rounded `y` (`ü` in *nǚ*, *qù*) vs unrounded `i` or back `u`.

### 4.4 Engine B: Pitch Contour ($F_0$) & Tone Scorer (`engine/pitch.py`)
1. Extract $F_0$ with `parselmouth`:
   - `pitch = snd.to_pitch_ac(time_step=0.01, pitch_floor=75.0, pitch_ceiling=500.0)`
   - Smooth 1-frame octave-jump artifacts and interpolate across tiny `<30ms` unvoiced micro-gaps inside a rime.
2. Convert voiced Hz values to semitones relative to `speaker_baseline_hz` (from calibration, or utterance median fallback).
3. **For Mandarin (`cmn`):**
   For each syllable `k` with expected surface tone `T_k ∈ {1, 2, 3, 4, 5}` (post-sandhi from `pypinyin`) and CTC rime window `[rime_start_ms, rime_end_ms]`:
   - Trim the first `15%` of the rime window to remove consonant-onset $F_0$ perturbation.
   - Sample `M = 15` evenly spaced time points across the voiced rime (if `<40ms` voiced frames exist, mark tone `"unvoiced/too_short"`).
   - Compute features: `mean_st` (height relative to baseline), `slope_st` (end minus start), `min_pos` (normalized position `[0..1]` of minimum $F_0$ for dipping Tone 3).
   - Compare via Dynamic Time Warping (DTW) against both:
     1. The reference TTS syllable's normalized $F_0$ slice (`ref_dtw_dist`), and
     2. Canonical speaker-relative Mandarin tone prototypes:
        - **Tone 1 (55):** high level (`+2.5` to `+5.0 st`, `|slope| < 1.8 st`)
        - **Tone 2 (35):** mid-rising (`slope > +2.0 st`, rises in second half)
        - **Tone 3 (21 / 214):** **Important linguistic rule!** In connected speech (non-final position before T1/T2/T4), Mandarin Tone 3 is **half-third (low falling/level `21`)**, NOT full dipping `214`! Only expect the rising tail in isolation or prepausal/final position—and even in final position, a low creaky/low-level realization (`mean_st < -1.5 st`) is completely native! Never penalize a native half-third tone for not rising at the end!
        - **Tone 4 (51):** sharp falling (`slope < -2.5 st`, starts above `0 st`).
        - **Tone 5 (neutral):** unstressed/short; accept unless overly lengthened/stressed.
   - Output `detected_tone`, `tone_ok: bool`, `tone_score: 0..100`, plus resampled `ref_curve` and `user_curve` arrays for SVG plotting.
4. **For Brazilian Portuguese (`pt-br`):**
   - Return full-utterance + per-word aligned `ref_curve` and `user_curve` so the user can visually compare melody/stress placement, without enforcing lexical tone rules.

### 4.5 Engine C: Blind Minimal-Pair Mode (`engine/minimal_pair.py`)
Input: user audio + pair `{target_a, target_b, intended: "a" | "b"}` (single word or 2-syllable compound).
1. Score audio against `target_a` and `target_b`:
   - `seg_ll(X)`: length-normalized CTC sequence log-likelihood (`-ctc_loss`) for `X`'s phoneme sequence.
   - `tone_ll(X)` (Mandarin only): negative DTW/prototype distance for `X`'s surface tones.
   - Combined score `S(X) = seg_ll(X) + w_tone * tone_ll(X)`.
2. Margin `margin = S(intended) - S(foil)` and confidence `conf = sigmoid(margin)`.
3. Verdict:
   - `margin >= 1.2`: **Pass (Clear contrast)** — machine unambiguously heard `intended`.
   - `0.0 <= margin < 1.2`: **Ambiguous** — leaned right, but too close for a native listener without context.
   - `margin < 0.0`: **Confused** — machine heard `foil` instead of `intended`!

---

## 5. Browser UI (`web/index.html`)

Clean, responsive, keyboard-first single-page interface (no build step, vanilla JS + SVG/Canvas):

1. **Top Bar:**
   - Language switcher (`🇧🇷 Português (BR)` | `🇨🇳 中文 (Mandarin)`)
   - Mode switcher (`Shadowing Phrases` | `Blind Minimal Pairs`)
   - Voice & Speed toggle (`Normal 1.0x` | `Slow 0.75x`, Male/Female reference)
   - Quick `Calibrate Pitch (5s)` button (stores `baseline_hz` in `localStorage` + server state)
2. **Prompt Card:**
   - **Shadowing mode:** Target text, Pinyin (for Mandarin) + expected IPA, English gloss, `R` key to play reference TTS, **`Hold Space` to record** (releasing Space immediately posts `16kHz` WAV to `/api/score`), `P` key to replay your own take, `D` key to play `Reference → Your Take` back-to-back (the single highest-leverage self-correction loop!).
   - **Minimal-Pair mode:** Shows both words side by side (e.g., **买 mǎi (buy)** vs **卖 mài (sell)**, or **avô (grandpa)** vs **avó (grandma)**), highlights which one you must try to make the machine hear (or "Random Target" streak mode!), and reveals a tug-of-war confidence meter after you release Space.
3. **Diagnostic Diff View (updates `<250ms` after releasing Space):**
   - **Word / Syllable chips** color-coded (`green` / `amber` / `red`) with per-phoneme breakdown underneath (`expected → heard`, GOP badge, and plain-English articulatory tip on hover/click, e.g., *"Expected palatal [ɕ] (tongue tip behind lower teeth); heard retroflex/English [ʃ]"*).
   - **SVG Pitch Overlay:** Side-by-side / overlaid syllable boxes showing dashed reference $F_0$ curve (in semitones) vs. solid user $F_0$ curve, with Mandarin tone badges (`T2 expected · T3 heard`) per syllable.

---

## 6. HTTP API & Thin MCP Interface

### 6.1 Local HTTP Endpoints (`server.py` on `127.0.0.1:8787`)
- `GET /` → serves `web/index.html`
- `GET /api/drills?lang=cmn|pt-br` → returns drill list (phrases + minimal pairs)
- `POST /api/tts` `{lang, text, voice, slow}` → returns `{audio_url, duration_ms, syllables_or_words, ref_f0}`
- `POST /api/calibrate` (multipart/raw WAV) → returns `{baseline_hz, p10_hz, p90_hz}`
- `POST /api/score` (WAV + query/json `{lang, text, baseline_hz}`) → runs Engine A + Engine B, saves take + JSON under `recordings/latest/`, broadcasts event to UI SSE stream, returns full structured JSON diagnostic.
- `POST /api/score-pair` (WAV + `{lang, text_a, text_b, intended, baseline_hz}`) → runs Engine C, saves to `recordings/latest/`, returns margin + phoneme/tone diff between `A` and `B`.
- `GET /api/session/latest` → returns last `N` scored attempts (for MCP inspection).
- `POST /api/session/push-drill` `{lang, mode, prompt}` → dynamically injects a custom phrase or minimal pair into the open browser UI via Server-Sent Events (`/api/events`)!

### 6.2 Thin MCP Tools (`mcp_server.py`)
Expose 4 concise MCP tools so Claude Code / Claude Desktop / `agy` can act as the live pronunciation coach (Loop #4) whenever connected:
1. `get_recent_attempts(limit: int = 5)` → Returns compact JSON of the user's recent takes, flagged phonemes (`p -> best_alt`, GOP), and Mandarin tone misses.
2. `get_phoneme_weaknesses()` → Aggregates rolling error rates across session takes by phoneme & tone pair.
3. `push_shadowing_drill(lang: str, text: str, gloss: str, coaching_note: str)` → Pushes a targeted custom sentence + coaching banner live to the browser UI and pre-warms its reference TTS.
4. `push_minimal_pair(lang: str, word_a: str, gloss_a: str, word_b: str, gloss_b: str, target: str, coaching_note: str)` → Pushes a custom blind minimal-pair challenge straight to the browser UI.

---

## 7. Seed Drill Sets (`drills/`)

Populate `drills/pt_br_core.json` and `drills/cmn_core.json` with **8 shadowing phrases + 8 high-value minimal pairs each**, specifically chosen to test English-speaker failure modes:
- **Portuguese (`pt-br`):**
  - Minimal pairs: *pão / pau* (nasal diphthong), *mão / mau*, *avô / avó* (closed vs open `o`), *sede [ê] / sede [é]*, *caro / carro* (`ɾ` vs `ʁ`), *filho / filo* (`ʎ` vs `l`), *manha / mana* (`ɲ` vs `n`), *tia / dia*.
  - Phrases covering connected palatalization, nasal vowels, and tap/trill contrasts.
- **Mandarin (`cmn`):**
  - Minimal pairs: *mā / mǎ*, *mǎi (买) / mài (卖)* (T3 vs T4), *má (麻) / mǎ (马)* (T2 vs T3), *xī (西) / shī (诗)* (`ɕ` vs `ʂ`), *qù (去) / chù (处)* (`tɕʰ` + `y` vs `ʈʂʰ` + `u`), *zǎo (早) / zhǎo (找)* (`ts` vs `ʈʂ`), *nǚ (女) / nǔ (努)* (`y` vs `u`), *bāng (帮) / bān (班)* (`ŋ` vs `n`).
  - Phrases including **3-3 tone sandhi** (*你好 nǐ hǎo*, *我想买水 wǒ xiǎng mǎi shuǐ*) and **`不`/`一` sandhi** (*不是 bú shì*, *一个 yí gè*).

---

## 8. Implementation & Verification Checklist

1. **Environment Setup:** Create `.venv`, install dependencies, verify `/opt/homebrew/lib/libespeak-ng.dylib` loads cleanly.
2. **Automated Pipeline Self-Test (`scripts/verify_pipeline.py`):**
   - Assert **zero OOV phoneme crashes** across every prompt and minimal pair in `pt_br_core.json` and `cmn_core.json`.
   - Synthesize native `edge-tts` reference WAVs for 4 `pt-br` and 4 `cmn` items and feed them through `POST /api/score` as synthetic "native takes":
     - Verify `pt-br` native TTS achieves `PER <= 0.15` and `mean_gop >= -0.6` (tune `variants.py` / `vocab_map.py` if any `espeak` ↔ `wav2vec2` symbol mismatch causes false flags on native TTS!).
     - Verify `cmn` native TTS achieves `>= 85%` tone accuracy (including a `3+3` sandhi phrase like `你好`) and `PER <= 0.20`.
   - Feed mismatched minimal-pair TTS (e.g., feed `卖 mài` TTS when `买 mǎi` is intended, and `pau` TTS when `pão` is intended) into `/api/score-pair` and assert Engine C flags **Confused (`margin < 0`)**, while matching TTS passes (`margin > 1.0`).
3. **Latency Check:** Measure warm `/api/score` latency on a 3-second WAV and confirm `< 400ms` end-to-end.
4. **README / Launch Command:** Document a one-liner (`./run.sh` or `.venv/bin/python server.py`) plus the `mcp_config.json` / `.mcp.json` snippet for connecting Claude Code or `agy`.
