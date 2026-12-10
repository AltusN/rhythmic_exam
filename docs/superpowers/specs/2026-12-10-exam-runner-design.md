# The exam runner — design

2026-12-10. Brainstormed with Altus; his decisions are marked as his, mine as mine. This is
the React island the original spec reserved for the practical exam
(`2026-07-28-rhythmic-exam-rebuild-design.md`, "Why a React island rather than a SPA"),
built last because its requirements are now settled by everything before it.

## Intent

A judge sits the practical exam in a browser: five routines, shown once per aspect
(`DA`, `DB`, `AV`, `EX`), twenty marks in all. Each video plays once, with no pause and no
seeking, and when it ends a countdown starts in which the judge types a mark. The result
must hold up if disputed, so **the server, not the browser, decides what time it is** and
what a candidate was allowed to do.

Why now: sign-in is finished, so a judge can reach their sittings page, and the marking,
freeze and certification behind it exist as functions with no way to reach them. This is
the screen that connects them.

## Goals

- A candidate sits a whole practical exam, start to submission, in one browser tab.
- The server is the only authority on every deadline, and on whether an answer arrived in
  time. The browser displays; it never decides.
- A reload, a closed tab or a dropped connection can never give a candidate extra time or
  a second viewing of a video.
- An abandoned sitting ends by itself: **auto-submitted at expiry** (Altus), which settles
  open question 7 in `CLAUDE.md`.
- Videos play without stalling: each is fully downloaded before it plays.

## Non-goals

- **The theory paper.** It stays a Django form. It has no client-side state to justify
  React (original spec).
- Pausing, seeking, replaying, going back, or changing an answer.
- Proctoring, tab-focus detection, screen recording.
- Real-time push (websockets). The browser asks; the server answers.
- Accessibility and mobile layout beyond a usable desktop screen. Revisit before any real
  sitting.
- A mutation-testing gate for TypeScript. The sweep reaches Python only.

## Anti-goals

Failures even if every test passes:

- **A clock the candidate can influence.** If any deadline depends on a moment the browser
  reports, someone will wait before reporting it.
- **A fabricated mark.** The runner must never write `"0"` for a candidate who answered
  nothing. A mark of 0 is compared with the expert score and can earn credit where that
  score is low. No answer is recorded as no answer (F10's principle, and
  `submit_sitting` already scores it 0%).
- **Marking data in the browser.** No expert score, marking table or grade band is ever
  sent.
- **The rules in two places.** One module decides every phase.

## Approaches considered

- **A. The server owns the state; React displays it. Chosen (Altus).** A pure Python
  module computes the phase from timestamps; a few JSON endpoints wrap it; React mirrors
  the phases with a reducer and ticks a display clock. The clock rule exists once and is
  testable without a browser or a database.
- B. The browser owns the state and the server only validates. Rejected: the rules would
  exist twice and could disagree, so a screen could say "5 seconds left" while the server
  said closed.
- C. Django templates with htmx and no React. Rejected: it would work, but the original
  spec reserves React for exactly this screen and Altus chose it to learn it.

## The timeline (decided with Altus)

Each of the twenty items passes through these phases, in order:

| phase | begins | ends | a reload does |
|---|---|---|---|
| `LEAD_IN` | the previous item closes (`started_at + prep_seconds`, for the first) | the judge presses Start, or the lead-in countdown runs out and the video starts | returns to the lead-in |
| `PLAYING` | the server stamps `video_started_at` | `video_seconds` later | **forfeits the item**: blank, closed `FORFEITED`, next item |
| `SCORING` | `video_started_at + video_seconds` | `+ score_seconds` | resumes with the server's remaining time |
| closed | a mark arrives in time (`ANSWERED`), or the deadline passes (`EXPIRED`) | | |

- **Server-computed deadline (Altus).** `video_started_at + video_seconds + score_seconds`,
  plus a small `grace_seconds` for network latency. The browser's "video ended" event is
  never reported and never trusted. Playback that stalls costs the candidate time, which is
  why the whole file is downloaded first.
- **A reload during the score window resumes** (Altus). The candidate gains nothing: no
  extra time and no second viewing.
- **No answer at the deadline is a blank**, which scores 0% (Altus).
- **Expiry is lazy.** No background job. Any request finds the items whose deadlines have
  passed and closes them. An item's `closed_at` is its *deadline*, not the moment the
  server noticed, so the next item's lead-in is measured from the true time. A candidate
  who walks away for an hour comes back to find every item that elapsed already closed in
  one pass, in order. *(My call.)*
- **The lead-in is server-bounded too** *(my call)*: if the video has not started by
  `opened_at + lead_in_seconds + grace_seconds`, the item closes `EXPIRED`. Otherwise a
  candidate could close the tab in a lead-in and pin the sitting open indefinitely.
- **The sitting ends** when every item is closed, and the settle step then calls
  `submit_sitting`. No stored `expires_at` is needed (amended 2026-12-10, while planning):
  the cascade above closes every item once the worst case has passed, so an abandoned
  sitting is submitted by the first request that finds it. An official still reviews before
  certifying.
- **Lazy expiry must be settled before anything reads a status.** An abandoned sitting stays
  `IN_PROGRESS` until something touches it, and that is exactly what blocks re-enrolment
  today (`CLAUDE.md`, open question 7). So `settle(sitting)`, which applies the rules above
  and submits an expired sitting, runs first on every path that decides from `status`:
  `enrol`'s `ALREADY_ENROLLED` check, the review list and the runner itself. A management
  command, `settle_sittings`, settles every open sitting, for a cron job or by hand.
  *(My call.)*
- **Answers are final.** A second answer to a closed item is refused. `record_response`
  overwrites today, so the runner's guard sits in front of it.

## Design

### Where the rules live

`exams/runner.py` is **pure**: it imports no Django and touches no database, like
`scoring/`, and takes `now` as an argument. Given an item's stored timestamps, its
`video_seconds`, the frozen timings and `now`, it returns the phase, the remaining time and
what to close. Every deadline rule in this document is in that one file.

Thin Django views load rows, call the runner, write the closures and respond. They own no
rule.

### What is stored, and what is frozen

On `SittingItem`: `video_started_at` (null until playing) and, when closed, `closed_at` and
`closed_reason` (`ANSWERED`, `EXPIRED`, `FORFEITED`). `opened_at` is not stored: it is the
previous item's `closed_at`, or `Sitting.started_at` for the first. Nothing is added to `Sitting` beyond the frozen timings.

**The timings are frozen at start, like everything else (F1).** `start_sitting` copies
`prep_seconds`, `lead_in_seconds`, `score_seconds` and `grace_seconds` onto the sitting, and each routine's
`video_seconds` into the item's snapshot. Editing the exam or a routine afterwards must not
change a sitting in progress. The four timings are fields on `Exam`, as data, not
literals; their real values are SAGF's call, and the sample data uses invented ones.

`Routine` gains a video length in seconds. Whether an official types it or it is read from
the file at upload is the builder's call; either way it is stored, because the server must
not depend on the browser to say how long a video is.

**`prep_seconds` exists because of a race found while planning.** The files cannot be
fetched before the sitting starts, since the gate needs the frozen items, but the first
lead-in must not run while five videos download. So the first item opens `prep_seconds`
after `started_at`, and the browser fetches all five blobs inside that window ("Preparing,
3 of 5"). Every later fetch is already cached.

### The JSON API

A Django view serves the page shell at `/sitting/<id>/`, `login_required`, for the
sitting's own judge only. Under it, JSON, same origin, session cookie, CSRF token sent in
an `X-CSRFToken` header:

| request | does |
|---|---|
| `POST …/begin/` | `start_sitting`, for a `PENDING` sitting |
| `POST …/resume/` | loads the state. If the item is `PLAYING` it closes it `FORFEITED`. A POST because it changes state |
| `POST …/start/` | stamps `video_started_at` and returns the remaining times |
| `POST …/answer/` | records the mark if the server finds the deadline not yet passed |

Every response is `{phase, position, total, apparatus, aspect, remaining_ms}`. **Never the
expert score, the marking table or the bands.** `remaining_ms` is a duration, not a
timestamp: the browser's clock may be wrong by minutes, so React counts down from the
moment it received the response, using `performance.now()`.

An unknown sitting, someone else's sitting and a sitting not `IN_PROGRESS` all answer the
same way (404), so the API does not reveal which sittings exist.

### Delivering the video

`GET …/video/<routine_id>/` serves a routine's file only to the sitting's own judge, while
the sitting is `IN_PROGRESS`, and only a routine in that sitting's items. It is keyed by
routine, not position, so twenty viewings share five downloads and the cache hits. The browser fetches
the five distinct files the exam uses, once each (twenty viewings share five downloads),
with `fetch`, reads each with `Response.blob()` and plays it from
`URL.createObjectURL(blob)`. The `<video>` has no controls. All five are
fetched during the prep window. The legacy files are 0.4 to 10.7 MB, so five fit
in memory.

### The React island

`rhythmic/frontend/`: Vite, React and TypeScript, built into Django's static files and
served by Django. In development, `vite build --watch`, not Vite's own server: a second
port would need CSRF origin exceptions for HMR the project does not need. *(My call.)*

The runner's state is a `useReducer` with one action per server response and one for each
tick. The reducer is a pure function and is where the tests are. Components render the
current phase: a lead-in with a Start button and countdown, a video, a score input with a
countdown, and a finished screen. The score input is a text field with no client-side
parsing beyond a convenience; the server stores the string and `to_decimal` judges it at
marking (F3, F4).

## Testing

- **`runner.py`:** a table of `(stored timestamps, now)` to phase, including both edges of
  every deadline and the cascade after a long absence. Written first and shown red; the
  catalogue gains an entry per rule.
- **Views:** Django test client. Not someone else's sitting; not a closed item; a late
  answer refused and not recorded; a reload during `PLAYING` forfeits; a reload during
  `SCORING` does not; the response never contains the marking key. Every assertion reads
  rows, not the response (F1's lesson).
- **The reducer:** Vitest, with fake timers.
- **The first real browser run is a task of its own**, as Task 6 of sign-in was. Three
  defects there passed 446 tests because every test supplied what the browser would have.

## Constraints

- Postgres and Django as built; no new service. No websocket layer.
- `Decimal` for marks; the runner never parses a mark.
- Times are the server's `timezone.now()`; none is trusted from the client.
- The tutoring rule applies: Altus writes the code. This document is the plan's input.

## Risks to check in a browser, not by reasoning

- **Autoplay.** A countdown that starts a video with no click may be blocked, especially
  in Safari. The Begin button provides one user gesture, which should be enough in
  Chrome and Edge. To be confirmed on each browser the SAGF will use.
- **Memory** on a low-end machine holding five blobs.
- **A second tab** counts as a reload, and forfeits an item that is `PLAYING`. This is
  consistent with the rule, but surprising.

## Left to the builder

The migration's exact shape; how a routine's length is entered; the three timing values'
samples; the component names; the build's static-files wiring; how views are tested at a
chosen time (an injected `now` is preferred to a time-travel dependency).

## Calls I made, for checking

1. The lead-in is server-bounded.
2. Expiry is lazy, with `closed_at` set to the deadline.
3. ~~`expires_at`~~ Dropped while planning: the cascade makes it redundant.
4. Build with `vite build --watch`, not the Vite dev server.
5. The video endpoint serves only the signed-in judge's own started sitting.
6. All unknown or foreign sittings answer 404.
7. `settle` runs before `enrol`'s already-enrolled check and the review list, with a
   `settle_sittings` command. This touches `exams/enrolment.py`, outside the runner.
