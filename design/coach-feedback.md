# Coach feedback log

Running list of primitives and fixes the Tutor wished it had during live sessions.

## Primitive wishes

- **`tone_trace` (single-tone practice with pitch visualization).** The learner asked to "practice individual tones". The grader is unreliable on lone syllables, so this card shouldn't give a pass/fail tone grade. It would draw the learner's F0 contour over the native contour for a syllable or a 2-syllable word, with a "match the shape" target. Today the only options are the three reliable minimal pairs or a hand-built `custom_widget`.
- **`listen_pick` "replay before answering" hint.** The learner missed 汤/糖 on the first listen. A card option that plays the audio twice, or requires one replay before choices unlock, would fit a slow-paced "ear first" round.

## Bugs / friction seen

- **Teach-card listening doesn't count as activity.** Replaying audio on a `teach` card doesn't reset `idle_s`, so a learner listening carefully gets the 5-minute "paused" nudge.
- **Stale result on the next push.** Right after onboarding, `push_deck_and_wait` for the new deck returned the *previous* deck's auto `deck_completed` event (old `deck_id`), so the Tutor needed one more `wait_for_learner` to see the new deck. Easy to misread as "the new deck finished instantly".

- **New card types aren't visible to an already-connected Tutor.** The MCP tool docstring is read at connect time, so `explain` wasn't in my `push_deck_and_wait` description after the restart. I found it by grepping `mcp_server.py`. Options: a `list_card_types()` tool, or have a rejected unknown-type error return the current schema.
- **`explain.examples[].tag` purpose is ambiguous.** I used it for post-sandhi pinyin (`ní hǎo`), which may duplicate the auto-added reading. Document what `tag` is for (e.g. "T3+T3", "question") and whether the auto-reading shows sandhi.
- **`examples_played: 0` is a useful signal.** Consider a soft nudge (or keep the CTA disabled until one example is tapped) when a concept is about sound.

## Pacing notes (Tutor-side, not code)

- Going from onboarding straight into full sentences felt like "trial by fire". Ramp: hear → contrast → chunk → sentence.
