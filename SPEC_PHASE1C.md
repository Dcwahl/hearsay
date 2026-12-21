# SPEC — Phase 1C: Tea Table Home Base, Paper Trail, Speed Order & Coach-Feedback Fixes

> **Visual contract:** [design/home-bakeoff.html](design/home-bakeoff.html) — **Concept 3 (Tea Table)** as Home Base (`view-home`) + **Concept 2 (Paper Trail)** as the Spine view (`view-trail`). Note: the `1×` speed pill is intentionally **removed** from Home Base and Trail headers and shown only on the active Stage.
> **Scope:** Keep `engine/*` untouched and keep `verify_pipeline.py`, `verify_v2.py`, and `verify_phase1.py` 100% green.

---

## 1. Two-State Navigation: Home Base (`view-home`) ↔ Focused Stage (`view-stage`) + Paper Trail (`view-trail`)

Give the learner a calm, low-text place to land, breathe, and initiate the next run—and return to after every finished round.

### 1.1 View States & Top Bar (`web/index.html`, `web/main.js`, `web/deck.js`)
Manage three clean top-level body modes (`body.view-home`, `body.view-trail`, `body.view-stage`):
- **On `view-home` and `view-trail` (Home Base & Trail):**
  - **Hide** `#speedBtn` (`1×`), `#dots` (progress pills), and `#lexBtn` from the top-right bar—keep the header serene: `语 Mandarin` (language switcher or brand button) on the left; quiet `● Tutor ready` status dot + `☾` theme toggle + `⚙` settings button on the right.
  - On `view-trail`, show a quiet **`← Back to desk`** button to return to `view-home`.
- **On `view-stage` (Active Deck):**
  - Show `#dots`, `#speedBtn`, `#lexBtn`, `☾`, `⚙` just as today.
  - Clicking `#homeBtn` (`语`) returns to `view-home` (confirm only if mid-recording; otherwise instant return—leaving the active deck resumable if unfinished via a subtle `"Resume round"` button on Home Base, or clean reset after completion).
- **Post-run closure:**
  - When a round completes and the learner clicks **`Back to desk`** (on the round summary Card), transition to `view-home` with a single dismissible Paper Press green closure banner at the top showing real deltas from that round (e.g., `✓ Round complete — +3 chunks · 2 solid · 1 note saved`). Zero confetti, zero XP, zero streaks.

### 1.2 Tea Table Home Base (`view-home`)
Match Concept 3 in [design/home-bakeoff.html](design/home-bakeoff.html):
- **Framed Risograph Study Desk SVG** (`max-width: 480px`, warm Paper Press card with crisp `2px` border & hard shadow):
  - **Window + hill + desk** (universal across languages; automatically shifts from sunlit daylight in Light Mode to cozy warm late-night in Dark Mode via CSS tokens).
  - **Open Notebook (left of desk):** Dynamically renders the learner's latest solid Lexicon item (e.g. `你好` for `cmn`, `Bom dia` for `pt-br`, fallback `语` if empty). Clicking the notebook opens the Lexicon & Notes Drawer (`Words | Notes`).
  - **Name Stamp (center-right):** Renders the first character of `profile.target_name` (e.g., `迭`) inside the vermilion chop when present; omitted cleanly when unset (e.g., Portuguese or pre-onboarding).
  - **Keepsake / Doodle Slot (right of desk, `120×120` `<g>` container):**
    - If `profile.desk_doodle_svg` is set (sanitized inline SVG, see §2), render it inside this slot!
    - Otherwise render the default language keepsake: **steaming ceramic teacup** (with gentle CSS steam float and painted tone wave) for `cmn`, or a **steaming espresso cup** for `pt-br`.
  - **Quiet caption bar** inside the bottom of the frame:
    - Left: `{target_name or lang_name} · {next_cluster_title}`
    - Right: `{due_today} due · {solid} solid · {notes_count} notes`
- **Day-1 vs. Returning Copy & Actions:**
  - **Day 1 (`!profile.name && stats.total === 0`):**
    - Headline: `"Take a breath."`
    - Subtitle: `"Let’s get your Mandarin desk set up—about 2 minutes."`
    - Primary button: **`▶ Start 2-minute intro`** (sends `"Start my first Mandarin onboarding session"` to the Tutor if connected, or launches the local intro deck if offline).
  - **Returning learner:**
    - Headline: `"Take a breath, {profile.name}."` (or `"Take a breath."` if unnamed).
    - Subtitle: `"Pick up where you left off, or flip through your notebook."`
    - Action row (3 crisp buttons):
      1. **`▶ Sit down & practice`** (primary vermilion) — if an unfinished deck is paused, resumes it; otherwise sends `"Start today's session"` to the Tutor (showing a subtle `"Preparing your desk…"` state until the deck arrives) or launches a local review/starter deck if no Tutor is connected.
      2. **`Open notebook`** — opens the existing Lexicon & Notes Drawer.
      3. **`Trail`** — switches to `view-trail`.
- **Quiet Bottom Ask Bar:** Single subtle input (`Or tell your Tutor what you feel like doing…`) + `↵` button—submitting sends the learner's message to the Tutor and transitions cleanly when a deck is pushed.

### 1.3 Paper Trail View (`view-trail`)
Match Concept 2 in [design/home-bakeoff.html](design/home-bakeoff.html):
- Vertical winding dashed SVG path connecting every cluster in `spine.clusters` (passing strictly through disc centers—never crossing text labels!).
- Three disc states:
  - **Completed (`done`):** Meadow green tint + checkmark icon; connected by solid `--ok-fg` path segment.
  - **Current / Next (`now`):** Larger warm marigold disc with vermilion `Start` pill on top + cluster icon + `6/10 · 4 due` subtitle.
  - **Upcoming (`future`):** Soft muted disc, **never locked**—clicking any stop sends `"Let's practice <Cluster Title> next"` to the Tutor (or starts local practice if offline).
- Keep the same quiet bottom Ask Bar + a clean **`← Back to desk`** button at top-left.

---

## 2. Dynamic Desk Keepsake SVG (`lexicon.py`, `server.py`, `mcp_server.py`)

Support optional LLM-drawn vector doodles on the right side of the Tea Table using the existing `learner_profile` KV table (`key = "desk_doodle_svg"` — no schema migration needed):
- **Server-side SVG Sanitizer (`sanitize_desk_svg(raw: str) -> str | None` in `lexicon.py`):**
  - Enforce max length `<= 8192` bytes and root `<svg ...>...</svg>` tag.
  - Parse strictly with `xml.etree.ElementTree` (reject malformed XML).
  - Allowlist safe geometry tags only: `svg`, `g`, `path`, `circle`, `ellipse`, `rect`, `line`, `polyline`, `polygon`, `text`, `tspan`. Reject/strip `<script>`, `<style>`, `<foreignObject>`, `<image>`, `<iframe>`, `<use>`, `<animate*>`, and any element outside the allowlist.
  - Strip all `on*` event attributes and any `href` / `xlink:href` / `url(...)` values; allow standard drawing attributes (`viewBox`, `d`, `x`, `y`, `cx`, `cy`, `r`, `rx`, `ry`, `width`, `height`, `x1`, `y1`, `x2`, `y2`, `points`, `fill`, `stroke`, `stroke-width`, `stroke-linecap`, `stroke-linejoin`, `stroke-dasharray`, `opacity`, `transform`, `class`, `font-size`, `font-weight`, `text-anchor`).
- Call `sanitize_desk_svg` whenever `save_learner_note` / `POST /api/lexicon/upsert` writes `profile.desk_doodle_svg` (return a clear 400 error if invalid/unsafe, or clear it when set to `""`).
- Return `profile.desk_doodle_svg` in `GET /api/lexicon` (for the browser desk) and **omit the raw SVG string** from `GET /api/learner/state` (replace with a tiny boolean `"has_desk_doodle": true` so we never burn Tutor context tokens!).
- Briefly document in `mcp_server.py` & `CLAUDE.md`: occasionally (e.g., when the learner finishes a Spine cluster or learns a fun word like `珍珠奶茶` boba), the Tutor may optionally gift a small `viewBox="0 0 120 120"` keepsake SVG using Paper Press CSS variables (`var(--accent)`, `var(--ok-tile)`, `var(--ok-fg)`, `var(--warn-bg)`, `var(--border-ink)`, `var(--surface)`) so it matches Light and Dark automatically.

---

## 3. Global Playback Speed Cycle Order (`web/core.js`)

- Change `SPEEDS` in `web/core.js` from `[1, 0.75, 1.2]` to **`[1, 1.2, 0.75]`** so pressing the speed button (or `S`) increments first: **`1× → 1.2× → 0.75× → 1×`**.
- Keep `#speedBtn` visible ONLY on `view-stage` (hidden on `view-home` and `view-trail`). Keep `#speedSeg` inside `⚙` Settings always available.

---

## 4. Coach-Feedback Reliability Fixes (from `design/coach-feedback.md`)

Fix the three concrete friction points logged by the live Tutor session:

1. **Prevent stale `deck_completed` leaking into the next `push_deck_and_wait` (`server.py`):**
   - When `POST /api/deck/push` installs a new deck (`new_deck_id`), drain/drop any stale queued `deck_completed` events from older `deck_id`s before waiting.
   - In `/api/session/wait`, ignore any `deck_completed` event whose `deck_id != current_deck_id`.
2. **Count audio playback as live learner activity (`server.py`):**
   - Touch the session's `last_activity` timestamp on `POST /api/tts` when `ui=1` AND when `POST /api/debug/trace` receives real learner interaction events (`audio_play`, `card_open`, `key`, `click`), so carefully replaying audio on `teach` / `explain` Cards never triggers a false 5-minute idle nudge.
3. **Clarify `explain.examples[].tag` (`mcp_server.py` + `CLAUDE.md`):**
   - Document clearly in `push_deck_and_wait`'s docstring and `CLAUDE.md` that `examples[].reading` is auto-populated with post-sandhi spoken pinyin for `cmn`, so `examples[].tag` is strictly for short tone/grammar tags (e.g., `"T3+T3"`, `"question"`)—never duplicate pinyin there.
   - *(Note: `tone_trace` and `listen_pick` replay-lock from `design/coach-feedback.md` are deferred to Phase 2—do not add them in Phase 1C.)*

---

## 5. Verification Gates (`scripts/verify_phase1.py`)

Before reporting done, all three scripts MUST pass:
1. `.venv/bin/python scripts/verify_pipeline.py`
2. `.venv/bin/python scripts/verify_v2.py`
3. `.venv/bin/python scripts/verify_phase1.py` — extend with checks for:
   - `SPEEDS` cycle order `[1, 1.2, 0.75]` and `#speedBtn` hidden on `view-home` / `view-trail`.
   - `sanitize_desk_svg` allows valid Paper Press `<svg>` keepsakes, rejects/strips `<script>`, `onload`, external `href`, and oversized payloads, and `get_learner_state` does NOT dump raw SVG text into the Tutor briefing.
   - Pushing deck B immediately after deck A's completion never returns deck A's stale `deck_completed` event to deck B's `wait`.
   - `POST /api/tts` with `ui=1` resets session `idle_s`.
   - Home Base (`view-home`) and Paper Trail (`view-trail`) containers render cleanly in `GET /`.
