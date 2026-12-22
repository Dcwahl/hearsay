---
name: daily-loop
description: 10-minute daily Mandarin loop. Use at the start of any returning cmn session (profile already set): review 2-3 due/shaky Lexicon items, add 2-3 fresh chunks from the next Spine cluster (or the learner's requested topic), in one tight 5-6 Card deck paced to profile.level (explain new concepts first), then a 2-sentence debrief.
---

# Daily Loop — 10-Minute Mandarin

One deck of 5–6 Cards that mixes **review** (what the Lexicon says is due or shaky) with **new** material (the next Spine cluster), then a short debrief. Repeat for 2–3 rounds if the learner wants more. Terminal stays silent (CLAUDE.md §2).

## Step 1: Read the learner
`get_learner_state("cmn")` returns:
- `profile`: name / `target_name` (greet them with it; if empty → `skills/onboard/SKILL.md`) and `level` (`novice` | `beginner` | `intermediate`; missing → treat as `novice`)
- `concepts_covered`: concepts an `explain` Card already taught (`{id, title, summary, last_seen}`)
- `due_today`: shaky items first, each with an `issue` like `"T2 heard as T3 on 迭"`
- `recurring_weaknesses`: issues seen 2+ times
- `known_solid`: safe material to recombine
- `spine.next_cluster`: `{id, title, progress, unseen[]}` suggested fresh chunks

## Step 2: Pick the material
- **Review: 2–3 items** from `due_today`, shaky ones first. Let their `issue` decide the drill: a tone issue gets a tone-pair listen, a sound issue gets a shadow line with `focus` on that character.
- **New: 2–3 chunks** from `spine.next_cluster.unseen`, **or** whatever topic the learner asked for in the Tutor Bar (the Spine is a suggestion, never a lock). If the learner tapped a Spine cluster in the drawer, you'll get "Let's practice X next": use that cluster.
- Recombine with `known_solid` so new lines are about 70% familiar.

## Pacing & Scaffolding Rules (check before designing any deck)
- **Check `profile.level` and `concepts_covered` first.**
- **Explain before testing:** when a round introduces a brand-new foundational concept (tones, 3-3 sandhi, `吗` yes/no questions, `不` negation, the measure word in `一杯`), open the deck with **one short `explain` Card** (`concept_id` set, e.g. `cmn-3-3-sandhi`, `cmn-ma-questions`, `cmn-bu-negation`, `cmn-measure-bei`) if it isn't already in `concepts_covered`. Never re-explain a covered concept unless the learner asks.
- **Novice pacing** (`level == "novice"` or fewer than 15 solid words, `stats.solid < 15`):
  - At most **1 new concept** or **2–3 new chunks** per deck.
  - Prefer **2–4 syllable** speaking targets (`你好`, `谢谢`, `我要茶`, `一杯咖啡`), and `shadow` (text visible) before `speak_from_cue` (recall from memory).
  - Ramp to 5–7 syllable sentences gradually, once the building-block chunks are in `known_solid`.
- **Beginner / intermediate pacing:** a shorter `teach`, a faster jump into `chunk_build` and `speak_from_cue` with `partner_line`.

## Step 3: One deck, 5–6 Cards
Order: **(explain, only for a new concept) → teach → listen_pick → chunk_build → shadow / speak_from_cue** (all spoken text hanzi-only, numbers in hanzi):

1. `teach`: the 2–3 new chunks (with `gloss`), at most 4 items. One `note` with the physical cue.
2. `listen_pick`: a **2-syllable tone-pair contrast** from a due item (e.g. `买菜` vs `卖菜`, `汤面` vs `糖面`). Use pairs from the reliable list in CLAUDE.md §6, not isolated single characters.
3. `chunk_build`: a sentence that combines a new chunk with a known one (English `cue`, 2–4 target chunks, 1–2 distractors).
4. `shadow`: a short sentence holding a shaky item, with `focus` on the broken character, `pass_score` 70.
5. `speak_from_cue` (+ optional `partner_line`): a real-life prompt that needs the new chunk from memory.
6. *(optional)* a second `speak_from_cue` re-asking an earlier review item (Pimsleur-style recall).

Every Card gets at most one `coaching_note`: a single physical cue for the #1 issue. Tone 3 = **low (21)**: "drop low and stay low; let the next syllable jump from there."

`quick_replies` (3–4): e.g. `["Another round", "More speaking", "Switch topic", "Wrap up"]`.

## Step 4: Debrief
On `deck_completed`, read `card_results` and `recent_weaknesses`, then `send_coach_message` **two plain-English sentences**: (1) what clicked, naming a chunk; (2) the one thing to fix, as a mouth/pitch cue. Add 2–3 `quick_replies`. Then push the next round, aimed at the #1 miss, or wrap up (CLAUDE.md §2.5) after about 10 minutes / 3 rounds. If `learner_message` is *"Back to desk (taking a breather)"*, they've stepped back to Home Base: still push the next round (it waits on their desk as *Ready* until they sit down), with a one-line `coach_intro`. When a round completes a Spine cluster, you may gift a desk keepsake (`save_learner_note(profile={"desk_doodle_svg": …})`, CLAUDE.md §2).

The Lexicon updates itself from every finished Card: no need to `save_learner_note` for practiced lines. Use it only for facts the Stage can't see (preferred topics, a nickname, a level change).

**Story round:** when they ask for a story, want a break from the mic, or have finished two rounds and want more, offer one `scene` Card instead (`skills/scene/SKILL.md`).

## Don'ts
- No more than 6 Cards (an `explain` Card counts), and no more than one new grammar idea per round.
- Don't test a new concept before explaining it, and don't re-explain one already in `concepts_covered`.
- No isolated one-character teach or speak rows (`马`, `好`): blind spots of the model (CLAUDE.md §6).
- Don't re-drill an item that just passed in this same session to "make it solid": the box only moves when the item is due again.
