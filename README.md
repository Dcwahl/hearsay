# Hearsay

**Turn the AI subscription you already pay for into a language tutor.** Your assistant does the teaching.
Hearsay runs on your laptop and gives it what a chat window can't: a page to teach on, voices, an ear for
your pronunciation, and a memory of every word you've met.

The goal is a tutor for any language. It speaks two so far, **Mandarin** and **Brazilian Portuguese**,
because those are the ones its author wanted to learn. [More on that below](#other-languages).

![The end of a story called Row 14: a grandmother with a bag, a flight attendant and rows of children in yellow hats on a plane, next to a short Mandarin conversation](docs/story.png)

## What you can do

- **Play a story.** Short illustrated scenes, told in English with the new language woven in and built from
  words you've already met. What you hear decides what you do next, and a wrong answer is a joke or a consequence,
  not a buzzer. Headphones only, no mic. Three come with the app, and the tutor can write new ones.
- **Practice a round.** Four to eight short Cards: hear new phrases, pick what you heard, build sentences,
  say them out loud, recall them from memory.
- **Ask anything, any time.** Type "slower?", "why is it 吗?" or "let's order coffee" without leaving the
  page. Mid-story, the tutor is told to nudge you before it gives the answer away.
- **Keep what you learn.** Every word lands in your Lexicon with spaced review, and the next session starts
  from what's due or shaky.
- **Get your pronunciation checked.** Hold Space and speak: a model on your laptop marks the sounds and tones
  that were off, usually in under 200 ms on Apple Silicon.

Stories are Mandarin only for now; everything else works in both languages.

## Other languages

The plan: pick a language, let Hearsay download the voices and speech models it needs, do a short
onboarding, and start. **That isn't built yet.** Today, adding a language means writing code.

Much of the app doesn't care which language you're learning: the Cards, the story player, spaced review, the
desk and the way your assistant drives it all. What each language still needs is its own voices, a starter
word list, reading aids where the script calls for them (pinyin, for example), and pronunciation scoring that
has been checked against native speech. That last one is the most work, and Mandarin and Portuguese are the
test cases for getting it right.

## Set it up

You need:

- a Mac with [Homebrew](https://brew.sh) (built and tested only on Apple Silicon)
- [uv](https://docs.astral.sh/uv/) and espeak-ng: `brew install uv espeak-ng`
- an AI assistant that can use MCP tools. It's built around [Claude Code](https://claude.com/claude-code);
  others are covered [below](#connect-an-llm-coach-mcp).

```bash
git clone https://github.com/Dcwahl/hearsay.git
cd hearsay
./run.sh          # the first start installs everything and downloads a 1.2 GB speech model
```

Leave that running and open <http://127.0.0.1:8787>. In a second terminal, in the same folder:

```bash
claude            # then type: start
```

The first session asks your name and level and helps you pick a Chinese name. After a few rounds, ask for a
story: they only use words you've met, so a brand-new learner has to earn the first one.

With no assistant connected you can still play the built-in demo rounds and review your own words.

## What leaves your laptop

- **Your voice doesn't.** Recordings are scored and stored locally.
- **Text to be spoken** goes to Microsoft's free Edge text-to-speech service the first time each line is
  needed, then plays from a local cache.
- **Your tutor** (Claude, or whichever assistant you connect) sees your messages, results and word list.

Your progress lives in `data/learner.db` and never enters git.

---

The rest of this file is reference: how the pages work, the tutor's tools, tests and the scoring model.
`CHARTER.md` has the thinking behind the product, and the `SPEC*.md` files record how it was built. The
project used to be called *Pronunciation Loop*, and its MCP server still is.

## The pages

In the browser you land on **Home Base**: a desk scene (your latest solid word in the notebook,
which opens the Lexicon; your name stamp; a teacup, espresso cup or a keepsake your Tutor drew;
daylight in Light mode, a late-night desk in Dark) with **▶ Sit down & practice** (resumes a paused
round, else asks the Tutor for today's session, or with no Tutor starts a self-practice round from
your Lexicon / the Spine), **Open notebook** and **Trail** (tap any stop to practice it; nothing is
locked). Rounds the Tutor sets out while you're on the desk wait there as *Ready*; the round summary's
**Back to desk** returns you with one line of what changed (`✓ Round complete — +3 chunks · …`).
The 语 brand goes back to the desk from anywhere. Keys on the desk: **Enter** sit down · **T** trail
· **L** notebook · **/** ask.

On the **Stage**, one Card at a time. The top bar has the round's progress dots, the
**speed pill** (1× → 1.2× → 0.75×, used by every audio button; 0.75× plays the natural slow TTS take,
1.2× speeds up the normal take with pitch preserved), **Lexicon (N)** (*Words*: your auto-tracked
words; *Notes*: every concept an `explain` Card taught, with its audio examples; plus the starter
Spine: tap a cluster to ask the Tutor for it), ☾/☀ theme and ⚙ (language, voice, speed,
**Calibrate my voice**, Dev mode); the dots, speed pill and Lexicon button only show on the Stage.
With no Tutor connected a first-time desk offers **Start 2-minute intro** (built-in demo decks:
*Café Counter* cmn, *Padaria Morning* and *Meeting Someone* pt-br). Speaking Cards show syllable/word tiles, a plain verdict
("5 of 6 solid" / "Try again") and one cue; **Inspect acoustics ▾** holds the pitch overlay, IPA and
GOP, and latency only appears in Dev mode. Keys: **hold Space** record · **R** listen · **D** model →
you · **P** your take · **S** cycle speed · **Enter** next · **←** back · **L** Lexicon · **/** Tutor Bar (no hotkey fires
while you type; **Esc** hands the keyboard back).

Everything a finished Card touches lands in `data/learner.db` (gitignored): seen/passed/missed,
Leitner box 0–4 (intervals 0/1/3/7/21 days), and the last issue (e.g. *T2 heard as T3 on 迭*). A pass
only moves the box when the item is due, so drilling it again the same day doesn't fake "solid".

## Connect an LLM coach (MCP)

`mcp_server.py` is a stateless stdio wrapper over the HTTP API (the server must be running).

| Tool | |
|---|---|
| `push_deck_and_wait(lang, title, cards, coach_intro, style_tag, quick_replies, timeout_s=40)` | show a deck, then long-poll the learner |
| `wait_for_learner(timeout_s=40)` | keep waiting (call again silently on `still_working`) |
| `send_coach_message(text, quick_replies, wait=True)` | reply in the Coach Bar without replacing the deck |
| `get_learner_state(lang)` | compact briefing: profile (incl. `level`), stats, `due_today`, `recurring_weaknesses`, `concepts_covered`, `spine.next_cluster` |
| `save_learner_note(lang, profile, items, concepts)` | store profile facts (name, level, Chinese name) / add Lexicon items / save concept Notes |
| `debug_trace(limit=40, kind, since)` | debugging only: server-vs-browser state + the newest browser trace events |
| `get_recent_attempts`, `get_phoneme_weaknesses`, `push_shadowing_drill`, `push_minimal_pair` | v1, unchanged |

Tutor playbooks: `skills/onboard/SKILL.md` (first session: name + level → pick a Chinese name by ear →
warm-up; novices get the tones `explain` Card and 2–4 syllable shadows first), `skills/daily-loop/SKILL.md` (due/shaky review + next Spine
chunks in one 5–6 Card deck) and `skills/scene/SKILL.md` (writing a story, and answering questions during one).

The loop: `push_deck_and_wait` → `still_working` (40 s, under the MCP call timeout; carries what
you did since the coach last checked and how long you've been idle) → `wait_for_learner` … →
`deck_completed` (per-card results + your steering chip; reaching the round summary reports it after
~15 s even if you tap nothing) or `learner_message` (you typed in the Coach Bar) → next deck. After
~5 idle minutes the coach posts one nudge and pauses until you say *resume* in the terminal.
Validation errors come back as one list naming each card, field and offending text. A speaking card
can name a `focus` word that must be right for the card to pass (checked against native audio when
the deck is pushed). `CLAUDE.md` is the coach playbook.

Claude Code — already configured via `.mcp.json`: start `claude` in the project's main folder (not a subfolder)
and approve the `pronunciation-loop` server when asked. Or add it globally:

```bash
claude mcp add pronunciation-loop -- "$PWD/.venv/bin/python" "$PWD/mcp_server.py"
```

Codex — `.codex/config.toml` has the entry, used once you trust the project; start `codex` in the main folder.

Claude Desktop / `agy` (`mcpServers` block of their config):

```json
{
  "mcpServers": {
    "pronunciation-loop": {
      "command": "/ABSOLUTE/PATH/hearsay/.venv/bin/python",
      "args": ["/ABSOLUTE/PATH/hearsay/mcp_server.py"]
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
.venv/bin/python scripts/verify_phase1.py       # Spine, input_choice, explain + Notes, Lexicon/Leitner, MCP tools, Stage UI, speed, skills, Home Base/Trail
.venv/bin/python scripts/verify_scenes.py       # story Cards: neutral-tone pinyin, the finished stories, Tutor round trip, Lexicon
```

`verify_phase1.py` (**64/64 pass**, ~11 s): all 111 Spine items validate with 0 OOV; `input_choice`
validation, TTS pre-warm and `card_results` round trip; Leitner box climb / not-due guard / miss →
shaky / `due_today` with an injected clock; `get_learner_state` + `save_learner_note` over the real
MCP bridge; auto-capture from card completions; test traffic never touches `data/learner.db`; `GET /`
serves the Paper Press tokens, no legacy tabs, latency only behind Dev mode. Phase 1C adds: the
1× → 1.2× → 0.75× speed cycle and a Stage-only speed pill; Home Base + Trail containers and copy; the
desk keepsake SVG sanitizer (keeps shapes, rejects `<script>` / `<use>` / oversized, strips `on*`,
`href`, `url()`) and `has_desk_doodle` instead of raw SVG in the Tutor briefing; a deck B pushed right
after deck A finished never sees A's `deck_completed`; `/api/tts` with `ui=1` and learner trace events
reset `idle_s`; the offline self-practice round (`POST /api/deck/local`).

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
| `PL_LEXICON_DB` | `data/learner.db` | the learner's Lexicon + profile (SQLite); `PL_TEST=1` keeps it in memory |

## Debugging

The page always streams a small event trace to the local server (in memory, last 2000 events,
never persisted or sent anywhere): Card open/close, every audio play (`play_id`, generation, how it
ended), recording, scored takes, button/shortcut actions (never typed letters), Tutor sends and JS
errors, each batch carrying the page's state snapshot.

```bash
curl -s '127.0.0.1:8787/api/debug/state' | python3 -m json.tool          # server view vs. browser snapshot
curl -s '127.0.0.1:8787/api/debug/trace?limit=40&kind=play_start,play_end'  # newest events (since=<seq> for newer)
```

**Dev mode** (⚙) adds a corner tag on every Card (`teach · deck-ab12 #0`), latency in Inspect, and
auto-reload: saving anything in `web/` reloads the page onto the same Card (held while recording,
scoring, or typing to the Tutor). Python changes still need a server restart.

## Layout (beyond SPEC §3)

* `deck.py` — v2 deck schema: validation, annotation, TTS pre-warm list, compact results for the coach
* `drills/demo_decks.json` — the 3 built-in demo decks
* `web/` — `index.html` (Paper Press tokens, styles, Stage shell), `core.js` (mic, playback,
  scoring, tiles / verdict / cue / Inspect helpers), `deck.js` (Card runner, 10 Cards, widget bridge,
  summary), `scene.js` + `scene.css` (the story player), `home.js` (Home Base, Trail), `coach.js` (Tutor Bar), `lexicon.js` (Lexicon & Spine drawer), `main.js`
  (theme, ⚙ settings, keyboard guard, SSE, boot)
* `lexicon.py` — learner store (SQLite): Leitner scheduling, auto-capture, `state()` briefing
* `spines/cmn_starter.json` — Mandarin Survival Spine: 8 clusters, 111 hanzi chunks with reading + gloss
* `scene.py` — story format, validation and vocabulary check; `design/scenes/` — the three finished stories
* `skills/` — Tutor playbooks (`onboard`, `daily-loop`, `scene`)
* `recordings/session/coach_state.json` — pushed decks, per-card progress and the coach chat
  (survives restarts and reloads; delete it to start fresh)
* `engine/audio.py` — decode / trim / WAV helpers; `engine/score.py` — Engine A+B orchestration
* `engine/tone_model.json` — fitted tone prototypes (regenerate with `scripts/tune_tones.py`)
* `recordings/latest/` — every take (`.wav` + full `.json`); `cache/` — TTS, references, reports

## License

[MIT](LICENSE)
