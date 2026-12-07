# Pronunciation Loop

Local, ~$0 real-time pronunciation + tone grading for **Mandarin (`cmn`)** and **Brazilian
Portuguese (`pt-br`)**. Hold Space, say the phrase, get a phone-by-phone diff, Mandarin tone
grades and a pitch overlay ~100–200 ms after you let go. An LLM client can optionally
attach over MCP to read your attempts and push targeted drills. See `SPEC.md` for the design.

## Run

```bash
./run.sh                      # = .venv/bin/python server.py  (creates .venv via uv on first run)
open http://127.0.0.1:8787
```

First start downloads `facebook/wav2vec2-xlsr-53-espeak-cv-ft` (~1.2 GB). Needs Homebrew
`espeak-ng` (`/opt/homebrew/lib/libespeak-ng.dylib`) and network access for reference audio
(free `edge-tts`, cached in `cache/` after the first fetch).

In the browser: **Calibrate pitch (5s)** once (sets your baseline so tones are judged relative
to *your* voice), then **R** reference · **hold Space** record · **P** your take ·
**D** reference → you · **←/→** next drill · **T** random target (pair mode).

## Connect an LLM coach (MCP)

`mcp_server.py` is a stateless stdio wrapper over the HTTP API (the server must be running).
Tools: `get_recent_attempts`, `get_phoneme_weaknesses`, `push_shadowing_drill`, `push_minimal_pair`.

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

Then e.g. *"look at my last attempts and push me a drill for whatever I'm worst at"* — the
drill appears in the open browser tab via Server-Sent Events.

## Verify

```bash
.venv/bin/python scripts/verify_pipeline.py     # uses the running server or starts one
```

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
| `PL_URL` | `http://127.0.0.1:8787` | where `mcp_server.py` finds the server |

## Layout (beyond SPEC §3)

* `engine/audio.py` — decode / trim / WAV helpers; `engine/score.py` — Engine A+B orchestration
* `engine/tone_model.json` — fitted tone prototypes (regenerate with `scripts/tune_tones.py`)
* `recordings/latest/` — every take (`.wav` + full `.json`); `cache/` — TTS, references, reports
