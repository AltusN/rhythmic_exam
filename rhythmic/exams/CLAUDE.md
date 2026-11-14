# exams app — history and derived findings

Moved here from the root `CLAUDE.md` on 2026-11-14. Loads when working under
`rhythmic/exams/`. These are the exams-and-sittings plan's task records and the
findings derived while building it; the rules they produced still apply.

**The exams-and-sittings plan is written** —
`docs/superpowers/plans/2026-08-24-exams-and-sittings.md`, ten tasks in two parts. Part A
is the exam definition (`Exam`, `ExamComponent`, marking tables and grade bands as rows,
explicit membership) and is independently shippable; Part B is the sitting, the freeze and
marking. **Six findings close in it** — F1 and F2 at the freeze, F3 and F4 at marking, F5 at
the component percentage, F9 at membership, F10/F11/F12 at the two-exam split and the
dated exam.

**Part A is finished — Tasks 1 to 5 landed.** `Exam` carries level, year and kind;
`ExamComponent` is one per marked section; `MarkingTableRow` and `GradeBandRow` hold
the tables as rows, with `exams/tables.py`
adapting them into `scoring/`'s frozen dataclasses; `ComponentQuestion` and
`ComponentPracticalItem` make membership explicit rows.

**Part B has started — Task 6 landed, `e33870b`.** `Sitting` is judge · exam with a
status defaulting to `PENDING`, nullable `started_at`/`submitted_at`/`certified_at`,
a `certified_by` pointing at the official rather than the candidate, and
`HistoricalRecords`.

**Task 7 landed, `7f1f824`.** `SittingItem` holds one foreign key, to its sitting;
the component's name, position and marking scheme are **copied strings**, and the
question is copied into `question_snapshot` with the answer in a separate
`marking_key`. `exams/freeze.py`'s `start_sitting` walks the components in order,
writes one item per member with a running position, and re-reads the sitting through
`select_for_update()` inside the transaction rather than trusting the instance it was
handed. The freeze costs **13 queries whether the paper has 1 member or 200** — it
was 385 before the prefetches, and `test_starting_a_sitting_does_not_issue_a_query_per_member`
pins it.

**Task 8 landed, `0dedf18`, and F3 and F4 close with it.** `exams/marking.py` holds
`record_response` and `submit_sitting`; marks are written once at submission and
nothing recomputes them.

**Task 9 landed, `1722971`, and F5 closes with it.** `ComponentResult` stores one
percentage and one grade per component, written once at submission. `score_component`
takes the mean of per-item percentages, so legacy's magic 20 has nowhere to hide. Two
mutants pin it: the bare sum, and a divisor hard-coded to the item count — the second
is invisible at five items, which is why the F5 test insists on six and asserts the
item count before anything else.

**Task 10 landed, `b8d7b6b`, and closes the plan.** The definition models are edited
through the admin with inlines, including the practical membership inline the plan
was missing until 2026-09-19. `Sitting`, `SittingItem` and `ComponentResult` are
records: all three return `False` from `has_add_permission`, `has_change_permission`
and `has_delete_permission`. **Permissions, not `readonly_fields`** — view-only mode
covers a field added later, and an allow-list had already gone stale twice.

**`Sitting` is locked down entirely** (decided 2026-09-25). The plan had given it a
plain `SimpleHistoryAdmin`, which inherits every permission, so an official could set a
`SUBMITTED` sitting back to `IN_PROGRESS` and `record_response` would accept answers
into a paper already marked. The cost is that `certified_by`/`certified_at`/`outcome`
cannot be set in the admin either — **certification belongs to the accounts plan as its
own action**, not to a change form that also exposes `status`.

**The review mutants found four guards no test reached** — add on all three models and
delete on `Sitting` — plus the exam page's component inline. Every one was written
correctly and none was executed: the guard-clause lesson from Task 9 again, at the
admin layer. Deleting a `Sitting` was the worst, since both FKs into it `CASCADE`. An
add guard is pinned by a GET returning 403, which is sufficient there because
`add_view` refuses before any form exists; a change guard is pinned only by the
reloaded row, because a change POST can 302 without saving.

**Findings closed by this plan:** F1 and F2 at the freeze
(`test_the_mark_uses_the_table_frozen_at_start_of_sitting`,
`test_the_grade_uses_the_bands_frozen_at_start_of_sitting`), F3 and F4 at marking, F5
at the component percentage, F9 by absence of any level comparison, and F10/F11/F12 by
the two-exam split and the dated exam.

**Grade bands are frozen onto the item as well** (decided 2026-09-13). Grading needs
bands, `SittingItem` holds no component to ask, and a lookup by frozen
`component_name` is F2's shape — so they ride on the item like the marking table, at
180 bytes a set. `submit_sitting` is a pure function of the rows it reads. Only
`test_the_grade_uses_the_bands_frozen_at_start_of_sitting` pins that:
`results-uses-live-bands` survived all 196 other tests, because every other test edits
bands *after* submission, when live and frozen still agree.

**The freeze refuses a component with no grade bands, and that guard shipped raising
`NameError`** — renamed at its class but not at its `raise` — under 192 green tests.
**A guard clause is the production code a suite is least likely to execute**, because
the fixtures that make every other test pass are exactly what stop it firing. Its own
test is what found it, and `grade-band-guard-wrong-name` keeps it found.

**F3 cannot fail quietly here, and that is a property of `Decimal` rather than of a
test.** `Decimal` refuses `float` operands, so a float reaching a mark raises
`TypeError` instead of shifting a band — the review-gate mutant dies on a type error,
not a wrong number. **F4 does not close itself inside `scoring`:** `to_decimal` raises
`UnparseableAnswer` and `mark_numeric` does not catch it, so the exception escapes —
which is the legacy crash. `submit_sitting` catches it and stores `0`, and the `try`
wraps only the `mark_numeric` call: widen it two lines and a corrupt frozen marking
table scores every candidate nought, which is F10's shape.

**The marking table is frozen into the item** (decided 2026-09-08, measured before
deciding — 41 KB of duplication per practical sitting, about 2 MB per fifty). That
makes `submit_sitting` a pure function of the row it marks, with no lookup and no key,
and it closes the window *between* freezing and submitting that the plan's own test
never reached. Only `test_the_mark_uses_the_table_frozen_at_start_of_sitting` has
teeth for it: a live-lookup implementation survived every other test in the suite,
because they all edit the table after submission when live and frozen still agree.

**F1 needs three tests and only one of them has teeth, which was not obvious.** The
claim splits into *what* was copied, *when* it was used, and *whether* it was recorded.
Task 7's snapshot test covers the first. Task 8's
`test_marks_are_not_recomputed_after_submission` was billed by the plan as "the F1 test
with teeth" and is not — like Task 7's, it edits upstream *after* submission, when a
stored column could not move anyway; both are standing guards against a future read
path that recomputes. The one that bites is
`test_the_mark_uses_the_table_frozen_at_start_of_sitting`, which edits *between* the
freeze and the submission: `marking-uses-live-table` survives the entire suite without
it. `freeze-reuses-live-question` stays out of the catalogue — there is still no read
path for it to break.

**F9 is closed, and closed by absence.** There is no level field on a membership row and no
comparison to a candidate's level anywhere — selection is "the component's members", so
legacy's `exam_level == user.level` has nothing to be written against. F10, F11 and F12
went with the two-exam split and the dated exam. What remains for Part B is F1 and F2 at
the freeze, F3 and F4 at marking, and F5 at the component percentage.

**F10 and F11 now have tests as well as a design.** A pending sitting *is* the
enrolment, so a candidate who did not sit the practical has no practical sitting and
legacy's fabricated `"0"` has no field to occupy. Nothing constrains `(judge)` or
`(judge, exam)`, which is what lets a judge accumulate sittings and retake — the two
migration mutants `unique-judge-sitting` and `unique-judge-exam-sitting` are what pin
that absence, since a diff cannot show a constraint that was never written.

**Still unguarded, and worth knowing before Part B.** `Exam.kind` and `ExamComponent.aspect`
are unconnected: a `THEORY` exam with a `DA` component is representable and nothing objects,
because a Postgres `CHECK` cannot reach across tables. `ExamComponent.marking_scheme` and
`difference_steps` *are* paired, by `ck_component_steps_match_marking_scheme` — the first
constraint in this app spanning two fields. And `level`/`year` accept `0`, since
`PositiveSmallIntegerField` only bounds them below.

**`exams/tables.py` is the only module in the tree importing both `scoring` and Django**,
and that is a property to preserve rather than a coincidence. `scoring/ruff.toml` bans the
frameworks inside `scoring/`; nothing bans `scoring` from the Django side, so the boundary
in that direction is held by keeping the join in one file where a reviewer can see it.

**Three near-misses in Task 4, all the same shape: the test's inputs matched what the
mutation would produce, so the assertion could not see it.**

- Rows inserted in *ascending* `expert_minimum` passed with `Meta.ordering` deleted — for a
  small unordered scan Postgres returns insertion order, which already matched. Inserting
  them descending is what makes the mutant die, at `scoring/types.py:40`.
- A `lookup` on the **middle** column of three survived a mutation reversing the
  percentages: index 1 is a fixed point of a 3-element reversal. Any other column kills it.
- A test named for grade bands asserted on marking-table lookups instead, so
  `build_grade_bands` could `return []` with the whole suite green.

The defence is mechanical: **make the test's inputs disagree with the order or shape the
mutation produces**, and pair a behavioural assertion through the public entry point with a
structural one on what was built. The structural assertion — comparing a whole row against
a tuple literal — killed both the reversal and a `list`-instead-of-`tuple` mutation that has
no behavioural symptom at all.
