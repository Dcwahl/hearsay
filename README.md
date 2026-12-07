# Pronunciation Loop

Local, ~$0 real-time pronunciation + tone grading for **Mandarin (`cmn`)** and **Brazilian
Portuguese (`pt-br`)**. Hold Space, say the phrase, get a phone-by-phone diff, Mandarin tone
grades and a pitch overlay ~100–200 ms after you let go. v2 adds **lesson decks** (7 card
types: teach, listen-and-pick, chunk building, shadowing, speaking from memory, blind minimal
pairs, sandboxed custom widgets) and an in-browser **Coach Bar**: an LLM coach attached over MCP
builds each round from your results and you never leave the browser. See `SPEC.md` / `SPEC_V2.md`.

## Run

```bash
./run.sh                      # = .venv/bin/python server.py  (creates .venv via uv on first run)
open http://127.0.0.1:8787
```

First start downloads `facebook/wav2vec2-xlsr-53-espeak-cv-ft` (~1.2 GB). Needs Homebrew
`espeak-ng` (`/opt/homebrew/lib/libespeak-ng.dylib`) and network access for reference audio
(free `edge-tts`, cached in `cache/` after the first fetch).

In the browser: **Calibrate pitch (5s)** once (sets your baseline so tones are judged relative
to *your* voice). The sidebar has three modes:

* **Decks** — coach decks (live, `LIVE` badge) and 3 built-in demo decks that work without any LLM:
  *Padaria Morning* (pt-br, mixed), *Café Counter* (cmn, ear-first), *Meeting Someone* (pt-br,
  Pimsleur-style recall). Each card shows its own keys; `Enter` advances, `←` goes back, the pills
  jump anywhere, and a round summary ends each deck.
* **Phrases** / **Pairs** — the v1 drill lists: **R** reference · **hold Space** record ·
  **P** your take · **D** reference → you · **←/→** next · **T** random target (pairs).

**/** focuses the Coach Bar; while you type there no hotkey fires, **Esc** hands the keyboard back.

## Connect an LLM coach (MCP)

`mcp_server.py` is a stateless stdio wrapper over the HTTP API (the server must be running).

| Tool | |
|---|---|
| `push_deck_and_wait(lang, title, cards, coach_intro, style_tag, quick_replies, timeout_s=40)` | show a deck, then long-poll the learner |
| `wait_for_learner(timeout_s=40)` | keep waiting (call again silently on `still_working`) |
| `send_coach_message(text, quick_replies, wait=True)` | reply in the Coach Bar without replacing the deck |
| `get_recent_attempts`, `get_phoneme_weaknesses`, `push_shadowing_drill`, `push_minimal_pair` | v1, unchanged |

The loop: `push_deck_and_wait` → `still_working` (40 s, under the MCP call timeout; carries what
you did since the coach last checked and how long you've been idle) → `wait_for_learner` … →
`deck_completed` (per-card results + your steering chip; reaching the round summary reports it after
~15 s even if you tap nothing) or `learner_message` (you typed in the Coach Bar) → next deck. After
~5 idle minutes the coach posts one nudge and pauses until you say *resume* in the terminal.
Validation errors come back as one list naming each card, field and offending text. A speaking card
can name a `focus` word that must be right for the card to pass (checked against native audio when
the deck is pushed). `CLAUDE.md` is the coach playbook.

Claude Code — already configured for this folder via `.mcp.json`, or globally:

```bash
claude mcp add pronunciation-loop -- "$PWD/.venv/bin/python" "$PWD/mcp_server.py"
```

Claude Desktop / `agy` (`mcpServers` block of their config):

```json
{
  "mcpServers": {
    "pronunciation-loop": {
      "command": "/ABSOLUTE/PATH/pronunciation-loop/.venv/bin/python",
      "args": ["/ABSOLUTE/PATH/pronunciation-loop/mcp_server.py"]
    }
  }
}
```

Then type **`start`** once in Claude Code and switch to the browser for the rest of the session.

**Allow the tools once**, or Claude Code asks for permission on every 40-second wait and you're
back in the terminal: pick "Yes, don't ask again" on the first prompt of each tool, or add this to
`.claude/settings.local.json` in this folder (the project-local file, not `~/.claude`):

```json
{ "permissions": { "allow": ["mcp__pronunciation-loop"] } }
```

## Verify

```bash
.venv/bin/python scripts/verify_pipeline.py     # v1 gates; uses the running server or starts one
.venv/bin/python scripts/verify_v2.py           # runs the v1 gates, then the v2 checks (--skip-v1: v2 only)
.venv/bin/python scripts/verify_v3.py           # runs v1 + v2, then the v3 checks (--skip-v2: v3 only)
```

`PL_URL=http://127.0.0.1:8788` points any of them at another server instance.

`verify_v3.py` (coach-loop fixes, **22/22 pass**): a `focus` word resolves to its units and is
checked on native audio (*pão* in a sentence: gated; *Não* on the female voice fails natively, so it
isn't enforced and the coach is warned); native audio of “Quero um **pau** com manteiga” read
against the *pão* sentence scores **96** overall but fails its focus; every graded syllable reports
`match / close / miss` plus whether the native reference got it; late or reordered card events never
move progress backwards; an ignored round summary reports the deck after the grace period, a chip
rides along with it or follows as a message, *Play again* cancels it; `still_working` carries live
telemetry and idle time, and after 5 idle minutes tells the coach to nudge once and stop.

`verify_v2.py` (last run — **16/16 pass**, incl. v1 12/12): 3 demo decks load with 0 OOV (33 spoken
texts) and no unreliable pairs; a 7-card deck with all 7 types is accepted and annotated (一杯 →
*yì bēi*); 5 bad decks (OOV 嗯, Latin in hanzi, empty text, bad `answer_index`, unknown type) get
422 with card index + text and nothing stored; `wait(timeout_s=0.3)` → `still_working` in ~300 ms;
a Coach Bar message wakes the waiting coach in **median 6 ms, p90 10 ms** (15 wakeups); `deck_completed`
carries per-card results; and the real MCP stdio bridge runs the push → wait → wake loop. All v2
traffic uses an isolated test channel that never shows up in your browser.

v1 gates:

Last run (Apple Silicon, forward pass on MPS) — **12/12 gates pass**:

| Gate | Target | Result |
|---|---|---|
| OOV self-check (all 48 drill items) | 0 | 0 errors, 0 decompositions |
| pt-br native TTS PER (8 phrases × 2 voices) | ≤ 0.15 | 0.069 |
| pt-br native mean GOP | ≥ −0.6 | −0.07 |
| cmn native tone accuracy (reference = the *other* voice) | ≥ 85% | 91% (51/56), 你好 sandhi 2/2 both voices |
| cmn native PER | ≤ 0.20 | 0.19 |
| 卖 said / 买 intended, pau said / pão intended | confused (< 0) | −7.3 / −5.0, −2.9 / −1.6 |
| 买 / pão said and intended | > PASS_MARGIN | +6.4 / +1.7, +1.7 / +3.3 |
| warm `/api/score`, 3 s take, end to end | < 400 ms | median 134 ms |

Full report incl. every minimal pair: `cache/verify/report.json`.

## How it scores

* **Engine A — segmental** (`engine/acoustic.py`): one wav2vec2 forward pass → CTC log-posteriors;
  greedy decode ("what you said"), CTC Viterbi alignment (word / syllable / rime spans) and
  substitution GOP per expected phone: `gop = good_ll − max(good_ll, best_unacceptable_ll)`.
  Flags: `ok ≥ −1.0 > warn ≥ −2.5 > err`. Accepted dialect variants (`engine/variants.py`) score 0.
* **Engine B — pitch / tones** (`engine/pitch.py`): parselmouth F0 → semitones vs. your baseline
  (calibration → rolling median of recent takes → utterance median). Mandarin tones are graded
  by context-dependent prototypes fitted on held-out native TTS (`scripts/tune_tones.py`,
  5 voices, no drill phrases): T2 after T4 looks nothing like T2 after T3, so prototypes are
  per (tone, expected previous tone). Half-third T3 is native; sandhi comes from pypinyin plus
  our own 3-3 / 不 / 一 rules (pypinyin alone misses 我想买水, 我很好).
* **Engine C — blind minimal pairs** (`engine/minimal_pair.py`): best CTC likelihood of each word
  over its accepted realisations, per differing phone, plus `W_TONE ×` the tone log-posterior ratio.

Calibrated values (chosen on native TTS, see verify output):

| Constant | Value | Meaning |
|---|---|---|
| `minimal_pair.PASS_MARGIN` | 1.0 | nats per differing phone (= e× likelier; same scale as the GOP ok boundary) |
| `minimal_pair.W_TONE` | 1.5 | weight of the tone log-posterior ratio |
| `pitch.ACCEPT_P` | 0.25 | tone ok if P(expected tone) ≥ chance; held-out-voice ROC: ~0.88 true-accept / ~0.25 false-accept |

## Known limitations (measured on native TTS)

* **Model can't hear some contrasts on native audio**, so these are accepted rather than
  graded (marked `MODEL-LIMIT` in `variants.py`): ü after j/q/x (native 学 *xué* is heard as
  *xié*; ü *is* graded after n/l), the apical vowel in 是/字, eu/meu diphthongs.
* **Minimal pairs that don't separate reliably** on native TTS: *filho/filo* (ʎ heard as l),
  *avó*, *sé* in isolation (open vowels heard closed), *mão* (female voice), 麻/马 (isolated
  T2 vs T3), 女/努 and 帮/班 (female voice). Overall: pt-br 25/32 and cmn 29/32 matching takes
  are heard as intended; 22/32 each clear the pass margin.
* **Tap `ɾ` in clusters** (*Brasil*, *branco*) is sometimes heard as English `ɹ` on native
  speech (GOP ≈ −1.0 to −1.3, a warning) — kept strict as the spec asks.
* **Aspiration before *a* isn't graded** (MODEL-LIMIT): native 他 *tā*, 怕 *pà*, 菜 *cài*, 咖 *kā* are
  heard unaspirated (GOP −2.5 to −7.4), so p/t/k/c/ch/q heard as their unaspirated partner is
  accepted before *a/ai/ao/an/ang*. Elsewhere (可以, 看书, 请) aspiration is still graded.
* **T4 after T3 with a voiced/zero initial** (*我要, 你要, 我也*) is often heard as T2 even on native
  TTS: the pitch rise out of the low half-third carries into 要's window, and the tone contexts
  don't distinguish onsets (是, 去, 看 after 我 are fine). Fix = onset-aware contexts in
  `scripts/tune_tones.py`; until then CLAUDE.md tells the coach not to flag it.
* **Mandarin sentences score lower than Portuguese** on native speech (~65–90 vs ~80–95), mostly
  the male TTS voice's reduced 我要; demo/coach `pass_score` for cmn is 70.
* **-ão after m/n on the female voice** (*não, mão, feijão*, “Não, obrigado.”) is heard as oral
  [a] on native audio (GOP −2 to −6); *pão* is clean in sentences. A `focus` on such a word is
  detected at push time and not enforced.
* **“Close” tones are routine on native audio for some syllables**: 你 in 你好 (heard ~T1,
  P(T2) ≈ 0.4) and isolated 好 (heard ~T2). They're accepted (`grade: close`) and reported with
  `native_ok`, so the coach can tell a learner's wobble from the model's.
* **Tone prototypes are fitted on TTS voices**, not human learners; calibrate pitch first.
  Held-out-*voice* argmax accuracy is ~74% (connected) / ~68% (isolated); the lenient
  `tone_ok` decision is what reaches 91% on the drills.

## Configuration

| Env var | Default | |
|---|---|---|
| `PL_PORT` / `PL_HOST` | `8787` / `127.0.0.1` | server address |
| `PL_DEVICE` | `mps` if available, else `cpu` | forward pass device (CTC always runs on CPU) |
| `PL_KEEPWARM_S` | `2` | idle heartbeat; without it the first take after ~20 s idle costs 1–2.5 s |
| `PL_THREADS` | `min(8, cores)` | torch CPU threads |
| `PL_URL` | `http://127.0.0.1:8787` | where `mcp_server.py` and the verify scripts find the server |
| `PL_SESSION_FILE` | `recordings/session/coach_state.json` | pushed decks, progress and coach chat |

## Layout (beyond SPEC §3)

* `deck.py` — v2 deck schema: validation, annotation, TTS pre-warm list, compact results for the coach
* `drills/demo_decks.json` — the 3 built-in demo decks
* `web/` — `index.html` (markup + styles), `core.js` (mic, playback, scoring, renderers),
  `practice.js` (Phrases/Pairs), `deck.js` (deck runner, 7 cards, widget bridge, summary),
  `coach.js` (Coach Bar), `main.js` (keyboard guard, SSE, boot)
* `recordings/session/coach_state.json` — pushed decks, per-card progress and the coach chat
  (survives restarts and reloads; delete it to start fresh)
* `engine/audio.py` — decode / trim / WAV helpers; `engine/score.py` — Engine A+B orchestration
* `engine/tone_model.json` — fitted tone prototypes (regenerate with `scripts/tune_tones.py`)
* `recordings/latest/` — every take (`.wav` + full `.json`); `cache/` — TTS, references, reports
