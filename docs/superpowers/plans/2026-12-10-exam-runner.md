# The exam runner Implementation Plan

> **How this plan is run.** Altus writes every line of implementation code and every test;
> Claude reviews, mutates, and writes the sweep catalogue (`CLAUDE.md`). So each task is
> "tests first, shown red, then the code", and ends with a review gate. Generated files
> (migrations, the Vite scaffold) are Claude's. The skills' execution-method choice does
> not apply here for that reason.

**Goal:** A judge sits the practical exam in the browser: twenty timed items, every
deadline decided by the server.

**Architecture:** A pure Python package `runner/` decides each item's phase from stored
timestamps; `exams/running.py` applies those decisions to the database; thin JSON views
expose them; a React island displays the server's state and counts down from the
durations it is sent.

**Tech Stack:** Django 6.1, Postgres, Vite, React, TypeScript, Vitest.

**Spec:** `docs/superpowers/specs/2026-12-10-exam-runner-design.md`

## Global Constraints

- **The server is the only clock.** Every deadline comes from `timezone.now()` and stored
  timestamps. Nothing in a request body is a time.
- **No answer is recorded as no answer.** The runner never writes `"0"` for a blank.
  `submit_sitting` already scores a missing response 0%.
- **Nothing marking-related reaches the browser.** No expert score, marking table or grade
  band, in any response.
- **Intervals are half-open: `[start, end)`.** At exactly the deadline the item is closed.
- **`runner/` imports nothing from Django and touches no database.** Enforced by ruff
  `TID251` in `runner/ruff.toml` and `tests/runner/ruff.toml`, the same pair of files
  `scoring/` has, with identical banned-api lists.
- **Functions take `now` as an argument**, defaulting to `timezone.now()` only at the
  Django layer. Tests pass a time; there is no time-travel dependency.
- **Timings are data**, fields on `Exam`, frozen onto the sitting at start (F1).
- **Reading a related row's status is how a stale guard happens.** Read `sitting_id`, not
  `item.sitting.status` (`exams/CLAUDE.md`, Task 8).
- **Answers, starts and forfeits run inside `transaction.atomic()` on a `select_for_update`
  of the sitting**, re-read, never trusting the instance passed in.
- **Python gate:** end of task `../.venv/bin/python tools/mutation_sweep.py --changed`;
  plan close, the bare run. **TypeScript has no sweep:** every test is shown red by
  breaking the code, and Claude does that by hand.
- **Commits:** scope `exams` for Tasks 1–8, `frontend` for 9–11, `docs` for 12–13.
- **Run tests with `env -u DJANGO_DEBUG`**, from `rhythmic/`.

## Review Focus

1. **`start` sent twice** (double click, two tabs). The second must be refused and must
   **not** restamp `video_started_at`; a restamp is extra time. Pinned in Task 5.
2. **An answer at the boundary, and a second answer.** One second before the deadline is
   recorded; at the deadline it is refused and recorded nowhere; a second answer to a
   closed item is refused. Pinned in Tasks 2 and 5.
3. **Downloads slower than `prep_seconds`.** Start stays disabled until all five blobs are
   ready; if the prep window passes first, item 1 lapses. The plan can only surface this in
   the first real browser run (Task 12), so the run measures it.
4. **The browser's clock is wrong by minutes.** The display counts down from a duration and
   the moment it arrived, never from a timestamp. Pinned in Task 10.
5. **The response leaks the key.** The payload's key set is asserted exactly, and the
   expert score is searched for in the whole body. Pinned in Task 7.

Not a task, but worth knowing: in `DEBUG`, `urls.py` serves `media/` to anyone, so the
gated video endpoint is the only gate in production, not in development.

---

## File structure

```
rhythmic/runner/__init__.py            empty                                            Task 2
rhythmic/runner/ruff.toml              the framework ban                                Task 2
rhythmic/runner/rules.py               phases, deadlines, the settle cascade — pure     Tasks 2–3
rhythmic/exams/models/definition.py    Exam timings                                     Task 1
rhythmic/questions/models.py           Routine.video_seconds                            Task 1
rhythmic/exams/models/sitting.py       SittingItem clock fields; Sitting timings        Task 4
rhythmic/exams/freeze.py               freezes timings and video length                 Task 4
rhythmic/exams/running.py              settle, start_item, answer_item, resume, state   Tasks 5–6
rhythmic/exams/enrolment.py            settles before the already-enrolled check        Task 6
rhythmic/exams/admin.py                review list settles first                        Task 6
rhythmic/exams/management/commands/settle_sittings.py                                   Task 6
rhythmic/exams/runner_views.py         page shell, JSON endpoints, the video gate       Tasks 7–8
rhythmic/exams/urls.py                 mounted at sitting/                              Task 7
rhythmic/exams/templates/exams/sitting.html   mounts the island                         Task 7
rhythmic/frontend/                     Vite + React + TypeScript                        Tasks 9–11
rhythmic/exams/static/exams/runner/    the build's output, git-ignored                  Task 9
rhythmic/tests/runner/                 test_rules.py (+ __init__.py, ruff.toml)         Tasks 2–3
rhythmic/tests/exams/                  test_timings.py, test_running.py, test_runner_api.py, test_runner_video.py
```

---

## Task 1: The timings and the video length

**Files:** Modify `exams/models/definition.py` (`Exam`), `questions/models.py`
(`Routine`), `exams/admin.py`, `questions/admin.py`, `exams/management/commands/load_samples.py`,
`docs/schema.html`. Migrations: Claude generates. Test: `tests/exams/test_timings.py`.

**Interfaces:**
- Produces: `Exam.prep_seconds`, `.lead_in_seconds`, `.score_seconds`, `.grace_seconds`
  (`PositiveSmallIntegerField(null=True, blank=True)`); `Routine.video_seconds`
  (`PositiveIntegerField(null=True, blank=True)`). A `CheckConstraint`
  `ck_practical_exam_has_timings`: a practical exam has all four timings set. A theory exam
  may leave them null.

- [ ] **Step 1: Write the failing tests.** The constraint is DDL, so it is tested through
  the database (`IntegrityError` inside `transaction.atomic()`), and the migration's
  mutant needs `--create-db` (`mutation-sweep` skill).

| test | asserts |
|---|---|
| `test_a_practical_exam_needs_all_four_timings` | parametrized over each of the four set to `None` in turn: saving raises `IntegrityError` |
| `test_a_theory_exam_needs_no_timings` | a theory exam with all four null saves, and re-reads null |
| `test_the_samples_carry_timings_and_lengths` | after `load_samples`, the practical exam has four non-null timings and all five routines a `video_seconds`; run with the rows absent first |

- [ ] **Step 2: Run, see them fail.** Step 3: add the fields and the constraint; Claude
  generates the migration; both admins show the new fields (`questions/admin.py`'s routine
  form too); `load_samples` sets invented values and a length per routine. Step 4: suite,
  ruff. Step 5: commit `feat(exams): store the runner's timings and each video's length`.
  Body: why the server needs the length (it must not ask the browser how long a video is).

**Existing rows (found 2026-12-11).** About 35 `Exam.objects.create(kind=...PRACTICAL)`
calls in `tests/exams/` and `tests/accounts/` carry no timings, so the constraint turns
them red. Give them one shared `TIMINGS` dict in `tests/timings.py` and pass `**TIMINGS`;
do not add model `default=`s, which would be timings as Python literals. A development
database already holding sample rows will refuse the migration: `flush`, `migrate`,
`load_samples`.

**Review gate (Claude).** Mutants: constraint dropped; one timing left off the constraint;
a sample length left null. The walkthrough test's literals are unaffected: confirm it still
passes.

## Task 2: The phase rules, pure

**Files:** Create `runner/__init__.py`, `runner/ruff.toml`, `runner/rules.py`,
`tests/runner/__init__.py`, `tests/runner/ruff.toml`, `tests/runner/test_rules.py`.
Modify `tools/mutation_sweep.py` (Claude: a `RUNNER_TESTS` list, a `"runner"` scope, the
list in `TEST_PATHS`).

**Interfaces:**
- Produces, all in `runner/rules.py`:
  - `class Phase(enum.Enum)`: `PREPARING`, `LEAD_IN`, `PLAYING`, `SCORING`, `CLOSED`.
    `PREPARING` is `now < opened_at`, which only the first item can ever be in.
  - `class CloseReason(enum.Enum)`: `ANSWERED`, `EXPIRED`, `FORFEITED`, values the strings
    `"answered"`, `"expired"`, `"forfeited"`.
  - `@dataclass(frozen=True) class Timings`: `prep: int`, `lead_in: int`, `score: int`,
    `grace: int` (seconds).
  - `@dataclass(frozen=True) class Item`: `video_seconds: int`,
    `video_started_at: datetime | None = None`, `closed_at: datetime | None = None`,
    `closed_reason: CloseReason | None = None`.
  - `@dataclass(frozen=True) class Reading`: `phase: Phase`, `remaining: timedelta | None`.
  - `deadline(item: Item, opened_at: datetime, timings: Timings) -> datetime`: the instant
    from which the item is expired. Before the video starts,
    `opened_at + lead_in + grace`; after,
    `video_started_at + video_seconds + score + grace`.
  - `read(item: Item, opened_at: datetime, timings: Timings, now: datetime) -> Reading`.

- [ ] **Step 1: Write the failing tests**, a table in `test_rules.py` with video 30 s,
  `Timings(prep=20, lead_in=10, score=15, grace=2)`, `opened_at = O`, started at `S`.
  Every row asserts the phase **and** the remaining time as literals (the grade-name rule:
  assert the value, not that two values differ).

| row | now | expect |
|---|---|---|
| before the item opens | `O - 5` | `PREPARING`, remaining 5 s |
| lead-in, early | `O + 3` | `LEAD_IN`, remaining 7 s |
| lead-in, in grace | `O + 11` | `LEAD_IN`, remaining 0 s (grace is invisible) |
| lead-in, lapsed | `O + 12` | `CLOSED`, none |
| playing, first second | started `S`, now `S` | `PLAYING`, remaining 30 s |
| playing, last second | now `S + 29` | `PLAYING`, remaining 1 s |
| scoring begins | now `S + 30` | `SCORING`, remaining 15 s |
| scoring, in grace | now `S + 46` | `SCORING`, remaining 0 s |
| scoring, lapsed | now `S + 47` | `CLOSED`, none |
| already closed | `closed_at` set | `CLOSED`, whatever `now` is |

  Plus `test_deadline_before_and_after_the_video_starts`: `O + 12` and `S + 47` as literals.

- [ ] **Step 2: Run, see them fail** (`ModuleNotFoundError: runner`). Step 3: write
  `rules.py`. `read` is the deadline arithmetic and nothing else. Both ruff files copy
  `scoring/`'s, with `runner/` in the messages; check with `ruff check --no-cache`. Step 4:
  suite, ruff. Step 5: commit `feat(exams): decide an item's phase from its timestamps`.

**Review gate (Claude).** Mutants, one per edge: `<` to `<=` in each of the three
comparisons and in the prep check; `+ grace` dropped from either deadline; remaining not clamped at zero;
`video_seconds` not added; a closed item reading as live.

## Task 3: Settling a whole sitting, pure

**Files:** Modify `runner/rules.py`, `tests/runner/test_rules.py`.

**Interfaces:**
- Consumes: `Item`, `Timings`, `read`, `deadline` (Task 2).
- Produces: `@dataclass(frozen=True) class Closure`: `index: int`, `closed_at: datetime`,
  `reason: CloseReason`; and
  `settle(items: Sequence[Item], started_at: datetime, timings: Timings, now: datetime) -> list[Closure]`:
  walks the items in order, closing every one whose deadline has passed, and stops at the
  first that is still live. The first item opens at `started_at + timings.prep`; each later
  item opens at the previous one's `closed_at`. A closed item is skipped and passes its
  `closed_at` on. A closure's `closed_at` is the **deadline**, never `now`.

- [ ] **Step 1: Write the failing tests.** Five items of 30 s, the Task 2 timings, the
  sitting started at `T`:

| test | asserts |
|---|---|
| `test_nothing_to_close_while_the_first_lead_in_runs` | `now = T + 25`: `[]` |
| `test_an_abandoned_sitting_closes_every_item_in_order` | nothing started, `now` a day later: five closures, all `EXPIRED`, `closed_at` equal to `T+32`, `T+44`, `T+56`, `T+68`, `T+80` as literals (prep 20 + 12 each) |
| `test_closing_stops_at_the_live_item` | `now = T + 50`: items 0 and 1 close at `T+32`, `T+44`; item 2 (opened `T+44`, lapses `T+56`) is live, so two closures |
| `test_an_answered_item_passes_its_close_time_on` | item 0 closed `ANSWERED` at `T+25`: item 1 opens at `T+25`, so it lapses at `T+37`, not `T+44` |
| `test_a_playing_item_is_not_closed` | item 0 started at `T+22`, `now = T+40`: `[]` |
| `test_a_scoring_item_lapses_at_its_own_deadline` | item 0 started `T+22`, `now = T+80`: item 0 closes at `T+22+47`, then item 1 at +12 |
| `test_settling_twice_closes_nothing_more` | feeding the closures back in as closed items returns `[]` |

- [ ] **Step 2: Run, see them fail.** Step 3: implement `settle` as a loop over `read`/
  `deadline`; no recursion. Step 4: suite, ruff. Step 5: commit
  `feat(exams): settle every lapsed item of a sitting in order`. Body: why `closed_at` is
  the deadline (the next lead-in is measured from the true time, not from when a request
  arrived).

**Review gate (Claude).** Mutants: `closed_at = now`; the chain restarts from `started_at`
for every item; the loop does not stop at the live item; an already-closed item is
re-closed; prep not added to the first item.

## Task 4: Persisting the clock

**Files:** Modify `exams/models/sitting.py`, `exams/freeze.py`; tests in
`tests/exams/test_freeze.py` (the existing file). Claude generates the migration.

**Interfaces:**
- Produces: `SittingItem.video_started_at` (nullable), `.closed_at` (nullable),
  `.closed_reason` (`CharField`, blank, choices `answered`/`expired`/`forfeited`);
  `Sitting.prep_seconds`, `.lead_in_seconds`, `.score_seconds`, `.grace_seconds`
  (nullable); a `video_seconds` key inside a practical item's `question_snapshot["routine"]`;
  `class RoutineHasNoVideoLength(Exception)` in `exams/freeze.py`.
- A `CheckConstraint`: `closed_at` and `closed_reason` are both set or both null.

- [ ] **Step 1: Write the failing tests** (rows, re-queried, never the instance):

| test | asserts |
|---|---|
| `test_starting_freezes_the_timings` | after `start_sitting`, the sitting row holds the exam's four timings; **then edit the exam's timings**, and the sitting row is unchanged |
| `test_starting_freezes_each_video_length` | the item's `question_snapshot["routine"]["video_seconds"]` equals the routine's; edit the routine afterwards, the item is unchanged |
| `test_a_routine_with_no_length_stops_the_start` | `RoutineHasNoVideoLength`, and **no** items and the sitting still `PENDING` |
| `test_a_started_sitting_has_open_items` | every item has `video_started_at`, `closed_at` and `closed_reason` empty |
| `test_a_close_needs_both_time_and_reason` | setting only one raises `IntegrityError` |

- [ ] Steps 2–5: red, implement, suite, commit
  `feat(exams): freeze the timings and give each item a clock`.

**Review gate (Claude).** Mutants: the timings copied after the exam is edited (read live);
video length read from the live routine; the missing-length guard removed; the constraint
dropped (migration, `--create-db`).

## Task 5: Acting on the clock

**Files:** Create `exams/running.py`, `tests/exams/test_running.py`.

**Interfaces:**
- Consumes: `runner.rules` (Tasks 2–3), `submit_sitting`.
- Produces, in `exams/running.py`, all taking `now: datetime | None = None`:
  - `settle(sitting: Sitting, now=None) -> None`: applies `runner.settle` to the stored
    items; when every item is closed, calls `submit_sitting`. A sitting not `IN_PROGRESS` is
    left alone.
  - `start_item(sitting: Sitting, now=None) -> None`: stamps `video_started_at` on the open
    item. Raises `NotInLeadIn` otherwise, **including a second call**.
  - `answer_item(sitting: Sitting, mark: str, now=None) -> None`: records the mark through
    `record_response` and closes the item `ANSWERED` at `now`. Raises `NotScoring` outside
    the score window.
  - `resume(sitting: Sitting, now=None) -> None`: settles; then, if the open item is
    `PLAYING`, closes it `FORFEITED` at `now`.
  - `class NotInLeadIn(Exception)`, `class NotScoring(Exception)`.
  - Each runs in `transaction.atomic()` on a `select_for_update` of the sitting, and settles
    first.

- [ ] **Step 1: Write the failing tests.** Build a started sitting; pass `now`; read rows.

| test | asserts |
|---|---|
| `test_starting_stamps_the_time_it_was_asked` | `video_started_at == now`, re-read |
| `test_a_second_start_is_refused_and_does_not_restamp` | `NotInLeadIn`; the stamp unchanged (Review Focus 1) |
| `test_start_during_prep_is_refused` | `now` before the first item opens: `NotInLeadIn`, stamp still null |
| `test_a_mark_is_recorded_and_closes_the_item` | `response == {"answer": "7.5"}`, `closed_reason == "answered"`, `closed_at == now` |
| `test_a_mark_one_second_before_the_deadline_is_recorded` | accepted (Review Focus 2) |
| `test_a_mark_at_the_deadline_is_refused_and_not_recorded` | `NotScoring`; `response is None` re-read |
| `test_a_second_mark_is_refused` | `NotScoring`; the first answer kept |
| `test_a_blank_is_never_written_as_zero` | let an item expire: `response is None`, and after submission `percentage == 0` |
| `test_a_reload_while_playing_forfeits_the_item` | `closed_reason == "forfeited"`, `closed_at == now` |
| `test_a_reload_while_scoring_changes_nothing` | the item stays open, the stamp unchanged |
| `test_a_reload_in_the_lead_in_changes_nothing` | likewise |
| `test_settling_submits_when_the_last_item_closes` | the sitting row is `SUBMITTED`, results exist |
| `test_an_abandoned_sitting_is_submitted_by_the_next_request` | nothing ever started, `now` a day later: `SUBMITTED`, every item `expired`, every `percentage` 0 |
| `test_acting_on_a_submitted_sitting_changes_nothing` | no exception, no new rows |

- [ ] Steps 2–5: red, implement, suite, commit `feat(exams): act on a sitting's clock`.
  Body: why every function re-reads the sitting (a stale instance once accepted an answer
  into a submitted paper).

**Review gate (Claude).** Mutants: the `NotInLeadIn` guard removed; the stamp overwritten
on a second start; `now` used where the deadline belongs; the answer check `<=`; a literal
`"0"` written on expiry; the reload forfeiting while scoring; settle not submitting;
`select_for_update` removed (untested by design, like Task 4's race).

## Task 6: Settle before anything reads a status

**Files:** Modify `exams/enrolment.py`, `exams/admin.py` (`review_view`); create
`exams/management/commands/settle_sittings.py`; tests in `tests/exams/test_enrolment.py`,
`tests/exams/test_running.py` and `tests/exams/test_admin.py`.

**Interfaces:**
- Consumes: `exams.running.settle`.
- Produces: `settle_sittings` management command: settles every `IN_PROGRESS` sitting and
  prints how many it submitted.

- [ ] **Step 1: Write the failing tests:**

| test | asserts |
|---|---|
| `test_an_abandoned_sitting_no_longer_blocks_enrolment` | an `IN_PROGRESS` sitting whose time is long past: `enrol` for the same exam succeeds, and the old sitting row is `SUBMITTED`. Run first with a **live** sitting (not past): `ALREADY_ENROLLED` |
| `test_the_review_list_includes_an_abandoned_sitting` | it appears after settling, and not before the request |
| `test_the_command_settles_every_open_sitting` | two abandoned, one live: output reports two, rows agree |

- [ ] Steps 2–5, commit `feat(exams): settle expired sittings before they are read`. Body:
  open question 7 and what it cost.

**Review gate (Claude).** Mutants: the settle call removed from `enrol`, from the review
view, and the command settling nothing. Edit the `CLAUDE.md` open question 7 to resolved.

## Task 7: The JSON API

**Files:** Create `exams/runner_views.py`, `exams/urls.py`,
`exams/templates/exams/sitting.html`, `tests/exams/test_runner_api.py`. Modify
`config/urls.py` (mount `exams/urls.py` at `sitting/`).

**Interfaces:**
- Consumes: `exams.running` (Task 5).
- Produces: URLs (names in brackets) under `/sitting/<int:pk>/`: `""` the page shell
  (`runner_page`, GET, `@login_required`, `@ensure_csrf_cookie`), `begin/`
  (`runner_begin`), `resume/` (`runner_resume`), `start/` (`runner_start`), `answer/`
  (`runner_answer`), all POST. `exams.running.state(sitting: Sitting, now=None) -> dict`.
- **Every JSON response is exactly** `{"phase", "position", "total", "apparatus", "aspect",
  "remaining_ms", "video"}`; `video` is `{"routine": int, "url": str}` or `null`. Phase is
  one of `preparing`, `lead_in`, `playing`, `scoring`, `finished`. The answer body is
  `{"mark": "<string>"}`.
- A wrong-phase action on your own sitting answers **409** with the current state. An
  unknown sitting, someone else's, and `begin` on a started sitting answer **404**.

- [ ] **Step 1: Write the failing tests** (client, signed-in judge; assert on rows):

| test | asserts |
|---|---|
| `test_the_page_needs_a_signed_in_judge_on_their_own_sitting` | anonymous 302; a **signed-in other judge** 404; an official 404 (a non-staff-only decorator fails the official case) |
| `test_begin_starts_the_sitting` | row `IN_PROGRESS`; response phase `preparing` |
| `test_the_payload_has_exactly_these_keys` | `set(response.json()) == {...}` |
| `test_the_payload_never_carries_the_marking_key` | the expert score of the first item, as a string, is **not in** `response.content`; run with a known score first to confirm the sitting really holds it |
| `test_start_and_answer_follow_the_phases` | start then answer in the right moments; recorded rows agree |
| `test_a_wrong_phase_action_is_409_and_changes_nothing` | answer in the lead-in: 409, `response is None` re-read |
| `test_a_post_without_a_csrf_token_is_refused` | `Client(enforce_csrf_checks=True)`: 403 |
| `test_remaining_is_a_duration` | `remaining_ms` is an `int` and is not a timestamp-sized number |

  For the clock, patch the one `timezone.now` the views call (`runner_views.timezone`), not
  a library.

- [ ] Steps 2–5, commit `feat(exams): expose the runner as JSON for the island`. Body: why
  `resume` is a POST.

**Review gate (Claude).** Mutants: `login_required` swapped for staff-only logic; the
sitting looked up without `judge=request.user`; a key added to the payload; the marking
key added; `ensure_csrf_cookie` removed; `csrf_exempt` added.

## Task 8: Delivering the video

**Files:** Modify `exams/runner_views.py`, `exams/urls.py`; create
`tests/exams/test_runner_video.py`.

**Interfaces:**
- Produces: `GET /sitting/<int:pk>/video/<int:routine_id>/` (`runner_video`). A routine is
  served only when it appears in an item of this sitting at a position at most the open
  item's position plus one, to the sitting's own judge, while `IN_PROGRESS`. Anything else
  is 404. `Content-Type: video/mp4`, `Cache-Control: private`.

- [ ] **Step 1: Write the failing tests:**

| test | asserts |
|---|---|
| `test_the_judge_gets_the_bytes_of_a_routine_in_their_sitting` | status 200 and the body equals the stored file's bytes (use the sample file's content, not its length) |
| `test_another_judge_gets_404` | a signed-in judge with no claim |
| `test_a_routine_from_another_exam_gets_404` | a routine that is in no item of this sitting |
| `test_a_pending_or_submitted_sitting_gets_404` | both statuses |
| `test_a_routine_far_ahead_is_not_yet_served` | an item at position 12 while the open item is position 1: 404; then settle forward and it is served |
| `test_one_routine_in_four_items_is_one_url` | the payload's `video.url` is identical for items 1 and 6 |

- [ ] Steps 2–5, commit `feat(exams): serve exam video only to the sitting that owns it`.

**Review gate (Claude).** Mutants: no ownership check; the position window removed; the
status check removed; `private` dropped.

## Task 9: The front-end scaffold

**Files:** Create `rhythmic/frontend/` (Claude runs the Vite generator, a chore), modify
`exams/templates/exams/sitting.html`, `.gitignore`, `readme.md`.

**Interfaces:**
- Produces: `npm run build` writes `exams/static/exams/runner/runner.js` and `runner.css`
  with **fixed names** (no hashed manifest); `npm run watch` is `vite build --watch`;
  `npm test` is Vitest; strict TypeScript. The template loads both files with `{% static %}`
  and mounts at `<div id="root">`.

- [ ] **Step 1: Claude scaffolds** Vite, React, TypeScript, Vitest and Testing Library;
  `frontend/` is committed, the build output is ignored. Altus runs `npm install`.
- [ ] **Step 2: Write the failing test** (Altus): `tests/exams/test_runner_api.py` gains
  `test_the_page_loads_the_built_bundle`: the shell's HTML contains the two static URLs
  and `id="root"`. Run with the template's references removed first.
- [ ] **Step 3:** Altus edits the template. **Step 4:** `npm run build`; open
  `/sitting/<id>/` and see the placeholder from the generator rendered by Django.
- [ ] **Step 5: Commit** `feat(frontend): mount a built React island on the sitting page`.

**Review gate (Claude).** Run `npm test` and `npm run build` from a clean checkout of the
commit. Confirm the ignore rule leaves no built file tracked.

## Task 10: The reducer

**Files:** Create `frontend/src/state.ts`, `frontend/src/state.test.ts`.

**Interfaces:**
- Produces: `type ServerState` (the Task 7 payload); `type State`; `type Action =
  { type: "server"; payload: ServerState; receivedAt: number } | { type: "tick"; now: number } | { type: "failed"; message: string }`;
  `initialState`; `reduce(state: State, action: Action): State`; and
  `displayMs(state: State): number`, the remaining time the screen shows.

- [ ] **Step 1: Write the failing tests** (Vitest, `performance.now()` values as plain
  numbers; the reducer takes the time in the action, so there is no real clock to fake):

| test | asserts |
|---|---|
| a server payload sets the phase and remaining | each phase maps one-to-one |
| `displayMs` counts down from the moment of receipt | 15 000 ms received at 1 000, now 6 000: 10 000 |
| it clamps at zero | now far later: 0, never negative |
| a **wrong wall clock cannot matter** | the same payload and the same elapsed time give the same display whatever `Date.now()` returns (Review Focus 4) |
| a newer payload replaces the countdown | no accumulation across payloads |
| `failed` keeps the last state and records the message | the screen can still show the candidate where they were |
| `finished` stops ticking | `displayMs` is 0 |

- [ ] Steps 2–5: red, implement, `npm test`, commit `feat(frontend): the runner's state as a reducer`.

**Review gate (Claude).** By hand, each shown red: the elapsed time subtracted twice;
`Date.now()` used in `displayMs`; the clamp removed; the payload merged instead of
replaced.

## Task 11: The island

**Files:** Create `frontend/src/api.ts`, `frontend/src/videos.ts`, the components under
`frontend/src/`, and their tests. Modify `frontend/src/main.tsx`.

**Interfaces:**
- Produces:
  - `api.ts`: `post(path: string, body?: object): Promise<ServerState>`, sending the
    `X-CSRFToken` header read from the `csrftoken` cookie; a 409 resolves with the state it
    carries, any other failure rejects.
  - `videos.ts`: `loadVideo(url: string): Promise<string>`, using `fetch`, `Response.blob()`
    and `URL.createObjectURL`, cached by `url`; `preload(urls: string[]): Promise<void>`
    with a progress callback.
- Screen behaviour:

| phase | the screen shows | the island does |
|---|---|---|
| `preparing` | "Preparing, n of 5"; no Start | preloads all five; Start enables when all are ready |
| `lead_in` | apparatus, aspect, position of total, countdown, **Start** | at zero, or on click, posts `start/` |
| `playing` | the video, **no controls**, no seeking | plays from the blob; nothing else |
| `scoring` | a text input, the countdown | **Enter** posts `answer/`; at zero posts `resume/` to learn the close |
| `finished` | "Your sitting has been submitted." | nothing; no result is shown |

  On page load the island posts `resume/` first, never `begin/`.

- [ ] **Step 1: Write the failing tests** with Testing Library and fake timers:
  Start is disabled until preload resolves; clicking Start posts `start/` once even if
  clicked twice; the `<video>` has no `controls` attribute; the score input submits the
  string as typed and never a parsed number; a 409 shows the server's state; load posts
  `resume/` and not `begin/`. A **positive control** for each "absent" assertion.
- [ ] Steps 2–5: red, implement, `npm test`, `npm run build`, commit
  `feat(frontend): the exam runner screen`.

**Review gate (Claude).** By hand: the double-click guard removed; `controls` added; the
parse added; load posting `begin/`.

## Task 12: The first real browser run

Not code. This is Task 6 of the sign-in plan over again: three defects there passed 446
tests because every test supplied what the browser would have.

- [ ] **Altus:** in Chrome **and** Edge, load the samples, enrol the sample judge, sign in
  as that judge in a private window, sit all twenty items with `npm run watch` running.
  Then, deliberately: reload during a video; reload during scoring; click Start twice; open
  a second tab mid-video; let one score window run out; close the tab mid-sitting, wait out the worst case, and enrol
  again; throttle the network in dev tools to see whether five blobs fit in
  `prep_seconds`; try Safari if available (autoplay).
- [ ] **Claude:** write up what was found (the plan's Global Constraints is where the last
  one went), fix what the run exposes as new tasks with tests first, and add a section to
  `docs/developer-guide.md`, "Sit the practical in the browser", and the Node setup to the
  readme. Replay the guide's `>>>` lines with `run.py` (memory).

## Task 13: Sweep and close

- [ ] Full sweep, suite, `npm test`, `npm run build`, `ruff check .`, `ruff format --check .`.
  No survivors.
- [ ] Claude updates `CLAUDE.md`: the state block, the new `runner/` boundary in Layout and
  Hard constraints, open question 7 resolved, and the next action.
