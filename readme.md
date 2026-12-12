# Rhythmic Exam

Online certification exam for SAGF rhythmic gymnastics judges. It runs the
examination, marks it against the published tables, and records the result in a
form that holds up if a candidate disputes it.

Two exams, enrolled for separately and never combined:

- **Practical** — the real certification. Five routines, one per apparatus, each
  judged on four aspects (`DA`, `DB`, `AV`, `EX`): twenty marks, each compared
  against an expert score.
- **Theory** — multiple choice. Kept to exercise the question formats; it does not
  decide a category.

The system computes the examination category. The awarded category is a separate
act, recorded against the official who makes it.

## Layout

```
rhythmic/              the system — Django project plus a framework-free core
  scoring/             marking and grading; imports no framework, touches no database
  questions/           question content: theory questions, routines, apparatus, media
  exams/               exam definitions, sittings, the freeze, marking, results,
                       cycles, enrolment, certification
  accounts/            the user, judge profiles, the roster
  config/              Django settings and URLs
  tests/               one subdirectory per package
  tools/               mutation_sweep.py
docs/developer-guide.md  a newcomer's path through the running system
docs/schema.html       the database as built: tables, keys, and the rules no ERD shows
docs/superpowers/
  specs/               design documents
  plans/               implementation plans, one per stage
  decisions-log.md     why things are the way they are, commit by commit
legacy/flask_backend/  the 2023 Flask app — reference only, not maintained
tools/run_ruff.sh      lint and format rhythmic/
compose.yaml           Postgres (and pgAdmin, on request)
pytest.ini             the only pytest config
```

## Setup

Requires Python 3.12+ and Docker.

```bash
python3 -m venv .venv
.venv/bin/pip install -e "rhythmic[dev,web]"

cp .env.example .env              # then fill in the blank values
docker compose up -d              # Postgres; add --profile tools for pgAdmin

git config core.hooksPath .githooks
```

**Don't skip the last line.** The pre-commit hook in `.githooks/` runs
`ruff format --check` and `ruff check` on the staged files and blocks the commit if
either fails. Git does not pick up a hooks path from a clone, so without this line
the hook simply never runs, and nothing tells you.

Then create the schema:

```bash
cd rhythmic
../.venv/bin/python manage.py migrate
```

Judges sign in with Google, and there is no password route for them. To try that
locally you need a Google OAuth client, `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`
in `.env`, and a roster entry for your address; the
[developer guide](docs/developer-guide.md#7-sign-in-as-a-judge) walks through it. The
keys may stay blank while `DJANGO_DEBUG=true`, and everything except signing in works
without them. Outside `DEBUG` the app refuses to start without them. Open the site as
`127.0.0.1`, never `localhost`: that is the address Google is told about.

Next, to see what the system actually does, follow the
[developer guide](docs/developer-guide.md): it loads an invented practical exam and
walks you through sitting it, marking it and certifying it by hand in the shell.

## Checks

Run these from `rhythmic/`, where the ruff rule set lives:

```bash
../.venv/bin/pytest
../.venv/bin/ruff check .
../.venv/bin/ruff format --check .
```

Most tests need Postgres running. The `scoring/` tests do not.

`tools/mutation_sweep.py` breaks the code one claim at a time and checks that some
test notices. It runs on committed code, so commit first. With `--jobs` it works in
throwaway worktrees of the last commit and you can carry on meanwhile; without it, leave
the tree alone until it finishes. At the end of each task, run only the mutants the
task's changes could affect; at the end of a plan, run the whole catalogue:

```bash
../.venv/bin/python tools/mutation_sweep.py --changed --jobs 3   # end of a task
../.venv/bin/python tools/mutation_sweep.py --jobs 3             # end of a plan
```

Any `SURVIVED` line means a change to the code that no test caught.

## Status

Being rebuilt from the ground up. The design is in
[`docs/superpowers/specs/2026-07-28-rhythmic-exam-rebuild-design.md`](docs/superpowers/specs/2026-07-28-rhythmic-exam-rebuild-design.md),
including the findings from the old app that the rebuild exists to fix. Work is
sequenced by the plans in `docs/superpowers/plans/`; the newest one is the
current stage.

A judge can sign in and see their sittings, but cannot yet sit an exam in the browser.
That is the exam runner, the current stage.

The Flask app under `legacy/` is kept for two things the rebuild still needs: the
exam media, and the question templates to check new rendering against. It is not
run and not maintained. It gets deleted once the media is migrated and the block
renderers are built.

## Note on spelling

The sport is *rhythmic*. The original project and its legacy code spell it
*rhytmic*. The repository was renamed to `rhythmic_exam` on 2026-07-28; GitHub
redirects the old URL, so existing clones keep working. New code uses the correct
spelling; the legacy tree keeps the old one.

## Exam content is not in this repository

This repository is public, so the question bank and answer key are deliberately
left out. `legacy/flask_backend/doc/example_format.csv` documents the legacy import
format using made-up questions. Never commit a database file or a data file
without first checking that it contains no questions or answers. `*.db` is
gitignored for this reason.
