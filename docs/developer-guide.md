# Developer guide: sit the practical exam by hand

This guide takes you from a working checkout to **watching the system do its one real
job**: a judge sits a practical exam, it is marked, it produces a category, and an
official certifies it. There is no screen for sitting the exam yet, so you drive every step
yourself in `manage.py shell`, and after each one you look at what changed.

Allow about an hour. By the end you should know which function does each step:

| step | function | file |
|---|---|---|
| enrol a judge | `enrol` | `rhythmic/exams/enrolment.py` |
| freeze the paper | `start_sitting` | `rhythmic/exams/freeze.py` |
| record an answer | `record_response` | `rhythmic/exams/marking.py` |
| mark and grade | `submit_sitting` | `rhythmic/exams/marking.py` |
| work out the category | `assess` | `rhythmic/exams/certification.py`, rules in `exams/awards.py` |
| certify | `certify` | `rhythmic/exams/certification.py` |

The marking arithmetic itself lives in `rhythmic/scoring/`, which imports no framework
and touches no database: `mark_numeric`, `score_component` and `grade`.

> **Everything in the sample data is invented.** The exam is dated 2099 so it cannot be
> mistaken for a real one. The marking table and expert scores are made up and are
> **not** SAGF's tables. The apparatus list and the grade bands are the only real
> values: the bands are FIG's published evaluation scale, and the category rules are
> §2.6 of the General Judges' Rules.

## 1. Before you start

Follow the [readme](../readme.md) up to and including `migrate`. Your `.env` must have
`DJANGO_DEBUG=true`, because the sample loader refuses to run without it. That stops it
ever putting a fake exam on a live server.

Then, from `rhythmic/`, create the account you will log into the admin with:

```bash
../.venv/bin/python manage.py createsuperuser
```

The rest of this guide calls that account `admin`. If you chose another username,
use yours wherever you see `"admin"`.

To look at the admin pages the guide mentions, run the server in a second terminal and
open <http://127.0.0.1:8000/admin/>:

```bash
../.venv/bin/python manage.py runserver
```

## 2. Load the samples

```bash
../.venv/bin/python manage.py load_samples
```

```
Loading apparatus...
Loading exam and components...
Loading routines and practical items...
Loading the cycle and category requirements...
Loading sample judges...
Loaded invented sample data: 5 apparatus, 1 exam, 4 components, 5 routines, 20 practical items, 1 cycle, 12 category requirements, 2 judges.
```

It only runs on an empty database. A superuser doesn't count, so creating `admin` first
is fine. Run it twice and the second run refuses, listing the tables it found rows in and
pointing at `flush` (see [Start again](#7-start-again)).

**What you just loaded:**

- **One practical exam**: level 2, 2099. It has four **components**, one per aspect, in
  the order a candidate meets them: `DA` (apparatus difficulty), `DB` (body
  difficulty), `AV` (artistic value) and `EX` (execution).
- **Five routines**, one per apparatus (Rope, Hoop, Ball, Clubs, Ribbon), each with a
  placeholder file instead of a video.
- **Twenty practical items**: each routine judged on each aspect, each with its own
  invented expert score. Every component holds five of them, one per apparatus.
- **A marking table and grade bands on every component.** These are rows, not code,
  because FIG republishes them every cycle.
- **A cycle**, 2097–2100, holding the §2.6 table of what each category requires.
- **Two judges**, each a login (`User`), an identity (`JudgeProfile`, keyed by SAGF
  number) and a roster entry saying which levels they may sit in 2099:

| username | SAGF number | may sit levels |
|---|---|---|
| `sample-judge-1` | `SAMPLE-0001` | 1, 2 |
| `sample-judge-2` | `SAMPLE-0002` | 1 only |

**Look at it in the admin:**

- **Exams → Exams → the 2099 exam.** Its components are listed inline.
- **Exams → Exam components → Apparatus Difficulty.** This is where the marking table
  and grade bands live. The marking table has one row: an answer within 0.30 of the
  expert scores 100%, within 0.60 scores 70%, within 1.00 scores 40%, and anything
  further scores 0%.
- **Questions → Routines.** These are the five routines.
- **Accounts → Roster entries.** These are the two judges' permissions for 2099.

## 3. Sit the exam

Open a shell from `rhythmic/`:

```bash
../.venv/bin/python manage.py shell
```

Django's shell imports every model for you, which is why `User`, `Exam` and
`MarkingTableRow` below need no import. The service functions are not models, so you
import those yourself.

### Enrol

```python
>>> from exams.enrolment import enrol
>>> from exams.freeze import start_sitting
>>> from exams.marking import record_response, submit_sitting
>>> admin = User.objects.get(username="admin")
>>> judge = User.objects.get(username="sample-judge-1")
>>> exam = Exam.objects.get()
>>> exam
<Exam: 2099 - Level 2 - PRACTICAL>
>>> sitting = enrol(judge, exam, official=admin)
>>> sitting.status, sitting.candidate_number
(Status.PENDING, '…')
```

`enrol` checks the judge against the roster for the exam's year, the retest limit in
the cycle, and whether they are already enrolled, and only then creates the
`Sitting`. **A pending sitting is the enrolment**: there is no separate enrolment
record. The `official` is whoever enrols the judge, and is recorded only if they
override a refusal (section 6).

The **candidate number** is random, so yours will differ. It is what an official sees
when reviewing results, instead of the judge's name (§2.2.1, "by judge number not name").

### Start: the paper is frozen

```python
>>> start_sitting(sitting)
>>> sitting.status
Status.PENDING
>>> sitting.refresh_from_db()
>>> sitting.status
'IN_PROGRESS'
```

**Read those four lines carefully.** `start_sitting` loads its own copy of the sitting
from the database, changes it and saves it. The `sitting` object in your shell was
loaded *before* that, so it still says `PENDING` until you re-read it. This is the most
common way to be fooled in this codebase, and in its tests. When you want to know what
happened, ask the database.

```python
>>> sitting.items.count()
20
>>> item = sitting.items.first()
>>> item.component_name, item.position
('Apparatus Difficulty', 1)
>>> item.question_snapshot
{'aspect': 'DA', 'routine': {'label': 'sample rope', 'video': 'routines/sample-rope.mp4', 'apparatus': {'name': 'Rope', 'position': 1}}}
>>> item.marking_key
{'expert_score': '4.20', 'marking_table': {'rows': [{'percentages': ['100.00', '70.00', '40.00', '0.00'], 'expert_minimum': '0.00'}], 'difference_steps': ['0.00', '0.30', '0.60', '1.00']}}
```

`start_sitting` wrote **twenty `SittingItem` rows**, one per item, in the order the
candidate will meet them: all five apparatus on `DA`, then all five on `DB`, then `AV`,
then `EX`. Each item **carries a copy** of what it needs: the routine, the expert score,
the marking table and the grade bands. Nothing is looked up again later. That is what
closes findings **F1 and F2** in the design spec: the old app recomputed marks against
whatever the tables said *now*.

(Your video path may have a random suffix, such as `sample-rope_AbC123x.mp4`. That
happens when an earlier load left files behind; see [Start again](#7-start-again).)

#### If you stopped here

A sitting that has started and is never submitted has no way out yet. Enrolling the same
judge again is refused, and no override lifts that refusal:

```python
>>> enrol(judge, exam, official=admin)
Traceback (most recent call last):
  …
exams.enrolment.EnrolmentRefused: Already enrolled for this exam
```

The unfinished sitting also counts against the judge's one retest in the cycle (§2.7).
The only way to close it today is to call `submit_sitting` from the shell, which scores
every unanswered item 0. The exam screen's timer is meant to make this impossible, and
the decision is recorded as open question 7 in `CLAUDE.md`.

### Prove the freeze: edit the live table

Change `DA`'s marking table *now*, after the freeze, so that every answer would
score 0%:

```python
>>> row = MarkingTableRow.objects.get(component__aspect="DA")
>>> row.percentages
[Decimal('100.00'), Decimal('70.00'), Decimal('40.00'), Decimal('0.00')]
>>> row.percentages = [0, 0, 0, 0]
>>> row.save()
```

If marking read the live table, judge 1 would now score nothing on `DA`. Keep going and
see whether it does.

### Answer the twenty items

```python
>>> RESPONSES = [
...     "4,2", "4.60", "3.90", "5.10", "4.80",
...     "3.30", "4.10", "2.50", "3.90", "2.70",
...     "7.20", "8.00", "6.50", "7.80", "6.60",
...     "8.10", "8.20", "7.90", "7.50", "eight",
... ]
>>> for item, response in zip(sitting.items.all(), RESPONSES, strict=True):
...     record_response(item, response)
...
```

`record_response` stores the answer **as typed**, as text. Nothing is marked yet. Two
of these answers are there on purpose:

- **`"4,2"`** has a comma for the decimal point. The expert score is `4.20`. Compared as
  text, the two differ, and that was the old app's bug (**F3**). Compared as numbers,
  they are equal.
- **`"eight"`** can't be read as a number at all. The old app crashed on input like this
  (**F4**).

Every other answer is either exactly the expert score or 0.40 away from it, which lands
in the 70% column.

### Submit: mark and grade

```python
>>> submit_sitting(sitting)
>>> for item in sitting.items.all()[:5]:
...     print(item.position, item.response, item.percentage)
...
1 {'answer': '4,2'} 100.00
2 {'answer': '4.60'} 100.00
3 {'answer': '3.90'} 100.00
4 {'answer': '5.10'} 100.00
5 {'answer': '4.80'} 70.00
```

That's the five `DA` items. Look at three things:

- **They are not 0%.** You zeroed `DA`'s live table, and the marks ignored it. Each item
  was marked against the table it froze at `start_sitting`. That's F1 and F2, closed.
- **Item 1 scored 100%.** `"4,2"` was read as the number 4.2 and matched `4.20`. That's
  F3, closed.
- **Item 5 scored 70%.** `4.80` against an expert `4.40` is a difference of 0.40.

```python
>>> sitting.items.get(position=20).response, sitting.items.get(position=20).percentage
({'answer': 'eight'}, Decimal('0.00'))
```

**`"eight"` scored 0 instead of crashing the submission.** That's F4, closed. It is 0
because the answer was unreadable, which is different from an unanswered item. That one
also scores 0, but for a different reason, and the distinction matters when a candidate
disputes a mark.

You can put the live `DA` table back now, or leave it, since the next section's reset
removes it anyway. Nothing already marked will change either way.

## 4. Read the result

```python
>>> for result in sitting.results.all():
...     print(result.aspect, result.percentage, result.grade_name)
...
DA 94.00 Excellent
DB 76.00 Very Good
AV 76.00 Good
EX 62.00 Pass
```

`submit_sitting` wrote one **`ComponentResult`** per aspect. Each one is stored, not
recomputed when you read it.

- **Each percentage is the mean of five items**, rounded to two places. `DA` is
  (100 + 100 + 100 + 100 + 70) / 5 = 94.00. The old app *summed* twenty marks worth 5
  each and called the total a percentage, which only worked because 5 × 4 happens to be
  20 (**F5**). Here, a sixth apparatus would change nothing.
- **`DB` and `AV` are both 76.00 but get different grades.** Difficulty and
  Artistry/Execution have different band sets. Very Good starts at 70% for Difficulty
  and at 80% for Artistry/Execution.
- **`EX` is only Pass.** The unreadable `"eight"` cost it 70 points on one item.

Look at **Exams → Component results** in the admin for the same four rows.

### The official's review

**Before you certify**, open **Exams → Sittings → Review** in the admin. It lists
submitted practical sittings by **candidate number, not by name**: this is the page an
official certifies from. Judge 1's sitting is listed until you certify it in section 5,
and then it leaves the list.

### The examination category

```python
>>> from exams.certification import assess
>>> assessment = assess(sitting)
>>> assessment.examination
<Category.FOUR: 4>
>>> assessment.bounds
Bounds(floor=None, cap=<Category.THREE: 3>, suggested=<Category.FOUR: 4>)
```

`assess` turns the four results into §2.6's three **dimensions**:

| dimension | from | here |
|---|---|---|
| Difficulty | the mean of `DA` and `DB`: (94.00 + 76.00) / 2 = 88.00 | Excellent |
| Artistry | `AV` | Good |
| Execution | `EX` | Pass |

The category is **the best one whose three minimums are all met**. Category 1 needs
Difficulty Excellent and the other two Very Good; Category 4 needs Pass in all three.
Difficulty alone would earn Category 1, but **Execution is only Pass, so the weakest
dimension caps the result at Category 4**.

The rule itself is in `exams/awards.py`, which imports no Django, like `scoring/`.

**The examination category is not the award.** `bounds` is what the rules allow the
official to award, given the judge's history in this system:

- **`cap=THREE`**: this is the judge's first cycle, and a first-cycle judge can be
  awarded Category 3 at best. It doesn't bind here, because 4 is already worse than 3.
- **`floor=None`**: a judge can drop at most two categories per cycle, but judge 1 has no
  previous cycle to drop from.
- **`suggested=FOUR`**: the examination category, held within those bounds.

## 5. Certify (optional)

```python
>>> from exams.certification import certify
>>> from exams.awards import Category
>>> certification = certify(sitting, official=admin, category=Category.FOUR)
>>> certification.category, certification.examination_category, certification.suggested_category
(<Category.FOUR: 4>, <Category.FOUR: 4>, <Category.FOUR: 4>)
>>> certification.cap, certification.floor
(<Category.THREE: 3>, None)
>>> sitting.refresh_from_db()
>>> sitting.status
'CERTIFIED'
```

`certify` records **what the official chose** (`category`) next to **what the system
computed** (`examination_category`, `suggested_category`, `cap`, `floor`), and who
certified it. An official may award something other than the suggestion, for example
because of judging experience, which this system doesn't model. In that case `certify`
requires a `reason`, and the database refuses a departure without one.

The sitting is now `CERTIFIED` and leaves the review list. Open **Exams →
Certifications** in the admin to see the row.

## 6. A refusal, and an override

Judge 2's roster allows level 1 only, and the exam is level 2:

```python
>>> from exams.enrolment import EnrolmentRefused
>>> judge2 = User.objects.get(username="sample-judge-2")
>>> try:
...     enrol(judge2, exam, official=admin)
... except EnrolmentRefused as refused:
...     print(refused.refusals)
...
[<Refusal.LEVEL_NOT_PERMITTED: 'The roster does not permit this level'>]
```

`enrol` collects **every** reason, not just the first, because an official deciding
whether to override needs the whole list. The rule is in `exams/eligibility.py`, which
imports no Django.

An official can override, but only with a reason, and the reason is recorded:

```python
>>> overridden = enrol(judge2, exam, official=admin, override_reason="Sample override for the developer guide")
>>> overridden.override_by, overridden.override_reason
(<User: admin>, 'Sample override for the developer guide')
```

A reason of only spaces counts as no reason. `Already enrolled` can't be overridden at
all: it marks a state that must not exist, not a judgement an official may overrule.

The same refusal, and the override, are available in the admin under **Exams →
Sittings → Enrol**.

## 7. Sign in as a judge

Everything so far drove the system from the shell. This section is the one place a
judge uses it as a judge would: signing in with Google and landing on **Your Sittings**,
the page that lists their own sittings and nothing else. It needs a Google account and a
few minutes in Google's console, so skip it if you only want the marking.

**The rule.** A judge has no password. Google proves who they are, and the system matches
the address Google has *verified* against the roster (`accounts/signin.py`). A judge who
is on the roster gets an account the first time; anyone else is refused, with the same
page whatever the reason. Officials keep the admin password at `/admin/login/`.

### Create a Google OAuth client

In the [Google Cloud console](https://console.cloud.google.com/) (the menu names move
around; the settings below are what matter):

1. Create a project.
2. Set up the **OAuth consent screen**: audience **External**, publishing status
   **Testing**. Add **two test users**: your own Google account, and a second one you will
   keep *off* the roster. Google refuses anyone else while the app is in testing, and you
   need the second account to see a refusal.
3. Create a **Web application** client. Leave **Authorised JavaScript origins** empty:
   the code exchange happens on the server. Under **Authorised redirect URIs** add
   exactly:

   ```
   http://127.0.0.1:8000/accounts/google/login/callback/
   ```

   The trailing slash matters. Google compares the address as text.

4. Copy the client ID and secret into `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in
   `.env`, then **restart the server**: `.env` is read once, at startup. Never commit
   either value.

### Put yourself on the roster

In the shell, with an `sagf_id` that is not one of the samples':

```python
from accounts.models import RosterEntry
RosterEntry.objects.create(sagf_id="DEV-1", email="you@gmail.com", year=2026, levels=[1])
```

Use the address of the first Google account, in any capitals; the roster stores it
lowercased.

### Sign in

Open a **private window**, so no admin session is in the way, and go to
<http://127.0.0.1:8000/accounts/google/login/>.

- **Use `127.0.0.1`, not `localhost`.** Django builds the redirect address from the one in
  your browser. `localhost` gives Google's `Error 400: redirect_uri_mismatch`, because
  the console only lists `127.0.0.1`.
- You first see allauth's page, **Sign In Via Google**: "You are about to sign in using a
  third-party account from Google." Press **Continue**.
- Google asks you to choose an account, and may ask you to approve sharing your email
  address. The system requests the email explicitly; without it every judge would be refused as
  unverified.
- You land on **Your Sittings**: an empty table and a **Sign Out** button. Empty is right,
  since nothing has enrolled you.

In the admin you can now see the new user under **Accounts → Users** (username `DEV-1`,
no password), the **Judge profiles** row linked to it, and the Google account under
**Social accounts**.

### Sign out, then be refused

**Sign Out** returns you to the **Sign In** page, which offers Google and nothing else.
Sign in again, this time with the second account. The page is:

> **Sign In Refused**
> Please contact SAGF

It is a 403, and it is the same page for every reason: not on the roster, an unverified
address, two judges sharing one address, or an official's address matched through the
roster. It never says which, so the page cannot be used to find out who is on the roster.
Nothing is written: no user, no profile, no Google account.

Two things that look like faults and are not:

- **Deleting your roster entry will not get you refused.** After the first sign-in your
  Google account is linked, and a linked account is recognised before the roster is
  consulted. Refusal needs an account that has never signed in, which is why there are
  two.
- **A Google error page is not our refusal.** If Google stops you before the callback,
  the account is probably not a test user on the consent screen. The refusal page above
  is ours, from our code.

### There is no password route

The sign-in page has no password form, no signup and no "forgot password". They are
switched off (`SOCIALACCOUNT_ONLY`), because allauth's password reset would let a judge
who has never had a password set one, and sign in without the roster rule. A judge who
cannot use Google cannot sign in; the rebuild accepts that.

### Before this goes anywhere real

The callback address must be added to the Google console as an `https` address on the real
domain, as well as the `127.0.0.1` one. Outside `DEBUG` the app refuses to start if either
Google value is blank, so that a missing key fails at launch and not in front of a
candidate.

## 8. Start again

```bash
../.venv/bin/python manage.py flush
../.venv/bin/python manage.py createsuperuser
../.venv/bin/python manage.py load_samples
```

`flush` empties **every table**, including your superuser and any Google account you
linked in section 7, which is why `createsuperuser` comes before the load. On a database you care about, don't: there is
deliberately no command that removes only the samples, because once you have sat the
exam they are tied to sittings, results and history rows, and a selective delete is one
mistake away from deleting a real candidate's record.

`flush` leaves the placeholder video files behind in `rhythmic/media/routines/`. Each
reload adds five more with random suffixes. They are harmless and gitignored; to clear
them:

```bash
rm rhythmic/media/routines/sample-*
```

## 9. Where to go next

- **The design**:
  [`docs/superpowers/specs/2026-07-28-rhythmic-exam-rebuild-design.md`](superpowers/specs/2026-07-28-rhythmic-exam-rebuild-design.md).
  It lists the findings (F1–F15) from the old app, each a bug the rebuild exists to fix.
  You have now watched F1–F5 being prevented.
- **Why things are the way they are**:
  [`docs/superpowers/decisions-log.md`](superpowers/decisions-log.md), commit by commit.
- **The database**: [`docs/schema.html`](schema.html), every table with its keys and
  the rules a diagram doesn't show.
- **The tests behind this guide**: `rhythmic/tests/exams/test_samples_walkthrough.py`
  sits the same exam with the same twenty answers and asserts the same four results and
  category. If the samples change, it fails before this guide goes stale.
- **The mutation sweep**: `rhythmic/tools/mutation_sweep.py` breaks the code one claim
  at a time and checks that a test notices. See the readme's Checks section.
