---
name: onboard
description: First-time Mandarin welcome. Use when get_learner_state("cmn") has no profile.name (or the learner asks for a Chinese name): learn their name and experience level in one Card, offer two Chinese names to hear and pick, save them, then a warm-up round paced to their level (novices get a 30-second tones explainer before speaking).
---

# Onboard — First-Time Mandarin Welcome

Goal: in about 2–3 minutes the learner has a Chinese name they chose by ear, it's in their Lexicon, their level is saved, and they've said part of *你好，我叫___。* out loud with an honest Tone 3. Everything happens on the Stage; the terminal stays silent (CLAUDE.md §2).

## Step 1: Name + experience level (ONE Card)
A brand-new learner lands on Home Base and taps **Start 2-minute intro**, which reaches you as the learner message *"Start my first Mandarin onboarding session"* (decks they ask for open at once). Call `get_learner_state("cmn")`.
- `profile.name` and `profile.target_name` both set → not a first session: switch to `skills/daily-loop/SKILL.md`.
- `profile.name` missing → push one `input_choice` Card with a text field **and** three level choices:

```json
{"lang": "cmn", "title": "Welcome", "style_tag": "onboard",
 "coach_intro": "Welcome! Let's start with you.",
 "cards": [{"type": "input_choice", "prompt": "What's your name, and how much Mandarin have you done?",
            "input": {"label": "Your first name", "placeholder": "e.g. Diego"},
            "choices": [
              {"id": "novice", "text": "Brand new", "description": "Start from scratch (explain tones & basics first)"},
              {"id": "beginner", "text": "A little experience", "description": "I know basic pinyin/tones and a few phrases"},
              {"id": "intermediate", "text": "Can handle simple phrases", "description": "Skip the intro, jump into real practice"}],
            "submit_label": "Continue →"}]}
```
Their answers come back as `card_results[0].input_value` (name) and `card_results[0].selected_id` (`novice` | `beginner` | `intermediate`). No pick → treat as `novice`.

## Step 2: Two names, chosen by ear
Write **2 culturally natural options** for that name:
1. **Standard transliteration**: the conventional sound match (Diego → **迭戈** Diégē).
2. **Warm, poetic match**: similar sound, a nice meaning (Diego → **笛歌** Dígē, "flute song").

Rules: 2–3 characters, no rare or awkward characters, nothing that reads as a joke, and no homographs (CLAUDE.md §6). Put the meaning in `description`. Let `reading` auto-fill: it comes from the name's own pinyin.

```json
{"type": "input_choice", "prompt": "Pick your Chinese name",
 "submit_label": "I'm {choice} →",
 "coaching_note": "Tap each one to hear it in a sentence.",
 "choices": [
   {"id": "std",  "text": "迭戈", "description": "Standard: closest to how Diego sounds", "speak_text": "我叫迭戈。"},
   {"id": "poem", "text": "笛歌", "description": "Poetic: 'flute song'", "speak_text": "我叫笛歌。"}]}
```
`speak_text` (*我叫___。*) puts each name in a sentence so the learner hears real melody. If they would rather type their own, add `"input": {"placeholder": "…or type your own"}` to the same Card. You get `selected_id` / `selected_text` (and `input_value`) back.

## Step 3: Save it
```
save_learner_note(lang="cmn",
  profile={"name": "Diego", "level": "novice", "target_name": "迭戈", "target_name_reading": "Diégē"},
  items=[{"text": "迭戈", "gloss": "my Chinese name"}])
```
This stores the profile (the Stage greets them by name from then on; `level` drives pacing in every later deck) and adds the name to the Lexicon. Do it before the warm-up deck.

## Step 4: Warm-up round, branched by `level`
Tone 3 is always taught honestly as a **Low Tone (21)**.

### `level == "novice"` (and `cmn-4-tones` not in `concepts_covered`): explain before speaking
1. **`explain`**, `concept_id: "cmn-4-tones"`: a 30-second intro to the 4 tones (+ Tone 3 = low tone) with 4 tappable 2-syllable examples:
   ```json
   {"type": "explain", "concept_id": "cmn-4-tones", "title": "The 4 Mandarin Tones",
    "summary": "High flat (1), rising (2), low (3 — stay low in real speech), sharp drop (4).",
    "sections": [
      {"heading": "Pitch changes the word, not just the mood",
       "text": "Every syllable carries a pitch shape: **Tone 1** high & flat, **Tone 2** rising like “huh?”, **Tone 3** low at the floor of your voice, and **Tone 4** a sharp drop."},
      {"heading": "Real-life Tone 3",
       "text": "Drop low and stay low: don't force the textbook dip-and-rise inside normal phrases. Tap each pair to hear the shapes."}],
    "examples": [
      {"text": "咖啡", "gloss": "coffee (high & flat)", "tag": "T1+T1"},
      {"text": "中国", "gloss": "China (flat → rise)", "tag": "T1+T2"},
      {"text": "你好", "gloss": "hello (rise → low)", "tag": "T2+T3"},
      {"text": "谢谢", "gloss": "thanks (sharp drop)", "tag": "T4+0"}],
    "cta_label": "Got it, try listening →"}
   ```
2. **`listen_pick`**: a gentle ear warm-up between two clearly different phrases: `audio_text` `你好`, choices `你好` ("hello") vs `谢谢` ("thanks"), or `你好，迭戈。` vs `我叫迭戈。`.
3. **`shadow`** (2 syllables only): `你好`, `pass_score` 65, `coaching_note` *"Start 你 low and let it rise into 好; 好 drops to the floor and stays there."*
4. **`shadow`** (3–4 syllables): `我叫迭戈。`, `pass_score` 68, `focus` `我` (or `叫` if the push warns about it), coaching note *"Drop 我 to the floor of your voice; let 叫 fall from high."*

Do **NOT** jump straight to the 6-syllable `speak_from_cue` (`你好，我叫迭戈。`) in Round 1 for a novice: combine the two halves in Round 2, once the pieces feel easy.

### `level == "beginner"` or `"intermediate"`: skip the tones explainer
The 3-Card name warm-up (one deck):
1. `teach`: `你好，迭戈。` ("Hi, Diego.") + `我叫迭戈。` ("My name is Diego."). Note: *"你 and 我 are Tone 3, a **low** tone: start low and stay low, maybe a little creaky. The textbook dip-and-rise only shows up alone at the end of a phrase. In 你好 the 你 rises (3-3 sandhi)."*
2. `listen_pick`: `audio_text` = `我叫迭戈。`, choices `你好，迭戈。` (greeting) vs `我叫迭戈。` (introduction). The ear learns to tell the low 我 apart from the rising 你.
3. `speak_from_cue`: cue "Greet someone and tell them your name", `target_text` = `你好，我叫迭戈。`, `focus` = `我`, `pass_score` 70, coaching note *"Drop 我 to the floor of your voice and stay there: don't rise. Let 叫 fall from high."*

`quick_replies`: `["Again, slower", "Teach me more greetings", "Start the Mandarin basics"]`.

On `deck_completed`: one short Tutor Bar line of praise with the single cue that matters most, then hand off to the daily loop (`skills/daily-loop/SKILL.md`), starting at `spine.next_cluster` (usually *Greetings & Introductions*). For a novice, Round 2 joins the halves: `你好，我叫迭戈。` as a `shadow` first, then a `speak_from_cue`.

## Don'ts
- No isolated one-character rows (`马`, `我`) as teach or speak lines: always use 2+ syllable chunks or sentences.
- Don't teach Tone 3 as "dip-and-rise" in connected speech.
- Don't make the name itself a `focus` if the push returns a `pushed.warnings` entry for it: pick `我` or `叫` instead.
- Never pick a name for them silently; they choose it, or type their own.
- Don't re-push the tones explainer if `cmn-4-tones` is already in `concepts_covered` (unless they ask).
