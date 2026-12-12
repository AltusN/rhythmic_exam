---
name: mutation-sweep
description: Use when running rhythmic/tools/mutation_sweep.py, adding mutants to its catalogue, or interpreting its SURVIVED/KILLED/UNAPPLIED verdicts — covers test scoping, which mutants need a fresh database, and where a claim actually lives.
---

# Running the mutation sweep

Run from `rhythmic/`:

```bash
../.venv/bin/python tools/mutation_sweep.py --changed       # end of task
../.venv/bin/python tools/mutation_sweep.py --changed=REF   # the same, from REF
../.venv/bin/python tools/mutation_sweep.py                 # plan close
../.venv/bin/python tools/mutation_sweep.py name ...        # named mutants
```

It breaks one claim at a time and checks that a test objects. A SURVIVED mutant is a
change to the code nobody noticed. It mutates the working tree: run it on committed code,
and don't edit or run tests until it finishes.

**`--jobs N` combines with any of the above** and lifts that restriction: it splits the
mutants across N throwaway worktrees of the last commit, each with its own test
database, then merges the remembered killers. It refuses uncommitted work under
`rhythmic/`, because a worktree would not contain it.

## Gating cheaply: remembered killers and `--changed`

Added 2026-11-08 (`36b3787`), when a gate passed thirty minutes. Measured: 85% of the run was
13 admin mutants at a median 71s, walking every exams file to reach a killer in the last one.

**The last killing test runs first**, from the git-ignored `.mutation_sweep.json`. An admin
mutant went from 73.4s to 2.0s. It only reorders the search, so it cannot change a verdict.
A remembered test that was renamed or deleted exits 4 and falls through to the normal search.

**`--changed` selects** mutants whose target changed since the last clean run, whose killer's
test file or a `conftest.py` above it changed, or that have no killer: new entries and earlier
survivors. It cannot see a test losing its teeth through a change to some other module it
relies on; the bare run at plan close is for that. Only a clean bare or `--changed` run records
`last_clean`, so a fresh clone needs one bare run, or `--changed=REF`.

**A new test file must be added to `EXAMS_TESTS` (or its app's list).** Left off, its tests
never run and every mutant it would kill reports SURVIVED. Task 11 lost an hour to that: 43
false survivors at 77s each. Suspect it when survivors are many and slow at the same time.

**Only exit codes 1 and 2 count as a kill.** 0 and 5 object to nothing; 3 and 4 mean pytest or
its arguments failed, and raise. Any non-zero used to be a kill, so a mistyped path would have
reported KILLED throughout.

**Stop a run with SIGINT or SIGTERM, never `kill -9`.** SIGTERM is translated to
KeyboardInterrupt so the `finally` restores the file. Before that, a `timeout` left a mutant in
the tree. Don't pipe it through `head` either: that ends the run early.

## Scoping and the survivor guard

**The sweep scopes each mutant to its app's tests, cheapest file first** (`86d24a4`). It ran
everything for every mutant and had started exceeding two minutes. The cost turned out to be
test selection, not the database — `--create-db` is only 0.6s dearer than `--reuse-db`, while
`test_admin` is 3.9s and `test_preview` 2.4s against 0.3-0.8s for every other file. Scoping
took an exams mutant from 6.2s to 0.7s and the whole run to 82s, verdicts unchanged.

**A mutant that survives its scope is re-run against everything before being reported**, and
that guard is the point. A KILLED verdict holds whatever the scope, because a test objected;
a SURVIVED verdict does not, because the killing test may not have run. Not parallelised
deliberately: the sweep mutates files in the working tree, so concurrent workers would each
need a git worktree and their own test database.

## Where to mutate, and which mutants need a fresh database

**Mutate where the claim actually lives, and know which ones need a fresh database.**
A `UniqueConstraint` or `CheckConstraint` is DDL: it must be mutated in the
**migration**, because the test database is built from migrations and not from
`models.py`. `Meta.ordering`, `default=`, `__str__` and `on_delete` produce no DDL, so
they are mutated in the **model** — pointing an ordering mutant at a migration's
`options` dict is unfalsifiable in both directions, and reported `UNAPPLIED` when it
was tried on 2026-08-27.

**The sweep used to run everything under `--reuse-db`, and that made migration mutants
unfalsifiable** (fixed 2026-08-27, `8f4c345`). pytest-django reuses the existing test
database and never re-applies migrations, so a mutated migration never reached the
schema and came back `SURVIVED`. Verified on `Exam`'s unique constraint: same
mutation, **6 passed** under `--reuse-db`, **2 failed** under `--create-db`. A false
`SURVIVED` is the expensive direction — it reads as a gap in the suite and sends you
to rewrite tests that were already correct. Mutants whose target path contains
`migrations` now get `--create-db`; the rest keep `--reuse-db`.

**`UNAPPLIED` is the sweep's most valuable line and the easiest to skim past.** It
does not mean the claim is safe; it means the tool could not find the code to break,
so it reported *nothing at all* about that claim. Exact-string matching plus a loud
`UNAPPLIED` is what makes the report trustworthy when the code moves underneath it —
a regex would have silently mutated something else. The consequence is that **the
catalogue is maintained alongside the code, exactly like a test**: refactor a model
and the sweep starts reporting less than it did, with no change in the survivor
count. `ordering-routine` went `UNAPPLIED` the moment Task 8 changed the ordering.

**The sweep cannot reach the schema, and that is a finding in itself.** The test
database is built from `questions/migrations/`, not from `models.py`, so renaming
`uq_one_correct_option_per_question` in the model passes the whole suite. Every
constraint test in this project therefore tests the *migration*, and is only as
trustworthy as someone having remembered to run `makemigrations`. Task 8 closed that
with `test_dry_run_makemigrations`, which is what makes the rest mean what they
appear to mean.

New mutants belong in the catalogue as behaviour is added — the file is a record of
what the code claims, which is why it is worth keeping rather than being a one-off
script.

## The survivor re-run must actually run everything

`TEST_PATHS` was `EXAMS_TESTS + QUESTIONS_TESTS` until Task 6 — no `tests/config/`, so
the one test that catches model-versus-migration drift across every app sat outside the
net that is supposed to be the last word. Demonstrated live rather than reasoned about:
reversing `Sitting.Meta.ordering` survives `tests/exams/` and dies against
`tests/config/test_smoke.py::test_dry_run_makemigrations`. That file is now in
`TEST_PATHS` and in no per-app scope, so only survivors pay for it.

Note *how* it kills. `test_dry_run_makemigrations` objects to the model and the
migration disagreeing, not to the ordering being wrong — nothing asserts `Sitting`
ordering anywhere. A KILLED from that test means "you forgot `makemigrations`", never
"this claim is pinned".

**Mutate a `Meta.ordering` by changing it, not by deleting it.** Deleting the line
leaves an empty `class Meta:` and the file will not import, which is unfalsifiable in
both directions.

## Migration mutants run without the drift test

Fixed 2026-09-25 (`e2a4da0`). A migration mutant makes the migration disagree with the
model **by construction**, so `test_dry_run_makemigrations` killed every one of them in
the fallback batch — the note above says such a KILLED means "makemigrations was not
run", but the sweep counted it as a kill regardless. A weakened unique key on
`candidate_number` survived all of `tests/exams/` and was still reported KILLED.

`run_tests` now excludes the drift test for migration mutants, **by name through `-k`**.
`--deselect` was tried first and deselected nothing, silently: it takes a node ID, node
IDs are relative to the rootdir, and the rootdir is the repository root because that is
where `pytest.ini` lives — so `tests/config/...` matched no item. After the fix all 21
earlier migration mutants were still killed by real tests; only the new one survived.

`mutation_sweep.py name ...` runs only the named mutants — for review gates. The bare
command is still the end-of-task run, because only it can show an old mutant surviving.

## A mutant can outlive its own restore, through bytecode

Fixed 2026-09-25 (`ef4e905`). A `.pyc` is trusted when the source's size and mtime —
to the **second** — match what it recorded. `FAIL = 5` → `FAIL = 0` changes no size; the
sweep wrote it, pytest cached the mutant's bytecode, the sweep restored the original
inside the same second, and the next ordinary `pytest` run executed the mutant. It showed
up as one inexplicable failure with the correct value on disk.

The mirror case is the dangerous one: a same-length mutant written within the second of
a cached *original* runs the original, and reports **SURVIVED having never run**.
`write_source` now deletes the file's cached bytecode on every mutant write and every
restore. **If a suite fails right after a sweep with a value the source does not
contain, suspect bytecode before code** — `find … -name __pycache__ -exec rm -rf {} +`.

## Some tests have no mutant, and that is worth knowing rather than hunting

Two from Task 6:

- `test_a_judge_accumulates_sittings_over_years` is **subsumed** by the retake test —
  every mutant that kills the first kills the second, so it adds no coverage on that
  axis.
- The F10 marker cannot be killed at all. The two `ExamKind` members can never collide,
  because `TextChoices` calls `enum.unique` at class creation and the mutation raises
  `ValueError` at *import*; `ck_exam_kind_is_valid` guards the column independently.

Both are **documentation tests**: they record a claim for whoever later proposes
changing it. Don't manufacture a catalogue entry for one, and don't read the absence of
a mutant as a gap in the suite — that is what separates it from a SURVIVED.


## Sweep history worth keeping

Moved here from the root `CLAUDE.md` on 2026-11-14.

The thirteen `exams/admin.py` mutants' nine permission flips anchor on each
class's comment line, because the guard methods are identical and the sweep replaces
only the first match; reword a comment and its mutants report `UNAPPLIED`.

**`list_filter` survived twelve runs because the obvious test cannot kill it.** The
admin's `lookup_allowed` accepts a lookup on any local field, so `?aspect=DB` filters
the changelist with or without `list_filter` — measured, 1 row of 4 both ways. What the
line adds is the sidebar, whose links read `?aspect__exact=DA`; the test asserts that
string. Assert on what the code adds, not on the framework behaviour beside it. The
run was 266s after Task 10, up from 205s — the thirteen admin mutants at 4-6s each.

**The sweep runs the likely killer first** (`142bf81`). Cheapest-file-first was
optimising the wrong thing: under `-x` a mutant costs the distance to the test that
objects, not the price of the files ahead of it, and the admin mutants were each
running 46 tests that cannot fail before reaching the twelve that can. `batches_for`
guesses a test file from the mutated module's name, falls back to the app scope, and
finally to everything still unrun — correctness in the fallback, speed in the guess.
137s to 99s, verdicts unchanged.
