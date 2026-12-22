# Hearsay: Product Charter

> **Turn the AI subscription you already pay for into a private language tutor with real ears, a voice, and a whiteboard—running locally on your laptop.**

## 1. Why We're Building This

- **Personal & open-source first.** Built so we can actually learn languages (Mandarin and Brazilian Portuguese) with tools we enjoy opening—not to chase growth metrics, streaks, or upsells.
- **Why not Duolingo / HelloChinese?** Rigid canned paths, endless gamification and upsell screens, another monthly subscription, and no real adaptability to what you actually want to say.
- **Why not raw ChatGPT / Claude Voice Mode?** Standard voice mode runs speech-to-text first, which autocorrects bad pronunciation into clean text (telling you *"Great job!"* even when your Mandarin tones were wrong), forgets what vocabulary you know, and traps learning inside a scrolling wall of chat text.
- **Our edge:** Combine your existing flat-rate coding agent (Claude Code, Gemini CLI, Codex, etc. over MCP) with a fast, deterministic local acoustic engine (phoneme + tone grading, local TTS) and a clean interactive browser Stage—at `$0` marginal API cost.

### Where this is going: any language

Hearsay is a **general framework**, not a Mandarin and Portuguese app. You plug in whatever LLM subscription you have, Hearsay downloads the right voice and speech models for the language you pick, a short onboarding runs, and your LLM teaches from there. Mandarin and Brazilian Portuguese are the case studies, chosen because we want to learn them.

We're not there yet, and we aren't building the language picker now. Until then, when adding a feature, keep language-specific rules out of shared code where that's cheap.

## 2. Audience

- **AI-native, laptop-using self-learners** who already pay for an LLM subscription, don't mind running a local command, and want to *speak and understand* a real language rather than farm streak flames.
- **Phase 1 anchor:** **True beginner Mandarin (`cmn`)**, designed so the same architecture naturally scales up to intermediate conversation (e.g., Brazilian Portuguese, Spanish) without changing the underlying model.

## 3. Canonical Vocabulary

Every file, tool name, and UI label should stick to these five nouns:

| Term | Meaning |
| :--- | :--- |
| **Stage** | The main browser canvas where the learner focuses on one thing at a time. No multi-tab test benches. |
| **Tutor** | The LLM driving the session over MCP—deciding what to teach, explaining mistakes in plain English, and adapting on the fly. |
| **Card** | An interactive UI primitive placed on the Stage by the Tutor (e.g., teach a chunk, listen & pick, build a phrase, speak & grade, input/onboard, or free conversation turn). |
| **Lexicon** | The learner's personal, automatically updated knowledge store (every word/chunk practiced, spoken/listening pass history, due schedule, and recurring sound weak spots). |
| **Spine** | An optional, unlocked reference list of starter vocabulary & phrases grouped into practical clusters (e.g., ~120–150 Survival / HSK-1 Mandarin items shipped in `spines/cmn_starter.json`, or custom LLM-generated topic lists). A menu for forward momentum, never locked Duolingo rails. |

## 4. Learning Principles (Phase 1: Beginner Mandarin)

1. **Both structured reps and free-form interaction belong on the same Stage.** Beginners need fast, structured reps; intermediate learners lean toward conversation. Both are just different **Cards** and **Skills** driven by the same **Tutor**.
2. **Language-agnostic Card data (`{ text, reading?, gloss? }`).** Cards render a phonetic reading line (Pinyin, Furigana) when present and omit it cleanly for Latin-script languages like Portuguese or Spanish. Per-syllable tone feedback applies to tonal languages; non-tonal languages use the exact same Speak Card at word level.
3. **Chunks & frames over isolated flashcards.** Teach reusable 2–5 word frames (`我叫…`, `我要一杯…`) rather than isolated words—better for memory, tone sandhi, and acoustic scoring accuracy.
4. **Tone pairs over single tones.** Drill 2-syllable tone combinations rather than isolated single characters.
5. **Spaced active retrieval.** The harness automatically updates the **Lexicon** after every graded Card and hands the Tutor a compact `get_learner_state` briefing (~200 tokens) so review happens automatically without the LLM having to remember.
6. **Constrained `i+1` micro-conversations (Phase 2).** Once local STT is wired in alongside the Lexicon, the Tutor can run short, unscripted roleplays using mostly known words plus 1–2 new ones.

## 5. Out of Scope (Anti-Goals)

- **No mobile / phone support** for now (laptop-first; macOS primary, Linux next).
- **No hosted backend, accounts, auth, or API-key billing.** Strictly local models + BYO coding agent.
- **No gamification theater.** Zero streaks, hearts, gems, XP bars, or upsell modals.
- **No locked 200-lesson curriculum tree.** Lightweight **Skills** (`onboard`, `daily-loop`, `tone-clinic`, `roleplay`) + an optional **Spine** replace rigid lesson trees.
- **No developer telemetry in default UI.** Never show inference latency (`138ms`), raw `Hz`, `skill://` paths, or raw IPA dumps by default—all acoustics/IPA details stay behind an explicit *Inspect* drawer or Dev Mode toggle.
- **Never put an LLM in the per-utterance scoring hot path.** Recording → acoustic feedback stays local and instant (`<200ms`).

## 6. Phase 1 Roadmap

1. **Visual Direction & Component Sheet (Now):** Pick a distinct, pleasant Light + Dark visual identity on real Mandarin Cards *before* rewriting the web UI.
2. **Clean Stage & Pruned Primitives:** Strip legacy test-bench tabs (`Practice`, `Phrases`, `History`, `Keys`), rebuild the frontend around one clean Stage + minimal Tutor bar, and keep only the Card primitives that earn their keep.
3. **Learner State (`Lexicon` + `cmn_starter` Spine):** Auto-log every completed Card locally, expose `get_learner_state` to the Tutor over MCP, and track simple due/shaky/solid status.
4. **First Real Skills (`onboard` + `daily-loop`):** Wire up the bespoke onboarding flow (e.g., `"What's your name?" → 迭戈 → first graded greeting`) and a repeatable 10-minute Mandarin daily session that blends due Lexicon reviews with fresh Spine clusters.
