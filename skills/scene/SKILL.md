---
name: scene
description: Write a Scene, a 3-minute illustrated story the learner plays by listening and replying in Mandarin. Use when they ask for a story, want a round without the mic, or need familiar words in a new setting.
---

# Write a Scene

A scene is a round of its own: a short story in English with the Chinese woven in, built from words this learner has already met. They listen, choose what to say, and see what happens. Nothing is scored.

Read one finished example before you write: `design/scenes/soup.json` and its picture `design/scenes/soup.svg`.

## 1. Find the story first
Decide these before writing any beats:

- **A situation with a problem.** The learner wants something simple and something is in the way. "You" is always the learner.
- **A moment where understanding the Chinese matters.** At least once, what they hear decides what happens. In the soup story, hearing 汤 or 糖 decides whether they get dinner. Prefer a sound or word they've been mixing up.
- **Cause and effect.** Tell yourself the plot in three sentences joined by "so" and "but". If you need "and then", it isn't a story yet. Say what the learner wants in the first two beats, and never have anyone do something without a reason the learner has seen.
- **A turn near the end** that changes how the earlier part looks, and that a careful listener could have seen coming.

Small and odd beats big and dramatic. One place, two or three characters, everyone basically kind.

## 2. Choose the words
- Use the learner's known words for nearly everything.
- Teach **one or two** new words. Each should turn up at least three times, and its meaning should be guessable or stated right before it's needed.
- Spoken lines are 1 to 7 characters, the kind a real person would say in that spot. If you aren't sure a sentence is natural, use a simpler one you are sure of. (Soup is 好喝, not 好吃. "I'm good" as a refusal is not 我很好.)

## 3. Write it
- Narration is second person, present tense, dry and warm. One to three short sentences per beat. Say what happens and let the learner find it funny.
- **Every choice changes something.** Both options lead somewhere, then the story carries on.
- **A wrong answer is a joke or a consequence, never "try again".** Someone takes the learner at their word: say "the teacher is delicious" and the cook moves the ladle away. Write what happens, not a correction.
- For `build`, look at the silly sentences the tiles allow and give the best two to four their own reaction.
- **Make it clear how they did.** When a question has a right answer (who has the soup, where is she going), mark that option `"answer": true`: the learner is told they got it, or what it was. Leave it off when both replies are fine.
- List options in the order the learner sees or hears them: the left-hand stall first, then the right. Don't always put the answer first.
- Include at least one listening moment (a `hidden` line, then a question with an `answer`) and one `build`.
- Never let the narration, the picture or an option give away an answer the learner is meant to hear.

## 4. Format
One JSON file. Keep the picture in its own file and point to it with `"svg": "@picture.svg"`.

```
{
  "title": "...",
  "new_words": [{"text": "要", "gloss": "to want"}],                    // 1-2, at most 3
  "glosses": {"汤": "soup"},                                            // meanings the checker asks for
  "readings": {"行": "háng"},                                           // only if the automatic pinyin is wrong
  "names": {"台北": "Taipei"},                                          // people and places; not counted as new words
  "cast": {"sis": {"name": "姐姐", "voice": "female2"}},                // voices: female, male, female2, male2, male3, child; a list of voices is a crowd
  "picture": {"svg": "@picture.svg", "alt": "one sentence", "night": false, "start": ["layer"]},
  "beats": [ ... ],                                                     // about 20-35
  "end": {"title": "You bought dinner in the dark."}
}
```

`"you"` is always in the cast. Beats:

```
{"beat": "narrate", "text": "She points at the {汤}. It's *hot*.", "next": "Sit down"}
{"beat": "line", "who": "sis", "text": "要汤吗？"}
{"beat": "line", "who": "sis", "text": "我卖糖。", "hidden": true}
{"beat": "picture", "show": ["lamps", "steam"]}
{"beat": "choice", "prompt": "What do you say?", "options": [{"text": "要，谢谢！", "then": [...]}, {"text": "再见！", "then": [...]}]}
{"beat": "choice", "prompt": "Who has the soup?", "hint": "...", "options": [{"label": "The sister", "answer": true, "then": [...]}, {"label": "The voice", "then": [...]}]}
{"beat": "build", "prompt": "Tell her the egg is delicious.", "tiles": ["老师", "很", "鸡蛋", "好吃"], "answer": "鸡蛋很好吃",
 "reactions": {"老师很好吃": [...]}, "otherwise": [...], "rescue": [...], "then": [...]}
```

- In narration, Chinese goes in `{braces}` and `*asterisks*` are emphasis.
- `next` on a narrate or line pauses the story on a button. Use it every few beats, with a label that belongs to the story ("Walk over", not "Next").
- `hidden` hides a line's text until the learner has answered the next choice. Use it for the moment that depends on listening.
- A choice may have a single option when the learner just needs to say something; that one needs no `then`.
- Option `text` is spoken aloud as the learner's reply. Option `label` is an English action or guess.
- When they build a sentence that has a reaction, the player says it aloud first; don't repeat it. `otherwise` is any other sentence, `rescue` plays after three misses, `then` follows the right answer.
- Inside `then`, `reactions`, `otherwise` and `rescue`, only narrate, line and picture beats are allowed.

## 5. Picture
One SVG, `viewBox="0 0 440 440"`, under 8 KB, plain shapes only (`g path circle ellipse rect line polyline polygon text tspan`): no `style` attributes, gradients, filters, `defs`, comments or animation.

- It should look like a print: flat fills, `stroke="var(--border-ink)" stroke-width="2"` on every shape.
- Colours: `var(--surface)`, `var(--surface-sub)`, `var(--chip-bg)`, `var(--accent)` orange, `var(--cobalt)` blue, `var(--ok-fg)` green, `var(--warn-fg)` yellow, and pale `var(--accent-soft)`, `var(--cobalt-soft)`, `var(--ok-bg)`, `var(--warn-bg)`. Sky, sun or moon, hills: `var(--scene-sky)`, `var(--scene-orb)`, `var(--scene-hill)`. Faces are `#FFFDF8` with `#1C1917` features. `"night": true` switches the colours to dark.
- Fill the whole square, background first. Few, large, simple things. People are a circle for the head, a rounded body, a hair shape, dots for eyes.
- Shapes outside any `on-` group always show. `"show": []` hides every layer.
- Anything that appears, disappears or changes goes in its own `<g class="on-NAME">`. A picture beat lists every layer that should be visible from then on.
- Change the picture two to five times, at the moments the story turns.

## 6. Check it, then play it
Save drafts in `data/scenes/<name>/scene.json` with `picture.svg` beside it (that folder stays off git, so the learner's name is fine there).

`.venv/bin/python scripts/build_scenes.py --check data/scenes/<name>/scene.json`

Fix everything it reports, then read the story once as the learner, taking the wrong option each time. Ask: does each wrong turn earn its place? Does the picture ever show something before the learner has worked it out? Would a native speaker say every line?

Then push it as the only card in its round:

`push_deck_and_wait("cmn", "<title>", [{"type": "scene", "file": "data/scenes/<name>/scene.json"}], coach_intro="...")`

Three stories are ready to play from `design/scenes/`, in this order because each uses the words before it: `soup.json` (要, 吗), `first-class.json` (不, 是), `row-14.json` (哪里, 我们). If a push is rejected for unmet words, play an earlier one first or teach those words.

Afterwards, `card_results[0].story` has their `picks` (`right: false` is a mishearing worth a round) and `builds` (`tries`). The new words, and sentences they built first try, are already in the Lexicon. A story never counts against them.

## 7. When they ask you something mid-story
Stay out of the story unless they write to you. Their message arrives with `card_results[0].story`: `recent` is what they've just read and heard (`hidden: true` means they can't see that text yet) and `now` is the open question. Answer with `send_coach_message`; the story waits.

- **Not what the story is testing right now** (what 吗 does, why she laughed, how to say something else): just answer, in a sentence or two.
- **The thing they're being asked to work out:** nudge first. Point at what to listen for: "Replay it and listen to the end of the word. Does it stay level or climb?" Don't name the answer, and don't reveal a line that's still hidden.
- **They ask again, or say "just tell me":** tell them, and say how they could have heard it. Never make them beg.
- Words they ask about twice are worth an `explain` Card or a review next round.
