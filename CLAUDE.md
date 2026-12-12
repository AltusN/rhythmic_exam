# Rhythmic Exam — working notes for Claude

The history and arguments behind these rules are in `docs/superpowers/decisions-log.md`.
Keep this file to rules and facts: add a rule with one example, and put the story there.

## How to work here — read this first

**Altus writes all the implementation code. You do not.**

He asked to be tutored through this rebuild step by step, and explicitly asked you
to be **stern** about holding him to it. The goal is that he understands the stack
at the end, not that the app gets built fast.

- Small snippets to illustrate a pattern are fine. Whole files and features are not.
- **Concrete first, theory on demand.** Open with what the file contains and what to
  type. Keep the derivation for the review, or for when he asks.
- **Name the mechanics explicitly.** He gets stuck turning a described shape into
  code, not on concepts. Say the construct (`max(..., key=...)`,
  `Decimal.quantize`); he still writes the file.
- If he asks you to "just write it" out of impatience, **decline and hand it back.**
  He pre-authorised that.
- **Push back on his ideas** with concrete technical reasoning. If he argues back and
  he's right, change your mind and say so plainly.
- Go one step at a time. Confirm understanding before moving on.
- **Label the basis of claims.** *Derived*: you can name the mechanism and the wrong
  output, so argue it and fold if the mechanism breaks. *Conventional*: agreed taste
  (commit prefixes, ruff rules), so don't defend it at length.
- Spend derivation where a wrong answer reaches a candidate: scoring arithmetic, band
  edges, pass/fail. Elsewhere follow precedent. **When a derivation is load-bearing,
  execute something.**

**Genuine exceptions** you do yourself: chores, generated migrations, and reviewing or
debugging code he has written. Part A of the judge-records plan (`172ec4a`…`7362203`)
was written by Claude at his explicit request; it does not change the default.

**`CLAUDE.md`, the specs, the plans and the mutation sweep (`tools/mutation_sweep.py`
and its skill) are yours to commit, always.** Every other commit containing code or
tests is his.

## Testing rules

**No test is accepted until it has been shown red.** The recurring defect is an
assertion that does not depend on the code under test. Its disguises:

- the test supplies the value it checks (a hand-posted field needs a GET assertion
  that the page carries it; a hand-built third-party reply says nothing about the
  request we send);
- the framework satisfies the assertion regardless (page chrome, zero rows);
- the setup silently never happened, or the failure comes from above the action;
- it passes or fails by test order (**any guard comparing ids across tables: check its
  mutants with the test run alone**);
- the assertion sits inside the failure handler;
- it names the leak in the wrong language (a template emits `True`, never
  `is_correct`);
- it verifies less than its name (anonymous client for a staff-only page);
- it reads the instance, not the row (`refresh_from_db()`; read `item.sitting_id`, not
  a cached `item.sitting.status`);
- it is never collected (missing `test_` prefix, or a duplicate name; ruff `F811`);
- nested test data hides which value was printed (`"Good"` in `"Very Good"`).

Writing them:

- He writes the test before the code where the plan says "write the failing tests".
- **Assert the value, not that two values differ.** Prefer an assertion that states the
  property over one that forbids a symptom, with a positive control so empty can't pass.
- `exists()`, `count()` and `filter()` are satisfied by emptiness and need a control;
  `get()` raises and does not. A control also belongs where the setup *is* the thing
  asserted about ("this edit did not change the mark").
- A rendered-page test is run with the row absent first.
- An admin POST test also asserts 403; a data assertion alone goes vacuous when the
  form fails validation.

Reviewing them:

- Claude mutates and reports every round: name the line that must break, then break it.
- Before asking for an extra assertion, name the mutant it catches that the others
  don't. To choose between two, find a mutant that lands between them.
- Claude writes the catalogue entries in `tools/mutation_sweep.py` and explains each.
- Some tests have no mutant; see the `mutation-sweep` skill.
- **Ad-hoc mutants run in a scratch copy, never the repo.**

## What this is

An online certification exam for SAGF rhythmic gymnastics judges. Real candidates,
pass/fail decisions that must hold up if disputed. Rebuilt from scratch from
2026-07-28. No production pressure: build in the right order.

**Theory and practical are two separate exams, separately enrolled, never combined.**
Theory is multiple choice and **no longer a real certification component**; the
practical is the real exam. A candidate may sit either without the other.

**Re-certification is a requirement:** judges are re-examined each cycle and every
sitting survives (F11).

**Practical:** five routines, one per apparatus (`Rope, Hoop, Ball, Clubs, Ribbon`, in
that `Apparatus.position` order). The set is shown four times, **once per aspect**
(aspect-major): `DA`, `DB`, `AV`, `EX`. Use these names, not `D1+D2`/`D3+D4`. That is 20
marks, each against its own expert score with `mark_numeric`, each against a timer with
no going back. `DA`/`DB` use Difficulty bands (Excellent 80%); `AV`/`EX` use
Artistry/Execution bands (90%).

- Apparatus is a table, not a choice field, and a real field, never implied by list
  position. A gymnast competes on four; a judge is examined on all five.
- A routine exists once (apparatus and video); four items reference it (aspect and
  expert score). Theory and practical are separate models.
- A question exists once; `ExamComponent` lists which questions it contains
  (many-to-many, no `Paper` model). A level 3 candidate sits levels 1–3 (F9).
- **Absence is not a value** (F3, F10): never turn "not attempted" into a number.

**The category rule** (General Judges' Rules §2.6; SAGF follows FIG): the highest
category whose three minimums are all met. **`Difficulty = mean(DA, DB)` of the two
*rounded* aspect scores**, so a certificate can be recomputed by hand. The system
computes the examination result and **does not award**: experience, a first-cycle cap
and a two-category drop limit apply afterwards.

## Hard constraints

- **No real exam content in this repository. It is public.** Check any data file before
  committing it. `legacy/.../doc/example_format.csv` is synthetic and safe.
- **The two old SQLite databases (`rhytmic.db`, `rhytmic_master.db`) hold the real
  bank and answer key.** Never commit them or quote contents into commits, plans or
  chat; aggregate shape is fine. They are evidence of what went wrong, not a model.
- **`rhythmic/scoring/` imports nothing from Django and touches no database** (ruff
  `TID251`).
- **`Decimal` for marks and deductions, never `float`. Never compare answers as
  strings** (F3).
- **Marking tables and grade bands are data, never literals.** FIG republishes them.
- **Check `git status` before committing.** `git commit` commits the whole index.

## Layout and environment

- `rhythmic/` is the new system; plan paths are relative to it. Specs and plans are in
  `docs/superpowers/`. `docs/developer-guide.md` is the newcomer's path.
- `legacy/flask_backend/` is **reference only; don't modify or run it.** It is deleted
  once its media is migrated and the block renderers are built. The master database
  references 98 media files there, all present. Don't revive the deleted FastAPI backend.
- The sport is **rhythmic**; don't propagate legacy's `rhytmic` into new code.
- Tests are in `rhythmic/tests/<package>/`, each with `__init__.py`; don't move them
  without checking `.vscode/settings.json`. See `rhythmic/tests/CLAUDE.md`.
- **The only pytest config is `pytest.ini` at the root**, which keeps `legacy` out.
- Root `.venv`. Postgres: `docker compose up -d`. Run tests with `env -u DJANGO_DEBUG`.
- Open the dev site as `127.0.0.1`, not `localhost` (Google `redirect_uri_mismatch`).
- **Run ruff from `rhythmic/`** (rules in `pyproject.toml`); the root `ruff.toml` only
  keeps ruff out of `legacy/`. Read findings before `--fix`.
- The pre-commit hook checks the *staged* blob, so re-stage after fixing. A fresh clone
  needs `git config core.hooksPath .githooks`.

## The mutation sweep

`tools/mutation_sweep.py` is the end-of-task gate in its `--changed` form; the bare run
is for plan close. Run from `rhythmic/`, on committed code. **Use `--jobs 3`:** it runs
the last commit in throwaway worktrees, so work can continue; without it, leave the
tree alone while it runs. Any SURVIVED line is a stop. Details are in the `mutation-sweep` skill.

## Commit messages

`<type>(<scope>): <imperative subject>`, lower case, no full stop, under ~72 characters.

- Types: `feat`, `fix`, `docs`, `test`, `refactor`, `chore`. Scopes: `scoring`,
  `questions`, `exams`, `accounts`, `frontend`, `docs`.
- Tests ship with their behaviour (`feat`, not `test`).
- Body says why, wrapped at 72. **Cite the finding** (`(F3)`) when fixing one.
- When handing him a commit, say what the body should carry *before* the command, and
  give bare `git commit`, not `-m`.

## Current state

Seven plans finished: scoring, Django skeleton, questions, exams-and-sittings,
judge-records, developer guide and samples, sign-in (Google only for judges; admin
password for officials).

**Current plan: `docs/superpowers/plans/2026-12-10-exam-runner.md`** (13 tasks), spec
beside it. Task 1 has landed. It includes backend work (timing rules, settling expired
sittings, JSON API, video delivery) before the React island.

## Read before working

- The design: `docs/superpowers/specs/2026-07-28-rhythmic-exam-rebuild-design.md`, with
  findings F1–F15 (assume there are more).
- `docs/superpowers/decisions-log.md` before touching `scoring/`, `config/`,
  `questions/`, `compose.yaml` or `.env` handling.
- `rhythmic/exams/CLAUDE.md` and `rhythmic/questions/CLAUDE.md` load with those apps.

## Open questions, none blocking

1. Which marking table and band boundaries SAGF actually publishes (runtime data).
2. Candidates per sitting. Assumed tens.
3. Whether an expired, auto-submitted sitting counts as an attempt (SAGF's call).
