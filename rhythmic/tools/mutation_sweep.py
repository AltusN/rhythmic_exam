"""Break one claim at a time and confirm a test objects.

A SURVIVED mutant is a change to the code that no test noticed — either a gap in
the suite, or a test that only appears to cover the behaviour. See CLAUDE.md,
"No test is accepted until it has been shown red".

Run from `rhythmic/`:

    ../.venv/bin/python tools/mutation_sweep.py            # every mutant: plan close
    ../.venv/bin/python tools/mutation_sweep.py --changed  # the end-of-task gate
    ../.venv/bin/python tools/mutation_sweep.py name ...   # named mutants only
    ../.venv/bin/python tools/mutation_sweep.py --jobs 3   # any of these, in parallel

`--jobs` runs the last commit in throwaway worktrees, so it refuses uncommitted
work, and this tree can be edited while it runs.

Nothing is committed by this script: each source file is restored in a `finally`
block, and the run ends by asserting `git status` is clean. SIGTERM is turned into
KeyboardInterrupt so that `finally` still runs when the sweep is killed; SIGKILL
cannot be caught, so after one check `git status`.
"""

import contextlib
import importlib.util
import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import threading
import time

import psycopg
from dotenv import dotenv_values

RHYTHMIC = pathlib.Path(__file__).resolve().parent.parent
PYTHON = RHYTHMIC.parent / ".venv" / "bin" / "python"

# Cheapest first, which is the right order for a mutant with no better guess --
# pytest honours argument order and every run uses `-x`, so a mutant killed by a
# cheap file never pays for the expensive ones. Measured 2026-08-30: admin 3.9s
# and preview 2.4s, every other file 0.3-0.8s, of which 0.56s is fixed interpreter
# and Django startup shared by all of them.
#
# When `batches_for` can name the likely killer it runs that first instead, and
# this order applies to what remains. Cheapest-first optimises the wrong thing on
# its own: a mutant is only as expensive as the distance to the test that objects.
QUESTIONS_TESTS = [
    "tests/questions/test_theory.py",
    "tests/questions/test_practical.py",
    "tests/questions/test_blocks.py",
    "tests/questions/test_history.py",
    "tests/questions/test_preview.py",
    "tests/questions/test_admin.py",
]
EXAMS_TESTS = [
    "tests/exams/test_membership.py",
    "tests/exams/test_tables.py",
    "tests/exams/test_definition.py",
    "tests/exams/test_timings.py",
    "tests/exams/test_sitting.py",
    "tests/exams/test_freeze.py",
    "tests/exams/test_marking.py",
    "tests/exams/test_results.py",
    "tests/exams/test_admin.py",
    "tests/exams/test_cycles.py",
    "tests/exams/test_eligibility.py",
    "tests/exams/test_enrolment.py",
    "tests/exams/test_awards.py",
    "tests/exams/test_certification.py",
    "tests/exams/test_category_import.py",
    "tests/exams/test_category_import_admin.py",
    "tests/exams/test_enrolement_form_lists_refusals.py",
    "tests/exams/test_load_samples.py",
    "tests/exams/test_samples_walkthrough.py",
]
ACCOUNTS_TESTS = [
    "tests/accounts/test_models.py",
    "tests/accounts/test_roster.py",
    "tests/accounts/test_roster_admin.py",
    "tests/accounts/test_signin.py",
    "tests/accounts/test_signin_adapter.py",
    "tests/accounts/test_my_sittings.py",
]
# By name, through -k: `--deselect` takes a node ID, and node IDs are relative to the
# rootdir, which is the repository root (pytest.ini) -- so "tests/config/..." matched
# nothing and deselected nothing, silently. Verified 2026-09-25.
DRIFT_TEST = "test_dry_run_makemigrations"
# The smoke test is only added to the fallback, never to a per-app scope: it is the
# one test that catches model-versus-migration drift across every app, and the
# re-run against "everything" should mean that.
TEST_PATHS = (
    EXAMS_TESTS + ACCOUNTS_TESTS + QUESTIONS_TESTS + ["tests/config/test_smoke.py"]
)

# Which tests can plausibly kill a mutant, by the app its target lives in. Scoping
# is what makes the sweep quick: an exams mutant took 6.2s against everything and
# 0.9s against tests/exams alone.
#
# Narrowing is only safe in one direction. A KILLED verdict is trustworthy whatever
# the scope -- some test objected, and that is a fact about the suite. A SURVIVED
# verdict is not: the killing test may simply not have run. So a mutant that
# survives its scope is re-run against everything before being reported, which
# costs a full run only for the rare survivor.
SCOPES = {
    "exams": EXAMS_TESTS,
    "accounts": ACCOUNTS_TESTS,
    "questions": QUESTIONS_TESTS,
}


def batches_for(relative_path: str) -> list[list[str]]:
    """Ordered batches to run, stopping at the first that fails.

    Batch one is the test file whose name matches the mutated module, when such a
    file exists. Under `-x` what matters is reaching the killing test early, not
    running the cheap files first -- measured 2026-09-06, the six `admin-*`
    mutants each ran 46 tests that cannot fail before reaching the twelve that
    can, at roughly 4-6s apiece.

    The guess is only a guess, and correctness lives in the fallback rather than
    in it. A wrong guess costs one extra interpreter start (0.54s); a module with
    no matching test file -- `questions/models.py`, every migration -- simply
    yields none and the scope runs as before.

    The final batch is `TEST_PATHS` minus everything already run. Narrowing is
    still only safe in one direction: a KILLED verdict holds whatever the scope,
    because some test objected, while a SURVIVED verdict does not, so a mutant
    that survives its scope must still face everything else. But the tests that
    already passed cannot kill it, so re-running them proves nothing and costs
    the survivor a second full pass.
    """
    app = relative_path.split("/", 1)[0]
    scope = SCOPES.get(app)
    if scope is None:
        return [TEST_PATHS]

    # Any extension, not just .py: a template mutant in questions/templates/.../
    # preview.html is killed by tests/questions/test_preview.py.
    stem = relative_path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    hint = f"tests/{app}/test_{stem}.py"
    batches = (
        [[hint], [path for path in scope if path != hint]]
        if hint in scope
        else [list(scope)]
    )
    already_run = {path for batch in batches for path in batch}
    return [*batches, [path for path in TEST_PATHS if path not in already_run]]


_PERMISSIONS = {
    "change": "def has_change_permission(self, request, obj=None):",
    "add": "def has_add_permission(self, request):",
    "delete": "def has_delete_permission(self, request, obj=None):",
}


def _allow(comment: str, permission: str) -> tuple[str, str]:
    """Flip one `return False` guard in `exams/admin.py` to `return True`.

    The three read-only admins carry word-for-word identical guard methods, and
    `main` replaces only the FIRST match -- so a bare method pattern would always
    mutate SittingItemAdmin. Each class's comment line is the unique anchor; the
    pattern runs from it down to the targeted method, in the order the file
    declares them (change, add, delete).
    """
    order = list(_PERMISSIONS)
    methods = [
        f"    {_PERMISSIONS[name]}\n        return False\n"
        for name in order[: order.index(permission) + 1]
    ]
    before = f"    # {comment}\n" + "\n".join(methods)
    cut = before.rindex("False")
    return before, before[:cut] + "True" + before[cut + len("False") :]


_SITTING_ITEM = "frozen at the sitting's start: an audit trail, not an editable record"
_COMPONENT_RESULT = "written once at submission: an audit trail, not an editable record"
_SITTING = "progresses only through start_sitting/submit_sitting, never a raw edit"

# (name, file, text to find, text to put in its place)
#
# Schema-level claims — CheckConstraint, UniqueConstraint, column types — cannot be
# mutated here. The test database is built from `questions/migrations/`, not from
# `models.py`, so renaming a constraint in the model changes nothing a test can see.
# Mutate the migration instead, or cover it with a `makemigrations --check` test.
MUTANTS = [
    (
        "ordering-apparatus",
        "questions/models.py",
        'verbose_name_plural = "apparatus"\n        ordering = ["position"]',
        'verbose_name_plural = "apparatus"',
    ),
    (
        "ordering-routine",
        "questions/models.py",
        'ordering = ["apparatus__position", "label", "pk"]',
        "ordering = []",
    ),
    (
        "ordering-routine-drop-label",
        "questions/models.py",
        'ordering = ["apparatus__position", "label", "pk"]',
        'ordering = ["apparatus__position", "pk"]',
    ),
    (
        "ordering-question",
        "questions/models.py",
        'class Meta:\n        ordering = ["reference"]',
        "class Meta:\n        ordering = []",
    ),
    (
        "ordering-contentblock",
        "questions/models.py",
        'abstract = True\n        ordering = ["position"]',
        "abstract = True\n        ordering = []",
    ),
    (
        "ondelete-routine-apparatus",
        "questions/models.py",
        "apparatus = models.ForeignKey(Apparatus, on_delete=models.PROTECT)",
        "apparatus = models.ForeignKey(Apparatus, on_delete=models.CASCADE)",
    ),
    (
        "ondelete-option-question",
        "questions/models.py",
        'Question, on_delete=models.CASCADE, related_name="options"',
        'Question, on_delete=models.DO_NOTHING, related_name="options"',
    ),
    (
        "ondelete-questionblock",
        "questions/models.py",
        'Question, on_delete=models.CASCADE, related_name="blocks"',
        'Question, on_delete=models.DO_NOTHING, related_name="blocks"',
    ),
    (
        "str-routine",
        "questions/models.py",
        'return f"{self.apparatus.name} - {self.label}"',
        'return "x"',
    ),
    (
        "str-practicalitem",
        "questions/models.py",
        'return f"{self.routine} - {self.aspect} - {self.expert_score}"',
        'return "x"',
    ),
    (
        "str-contentblock-text",
        "questions/models.py",
        'return f"{kind_display} Block at position {self.position}: '
        '{Truncator(self.text).chars(40)}"',
        'return "x"',
    ),
    (
        "admin-formset-rule",
        "questions/admin.py",
        "if correct_options != 1:",
        "if False:",
    ),
    (
        "admin-select-related",
        "questions/admin.py",
        'list_select_related = ("routine__apparatus",)',
        "",
    ),
    (
        "admin-plain-modeladmin",
        "questions/admin.py",
        "class PracticalItemAdmin(SimpleHistoryAdmin):",
        "class PracticalItemAdmin(admin.ModelAdmin):",
    ),
    (
        "admin-unregister-option",
        "questions/admin.py",
        "@admin.register(Option)\nclass OptionAdmin",
        "class OptionAdmin",
    ),
    (
        "admin-drop-option-inline",
        "questions/admin.py",
        "inlines = [QuestionBlockInline, OptionInline]",
        "inlines = [QuestionBlockInline]",
    ),
    (
        "history-off-optionblock",
        "questions/models.py",
        'Option, on_delete=models.CASCADE, related_name="blocks")\n'
        "    history = HistoricalRecords()",
        'Option, on_delete=models.CASCADE, related_name="blocks")',
    ),
    (
        # Swaps the decorator's behaviour without touching the decorator line, so
        # the substitution stays contiguous. Only a signed-in NON-staff user can
        # tell these apart: anonymous gets a 302 from either one.
        "preview-login-required-not-staff",
        "questions/views.py",
        "from django.contrib.admin.views.decorators import staff_member_required",
        "from django.contrib.auth.decorators import login_required as staff_member_required",
    ),
    (
        # Any leak works here — a printed value, a conditional class, conditional
        # markup. The test asserts two options differing only in is_correct render
        # identically, so it catches the property rather than one spelling of it.
        "preview-leaks-is-correct",
        "questions/templates/questions/preview.html",
        "<li>",
        "<li>{{ option.is_correct }}",
    ),
    (
        "admin-drop-list-filter-aspect",
        "questions/admin.py",
        'list_filter = ("aspect",)',
        "",
    ),
    (
        "ordering-exam",
        "exams/models/definition.py",
        'ordering = ["-year", "level", "kind"]',
        "ordering = []",
    ),
    (
        # Drops "year" from the key, so two exams a level apart in re-certification
        # (same level, same kind, different year) collide instead of coexisting.
        "uq-exam-level-year-kind",
        "exams/migrations/0001_initial.py",
        'fields=("level", "year", "kind"),\n                        name="uq_one_exam_per_level_year_kind",',
        'fields=("level", "kind"),\n                        name="uq_one_exam_per_level_year_kind",',
    ),
    (
        # level__gte=0 always holds for a PositiveSmallIntegerField, so this
        # disables the check regardless of what kind is actually saved.
        "ck-exam-kind-valid",
        "exams/migrations/0001_initial.py",
        'condition=models.Q(("kind__in", ["PRACTICAL", "THEORY"])),',
        'condition=models.Q(("level__gte", 0)),',
    ),
    (
        # Replaces the whole condition with one that always holds, so every exam is
        # accepted. Killed by each case of test_a_practical_exam_needs_all_four_timings:
        # the exam with a missing timing saves and pytest.raises sees nothing.
        "practical-timings-check-dropped",
        "exams/migrations/0017_exam_timings.py",
        'condition=models.Q(\n                    models.Q(("kind", "PRACTICAL"), _negated=True),\n'
        "                    models.Q(\n"
        '                        ("grace_seconds__isnull", False),\n'
        '                        ("lead_in_seconds__isnull", False),\n'
        '                        ("prep_seconds__isnull", False),\n'
        '                        ("score_seconds__isnull", False),\n'
        "                    ),\n"
        '                    _connector="OR",\n'
        "                ),",
        'condition=models.Q(("level__gte", 0)),',
    ),
    (
        # Takes grace_seconds out of the "all four set" arm. Only the grace case of
        # the parametrized test sets that one field to None, so only it can notice.
        "practical-timings-grace-unchecked",
        "exams/migrations/0017_exam_timings.py",
        '                        ("grace_seconds__isnull", False),\n',
        "",
    ),
    (
        # As above for lead_in_seconds: killed by the lead_in_seconds case alone.
        "practical-timings-lead-in-unchecked",
        "exams/migrations/0017_exam_timings.py",
        '                        ("lead_in_seconds__isnull", False),\n',
        "",
    ),
    (
        # As above for prep_seconds: killed by the prep_seconds case alone.
        "practical-timings-prep-unchecked",
        "exams/migrations/0017_exam_timings.py",
        '                        ("prep_seconds__isnull", False),\n',
        "",
    ),
    (
        # As above for score_seconds: killed by the score_seconds case alone.
        "practical-timings-score-unchecked",
        "exams/migrations/0017_exam_timings.py",
        '                        ("score_seconds__isnull", False),\n',
        "",
    ),
    (
        # Un-negates the kind test, so the rule demands timings of every exam EXCEPT
        # practicals. Killed from both sides: the four practical cases now save, and the
        # theory exam is refused (Failing row ... THEORY, null, null, null, null).
        "practical-timings-rule-inverted",
        "exams/migrations/0017_exam_timings.py",
        "_negated=True",
        "_negated=False",
    ),
    (
        # OR becomes AND: a theory exam would have to be "not practical AND all four
        # set". Only test_a_theory_exam_needs_no_timings can see it, because a
        # practical exam with a missing timing is still refused either way.
        "practical-timings-or-becomes-and",
        "exams/migrations/0017_exam_timings.py",
        '_connector="OR"',
        '_connector="AND"',
    ),
    (
        # The sample routines must carry a length. NULL is the absence the runner has
        # to refuse, so a loader that forgets it must fail a test, not a candidate.
        "sample-video-length-null",
        "exams/management/commands/load_samples.py",
        "video_seconds=90",
        "video_seconds=None",
    ),
    (
        "ordering-component",
        "exams/models/definition.py",
        'ordering = ["position"]',
        "ordering = []",
    ),
    (
        # A component has no meaning without its exam. Under PROTECT the exam
        # cannot be deleted at all, so the cascade test stops seeing an empty table.
        "ondelete-component-exam",
        "exams/models/definition.py",
        'on_delete=models.CASCADE, related_name="components"',
        'on_delete=models.PROTECT, related_name="components"',
    ),
    (
        # Swaps the key onto a column the tests vary freely, so the constraint
        # still exists and still never fires.
        "uq-component-position",
        "exams/migrations/0002_examcomponent.py",
        'fields=("exam", "position"),\n                        name="uq_one_component_position_per_exam",',
        'fields=("exam", "name"),\n                        name="uq_one_component_position_per_exam",',
    ),
    (
        "uq-component-aspect",
        "exams/migrations/0002_examcomponent.py",
        'fields=("exam", "aspect"),\n                        name="uq_one_component_per_aspect_per_exam",',
        'fields=("exam", "name"),\n                        name="uq_one_component_per_aspect_per_exam",',
    ),
    (
        # position__gte=0 always holds, so the check passes whatever marking
        # scheme is stored -- including the '' Django writes for an unset field.
        "ck-component-marking-scheme",
        "exams/migrations/0002_examcomponent.py",
        '("marking_scheme__in", ["CHOICE", "NUMERIC"])',
        '("position__gte", 0)',
    ),
    (
        "ordering-markingtablerow",
        "exams/models/definition.py",
        'ordering = ["expert_minimum"]',
        "ordering = []",
    ),
    (
        "ordering-gradebandrow",
        "exams/models/definition.py",
        'ordering = ["minimum"]',
        "ordering = []",
    ),
    (
        "tables-empty-grade-bands",
        "exams/tables.py",
        "return [\n        GradeBand(name=row.name, minimum=row.minimum)\n        for row in component.grade_bands.all()\n    ]",
        "return []",
    ),
    (
        "tables-percentages-not-tuple",
        "exams/tables.py",
        "percentages=tuple(row.percentages)",
        "percentages=row.percentages",
    ),
    (
        # __gte instead of __gt lets a NUMERIC component keep an empty
        # difference_steps array, which the design says must never happen.
        "ck-component-steps-numeric",
        "exams/migrations/0005_alter_examcomponent_difference_steps_and_more.py",
        '("difference_steps__len__gt", 0), ("marking_scheme", "NUMERIC")',
        '("difference_steps__len__gte", 0), ("marking_scheme", "NUMERIC")',
    ),
    (
        "uq-row-expert-minimum",
        "exams/migrations/0004_alter_gradebandrow_minimum_and_more.py",
        'fields=("component", "expert_minimum"),\n                name="uq_one_row_per_expert_minimum_per_component",',
        'fields=("component",),\n                name="uq_one_row_per_expert_minimum_per_component",',
    ),
    (
        # question's FK carries the same PROTECT as practical_item's, so the
        # anchor must include the field name above it to hit only this one.
        "ondelete-membership-question",
        "exams/models/membership.py",
        "question = models.ForeignKey(\n        Question,\n        on_delete=models.PROTECT,",
        "question = models.ForeignKey(\n        Question,\n        on_delete=models.CASCADE,",
    ),
    (
        "uq-membership-duplicate",
        "exams/migrations/0007_componentpracticalitem_componentquestion.py",
        'fields=("component", "question"),\n                        name="uq_one_question_per_component",',
        'fields=("component", "position"),\n                        name="uq_one_question_per_component",',
    ),
    (
        "history-off-sitting",
        "exams/models/sitting.py",
        'override_reason = models.TextField(blank=True, default="")\n\n'
        "    history = HistoricalRecords()",
        'override_reason = models.TextField(blank=True, default="")',
        # Re-anchored 2026-09-25: Task 4 of the judge-records plan put fields
        # between `outcome` and `history`, and this went UNAPPLIED.
    ),
    (
        "ondelete-sitting-judge",
        "exams/models/sitting.py",
        'settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="sittings"',
        'settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="sittings"',
    ),
    (
        "status-default-pending",
        "exams/models/sitting.py",
        "max_length=11, choices=Status.choices, default=Status.PENDING",
        "max_length=11, choices=Status.choices, default=Status.SUBMITTED",
    ),
    (
        # Schema-level: no such constraint exists, so this needs --create-db to
        # take effect. Only "retake the same exam" (test 2) tells this apart
        # from unique-judge-exam-sitting below.
        "unique-judge-sitting",
        "exams/migrations/0008_historicalsitting_sitting.py",
        '            options={\n                "ordering": ["exam", "started_at", "pk"],\n            },\n        ),\n    ]',
        '            options={\n                "ordering": ["exam", "started_at", "pk"],\n            },\n        ),\n        migrations.AddConstraint(\n            model_name="sitting",\n            constraint=models.UniqueConstraint(\n                fields=("judge",), name="uq_test_mutant_judge_only"\n            ),\n        ),\n    ]',
    ),
    (
        "unique-judge-exam-sitting",
        "exams/migrations/0008_historicalsitting_sitting.py",
        '            options={\n                "ordering": ["exam", "started_at", "pk"],\n            },\n        ),\n    ]',
        '            options={\n                "ordering": ["exam", "started_at", "pk"],\n            },\n        ),\n        migrations.AddConstraint(\n            model_name="sitting",\n            constraint=models.UniqueConstraint(\n                fields=("judge", "exam"), name="uq_test_mutant_judge_exam"\n            ),\n        ),\n    ]',
    ),
    (
        # Same trap as the on_delete above: ComponentPracticalItem carries an
        # identical ordering line, so the anchor needs the class header.
        "ordering-membership",
        "exams/models/membership.py",
        'class ComponentQuestion(models.Model):\n    component = models.ForeignKey(\n        ExamComponent,\n        on_delete=models.CASCADE,\n        related_name="question_members",\n    )\n    question = models.ForeignKey(\n        Question,\n        on_delete=models.PROTECT,\n        related_name="component_memberships",\n    )\n    position = models.PositiveSmallIntegerField(\n        help_text="The position of the question within the component."\n    )\n\n    class Meta:\n        ordering = ["position"]',
        'class ComponentQuestion(models.Model):\n    component = models.ForeignKey(\n        ExamComponent,\n        on_delete=models.CASCADE,\n        related_name="question_members",\n    )\n    question = models.ForeignKey(\n        Question,\n        on_delete=models.PROTECT,\n        related_name="component_memberships",\n    )\n    position = models.PositiveSmallIntegerField(\n        help_text="The position of the question within the component."\n    )\n\n    class Meta:\n        ordering = []',
    ),
    (
        # Drops the correctness filter, so the generator yields the first option
        # regardless of is_correct. Only a snapshot assertion on which option is
        # actually recorded correct catches this.
        "freeze-key-ignores-correctness",
        "exams/freeze.py",
        "(option for option in question.options.all() if option.is_correct), None",
        "(option for option in question.options.all()), None",
    ),
    (
        "freeze-empty-blocks",
        "exams/freeze.py",
        '"blocks": [_block(block) for block in question.blocks.all()],',
        '"blocks": [],',
    ),
    (
        "freeze-position-constant",
        "exams/freeze.py",
        "position=next(positions),",
        "position=1,",
    ),
    (
        "freeze-expert-score-float",
        "exams/freeze.py",
        '"expert_score": str(practical_item.expert_score),',
        '"expert_score": str(float(practical_item.expert_score)),',
    ),
    (
        # Reads sitting.status off the caller's object instead of the row the
        # select_for_update just locked -- the bug this actually shipped with,
        # found by probe rather than by a test. test_starting_an_already_started
        # _sitting_raises kills it precisely because it does NOT refresh the
        # sitting: start_sitting rebinds its local to the re-fetched row, so the
        # caller's object still reads PENDING and the second call can only raise
        # by consulting the database. Put a refresh_from_db back in that test and
        # this mutant survives.
        "freeze-guard-before-lock",
        "exams/freeze.py",
        "        sitting = Sitting.objects.select_for_update().get(pk=sitting.pk)\n"
        "        if sitting.status != Status.PENDING:\n"
        "            raise SittingAlreadyStarted()",
        "        if sitting.status != Status.PENDING:\n"
        "            raise SittingAlreadyStarted()\n"
        "        sitting = Sitting.objects.select_for_update().get(pk=sitting.pk)",
    ),
    (
        "ordering-sittingitem",
        "exams/models/sitting.py",
        'ordering = ["position", "pk"]',
        'ordering = ["-position", "pk"]',
    ),
    (
        # Passes a float where a Decimal is required. It cannot silently misprice a
        # mark -- Decimal refuses float operands outright -- so this dies on a
        # TypeError inside mark_numeric rather than on an assertion. That refusal is
        # what makes F3 unable to be quiet in this codebase.
        "marking-float-cast",
        "exams/marking.py",
        'expert = Decimal(item.marking_key["expert_score"])',
        'expert = float(item.marking_key["expert_score"])',
    ),
    (
        # Removes the catch that closes F4, so an unreadable answer escapes
        # submit_sitting as UnparseableAnswer -- exactly the legacy crash, on exactly
        # the legacy input. Killed by test_an_unreadable_numeric_response_scores_zero.
        "marking-no-unparseable-catch",
        "exams/marking.py",
        """                try:
                    item.percentage = mark_numeric(response, expert, table)
                except UnparseableAnswer:
                    item.percentage = Decimal("0")  # F4""",
        "                item.percentage = mark_numeric(response, expert, table)",
    ),
    (
        # Marks against the live component instead of the table frozen into the item,
        # which is the whole of the 2026-09-08 decision. Only
        # test_the_mark_uses_the_table_frozen_at_start_of_sitting can see it: every
        # other test edits the table AFTER submission, when the live and frozen tables
        # still agree. That test's positive control is load-bearing -- with its filter
        # matching no rows, this mutant survives again.
        "marking-uses-live-table",
        "exams/marking.py",
        '                table = marking_table_from_json(item.marking_key["marking_table"])',
        "                table = build_marking_table(\n"
        "                    sitting.exam.components.get(position=item.component_position)\n"
        "                )",
    ),
    (
        # Reads sitting.status through item.sitting -- a related object Django caches
        # on the instance after first access -- instead of the row just locked. This
        # was shipped and found by probe on 2026-09-12: a submitted sitting accepted a
        # further response, because the cached Sitting still said IN_PROGRESS. The
        # third appearance of "the object in memory is not the row".
        "record-guard-reads-cached-fk",
        "exams/marking.py",
        """        sitting = Sitting.objects.select_for_update().get(pk=item.sitting_id)
        if sitting.status != Status.IN_PROGRESS:
            raise SittingNotInProgress("Sitting is not in progress.")""",
        """        if item.sitting.status != Status.IN_PROGRESS:
            raise SittingNotInProgress("Sitting is not in progress.")
        sitting = Sitting.objects.select_for_update().get(pk=item.sitting_id)""",
    ),
    (
        # Drops the guard, so a sitting can be submitted twice and every mark is
        # recomputed and rewritten. Killed by test_submitting_twice_raises_an_exception.
        "submit-guard-removed",
        "exams/marking.py",
        """        sitting = Sitting.objects.select_for_update().get(pk=sitting.pk)
        if sitting.status != Status.IN_PROGRESS:
            raise SittingNotInProgress("Sitting is not in progress.")
""",
        "        sitting = Sitting.objects.select_for_update().get(pk=sitting.pk)\n",
    ),
    (
        # Sends choice items down the numeric branch and vice versa. Kills eight tests,
        # so it proves little on its own -- it is here because a branch with no mutant
        # is a branch nobody has confirmed is reached.
        "marking-scheme-branch-swapped",
        "exams/marking.py",
        "            if item.marking_scheme == MarkingScheme.CHOICE:",
        "            if item.marking_scheme != MarkingScheme.CHOICE:",
    ),
    (
        # F5 itself: the total instead of the mean. Legacy summed twenty marks worth
        # five each and printed the total with a % on it, correct only because
        # 5 apparatus x 4 aspects happened to equal 20.
        "results-sum-not-mean",
        "exams/marking.py",
        "            percentage = score_component([item.percentage for item in group])",
        "            percentage = sum(item.percentage for item in group)",
    ),
    (
        # The subtler half of F5: a divisor that happens to match the item count.
        # Invisible at five items, visible at six -- which is why the F5 test insists
        # on six and asserts len(items) == 6 before anything else.
        "results-divisor-hardcoded",
        "exams/marking.py",
        "            percentage = score_component([item.percentage for item in group])",
        "            percentage = sum(item.percentage for item in group) / Decimal(5)",
    ),
    (
        # Grades every component against the live ExamComponent instead of the bands
        # frozen into its items. grade() only reads .name and .minimum, so GradeBandRow
        # rows duck-type straight in. Killed ONLY by
        # test_the_grade_uses_the_bands_frozen_at_start_of_sitting: every other test
        # edits bands after submission, when live and frozen still agree. Verified
        # 2026-09-17 to survive all 196 tests without it.
        "results-uses-live-bands",
        "exams/marking.py",
        "                        bands=grade_bands_from_json(group[0].grade_bands),",
        "                        bands=sitting.exam.components.get(\n"
        "                            name=component_name\n"
        "                        ).grade_bands.all(),",
    ),
    (
        # Grades every group with the first item's bands, so one component's band set
        # leaks across all of them. Killed by the two-band-sets test -- and note an
        # assertion of the form `da != av` also catches this one, while missing the
        # swap, which is why that test asserts two literals.
        "results-bands-leak-across-components",
        "exams/marking.py",
        "                        bands=grade_bands_from_json(group[0].grade_bands),",
        "                        bands=grade_bands_from_json(\n"
        "                            sitting.items.first().grade_bands\n"
        "                        ),",
    ),
    (
        # The freeze accepts a component that cannot be graded, so grade() raises at
        # submission instead -- after a candidate has sat the whole paper.
        "grade-band-guard-removed",
        "exams/freeze.py",
        "            if not bands_json:\n"
        "                raise ComponentHasNoGradeBands(component.name)\n",
        "",
    ),
    (
        # The defect this guard actually shipped with on 2026-09-15: renamed at the
        # class but not at the raise, so firing it gave NameError under a fully green
        # suite. Every component in the suite had just gained bands, which is exactly
        # what stopped the guard ever running. Its own test is what found it.
        "grade-band-guard-wrong-name",
        "exams/freeze.py",
        "raise ComponentHasNoGradeBands(component.name)",
        "raise ComponentHasNoQuestions(component.name)",
    ),
    (
        # component_position exists so results read DA, DB, AV, EX rather than
        # alphabetically. Ordering by name is caught by the four-results test;
        # removing the ordering outright needs the direct-creation test, because the
        # freeze always inserts results in position order anyway.
        "ordering-componentresult",
        "exams/models/sitting.py",
        'ordering = ["component_position", "pk"]',
        'ordering = ["component_name"]',
    ),
    (
        # Nothing but the changelist test reaches ExamAdmin, so unregistering it is
        # the one way the exam admin can vanish that a test sees as a 404.
        "exams-admin-unregister-exam",
        "exams/admin.py",
        "@admin.register(Exam)\nclass ExamAdmin",
        "class ExamAdmin",
    ),
    (
        # Survived all eleven admin tests on 2026-09-25 before the change-page GET:
        # nothing rendered or posted the exam page. Killed by components-TOTAL_FORMS.
        "exams-admin-drop-component-inline",
        "exams/admin.py",
        "inlines = [ExamComponentInline]",
        "inlines = []",
    ),
    (
        # The inline the plan was missing until 2026-09-19. Without it an official
        # can author only the theory half, which decides nothing.
        "exams-admin-drop-practical-inline",
        "exams/admin.py",
        "        ComponentPracticalItemInline,\n",
        "",
    ),
    (
        # A plain ModelAdmin still has a history page -- Django's own admin log --
        # so the URL resolves. Only asserting the OLD status tells them apart.
        "exams-admin-sitting-plain-modeladmin",
        "exams/admin.py",
        "class SittingAdmin(SimpleHistoryAdmin):",
        "class SittingAdmin(admin.ModelAdmin):",
    ),
    # The nine read-only guards, each flipped to True in turn. Change is killed by
    # asserting on the reloaded row, never the status code; delete by exists() after
    # POSTing {"post": "yes"}; add by a GET returning 403, which is sufficient there
    # because add_view refuses before any form exists. All three add guards and
    # the Sitting delete guard survived until 2026-09-25's last two tests.
    (
        "exams-admin-sittingitem-changeable",
        "exams/admin.py",
        *_allow(_SITTING_ITEM, "change"),
    ),
    (
        "exams-admin-sittingitem-addable",
        "exams/admin.py",
        *_allow(_SITTING_ITEM, "add"),
    ),
    (
        "exams-admin-sittingitem-deletable",
        "exams/admin.py",
        *_allow(_SITTING_ITEM, "delete"),
    ),
    (
        "exams-admin-result-changeable",
        "exams/admin.py",
        *_allow(_COMPONENT_RESULT, "change"),
    ),
    ("exams-admin-result-addable", "exams/admin.py", *_allow(_COMPONENT_RESULT, "add")),
    (
        "exams-admin-result-deletable",
        "exams/admin.py",
        *_allow(_COMPONENT_RESULT, "delete"),
    ),
    # Reopening a SUBMITTED sitting would let record_response accept answers into a
    # paper already marked -- the reason Sitting was locked down entirely.
    ("exams-admin-sitting-changeable", "exams/admin.py", *_allow(_SITTING, "change")),
    ("exams-admin-sitting-addable", "exams/admin.py", *_allow(_SITTING, "add")),
    # --- judge records, Task 1 -------------------------------------------------
    (
        # The category import creates judges who have never signed in.
        "accounts-judge-profile-user-required",
        "accounts/migrations/0002_judge_profile_and_roster.py",
        "models.OneToOneField(\n                        blank=True,\n                        null=True,\n",
        "models.OneToOneField(\n                        blank=True,\n",
    ),
    (
        # A ForeignKey drops the uniqueness a OneToOneField carries: one login could
        # then be bound to two judges' histories.
        "accounts-judge-profile-user-not-unique",
        "accounts/migrations/0002_judge_profile_and_roster.py",
        "models.OneToOneField(\n                        blank=True,",
        "models.ForeignKey(\n                        blank=True,",
    ),
    (
        # The plausible "fix" for a nullable one-to-one: NULLS NOT DISTINCT makes the
        # second unlinked judge collide with the first. Only the two-profiles test
        # sees it -- the single-profile test passes either way. This is the mutant
        # that earns that test its place.
        "accounts-judge-profile-nulls-not-distinct",
        "accounts/migrations/0002_judge_profile_and_roster.py",
        '"ordering": ["sagf_id"],\n',
        '"ordering": ["sagf_id"],\n"constraints": [models.UniqueConstraint('
        'fields=("user",), nulls_distinct=False, name="mutant")],\n',
    ),
    (
        "accounts-roster-no-unique-sagf-year",
        "accounts/migrations/0002_judge_profile_and_roster.py",
        '                "constraints": [\n'
        "                    models.UniqueConstraint(\n"
        '                        fields=("sagf_id", "year"),\n'
        '                        name="uq_one_roster_entry_per_judge_per_year",\n'
        "                    )\n"
        "                ],\n",
        '                "constraints": [],\n',
    ),
    (
        # Plan 2 matches Google's verified address against this column.
        "accounts-roster-email-not-lowered",
        "accounts/models.py",
        "        self.email = self.email.lower()\n",
        "",
    ),
    # --- judge records, Task 2 -------------------------------------------------
    (
        # An exclusive bound moves a cycle's first year out of it.
        "cycle-for-year-first-exclusive",
        "exams/models/definition.py",
        "first_year__lte=year",
        "first_year__lt=year",
    ),
    (
        "cycle-for-year-last-exclusive",
        "exams/models/definition.py",
        "last_year__gte=year",
        "last_year__gt=year",
    ),
    (
        "ck-cycle-ends-after-it-starts",
        "exams/migrations/0011_cycles_and_category_requirements.py",
        'condition=models.Q(("first_year__lte", models.F("last_year"))),',
        'condition=models.Q(("first_year__lte", models.F("last_year") + 100)),',
    ),
    (
        # Two minimums for one cell is F2's two-answer-keys shape.
        "uq-category-requirement-cell",
        "exams/migrations/0011_cycles_and_category_requirements.py",
        'fields=("cycle", "category", "dimension"),',
        'fields=("cycle", "category", "dimension", "minimum_grade"),',
    ),
    (
        "ck-category-lower-bound",
        "exams/migrations/0011_cycles_and_category_requirements.py",
        '("category__gte", 1), ("category__lte", 4)',
        '("category__gte", 0), ("category__lte", 4)',
    ),
    (
        "ck-category-upper-bound",
        "exams/migrations/0011_cycles_and_category_requirements.py",
        '("category__gte", 1), ("category__lte", 4)',
        '("category__gte", 1), ("category__lte", 5)',
    ),
    (
        "ck-category-requirement-dimension",
        "exams/migrations/0011_cycles_and_category_requirements.py",
        '("dimension__in", ["DIFFICULTY", "EXECUTION", "ARTISTRY"])',
        '("dimension__in", ["DIFFICULTY", "EXECUTION", "ARTISTRY", "BALANCE"])',
    ),
    # --- judge records, Task 3 -------------------------------------------------
    (
        # Allows a second retest.
        "eligibility-retest-exclusive",
        "exams/eligibility.py",
        "prior_practical_sittings >= PRACTICAL_SITTINGS_PER_CYCLE",
        "prior_practical_sittings > PRACTICAL_SITTINGS_PER_CYCLE",
    ),
    (
        # Refuses the one retest section 2.7 allows.
        "eligibility-no-retest",
        "exams/eligibility.py",
        "PRACTICAL_SITTINGS_PER_CYCLE = 2",
        "PRACTICAL_SITTINGS_PER_CYCLE = 1",
    ),
    (
        "eligibility-theory-retest-limited",
        "exams/eligibility.py",
        "if exam_is_practical and prior_practical_sittings",
        "if prior_practical_sittings",
    ),
    (
        # Conflates "no roster entry" with "an entry permitting nothing".
        "eligibility-roster-truthiness",
        "exams/eligibility.py",
        "if roster_levels is None:",
        "if not roster_levels:",
    ),
    (
        "eligibility-first-refusal-only",
        "exams/eligibility.py",
        "        found.append(Refusal.NOT_ON_ROSTER)\n",
        "        return [Refusal.NOT_ON_ROSTER]\n",
    ),
    # --- judge records, Task 4 -------------------------------------------------
    # Not catalogued: select_for_update() on the judge's profile in enrol(). It only
    # matters when two enrolments race, and no single-threaded test can make them
    # race -- see the mutation-sweep skill on tests that have no mutant.
    (
        # A reason of spaces passes CHECK (reason <> '') and becomes an override.
        "enrol-no-strip",
        "exams/enrolment.py",
        'reason = (override_reason or "").strip()',
        'reason = override_reason or ""',
    ),
    (
        "enrol-override-on-eligible",
        "exams/enrolment.py",
        "            override_by=official if found else None,\n"
        '            override_reason=reason if found else "",\n',
        "            override_by=official if reason else None,\n"
        "            override_reason=reason,\n",
    ),
    (
        # Counts per exam instead of per cycle: two attempts on 2025 and 2027 papers
        # leave the 2028 paper looking unattempted.
        "enrol-count-by-exam",
        "exams/enrolment.py",
        "                exam__year__gte=cycle.first_year,\n"
        "                exam__year__lte=cycle.last_year,\n",
        "                exam=exam,\n",
    ),
    (
        # Counts every earlier cycle too, so a new cycle never resets the limit.
        "enrol-count-ignores-cycle-start",
        "exams/enrolment.py",
        "                exam__year__gte=cycle.first_year,\n",
        "",
    ),
    (
        "enrol-open-sitting-never-checked",
        "exams/enrolment.py",
        "            has_open_sitting=Sitting.objects.filter(",
        "            has_open_sitting=False and Sitting.objects.filter(",
    ),
    (
        # A submitted sitting would block the retest a failed judge is allowed.
        "enrol-open-sitting-any-status",
        "exams/enrolment.py",
        "                status__in=[Status.PENDING, Status.IN_PROGRESS],\n",
        "",
    ),
    (
        # Any refusal waved through: the off-roster, blank-reason and retest tests.
        "enrol-refuses-nothing-without-reason",
        "exams/enrolment.py",
        "        if (found and not reason) or any(",
        "        if any(",
    ),
    (
        # A reason clears ALREADY_ENROLLED, so a resubmitted override form makes a
        # second open sitting -- the defect 1468467 fixed.
        "enrol-reason-overrides-open-sitting",
        "exams/enrolment.py",
        " or any(r in NON_OVERRIDABLE_REFUSALS for r in found):",
        ":",
    ),
    (
        # Re-anchored in sign-in Task 2, when OFFICIAL joined the set.
        "non-overridable-set-empty",
        "exams/eligibility.py",
        "NON_OVERRIDABLE_REFUSALS = frozenset({Refusal.ALREADY_ENROLLED, Refusal.OFFICIAL})",
        "NON_OVERRIDABLE_REFUSALS = frozenset()",
    ),
    # --- sign-in plan, Task 2 ----------------------------------------------------
    (
        # Killers: test_refusals[official], [every-refusal-at-once], and
        # test_an_official_cannot_be_enrolled_even_with_an_override.
        "eligibility-official-not-refused",
        "exams/eligibility.py",
        "        found.append(Refusal.OFFICIAL)\n",
        "        pass\n",
    ),
    (
        # An override reason enrols an official. Only the enrolment test sees it:
        # the pure rule still reports OFFICIAL, enrol just stops treating it as final.
        "official-refusal-overridable",
        "exams/eligibility.py",
        "frozenset({Refusal.ALREADY_ENROLLED, Refusal.OFFICIAL})",
        "frozenset({Refusal.ALREADY_ENROLLED})",
    ),
    (
        # The rule is right and never consulted. Killer: the enrolment test alone,
        # since test_refusals passes the flag in directly.
        "enrol-ignores-staff",
        "exams/enrolment.py",
        "judge_is_official=judge.is_staff,",
        "judge_is_official=False,",
    ),
    (
        "candidate-number-constant",
        "exams/models/sitting.py",
        "    return secrets.token_hex(4).upper()",
        '    return "AAAA0000"',
    ),
    (
        "uq-candidate-number-per-exam",
        "exams/migrations/0014_candidate_number_required_and_unique.py",
        'fields=("exam", "candidate_number"),',
        'fields=("exam", "candidate_number", "judge"),',
    ),
    (
        # Accepts an official with a blank reason.
        "ck-override-reason-blank",
        "exams/migrations/0012_sitting_candidate_number_and_override.py",
        '                        models.Q(("override_reason", ""), _negated=True),\n',
        "",
    ),
    (
        # Accepts a reason with no official.
        "ck-override-official-missing",
        "exams/migrations/0012_sitting_candidate_number_and_override.py",
        '("override_by__isnull", True), ("override_reason", "")',
        '("override_by__isnull", True)',
    ),
    # --- judge records, Task 5 -------------------------------------------------
    (
        "freeze-drops-component-aspect",
        "exams/freeze.py",
        "                        component_aspect=component.aspect,\n",
        "",
    ),
    (
        "results-drop-aspect",
        "exams/marking.py",
        "                    aspect=group[0].component_aspect,\n",
        "",
    ),
    # --- judge records, Task 6 -------------------------------------------------
    (
        # F3's shape: as strings "Pass" >= "Good".
        "awards-compare-grade-names",
        "exams/awards.py",
        "            _rank(achieved.grade, achieved.bands)\n"
        "            >= _rank(requirements[category, dimension], achieved.bands)\n",
        "            achieved.grade >= requirements[category, dimension]\n",
    ),
    (
        # Grades 79.995 before quantizing: below the 80 edge where 80.00 is not.
        "awards-difficulty-unquantized",
        "exams/awards.py",
        "difficulty = score_component([da.percentage, db.percentage])",
        "difficulty = (da.percentage + db.percentage) / 2",
    ),
    (
        "awards-difficulty-bands-unchecked",
        "exams/awards.py",
        "    if da.bands != db.bands:",
        "    if False:",
    ),
    (
        # Returns the worst category met instead of the best.
        "awards-last-category-met",
        "exams/awards.py",
        "(Category.ONE, Category.TWO, Category.THREE, Category.FOUR)",
        "(Category.FOUR, Category.THREE, Category.TWO, Category.ONE)",
    ),
    (
        "awards-execution-reads-artistry",
        "exams/awards.py",
        'DimensionGrade(results["EX"].grade, results["EX"].bands)',
        'DimensionGrade(results["AV"].grade, results["AV"].bands)',
    ),
    (
        # A typo in the section 2.6 table ranks as Fail and is always met.
        "awards-unknown-grade-ranks-lowest",
        "exams/awards.py",
        "    raise UnknownGrade(name)",
        "    return 0",
    ),
    # --- judge records, Task 7 -------------------------------------------------
    (
        # The original spec's formula: the drop limit treated as another cap. A
        # previous Category 1 examined at 4 is awarded 4 instead of 3.
        "bounds-floor-as-cap",
        "exams/awards.py",
        "suggested = Category(min(suggested, floor))",
        "suggested = Category(max(suggested, floor))",
    ),
    (
        "bounds-floor-replaces-result",
        "exams/awards.py",
        "suggested = Category(min(suggested, floor))",
        "suggested = floor",
    ),
    (
        "bounds-cap-replaces-result",
        "exams/awards.py",
        "suggested = Category(max(suggested, cap))",
        "suggested = cap",
    ),
    (
        "bounds-drop-limit-one",
        "exams/awards.py",
        "DROP_LIMIT = 2",
        "DROP_LIMIT = 1",
    ),
    (
        # Category 2's floor of 4 disappears.
        "bounds-floor-edge-exclusive",
        "exams/awards.py",
        "previous[-1] + DROP_LIMIT <= Category.FOUR",
        "previous[-1] + DROP_LIMIT < Category.FOUR",
    ),
    (
        # Best rather than latest: a worse retest would not replace the result.
        "bounds-floor-from-best",
        "exams/awards.py",
        "    floor = None\n",
        "    floor = None\n    previous = sorted(previous, reverse=True)\n",
    ),
    (
        # Any earlier cycle, not the previous one: no interruption rule.
        "bounds-floor-from-any-earlier-cycle",
        "exams/awards.py",
        "if prior.cycle_first_year == previous_cycle_first_year",
        "if prior.cycle_first_year < cycle_first_year",
    ),
    (
        # A retest's own first attempt would lift the first-cycle cap.
        "bounds-this-cycle-counts-as-earlier",
        "exams/awards.py",
        "prior.cycle_first_year < cycle_first_year for prior in history",
        "prior.cycle_first_year <= cycle_first_year for prior in history",
    ),
    (
        # FAIL would compare as better than Category 1.
        "category-fail-zero",
        "exams/awards.py",
        "    FAIL = 5",
        "    FAIL = 0",
    ),
    # --- judge records, Task 8 -------------------------------------------------
    # `models.Q(("reason", ""), _negated=True)` occurs in two constraints, so the
    # two reason mutants anchor on the line before it; the sweep replaces only the
    # first match.
    (
        "ck-cert-exam-without-sitting",
        "exams/migrations/0016_certification.py",
        'models.Q(("source", "EXAM"), ("sitting__isnull", False)),',
        'models.Q(("source", "EXAM")),',
    ),
    (
        "ck-cert-imported-reason-optional",
        "exams/migrations/0016_certification.py",
        '                            ("source", "EXAM"),\n'
        '                            models.Q(("reason", ""), _negated=True),\n',
        '                            ("source", "EXAM"),\n'
        '                            models.Q(("source", "IMPORTED")),\n',
    ),
    (
        # Only the [cap] case of the per-column test sees this.
        "ck-cert-imported-may-have-cap",
        "exams/migrations/0016_certification.py",
        '                                ("cap__isnull", True),\n',
        "",
    ),
    (
        "ck-cert-exam-may-lack-suggestion",
        "exams/migrations/0016_certification.py",
        '                                ("suggested_category__isnull", False),\n',
        "",
    ),
    (
        # Refuses a departure even with a reason.
        "ck-cert-departure-reason-ignored",
        "exams/migrations/0016_certification.py",
        '                            ("category", models.F("suggested_category")),\n'
        '                            models.Q(("reason", ""), _negated=True),\n',
        '                            ("category", models.F("suggested_category")),\n',
    ),
    (
        # Demands a reason for following the suggestion: only the valid-row control
        # test sees this.
        "ck-cert-following-needs-reason",
        "exams/migrations/0016_certification.py",
        '                            ("category", models.F("suggested_category")),\n',
        "",
    ),
    (
        "ck-cert-range-forgets-floor",
        "exams/migrations/0016_certification.py",
        '                            ("floor__range", (1, 5)),\n',
        "",
    ),
    (
        "ck-cert-range-admits-zero",
        "exams/migrations/0016_certification.py",
        '                            ("category__range", (1, 5)),\n',
        '                            ("category__range", (0, 5)),\n',
    ),
    # --- judge records, Task 9 -------------------------------------------------
    (
        # Without the locked re-read the guards read the caller's instance: a stale
        # object still saying SUBMITTED lets an already-certified sitting through.
        # Re-anchored in sign-in Task 1, when the candidate guard landed between the
        # re-read and the status check; the old anchor spanned both and went
        # UNAPPLIED. It also drops the row lock, which no test can see (untested by
        # design: a race needs two connections).
        "certify-guard-trusts-instance",
        "exams/certification.py",
        "        sitting = Sitting.objects.select_for_update().get(pk=sitting.pk)\n",
        "",
    ),
    (
        # --- sign-in plan, Task 1. Killer: test_an_official_cannot_certify_their_own_sitting.
        "certify-candidate-may-certify-themselves",
        "exams/certification.py",
        "        if sitting.judge_id == official.pk:\n",
        "        if False:\n",
    ),
    (
        # Compares a JudgeProfile id with a User id, the plausible slip. Survives
        # whenever every table's sequence is at 1, so the killer requests
        # `official` first to push the candidate to user pk 2, and asserts the ids
        # differ so dropping that fixture fails instead of disarming the test.
        "certify-candidate-check-reads-profile-id",
        "exams/certification.py",
        "sitting.judge_id == official.pk",
        "sitting.judge.judge_profile.pk == official.pk",
    ),
    (
        "certify-theory-allowed",
        "exams/certification.py",
        "    if sitting.exam.kind != ExamKind.PRACTICAL:",
        "    if False:",
    ),
    (
        "certify-results-check-forgets-av",
        "exams/certification.py",
        "missing = set(Aspect.values) - set(",
        'missing = {"DA", "DB", "EX"} - set(',
    ),
    (
        "certify-sitting-left-submitted",
        "exams/certification.py",
        "        sitting.status = Status.CERTIFIED\n",
        "",
    ),
    (
        # Every judge's certifications counted as this judge's history.
        "certify-history-anyones",
        "exams/certification.py",
        "profile.certifications.select_related",
        "Certification.objects.select_related",
    ),
    (
        # Every judge treated as a first-time brevet: a returning Category 1 capped at 3.
        "certify-history-ignored",
        "exams/certification.py",
        "            history=history,\n",
        "            history=[],\n",
    ),
    (
        # Best rather than latest -- section 2.7's retest would not be final.
        "certify-history-newest-first",
        "exams/certification.py",
        '.order_by("pk")',
        '.order_by("-pk")',
    ),
    (
        "certify-no-previous-cycle",
        "exams/certification.py",
        "previous_cycle_first_year=previous.first_year if previous else None,",
        "previous_cycle_first_year=None,",
    ),
    (
        "certify-reason-not-stripped",
        "exams/certification.py",
        "reason=reason.strip(),",
        "reason=reason,",
    ),
    (
        # The official's judgement silently replaced by the suggestion. Only a
        # departure can tell the two apart -- every other test follows it.
        "certify-stores-suggestion-not-choice",
        "exams/certification.py",
        "            category=category,\n",
        "            category=bounds.suggested,\n",
    ),
    (
        "certify-examination-stored-as-suggested",
        "exams/certification.py",
        "examination_category=assessment.examination,",
        "examination_category=assessment.bounds.suggested,",
    ),
    # Both FKs into Sitting CASCADE, so this one click erases every mark and grade.
    ("exams-admin-sitting-deletable", "exams/admin.py", *_allow(_SITTING, "delete")),
    # --- judge records, Task 10: parse ---------------------------------------
    (
        "roster-email-not-lowercased",
        "accounts/roster.py",
        '(row.get("email") or "").strip().lower()',
        '(row.get("email") or "").strip()',
    ),
    (
        "roster-levels-split-on-comma",
        "accounts/roster.py",
        '(row.get("levels") or "").split(";")',
        '(row.get("levels") or "").split(",")',
    ),
    (
        # A blank id is an entry no real judge can ever match.
        "roster-parse-accepts-blank-id",
        "accounts/roster.py",
        "if not sagf_id:",
        "if False:",
    ),
    (
        "roster-parse-accepts-spaces-as-id",
        "accounts/roster.py",
        '(row.get("sagf_id") or "").strip()',
        '(row.get("sagf_id") or "")',
    ),
    (
        "roster-parse-missing-id-crashes",
        "accounts/roster.py",
        '(row.get("sagf_id") or "").strip()',
        'row.get("sagf_id").strip()',
    ),
    (
        # csv.DictReader gives None for a column a short row does not reach.
        "roster-parse-missing-levels-crashes",
        "accounts/roster.py",
        '(row.get("levels") or "").split(";")',
        'row.get("levels").split(";")',
    ),
    (
        "roster-parse-accepts-blank-email",
        "accounts/roster.py",
        "if not email:",
        "if False:",
    ),
    (
        "roster-parse-accepts-spaces-as-email",
        "accounts/roster.py",
        '(row.get("email") or "").strip().lower()',
        '(row.get("email") or "").lower()',
    ),
    (
        "roster-parse-missing-email-crashes",
        "accounts/roster.py",
        '(row.get("email") or "").strip().lower()',
        'row.get("email").strip().lower()',
    ),
    (
        # The plan's review gate: a second row silently replaces the first.
        "roster-duplicates-last-wins",
        "accounts/roster.py",
        "        if sagf_id in seen:\n",
        "        if False:\n",
    ),
    (
        # Only a third row with the same id sees this: the second would still be
        # reported, but then overwrites `seen`, so the third names the wrong line.
        "roster-duplicate-not-skipped",
        "accounts/roster.py",
        "            continue\n        seen[sagf_id] = line\n",
        "            pass\n        seen[sagf_id] = line\n",
    ),
    (
        "roster-line-numbers-ignore-header",
        "accounts/roster.py",
        "enumerate(rows, start=2)",
        "enumerate(rows, start=1)",
    ),
    (
        "roster-errors-do-not-reject-file",
        "accounts/roster.py",
        "return ([] if errors else parsed, errors)",
        "return (parsed, errors)",
    ),
    (
        # An id of exactly the column's length must still parse.
        "roster-sagf-id-length-off-by-one",
        "accounts/roster.py",
        "if len(sagf_id) > MAX_SAGF_ID:",
        "if len(sagf_id) >= MAX_SAGF_ID:",
    ),
    (
        # Postgres would refuse it at confirm, as a 500 instead of a line number.
        "roster-sagf-id-length-unchecked",
        "accounts/roster.py",
        "if len(sagf_id) > MAX_SAGF_ID:",
        "if False:",
    ),
    # --- judge records, Task 10: diff ----------------------------------------
    (
        "roster-diff-no-adds",
        "accounts/roster.py",
        "return RosterChanges(add=added, change=change, remove=remove)",
        "return RosterChanges(add=[], change=change, remove=remove)",
    ),
    (
        "roster-diff-no-removes",
        "accounts/roster.py",
        "return RosterChanges(add=added, change=change, remove=remove)",
        "return RosterChanges(add=added, change=change, remove=[])",
    ),
    (
        "roster-diff-unchanged-is-change",
        "accounts/roster.py",
        "existing_by_id[row.sagf_id] != row\n",
        "existing_by_id[row.sagf_id] == row\n",
    ),
    (
        # A levels-only change would pass unnoticed into the stored roster.
        "roster-diff-compares-email-only",
        "accounts/roster.py",
        "existing_by_id[row.sagf_id] != row\n",
        "existing_by_id[row.sagf_id].email != row.email\n",
    ),
    (
        # The stored row dropped from the pair. An edit to a judge already in the
        # diff then leaves the diff identical, and the stale check cannot see it --
        # which is how the pair came to exist (2026-10-24).
        "roster-diff-change-forgets-stored",
        "accounts/roster.py",
        "(existing_by_id[row.sagf_id], row)",
        "(row, row)",
    ),
    # --- judge records, Task 10: apply ---------------------------------------
    (
        # bulk_create skips save() and signals: no history row for the add.
        "roster-apply-bulk-create",
        "accounts/roster.py",
        "        for row in changes.add:\n"
        "            RosterEntry.objects.create(\n"
        "                sagf_id=row.sagf_id,\n"
        "                email=row.email,\n"
        "                year=year,\n"
        "                levels=row.levels,\n"
        "            )\n",
        "        RosterEntry.objects.bulk_create(\n"
        "            RosterEntry(\n"
        "                sagf_id=row.sagf_id, email=row.email, year=year, levels=row.levels\n"
        "            )\n"
        "            for row in changes.add\n"
        "        )\n",
    ),
    (
        # The plan's review gate: update() writes the row and no history.
        "roster-apply-bulk-update",
        "accounts/roster.py",
        "            entry = RosterEntry.objects.get(sagf_id=row.sagf_id, year=year)\n"
        "            entry.email = row.email\n"
        "            entry.levels = row.levels\n"
        "            entry.save()\n",
        "            RosterEntry.objects.filter(sagf_id=row.sagf_id, year=year).update(\n"
        "                email=row.email, levels=row.levels\n"
        "            )\n",
    ),
    (
        # Killed only under django_db(transaction=True): inside the default test
        # transaction the DataError aborts everything anyway.
        "roster-apply-not-atomic",
        "accounts/roster.py",
        "    with transaction.atomic():\n        for row in changes.add:\n",
        "    if True:\n        for row in changes.add:\n",
    ),
    (
        "roster-remove-ignores-year",
        "accounts/roster.py",
        "            entry = RosterEntry.objects.get(sagf_id=row.sagf_id, year=year)\n"
        "            entry.delete()\n",
        "            RosterEntry.objects.filter(sagf_id=row.sagf_id).delete()\n",
    ),
    (
        # Empties the year's whole roster to remove one judge.
        "roster-remove-ignores-sagf-id",
        "accounts/roster.py",
        "            entry = RosterEntry.objects.get(sagf_id=row.sagf_id, year=year)\n"
        "            entry.delete()\n",
        "            RosterEntry.objects.filter(year=year).delete()\n",
    ),
    # --- judge records, Task 10: load, confirm, session ----------------------
    (
        "roster-load-all-years",
        "accounts/roster.py",
        "RosterEntry.objects.filter(year=year).values(",
        "RosterEntry.objects.all().values(",
    ),
    (
        # Survives a test that inserts in sorted order: Postgres hands back a small
        # table in insertion order. The test inserts SAGF-0003 before SAGF-0002.
        "roster-load-unordered",
        "accounts/roster.py",
        '.values("sagf_id", "email", "levels")',
        '.values("sagf_id", "email", "levels").order_by()',
    ),
    (
        # [1, 2] != (1, 2): every stored judge becomes a change.
        "roster-load-levels-as-list",
        "accounts/roster.py",
        'levels=tuple(row["levels"]),',
        'levels=row["levels"],',
    ),
    (
        # The plan's review gate.
        "roster-confirm-no-stale-check",
        "accounts/roster.py",
        "    if diff_roster(load_roster(year=year), incoming) != preview:\n"
        "        raise RosterChanged\n",
        "",
    ),
    (
        # Only test_confirm_applies_a_fresh_roster sees this: every other confirm
        # test expects a refusal.
        "roster-confirm-always-refuses",
        "accounts/roster.py",
        "    if diff_roster(load_roster(year=year), incoming) != preview:\n"
        "        raise RosterChanged\n",
        "    raise RosterChanged\n",
    ),
    (
        # Still raises, so pytest.raises is satisfied; only the table literal sees
        # the direct edit overwritten.
        "roster-confirm-checks-after-writing",
        "accounts/roster.py",
        "    if diff_roster(load_roster(year=year), incoming) != preview:\n"
        "        raise RosterChanged\n"
        "\n"
        "    apply_roster(preview, year=year)\n",
        "    stale = diff_roster(load_roster(year=year), incoming) != preview\n"
        "    apply_roster(preview, year=year)\n"
        "    if stale:\n"
        "        raise RosterChanged\n",
    ),
    (
        # Invisible unless the test sends the data through json: in memory the
        # tuples survive and tuple() of a tuple changes nothing.
        "roster-session-levels-as-list",
        "accounts/roster.py",
        'levels=tuple(data["levels"]),',
        'levels=data["levels"],',
    ),
    (
        "roster-session-change-pair-reversed",
        "accounts/roster.py",
        "                _row_from_dict(old),\n                _row_from_dict(new),\n",
        "                _row_from_dict(new),\n                _row_from_dict(old),\n",
    ),
    # --- judge records, Task 10: admin views ---------------------------------
    (
        # The admin's catch-all <path:object_id>/ takes "import" for a pk.
        "roster-admin-urls-after-catchall",
        "accounts/admin.py",
        '        return [\n            path(\n                "import/",\n',
        "        return super().get_urls() + [\n"
        "            path(\n"
        '                "import/",\n',
    ),
    (
        "roster-admin-import-not-staff-only",
        "accounts/admin.py",
        "self.admin_site.admin_view(self.import_view)",
        "self.import_view",
    ),
    (
        # A non-staff client cannot reach this: it could not upload, so nothing is
        # waiting. Only an official demoted after uploading separates them.
        "roster-admin-confirm-not-staff-only",
        "accounts/admin.py",
        "self.admin_site.admin_view(require_POST(self.confirm_view))",
        "require_POST(self.confirm_view)",
    ),
    (
        # CSRF protection does not check GET: any page could confirm an import.
        "roster-admin-confirm-accepts-get",
        "accounts/admin.py",
        "require_POST(self.confirm_view)",
        "self.confirm_view",
    ),
    (
        # The plan's review gate, and count() == 1 could not see it: the fixture's
        # one add and one remove cancel. Only the table literal kills it.
        "roster-admin-preview-writes",
        "accounts/admin.py",
        "                    preview = diff_roster(load_roster(year), parsed)\n",
        "                    preview = diff_roster(load_roster(year), parsed)\n"
        '                    __import__("accounts.roster").roster.apply_roster(\n'
        "                        preview, year=year\n"
        "                    )\n",
    ),
    (
        # ModelAdmin is one instance for every request: a preview kept on it shows
        # one official's file to the next.
        "roster-admin-preview-shared-between-requests",
        "accounts/admin.py",
        "        preview = None\n"
        "        errors = []\n"
        "        from django.shortcuts import render\n"
        "\n"
        '        if request.method == "POST":\n'
        "            form = RosterImportForm(request.POST, request.FILES)\n"
        "            if form.is_valid():\n"
        '                uploaded_file = form.cleaned_data["roster"]\n'
        '                year = form.cleaned_data["year"]\n'
        '                lines = uploaded_file.read().decode("utf-8-sig").splitlines()\n'
        "                rows = list(csv.DictReader(lines))\n"
        "                parsed, errors = parse_roster(rows)\n"
        "                if not errors:\n"
        "                    preview = diff_roster(load_roster(year), parsed)\n",
        '        preview = getattr(type(self), "_last_preview", None)\n'
        "        errors = []\n"
        "        from django.shortcuts import render\n"
        "\n"
        '        if request.method == "POST":\n'
        "            form = RosterImportForm(request.POST, request.FILES)\n"
        "            if form.is_valid():\n"
        '                uploaded_file = form.cleaned_data["roster"]\n'
        '                year = form.cleaned_data["year"]\n'
        '                lines = uploaded_file.read().decode("utf-8-sig").splitlines()\n'
        "                rows = list(csv.DictReader(lines))\n"
        "                parsed, errors = parse_roster(rows)\n"
        "                if not errors:\n"
        "                    preview = diff_roster(load_roster(year), parsed)\n"
        "                    type(self)._last_preview = preview\n",
    ),
    (
        "roster-admin-diffs-wrong-year",
        "accounts/admin.py",
        "diff_roster(load_roster(year), parsed)",
        "diff_roster(load_roster(year - 1), parsed)",
    ),
    (
        # One bad cell parses to [] -- and [] diffs as "remove every judge".
        "roster-admin-diffs-despite-errors",
        "accounts/admin.py",
        "                if not errors:\n",
        "                if True:\n",
    ),
    (
        # Excel's CSV UTF-8 starts with a BOM; the first header becomes ﻿sagf_id.
        "roster-admin-ignores-bom",
        "accounts/admin.py",
        'decode("utf-8-sig")',
        'decode("utf-8")',
    ),
    (
        "roster-admin-session-not-stored",
        "accounts/admin.py",
        'request.session["roster_import"] = {',
        "_ = {",
    ),
    (
        # The view bypassing the stale check -- confirm_roster's own tests cannot
        # see which function the view calls.
        "roster-admin-confirm-skips-stale-check",
        "accounts/admin.py",
        'confirm_roster(incoming, year=data["year"], preview=preview)',
        '__import__("accounts.roster").roster.apply_roster(preview, year=data["year"])',
    ),
    (
        # Nothing applied and nothing said: the official assumes it worked.
        "roster-admin-stale-is-silent",
        "accounts/admin.py",
        "            messages.error(\n"
        '                request, "The roster changed since the preview. Upload the file again."\n'
        "            )\n",
        "",
    ),
    (
        "roster-admin-nothing-waiting-crashes",
        "accounts/admin.py",
        'request.session.pop("roster_import", None)',
        'request.session.pop("roster_import")',
    ),
    # --- judge records, Task 10: the preview template ------------------------
    (
        "roster-template-hides-errors",
        "accounts/templates/admin/accounts/rosterentry/import.html",
        "    {% for error in errors %}\n"
        "      <p>Line {{ error.line }}: {{ error.message }}</p>\n"
        "    {% endfor %}\n",
        "",
    ),
    (
        "roster-template-hides-adds",
        "accounts/templates/admin/accounts/rosterentry/import.html",
        "      {% for row in preview.add %}\n",
        "      {% for row in preview.nothing %}\n",
    ),
    (
        "roster-template-hides-changes",
        "accounts/templates/admin/accounts/rosterentry/import.html",
        "      {% for stored, incoming in preview.change %}\n",
        "      {% for stored, incoming in preview.nothing %}\n",
    ),
    (
        "roster-template-hides-removes",
        "accounts/templates/admin/accounts/rosterentry/import.html",
        "      {% for row in preview.remove %}\n",
        "      {% for row in preview.nothing %}\n",
    ),
    (
        "roster-template-no-confirm-button",
        "accounts/templates/admin/accounts/rosterentry/import.html",
        "{% url 'admin:accounts_rosterentry_confirm' %}",
        "",
    ),
    # --- judge records, Task 11: parsing and the diff ------------------------
    (
        "category-parse-fail-importable",
        "exams/category_import.py",
        "if category == Category.FAIL:",
        "if False:",
    ),
    (
        "category-parse-duplicate-last-wins",
        "exams/category_import.py",
        "if sagf_id in seen:",
        "if False:",
    ),
    (
        "category-parse-malformed-crashes",
        "exams/category_import.py",
        "except (ValueError, TypeError):",
        "except TypeError:",
    ),
    (
        # int(None): what csv.DictReader gives for a short row or a wrong header.
        "category-parse-short-row-crashes",
        "exams/category_import.py",
        "except (ValueError, TypeError):",
        "except ValueError:",
    ),
    (
        # Confirming would create a judge whose id is "" and certify them.
        "category-parse-accepts-blank-id",
        "exams/category_import.py",
        "if not sagf_id:",
        "if False:",
    ),
    (
        "category-parse-accepts-spaces-as-id",
        "exams/category_import.py",
        '(row.get("sagf_id") or "").strip()',
        '(row.get("sagf_id") or "")',
    ),
    (
        "category-parse-missing-id-crashes",
        "exams/category_import.py",
        '(row.get("sagf_id") or "").strip()',
        'row.get("sagf_id").strip()',
    ),
    (
        # A partly valid file must be rejected whole, or one typo imports the rest.
        "category-parse-keeps-rows-on-error",
        "exams/category_import.py",
        "return parsed_rows if not errors else [], errors",
        "return parsed_rows, errors",
    ),
    (
        "category-parse-line-numbers-off",
        "exams/category_import.py",
        "enumerate(rows, start=2)",
        "enumerate(rows, start=1)",
    ),
    (
        "category-diff-unchanged-is-supersede",
        "exams/category_import.py",
        "elif old_row.category != new_row.category:",
        "else:",
    ),
    (
        # What the (stored, incoming) pair exists for: with only the incoming row,
        # drift at the source leaves the recomputed diff identical.
        "category-diff-incoming-only",
        "exams/category_import.py",
        "supercedes.append((old_row, new_row))",
        "supercedes.append((new_row, new_row))",
    ),
    (
        "category-diff-drops-adds",
        "exams/category_import.py",
        "add.append(new_row)",
        "pass",
    ),
    (
        # Matching a 2021 TWO against a 2025 TWO would cost the judge their floor.
        "category-load-ignores-cycle",
        "exams/category_import.py",
        "Certification.objects.filter(cycle=cycle)",
        "Certification.objects.all()",
    ),
    (
        "category-load-imported-only",
        "exams/category_import.py",
        "Certification.objects.filter(cycle=cycle)",
        "Certification.objects.filter(cycle=cycle, source=Source.IMPORTED)",
    ),
    (
        "category-load-oldest-wins",
        "exams/category_import.py",
        '.order_by("pk")',
        '.order_by("-pk")',
    ),
    # --- judge records, Task 11: apply and the stale check -------------------
    (
        "category-apply-skips-adds",
        "exams/category_import.py",
        "for row in changes.add:",
        "for row in []:",
    ),
    (
        "category-apply-skips-supersedes",
        "exams/category_import.py",
        "for _old_row, new_row in changes.supercedes:",
        "for _old_row, new_row in []:",
    ),
    (
        "category-apply-add-wrong-cycle",
        "exams/category_import.py",
        "                cycle=cycle,\n"
        "                certified_by=official,\n"
        "                source=Source.IMPORTED,\n"
        "                category=row.category,\n",
        "                cycle=Cycle.objects.first(),\n"
        "                certified_by=official,\n"
        "                source=Source.IMPORTED,\n"
        "                category=row.category,\n",
    ),
    (
        "category-apply-supersede-wrong-cycle",
        "exams/category_import.py",
        "                cycle=cycle,\n"
        "                certified_by=official,\n"
        "                source=Source.IMPORTED,\n"
        "                category=new_row.category,\n",
        "                cycle=Cycle.objects.first(),\n"
        "                certified_by=official,\n"
        "                source=Source.IMPORTED,\n"
        "                category=new_row.category,\n",
    ),
    (
        "category-apply-supersede-keeps-old-category",
        "exams/category_import.py",
        "category=new_row.category,",
        "category=_old_row.category,",
    ),
    (
        "category-apply-add-reason-undated",
        "exams/category_import.py",
        "                category=row.category,\n"
        '                reason=f"Imported from the SAGF register, {date}",\n',
        "                category=row.category,\n"
        '                reason="Imported from the SAGF register",\n',
    ),
    (
        "category-apply-supersede-reason-undated",
        "exams/category_import.py",
        "                category=new_row.category,\n"
        '                reason=f"Imported from the SAGF register, {date}",\n',
        "                category=new_row.category,\n"
        '                reason="Imported from the SAGF register",\n',
    ),
    (
        "category-apply-add-duplicates-profile",
        "exams/category_import.py",
        "profile, _created = JudgeProfile.objects.get_or_create(sagf_id=row.sagf_id)",
        "profile = JudgeProfile.objects.create(sagf_id=row.sagf_id)",
    ),
    (
        "category-apply-not-atomic",
        "exams/category_import.py",
        "with transaction.atomic():",
        'with __import__("contextlib").nullcontext():',
    ),
    (
        "category-confirm-no-stale-check",
        "exams/category_import.py",
        "if diff_categories(load_categories(cycle), incoming) != preview:",
        "if False:",
    ),
    (
        # Only the fresh-preview test sees this: every other test expects a refusal.
        "category-confirm-always-refuses",
        "exams/category_import.py",
        "if diff_categories(load_categories(cycle), incoming) != preview:",
        "if True:",
    ),
    (
        # Survives a fresh-preview test that starts from an empty table.
        "category-confirm-ignores-database",
        "exams/category_import.py",
        "diff_categories(load_categories(cycle), incoming)",
        "diff_categories([], incoming)",
    ),
    (
        "category-confirm-checks-after-writing",
        "exams/category_import.py",
        "    if diff_categories(load_categories(cycle), incoming) != preview:\n"
        '        raise CategoryChanged("Incoming categories do not match the preview")\n'
        "\n"
        "    apply_categories(preview, cycle=cycle, official=official, date=date)\n",
        "    apply_categories(preview, cycle=cycle, official=official, date=date)\n"
        "    if diff_categories(load_categories(cycle), incoming) != preview:\n"
        '        raise CategoryChanged("Incoming categories do not match the preview")\n',
    ),
    # --- judge records, Task 11: the session round trip ----------------------
    (
        "category-session-pair-swapped",
        "exams/category_import.py",
        "(_row_to_dict(old), _row_to_dict(new))",
        "(_row_to_dict(new), _row_to_dict(old))",
    ),
    (
        # JSON turns a tuple into a list; left as a list, a fresh preview compares
        # unequal to the recomputed diff and every confirm is refused.
        "category-session-pair-is-list",
        "exams/category_import.py",
        "(_row_from_dict(old), _row_from_dict(new))",
        "[_row_from_dict(old), _row_from_dict(new)]",
    ),
    (
        "category-session-drops-supersedes",
        "exams/category_import.py",
        'for old, new in preview_data["supercedes"]',
        "for old, new in []",
    ),
    (
        "category-session-drops-adds",
        "exams/category_import.py",
        'for row in preview_data["add"]',
        "for row in []",
    ),
    # --- judge records, Task 11: the admin -----------------------------------
    (
        "certification-admin-allows-add",
        "exams/admin.py",
        "class CertificationAdmin(admin.ModelAdmin):\n"
        "    def has_add_permission(self, request):\n"
        "        return False\n",
        "class CertificationAdmin(admin.ModelAdmin):\n"
        "    def has_add_permission(self, request):\n"
        "        return True\n",
    ),
    (
        "certification-admin-allows-change",
        "exams/admin.py",
        "class CertificationAdmin(admin.ModelAdmin):\n"
        "    def has_add_permission(self, request):\n"
        "        return False\n"
        "\n"
        "    def has_change_permission(self, request, obj=None):\n"
        "        return False\n",
        "class CertificationAdmin(admin.ModelAdmin):\n"
        "    def has_add_permission(self, request):\n"
        "        return False\n"
        "\n"
        "    def has_change_permission(self, request, obj=None):\n"
        "        return True\n",
    ),
    (
        "certification-admin-allows-delete",
        "exams/admin.py",
        "    def has_delete_permission(self, request, obj=None):\n"
        "        return False\n"
        "\n"
        "    def get_urls(self):\n",
        "    def has_delete_permission(self, request, obj=None):\n"
        "        return True\n"
        "\n"
        "    def get_urls(self):\n",
    ),
    (
        "category-admin-import-not-staff-only",
        "exams/admin.py",
        "self.admin_site.admin_view(self.import_view)",
        "self.import_view",
    ),
    (
        # A non-staff client cannot reach this: it could not upload, so nothing is
        # waiting. Only an official demoted after uploading separates them.
        "category-admin-confirm-not-staff-only",
        "exams/admin.py",
        "self.admin_site.admin_view(require_POST(self.confirm_view))",
        "require_POST(self.confirm_view)",
    ),
    (
        # CSRF protection does not check GET: any page could confirm an import.
        "category-admin-confirm-accepts-get",
        "exams/admin.py",
        "require_POST(self.confirm_view)",
        "self.confirm_view",
    ),
    (
        # Empty <select>: `name="cycle"` is still on the page, the cycle's name is not.
        "category-admin-no-cycles-offered",
        "exams/admin.py",
        "forms.ModelChoiceField(queryset=Cycle.objects.all())",
        "forms.ModelChoiceField(queryset=Cycle.objects.none())",
    ),
    (
        # Excel's byte order mark would otherwise become part of the first header.
        "category-admin-decodes-without-bom",
        "exams/admin.py",
        'decode("utf-8-sig")',
        'decode("utf-8")',
    ),
    (
        "category-admin-preview-writes",
        "exams/admin.py",
        "                    preview = diff_categories(load_categories(cycle), parsed)\n",
        "                    preview = diff_categories(load_categories(cycle), parsed)\n"
        '                    __import__("exams.category_import").category_import.apply_categories(preview, cycle=cycle, official=request.user, date=timezone.localdate())\n',
    ),
    (
        "category-admin-preview-ignores-stored",
        "exams/admin.py",
        "preview = diff_categories(load_categories(cycle), parsed)",
        "preview = diff_categories([], parsed)",
    ),
    (
        "category-admin-rejected-file-is-diffed",
        "exams/admin.py",
        "                if not errors:\n",
        "                if True:\n",
    ),
    (
        "category-admin-session-not-stored",
        "exams/admin.py",
        'request.session["category_import_preview"] = {',
        "_ = {",
    ),
    (
        "category-admin-session-stores-first-cycle",
        "exams/admin.py",
        '"cycle": cycle.pk,',
        '"cycle": Cycle.objects.first().pk,',
    ),
    (
        "category-admin-confirm-first-cycle",
        "exams/admin.py",
        'Cycle.objects.get(pk=data["cycle"])',
        "Cycle.objects.first()",
    ),
    (
        "category-admin-confirm-wrong-official",
        "exams/admin.py",
        "official=request.user,",
        'official=type(request.user).objects.order_by("-pk").first(),',
    ),
    (
        "category-admin-confirm-fixed-date",
        "exams/admin.py",
        "date=timezone.localdate(),",
        'date=__import__("datetime").date(2000, 1, 1),',
    ),
    (
        # Survived while the test patched in today's date: the clock and the patch
        # agreed. The patched date must be one that cannot be today.
        "category-admin-confirm-reads-the-clock",
        "exams/admin.py",
        "date=timezone.localdate(),",
        'date=__import__("datetime").date.today(),',
    ),
    (
        # The view bypassing the stale check -- confirm_categories' own tests
        # cannot see which function the view calls.
        "category-admin-confirm-skips-stale-check",
        "exams/admin.py",
        "            confirm_categories(\n"
        "                incoming,\n"
        "                cycle=cycle,\n"
        "                official=request.user,\n"
        "                date=timezone.localdate(),\n"
        "                preview=preview,\n"
        "            )\n",
        '            __import__("exams.category_import").category_import.apply_categories(\n'
        "                preview,\n"
        "                cycle=cycle,\n"
        "                official=request.user,\n"
        "                date=timezone.localdate(),\n"
        "            )\n",
    ),
    (
        "category-admin-stale-crashes",
        "exams/admin.py",
        "except CategoryChanged:",
        "except ZeroDivisionError:",
    ),
    (
        "category-admin-stale-is-silent",
        "exams/admin.py",
        'messages.error(request, "The data has changed since the preview.")',
        "pass",
    ),
    (
        "category-admin-nothing-waiting-crashes",
        "exams/admin.py",
        'request.session.pop("category_import_preview", None)',
        'request.session.pop("category_import_preview")',
    ),
    (
        # A double-click would be told the data changed, which is alarming and wrong.
        "category-admin-second-confirm-finds-the-preview",
        "exams/admin.py",
        'request.session.pop("category_import_preview", None)',
        'request.session.get("category_import_preview", None)',
    ),
    (
        "category-admin-nothing-waiting-is-silent",
        "exams/admin.py",
        'messages.error(request, "No category import to confirm.")',
        "pass",
    ),
    (
        "category-admin-success-is-silent",
        "exams/admin.py",
        'messages.success(request, "Category import confirmed.")',
        "pass",
    ),
    # --- judge records, Task 11: the preview template ------------------------
    (
        "category-template-hides-errors",
        "exams/templates/admin/exams/certification/import.html",
        "<p>Line {{ error.line }}: {{ error.message }}</p>",
        "",
    ),
    (
        "category-template-hides-adds",
        "exams/templates/admin/exams/certification/import.html",
        "<li>{{ row.sagf_id }} - {{ row.category }}</li>",
        "",
    ),
    (
        "category-template-swaps-the-supersede",
        "exams/templates/admin/exams/certification/import.html",
        "{{ stored.category }} → {{ incoming.category }}",
        "{{ incoming.category }} → {{ stored.category }}",
    ),
    (
        "category-template-no-confirm-button",
        "exams/templates/admin/exams/certification/import.html",
        "{% url 'admin:exams_certification_confirm' %}",
        "{% url 'admin:exams_certification_import' %}",
    ),
    (
        # Shown after a rejected file, the button would apply an earlier upload
        # still waiting in the session.
        "category-template-button-without-a-preview",
        "exams/templates/admin/exams/certification/import.html",
        '    <form method="post" action="{% url \'admin:exams_certification_confirm\' %}">\n'
        "      {% csrf_token %}\n"
        '      <input type="submit" value="Confirm import">\n'
        "    </form>\n"
        "  {% endif %}\n",
        "  {% endif %}\n"
        '    <form method="post" action="{% url \'admin:exams_certification_confirm\' %}">\n'
        "      {% csrf_token %}\n"
        '      <input type="submit" value="Confirm import">\n'
        "    </form>\n",
    ),
    # --- The enrolment view (judge records, Task 12). One killer each, all in
    # test_enrolement_form_lists_refusals.py. Deliberately absent: the success
    # redirect, whose removal only changes the official's next screen; the
    # double-submit it seemed to guard against is enrol's own defect, since a
    # double-click sends both POSTs before either redirect arrives.
    (
        # A signed-in non-staff user would reach the form and could enrol anyone.
        "sitting-admin-enrol-not-staff-only",
        "exams/admin.py",
        "self.admin_site.admin_view(self.enrol_view)",
        "self.enrol_view",
    ),
    (
        # The official overrides blind: refused, but told nothing of why.
        "sitting-admin-enrol-swallows-refusals",
        "exams/admin.py",
        "refusals = refused.refusals",
        "refusals = []",
    ),
    (
        # The override names nobody; ck_sitting_override_has_official_and_reason
        # refuses the row, so the official gets a 500. Anchored on the next line:
        # the category confirm passes official=request.user too.
        "sitting-admin-enrol-no-official",
        "exams/admin.py",
        "official=request.user,\n"
        '                        override_reason=form.cleaned_data["override_reason"],',
        "official=None,\n"
        '                        override_reason=form.cleaned_data["override_reason"],',
    ),
    (
        # Records a reason the official never typed. Non-blank, so the check
        # constraint accepts it; only the stored-reason assertion objects.
        "sitting-admin-enrol-fixed-reason",
        "exams/admin.py",
        'override_reason=form.cleaned_data["override_reason"],',
        'override_reason="override",',
    ),
    (
        # The page renders with no fields at all. Killed by the GET's name="judge".
        "sitting-admin-enrol-form-missing",
        "exams/admin.py",
        '"form": form,\n                "refusals": refusals,',
        '"refusals": refusals,',
    ),
    (
        # A user without a profile is offered; choosing one raises JudgeHasNoProfile
        # through the view as a 500 instead of a form error.
        "sitting-admin-enrol-any-user",
        "exams/admin.py",
        "User.objects.filter(judge_profile__isnull=False)",
        "User.objects.all()",
    ),
    (
        # Prints Refusal.NOT_ON_ROSTER, Python's name, instead of the official's text.
        "sitting-admin-enrol-prints-enum-name",
        "exams/templates/admin/exams/sitting/enrol.html",
        "{{ refusal.value }}",
        "{{ refusal }}",
    ),
    # --- The review list (judge records, Task 12 Step 3). Killers are in
    # test_admin.py unless noted. The fixture's AV and EX grades, and its cap
    # and suggestion, were equal until the test set AV to Pass; column swaps
    # survived until then. The per-column template swaps (AV/EX, DA showing DB)
    # went with the refactor that loops over Aspect.values: there is one grade
    # cell left to swap, and grades-reordered breaks its source instead.
    (
        # Killed by require_staff[admin:exams_sitting_review], in the enrolment file.
        "sitting-admin-review-not-staff-only",
        "exams/admin.py",
        "self.admin_site.admin_view(self.review_view)",
        "self.review_view",
    ),
    (
        # A pending sitting reaches assess and raises ResultsIncomplete: a 500.
        "sitting-admin-review-any-status",
        "exams/admin.py",
        "status=Status.SUBMITTED, exam__kind=ExamKind.PRACTICAL",
        "exam__kind=ExamKind.PRACTICAL",
    ),
    (
        # A submitted theory sitting raises NotAPracticalSitting: a 500.
        "sitting-admin-review-any-kind",
        "exams/admin.py",
        "status=Status.SUBMITTED, exam__kind=ExamKind.PRACTICAL",
        "status=Status.SUBMITTED",
    ),
    # Retired: sitting-admin-review-prints-profile. While the template was handed
    # the whole Assessment, {{ row.assessment.profile }} printed the SAGF ID and
    # only test_the_review_list_hides_the_judge stood in the way. The view now
    # passes display values alone, so no template edit can reach the judge and the
    # mutant has nothing left to break. Bringing it back takes two edits -- the
    # Assessment into the context and a template line printing it -- and the
    # anonymity test still kills that pair.
    (
        # Grade cells come from Aspect.values, the one place the column order lives.
        "sitting-admin-review-grades-reordered",
        "exams/admin.py",
        "for aspect in Aspect.values",
        "for aspect in reversed(Aspect.values)",
    ),
    (
        "sitting-admin-review-cap-shows-suggestion",
        "exams/admin.py",
        '"cap": assessment.bounds.cap,',
        '"cap": assessment.bounds.suggested,',
    ),
    (
        "sitting-admin-review-drops-floor",
        "exams/templates/admin/exams/sitting/review.html",
        '<td>{{ row.floor.label | default:"-" }}</td>',
        "",
    ),
    (
        # None.label is a failed lookup, rendered "" rather than None, so
        # default_if_none never fires and the cell comes out blank.
        "sitting-admin-review-floor-default-if-none",
        "exams/templates/admin/exams/sitting/review.html",
        'floor.label | default:"-"',
        'floor.label | default_if_none:"-"',
    ),
    (
        # Prints the IntEnum's number, so a fail would read as "5".
        "sitting-admin-review-examination-unlabelled",
        "exams/templates/admin/exams/sitting/review.html",
        "row.examination.label",
        "row.examination",
    ),
    # --- Category.label. Killers are the rows of test_a_category_labels_itself in
    # test_awards.py; no fixture anywhere renders a fail, so before that test the
    # first mutant survived all 204 exams tests.
    (
        "category-label-fail-reads-as-category-5",
        "exams/awards.py",
        '        if self is Category.FAIL:\n            return "Fail"\n',
        "",
    ),
    (
        # The boundary neighbour: only the FOUR row objects.
        "category-label-four-reads-as-fail",
        "exams/awards.py",
        "if self is Category.FAIL:",
        "if self >= Category.FOUR:",
    ),
    # --- The certify form (judge records, Task 12 Step 4). Killers in test_admin.py.
    # The first test written followed one path, accepting the suggestion with no
    # reason, and all but the status filter survived it; each later test is named
    # for the path it added.
    (
        # A signed-in non-staff user -- the judge -- could certify their own sitting.
        "sitting-admin-certify-not-staff-only",
        "exams/admin.py",
        "self.admin_site.admin_view(self.certify_view)",
        "self.certify_view",
    ),
    (
        # A pending sitting reaches assess: ResultsIncomplete, a 500 on the GET.
        "sitting-admin-certify-any-status",
        "exams/admin.py",
        "            status=Status.SUBMITTED,\n"
        "            exam__kind=ExamKind.PRACTICAL,\n"
        "        )\n"
        "        assessment = assess(sitting)",
        "            exam__kind=ExamKind.PRACTICAL,\n"
        "        )\n"
        "        assessment = assess(sitting)",
    ),
    (
        "sitting-admin-certify-any-kind",
        "exams/admin.py",
        "            exam__kind=ExamKind.PRACTICAL,\n"
        "        )\n"
        "        assessment = assess(sitting)",
        "        )\n        assessment = assess(sitting)",
    ),
    (
        # Only a departure separates the chosen category from the suggestion.
        "sitting-admin-certify-ignores-chosen-category",
        "exams/admin.py",
        'category=Category(form.cleaned_data["category"]),',
        "category=assessment.bounds.suggested,",
    ),
    (
        # A departure with no reason trips ck_certification_departure_has_reason.
        "sitting-admin-certify-drops-reason",
        "exams/admin.py",
        'reason=form.cleaned_data["reason"],\n                        )',
        'reason="",\n                        )',
    ),
    (
        # The name is the confirmation; without it the absent-then-present pair fails.
        "sitting-admin-certify-message-anonymous",
        "exams/admin.py",
        'f"{sitting.judge.get_full_name()}\'s certification successful."',
        '"Certification successful."',
    ),
    (
        "sitting-admin-certify-no-preselection",
        "exams/admin.py",
        '                    "category": assessment.bounds.suggested.value,\n'
        '                    "shown_suggestion"',
        '                    "shown_suggestion"',
    ),
    (
        "sitting-admin-certify-shows-floor-as-suggestion",
        "exams/admin.py",
        '"suggested": assessment.bounds.suggested,\n            },',
        '"suggested": assessment.bounds.floor,\n            },',
    ),
    (
        # The positive control behind the GET's "name absent" assertion.
        "sitting-admin-certify-hides-candidate-number",
        "exams/templates/admin/exams/sitting/certify.html",
        "<p>Candidate Number: {{ candidate_number }}</p>",
        "",
    ),
    (
        # Renders "3", and "5" for a fail.
        "sitting-admin-certify-suggestion-unlabelled",
        "exams/templates/admin/exams/sitting/certify.html",
        "{{ suggested.label  }}",
        "{{ suggested }}",
    ),
    # --- The stale-suggestion guard (8a48ef0). Killers in test_admin.py.
    (
        "sitting-admin-certify-stale-check-never-fires",
        "exams/admin.py",
        '                    form.cleaned_data["shown_suggestion"]\n'
        "                    != assessment.bounds.suggested.value",
        "                    False",
    ),
    (
        # The bound form echoes the stale shown_suggestion, so every resubmit is
        # stale again and the official can never certify.
        "sitting-admin-certify-stale-rerender-keeps-bound-form",
        "exams/admin.py",
        "                    form = CertificationForm(\n"
        "                        initial={\n"
        '                            "category": assessment.bounds.suggested.value,\n'
        '                            "shown_suggestion": assessment.bounds.suggested.value,\n'
        "                        }\n"
        "                    )\n",
        "",
    ),
    (
        # The page sends value="" and a real browser's POST fails the required
        # field. Every other test posts the value by hand, so only the GET
        # assertion in test_the_certify_form_opens_on_the_suggestion objects.
        "sitting-admin-certify-get-omits-shown-suggestion",
        "exams/admin.py",
        '                    "shown_suggestion": assessment.bounds.suggested.value,\n'
        "                }\n"
        "            )\n"
        "        return render(",
        "                }\n            )\n        return render(",
    ),
    # --- The self-certification refusal (sign-in plan, Task 1). Killer:
    # test_the_admin_refuses_an_official_certifying_their_own_sitting.
    (
        # The refusal escapes the view: a 500 in production, a re-raise in tests.
        "sitting-admin-certify-self-refusal-uncaught",
        "exams/admin.py",
        "except OfficialIsTheCandidate:",
        "except ZeroDivisionError:",
    ),
    (
        # The page re-renders with a 200 and says nothing. The message assertion
        # objects; this is its run against a page without the string.
        "sitting-admin-certify-self-refusal-silent",
        "exams/admin.py",
        "                        messages.error(\n"
        "                            request,\n"
        '                            "You cannot certify your own sitting.",\n'
        "                        )\n",
        "                        pass\n",
    ),
    (
        # Success and redirect fall through after the except: the refused official
        # is told both, and gets a 302. The status assertion objects.
        "sitting-admin-certify-self-refusal-falls-through",
        "exams/admin.py",
        "                    else:\n                        messages.success(",
        "                    if True:\n                        messages.success(",
    ),
    # load_samples (developer-guide plan, Task 1). The tables, bands, expert scores
    # and judges' levels are pinned by Task 2's walkthrough, and are catalogued there.
    (
        # Only test_the_samples_refuse_without_debug objects: every other test runs with DEBUG on.
        "samples-debug-guard-off",
        "exams/management/commands/load_samples.py",
        "        if not settings.DEBUG:\n",
        "        if False:\n",
    ),
    (
        # The three [app] cases of the refusal test object.
        "samples-emptiness-guard-off",
        "exams/management/commands/load_samples.py",
        "        if labels:\n",
        "        if False:\n",
    ),
    (
        # Only the [questions] case objects -- each app has its own case.
        "samples-emptiness-skips-questions",
        "exams/management/commands/load_samples.py",
        '("questions", "exams", "accounts")',
        '("exams", "accounts")',
    ),
    (
        "samples-emptiness-skips-exams",
        "exams/management/commands/load_samples.py",
        '("questions", "exams", "accounts")',
        '("questions", "accounts")',
    ),
    (
        "samples-emptiness-skips-accounts",
        "exams/management/commands/load_samples.py",
        '("questions", "exams", "accounts")',
        '("questions", "exams")',
    ),
    (
        # test_a_superuser_does_not_count_as_data: the guide runs createsuperuser before the load.
        "samples-emptiness-counts-the-user",
        "exams/management/commands/load_samples.py",
        "                if model is get_user_model():\n                    continue\n\n",
        "",
    ),
    (
        # `if True:` keeps the block and drops the rollback. Only the failure-partway test objects.
        "samples-load-not-atomic",
        "exams/management/commands/load_samples.py",
        "        with transaction.atomic():\n",
        "        if True:\n",
    ),
    (
        # Names are created in FIG order, so only the position column can disagree with it.
        "samples-apparatus-positions-reversed",
        "exams/management/commands/load_samples.py",
        "Apparatus.objects.create(name=name, position=position)",
        "Apparatus.objects.create(name=name, position=6 - position)",
    ),
    (
        "samples-components-da-db-swapped",
        "exams/management/commands/load_samples.py",
        "[Aspect.DA, Aspect.DB, Aspect.AV, Aspect.EX]",
        "[Aspect.DB, Aspect.DA, Aspect.AV, Aspect.EX]",
    ),
    (
        # Membership position, not apparatus position: the loop's apparatus-names assertion.
        "samples-members-reversed",
        "exams/management/commands/load_samples.py",
        "                practical_item=practical_item,\n                position=position,\n",
        "                practical_item=practical_item,\n                position=6 - position,\n",
    ),
    (
        # Each component holds the previous aspect's items. Nothing in the schema relates an item's aspect to its component's; only the loop's actual_aspects assertion does.
        "samples-items-on-the-wrong-component",
        "exams/management/commands/load_samples.py",
        "                component=component,\n                practical_item=practical_item,\n",
        "                component=list(components.values())[list(components).index(aspect) - 1],\n                practical_item=practical_item,\n",
    ),
    (
        # Rows 2-4 are uniform, so only Category 1 changes -- and the walkthrough never reads it. The §2.6 set assertion is the only killer.
        "samples-dimensions-out-of-order",
        "exams/management/commands/load_samples.py",
        "        Dimension.DIFFICULTY,\n        Dimension.EXECUTION,\n",
        "        Dimension.EXECUTION,\n        Dimension.DIFFICULTY,\n",
    ),
    (
        # A name with no file behind it: startswith still passes, is_file does not.
        "samples-video-name-only",
        "exams/management/commands/load_samples.py",
        '                video=ContentFile(\n                    b"placeholder, not a video",\n                    name=f"sample-{name}.mp4",\n                ),\n',
        '                video=f"routines/sample-{name}.mp4",\n',
    ),
    # load_samples, Task 2: only the walkthrough reads these. Every one is killed in
    # tests/exams/test_samples_walkthrough.py, at enrol or at one of its two asserts.
    (
        # The spec's named mutant: the load succeeds with every count right, and only enrol objects.
        "samples-judge-1-loses-level",
        "exams/management/commands/load_samples.py",
        "    (1, [1, 2]),\n",
        "    (1, [1]),\n",
    ),
    (
        "samples-judge-2-gains-level",
        "exams/management/commands/load_samples.py",
        "    (2, [1]),\n",
        "    (2, [1, 2]),\n",
    ),
    (
        "samples-exam-level-raised",
        "exams/management/commands/load_samples.py",
        "level=2,\n        year=2099",
        "level=3,\n        year=2099",
    ),
    (
        # enrol's Cycle.objects.for_year(2099) raises DoesNotExist. Nothing in Task 1 reads the cycle's years.
        "samples-cycle-excludes-exam-year",
        "exams/management/commands/load_samples.py",
        "last_year=2100",
        "last_year=2098",
    ),
    (
        "samples-roster-wrong-year",
        "exams/management/commands/load_samples.py",
        "            year=2099,\n            levels=levels,",
        "            year=2098,\n            levels=levels,",
    ),
    (
        # The roster is matched to the profile by sagf_id value, not a foreign key.
        "samples-roster-sagf-id-drifts",
        "exams/management/commands/load_samples.py",
        "        RosterEntry.objects.create(\n            sagf_id=sagf_id,",
        '        RosterEntry.objects.create(\n            sagf_id=sagf_id + "X",',
    ),
    (
        # Killed at the results literal (DB's grade_name); assess() would raise UnknownGrade next.
        "samples-band-name-respelled",
        "exams/management/commands/load_samples.py",
        '    ("Very Good", Decimal("70")),',
        '    ("Very good", Decimal("70")),',
    ),
    (
        "samples-band-sets-swapped",
        "exams/management/commands/load_samples.py",
        "    Aspect.DA: DIFFICULTY_BANDS,\n    Aspect.DB: DIFFICULTY_BANDS,\n    Aspect.AV: ARTISTRY_EXECUTION_BANDS,\n    Aspect.EX: ARTISTRY_EXECUTION_BANDS,",
        "    Aspect.DA: ARTISTRY_EXECUTION_BANDS,\n    Aspect.DB: ARTISTRY_EXECUTION_BANDS,\n    Aspect.AV: DIFFICULTY_BANDS,\n    Aspect.EX: DIFFICULTY_BANDS,",
    ),
    (
        "samples-marking-percentage-moved",
        "exams/management/commands/load_samples.py",
        '                Decimal("70"),\n                Decimal("40"),',
        '                Decimal("75"),\n                Decimal("40"),',
    ),
    (
        "samples-difference-step-moved",
        "exams/management/commands/load_samples.py",
        'Decimal("0.30")',
        'Decimal("0.50")',
    ),
    (
        # DB 76.00 -> 70.00 with its grade and the category unchanged: only the percentage literal sees it.
        "samples-expert-score-moved",
        "exams/management/commands/load_samples.py",
        'Decimal("3.30")',
        'Decimal("3.70")',
    ),
    (
        # Every percentage and grade unchanged; only the category assertion objects.
        "samples-category-4-execution-raised",
        "exams/management/commands/load_samples.py",
        '4: ("Pass", "Pass", "Pass"),',
        '4: ("Pass", "Good", "Pass"),',
    ),
    # --- The sign-in rule (sign-in plan, Task 3). Killers are rows of test_decide
    # in tests/accounts/test_signin.py; one row each unless noted.
    (
        # An existing user signs in unverified. Killer: [unverified-existing-user];
        # [unverified] alone cannot see the order, since it has no user to match.
        "signin-verified-checked-after-email-match",
        "accounts/signin.py",
        "    if not verified:\n"
        "        return Refused.UNVERIFIED\n"
        "    if user_with_email is not None:\n"
        "        return SignInAs(user_with_email.user_id, update_email=False)\n",
        "    if user_with_email is not None:\n"
        "        return SignInAs(user_with_email.user_id, update_email=False)\n"
        "    if not verified:\n"
        "        return Refused.UNVERIFIED\n",
    ),
    (
        # Step 2 returns on every path, so running it before step 1 makes step 1
        # unreachable: the swap and the deletion are one mutant. [official-also-on-roster]
        # is the row that says why it matters -- the official comes back as the judge,
        # with the judge's email about to be written over theirs.
        "signin-email-match-skipped",
        "accounts/signin.py",
        "    if user_with_email is not None:\n"
        "        return SignInAs(user_with_email.user_id, update_email=False)\n",
        "",
    ),
    (
        # Two judges sharing an address: the first id would be taken. Killer: [ambiguous],
        # which sits on the boundary with exactly two ids.
        "signin-ambiguous-needs-three",
        "accounts/signin.py",
        "len(latest_roster_sagf_ids) > 1",
        "len(latest_roster_sagf_ids) > 2",
    ),
    (
        # A judge whose roster email changed signs in and keeps the stale address.
        "signin-email-never-updated",
        "accounts/signin.py",
        "update_email=True",
        "update_email=False",
    ),
    (
        # An official reached through the roster signs in as a candidate.
        "signin-roster-path-admits-staff",
        "accounts/signin.py",
        "    if profile.user.is_staff:",
        "    if False:",
    ),
    # accounts/adapter.py. Untested by design, so no entries: the social adapter's own
    # is_open_for_signup (pre_social_login settles everyone first), `.lower()` (every
    # lookup is iexact), updating the email on an email match (differs only in case),
    # select_for_update (needs two connections) and the settings startup guard.
    (
        # The rule runs again for a linked Google account, so a judge whose Google
        # address is no longer on the roster is refused on a later visit. Killer: the
        # returning-judge test, whose second email is found nowhere.
        "adapter-returning-judge-reruns-rule",
        "accounts/adapter.py",
        "if sociallogin.is_existing:",
        "if False:",
    ),
    (
        # The judge's new roster email is never saved on their account.
        "adapter-email-never-updated",
        "accounts/adapter.py",
        "if decision.update_email:",
        "if False:",
    ),
    (
        # Every year counts, so an old holder of the address makes it ambiguous.
        "adapter-every-roster-year-counts",
        "accounts/adapter.py",
        "                        year=newest,\n",
        "",
    ),
    # --- Settings the first real sign-in found missing (sign-in Task 6). None of these is
    # code a test can import: each is a line of config/settings.py, and what it changes
    # is what we send to Google or which allauth URLs exist. `config/` has no scope in
    # SCOPES, so each runs against everything until its killer is remembered.
    # Not catalogued, untested by design: ACCOUNT_EMAIL_VERIFICATION = "none". allauth
    # insists on it beside SOCIALACCOUNT_ONLY, but only through a system check, and
    # pytest does not run the checks.
    (
        # allauth asks Google for `profile` alone, so no email comes back and the rule
        # refuses every judge as unverified. Every adapter test supplies the email itself,
        # so only the redirect to Google can see it. Killer:
        # test_google_is_asked_for_the_email.
        "signin-google-scope-without-email",
        "config/settings.py",
        '"SCOPE": ["email", "profile"],',
        '"SCOPE": ["profile"],',
    ),
    (
        # allauth's default after signing out is `/`, which has no page. Killer:
        # test_signing_out_lands_on_the_sign_in_page, which follows the redirect.
        "signin-logout-redirects-to-nothing",
        "config/settings.py",
        'ACCOUNT_LOGOUT_REDIRECT_URL = "account_login"\n',
        "",
    ),
    (
        # allauth's local accounts come back: password reset, which lets a passwordless
        # judge set a password and skip the roster rule, and password signup. Killers:
        # test_there_is_no_password_reset and test_local_signup_is_closed.
        "signin-local-accounts-allowed",
        "config/settings.py",
        "SOCIALACCOUNT_ONLY = True",
        "SOCIALACCOUNT_ONLY = False",
    ),
    (
        # Google's address is lowercased but User.email keeps its capitals. Killer: the
        # official test -- capitals must be on the USER, since RosterEntry.save lowers its own.
        "adapter-user-email-case-sensitive",
        "accounts/adapter.py",
        "User.objects.get(email__iexact",
        "User.objects.get(email",
    ),
    (
        # An address Google never verified is matched against the roster.
        "adapter-unverified-email-accepted",
        "accounts/adapter.py",
        "            if address.verified\n",
        "",
    ),
    (
        # Officials get a different page, which says who holds the address. The page
        # named here is allauth's own, so it renders; a missing one would kill by error.
        "adapter-refusal-names-the-official",
        "accounts/adapter.py",
        '"accounts/signin_refused.html",',
        '"accounts/signin_refused.html"\n'
        "                    if decision is not Refused.OFFICIAL\n"
        '                    else "account/signup_closed.html",',
    ),
    (
        # The new user never gets their judge profile.
        "adapter-profile-not-linked",
        "accounts/adapter.py",
        "profile.user = user\n",
        "pass\n",
    ),
    (
        # The account is made with a blank email.
        "adapter-new-user-without-email",
        "accounts/adapter.py",
        "                    email=email,\n"
        "                )\n"
        "                profile.user",
        "                )\n                profile.user",
    ),
    (
        # Signed in, but the Google account is not stored against the user.
        "adapter-new-user-google-not-linked",
        "accounts/adapter.py",
        "\n                sociallogin.connect(request, user)",
        "\n                sociallogin.user = user",
    ),
    (
        # The same for a judge who already has an account.
        "adapter-existing-user-google-not-linked",
        "accounts/adapter.py",
        "            sociallogin.connect(request, user)\n            return",
        "            sociallogin.user = user\n            return",
    ),
    (
        # A failure halfway leaves a user with no profile, and the email match then
        # signs that user in from there on, so it is never repaired.
        "adapter-link-not-atomic",
        "accounts/adapter.py",
        "with transaction.atomic():",
        "if True:",
    ),
    # --- "Your sittings" (sign-in Task 5). The settings LOGIN_URL and
    # LOGIN_REDIRECT_URL have no entry: the first equals Django's default, the
    # second is reached only through a real Google sign-in. Untested by design.
    (
        # A signed-out visitor sees an empty judge's page instead of signing in.
        "sittings-signed-out-allowed",
        "accounts/views.py",
        "@login_required\ndef my_sittings",
        "def my_sittings",
    ),
    (
        # An official who is staff but not a superuser lands on a judge's page.
        # Killed only because the test's user is not a superuser.
        "sittings-staff-check-superuser",
        "accounts/views.py",
        "if request.user.is_staff:",
        "if request.user.is_superuser:",
    ),
    (
        "sittings-staff-see-judge-page",
        "accounts/views.py",
        "if request.user.is_staff:",
        "if False:",
    ),
    (
        # Every judge's sittings on everyone's page. Also killed by the no-result
        # test's one-row control, independently.
        "sittings-every-judge",
        "accounts/views.py",
        "filter(judge=request.user)",
        "all()",
    ),
    (
        # Survived the six tests the plan listed; test_newest_exam_comes_first
        # was added for it.
        "sittings-oldest-first",
        "accounts/views.py",
        '"-exam__year"',
        '"exam__year"',
    ),
    (
        "sittings-status-words-swapped",
        "accounts/views.py",
        'Status.PENDING: "enrolled",\n    Status.IN_PROGRESS: "in progress",',
        'Status.PENDING: "in progress",\n    Status.IN_PROGRESS: "enrolled",',
    ),
    (
        # The one the page exists to prevent: marks visible before
        # certification. Killed by the byte-identical tables of two judges.
        "sittings-results-before-certification",
        "accounts/views.py",
        '            row["results"] = s.results',
        '        row["results"] = s.results',
    ),
    (
        "sittings-results-reversed",
        "accounts/views.py",
        'order_by("component_position")',
        'order_by("-component_position")',
    ),
    (
        # Three category fields; the test gives each a different value.
        "sittings-shows-suggested-category",
        "accounts/views.py",
        "certification.category)",
        "certification.suggested_category)",
    ),
    (
        "sittings-shows-examination-category",
        "accounts/views.py",
        "certification.category)",
        "certification.examination_category)",
    ),
    (
        "sittings-template-no-status-words",
        "accounts/templates/accounts/my_sittings.html",
        "<td>{{ row.words }}</td>",
        "<td></td>",
    ),
    (
        "sittings-template-no-category",
        "accounts/templates/accounts/my_sittings.html",
        "<td>{{ row.category }}</td>",
        "<td></td>",
    ),
    (
        # Killed only because the test's component names do not contain the
        # aspect code; with f"Component {aspect}" it survived.
        "sittings-template-name-not-aspect",
        "accounts/templates/accounts/my_sittings.html",
        "{{ result.aspect }}",
        "{{ result.component_name }}",
    ),
    (
        "sittings-template-no-grade",
        "accounts/templates/accounts/my_sittings.html",
        "{{ result.grade_name }}",
        "",
    ),
    (
        "sittings-template-no-sign-out",
        "accounts/templates/accounts/my_sittings.html",
        "action=\"{% url 'account_logout' %}\"",
        'action=""',
    ),
    (
        # The test client skips CSRF, so only reading the page sees this; in a
        # browser every sign-out would be a 403.
        "sittings-template-no-csrf",
        "accounts/templates/accounts/my_sittings.html",
        "{% csrf_token %}",
        "",
    ),
]

HISTORY_TAILS = {
    "question": 'blank=True, help_text="Internal notes or context for the question."',
    "practicalitem": 'max_digits=4, decimal_places=2, help_text="Expert score for this item."',
    "option": 'default=False, help_text="Indicates if this option is the correct answer."',
}
for model, tail in HISTORY_TAILS.items():
    MUTANTS.append(
        (
            f"history-off-{model}",
            "questions/models.py",
            f"{tail}\n    )\n    history = HistoricalRecords()",
            f"{tail}\n    )",
        )
    )


def write_source(source: pathlib.Path, text: str) -> None:
    """Write `text` and discard `source`'s cached bytecode.

    A .pyc is trusted when the source's size and mtime -- to the second -- match
    what it recorded. A same-length mutant (`FAIL = 5` -> `FAIL = 0`) written and
    restored within one second leaves the mutant's bytecode in place, and the next
    ordinary test run executes the mutant: found 2026-09-25, when the suite failed
    on `Category.FAIL: 0` with `FAIL = 5` on disk. The reverse is worse -- a mutant
    written within the second of a cached original runs the original, and reports
    SURVIVED having never run at all.
    """
    source.write_text(text)
    if source.suffix == ".py":
        pathlib.Path(importlib.util.cache_from_source(str(source))).unlink(
            missing_ok=True
        )


# Git-ignored and rebuilt by running: {"killers": {mutant: test}, "last_clean": sha}.
STATE_FILE = RHYTHMIC / ".mutation_sweep.json"

# pytest exit codes. 1 is a failing test and 2 a collection error, which is how a
# mutant that breaks an import dies. 5 is "no tests collected", which objects to
# nothing. 3 and 4 are pytest or its arguments failing: never evidence about the
# code, and counting them as kills would report KILLED for a mistyped path.
KILLING_CODES = {1, 2}
NO_OBJECTION_CODES = {0, 5}


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {"killers": {}, "last_clean": None}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")


def first_failure(output: str) -> str | None:
    """The test named on pytest's first FAILED or ERROR summary line, if any.

    Only lines after the summary header count. A captured log record starts with
    its padded level name, so Django's `ERROR    django.request:log.py:283 Internal
    Server Error` matched too, and every mutant producing a 500 remembered a log
    line as its killer -- pytest then refused it as an argument (exit 4) and the
    mutant paid the full search on every run. Found 2026-11-14, Task 12.
    """
    _, header, summary = output.partition("short test summary info")
    if not header:
        return None
    for line in summary.splitlines():
        if line.startswith(("FAILED ", "ERROR ")):
            return line.split(" ", 1)[1].split(" - ", 1)[0]
    return None


def _git(*arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments], cwd=RHYTHMIC, capture_output=True, text=True, check=True
    ).stdout.strip()


def changed_files(base: str) -> set[str]:
    """Paths relative to rhythmic/ that differ from `base`, plus untracked files."""
    tracked = _git("diff", "--name-only", "--relative", base)
    untracked = _git("ls-files", "--others", "--exclude-standard")
    return set(tracked.split()) | set(untracked.split())


def needs_running(name: str, target: str, killers: dict, changed: set[str]) -> bool:
    """Whether this change can have altered this mutant's verdict.

    Run it if the code it breaks changed, if the test that killed it changed, if a
    conftest above that test changed, or if nothing is known to kill it -- a new
    entry, or an earlier survivor, which therefore stays visible until it dies.

    Not caught: a test losing its teeth through a change to some other module it
    happens to rely on. That is what the bare run at plan close is for.
    """
    killer = killers.get(name)
    if killer is None or target in changed:
        return True
    killer_file = killer.split("::", 1)[0]
    if killer_file in changed:
        return True
    suffix = "conftest.py"
    return any(
        path.endswith(suffix) and killer_file.startswith(path[: -len(suffix)])
        for path in changed
    )


def run_tests(paths: list[str], *, fresh_database: bool) -> tuple[int, str]:
    """Run `paths` once. `fresh_database` rebuilds the test database first.

    `--reuse-db` keeps the sweep fast, but pytest-django then never re-applies
    migrations, so a mutated migration is invisible and its mutant is reported
    SURVIVED when the tests would in fact have killed it. Any mutant that edits a
    migration must therefore pay for `--create-db`.
    """
    result = subprocess.run(
        [
            str(PYTHON),
            "-m",
            "pytest",
            *paths,
            "-q",
            "-x",
            "--no-header",
            "--create-db" if fresh_database else "--reuse-db",
            # A migration mutant makes the migration disagree with the model by
            # construction, so the drift test kills every one of them whether or not
            # anything else notices -- a KILLED from it means "makemigrations was not
            # run", never "this constraint is pinned". Found 2026-09-25, when a
            # weakened unique key survived all of tests/exams and was reported KILLED.
            *(["-k", f"not {DRIFT_TEST}"] if fresh_database else []),
            "-p",
            "no:cacheprovider",
        ],
        cwd=RHYTHMIC,
        capture_output=True,
        text=True,
    )
    return result.returncode, result.stdout


def _clock(seconds: float) -> str:
    minutes, seconds = divmod(int(seconds), 60)
    return f"{minutes}m{seconds:02d}s"


def report(
    position: int, total: int, verdict: str, name: str, took: float, started: float
) -> None:
    """One line per mutant, flushed as it is printed.

    A full run takes nearly twenty minutes, and stdout to a pipe or a file is
    block-buffered, so without `flush=True` nothing appears until the end -- which
    is how runs looked before 2026-10-12. The estimate is the mean time per
    mutant so far times the mutants left; migration mutants rebuild the database
    and cost several times the others, so it drifts, but it drifts in sight.
    """
    elapsed = time.monotonic() - started
    left = elapsed / position * (total - position)
    print(
        f"[{position:>{len(str(total))}}/{total}] {verdict:9s} {name:42s} "
        f"{took:5.1f}s  elapsed {_clock(elapsed)}  ~{_clock(left)} left",
        flush=True,
    )


def print_summary(killed: int, survived: list[str], unapplied: list[str]) -> None:
    print(f"\nkilled={killed} survived={len(survived)}")
    for name in survived:
        print(f"  SURVIVED  {name}")
    for name in unapplied:
        print(f"  UNAPPLIED {name}")


def _relay(job: int, stream, lines: list[str]) -> None:
    """Keep a worker's output and show it as it arrives."""
    for line in stream:
        lines.append(line.rstrip("\n"))
        print(f"job {job} | {line}", end="", flush=True)


def _drop_test_database(env: dict[str, str | None], name: str) -> None:
    """Best effort: a leftover scratch database is clutter, never a wrong verdict."""
    try:
        with psycopg.connect(
            dbname="postgres",
            user=env["POSTGRES_USER"],
            password=env["POSTGRES_PASSWORD"],
            host=env.get("POSTGRES_HOST") or "127.0.0.1",
            port=env.get("POSTGRES_PORT") or "5432",
            autocommit=True,
        ) as connection:
            connection.execute(f'DROP DATABASE IF EXISTS "test_{name}"')
    except psycopg.Error as error:
        print(f"could not drop test_{name}: {error}")


def run_parallel(names: list[str], jobs: int, state: dict, *, record: bool) -> int:
    """Run `names` in `jobs` throwaway worktrees, each with its own test database.

    A worktree holds the last commit and nothing else, so this tree can be edited
    while the sweep runs. It also means uncommitted work would not be tested, which
    is refused rather than reported as a verdict on code that never ran.
    """
    root = RHYTHMIC.parent
    uncommitted = _git("status", "--porcelain", "--", ".", "../pytest.ini")
    if uncommitted:
        print(f"--jobs tests the last commit, so commit first:\n{uncommitted}")
        return 2
    # Read now: a commit made while the sweep runs has not been swept.
    head = _git("rev-parse", "HEAD")
    env = {**dotenv_values(root / ".env"), **os.environ}
    env.pop("DJANGO_DEBUG", None)
    shards = [shard for shard in (names[job::jobs] for job in range(jobs)) if shard]
    workers = []
    survived, unapplied = [], []
    killed, broken = 0, False
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="sweep-") as scratch:
        try:
            for job, shard in enumerate(shards, start=1):
                tree = pathlib.Path(scratch) / f"job{job}"
                _git("worktree", "add", "--detach", "--quiet", str(tree), head)
                database = f"{env['POSTGRES_DB']}_sweep{os.getpid()}_{job}"
                worker = {"tree": tree, "shard": shard, "database": database}
                workers.append(worker)
                for untracked in (".env", ".venv"):
                    if (root / untracked).exists():
                        (tree / untracked).symlink_to(root / untracked)
                if STATE_FILE.exists():
                    (tree / "rhythmic" / STATE_FILE.name).write_text(
                        STATE_FILE.read_text()
                    )
                worker["process"] = subprocess.Popen(
                    [str(PYTHON), "tools/mutation_sweep.py", *shard],
                    cwd=tree / "rhythmic",
                    env={**env, "POSTGRES_DB": database},
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                worker["lines"] = []
                worker["relay"] = threading.Thread(
                    target=_relay,
                    args=(job, worker["process"].stdout, worker["lines"]),
                )
                worker["relay"].start()
            for worker in workers:
                returncode = worker["process"].wait()
                worker["relay"].join()
                lines = worker["lines"]
                # A crash also exits 1, so the summary line is what proves it finished.
                totals = [line for line in lines if line.startswith("killed=")]
                if returncode not in (0, 1) or not totals:
                    broken = True
                    continue
                killed += int(totals[-1].split()[0].removeprefix("killed="))
                for line in lines:
                    if line.startswith("  SURVIVED  "):
                        survived.append(line.split()[-1])
                    elif line.startswith("  UNAPPLIED "):
                        unapplied.append(line.split()[-1])
        finally:
            for worker in workers:
                process = worker.get("process")
                if process and process.poll() is None:
                    process.terminate()
                    process.wait()
                learned = worker["tree"] / "rhythmic" / STATE_FILE.name
                if learned.exists():
                    theirs = json.loads(learned.read_text())["killers"]
                    for name in worker["shard"]:
                        if name in theirs:
                            state["killers"][name] = theirs[name]
                        else:
                            state["killers"].pop(name, None)
                with contextlib.suppress(subprocess.CalledProcessError):
                    _git("worktree", "remove", "--force", str(worker["tree"]))
                _drop_test_database(env, worker["database"])
            save_state(state)

    print_summary(killed, survived, unapplied)
    print(f"{len(shards)} jobs, {_clock(time.monotonic() - started)}")
    if broken:
        print("A JOB DID NOT FINISH: its mutants have no verdict.")
        return 2
    if record and not survived and not unapplied:
        state["last_clean"] = head
        save_state(state)
    return 1 if survived or unapplied else 0


def main() -> int:
    # `mutation_sweep.py name ...` runs only the named mutants -- for a review gate,
    # where the new entries are what is in question. The end-of-task run is still
    # the bare command, because only that one can show an OLD mutant surviving.
    #
    # `--changed` is the end-of-task gate: only the mutants this work can have
    # affected, measured from the last clean run. `--changed=REF` picks the base.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    #
    # `--jobs N` splits whichever of those was asked for across N worktrees.
    arguments = sys.argv[1:]
    jobs = 1
    for index, argument in enumerate(arguments):
        flag, equals, value = argument.partition("=")
        if flag != "--jobs":
            continue
        taken = 1
        if not equals:
            value, taken = "".join(arguments[index + 1 : index + 2]), 2
        if not value.isdigit() or int(value) < 1:
            print("--jobs needs a whole number, such as --jobs 3")
            return 2
        jobs = int(value)
        del arguments[index : index + taken]
        break
    changed_flags = [a for a in arguments if a.split("=")[0] == "--changed"]
    selected = set(arguments) - set(changed_flags)
    unknown = selected - {name for name, *_ in MUTANTS}
    if unknown:
        print(f"no such mutant: {', '.join(sorted(unknown))}")
        return 2
    state = load_state()
    killers = state["killers"]
    chosen = [mutant for mutant in MUTANTS if not selected or mutant[0] in selected]
    if changed_flags:
        _, _, ref = changed_flags[0].partition("=")
        base = ref or state["last_clean"]
        if base is None:
            print("no clean run recorded yet: use --changed=REF, or run them all")
            return 2
        changed = changed_files(base)
        chosen = [m for m in chosen if needs_running(m[0], m[1], killers, changed)]
        print(f"--changed against {base[:10]}: {len(chosen)} of {len(MUTANTS)} mutants")
    if jobs > 1:
        names = [mutant[0] for mutant in chosen]
        return run_parallel(names, jobs, state, record=not selected)
    survived, unapplied = [], []
    ran = 0
    started = time.monotonic()
    for position, (name, relative_path, before, after) in enumerate(chosen, start=1):
        began = time.monotonic()
        source = RHYTHMIC / relative_path
        original = source.read_text()
        if before not in original:
            unapplied.append(name)
            report(position, len(chosen), "UNAPPLIED", name, 0.0, started)
            continue
        ran += 1
        try:
            write_source(source, original.replace(before, after, 1))
            fresh = "migrations" in relative_path
            # The last killer goes first. It only reorders the search: a KILLED
            # holds whichever test objected, and a survivor still faces everything.
            remembered = killers.get(name)
            batches = [[remembered]] if remembered else []
            batches += batches_for(relative_path)
            killed, killer = False, None
            for batch in batches:
                if not batch:
                    continue
                returncode, output = run_tests(batch, fresh_database=fresh)
                if returncode in KILLING_CODES:
                    killed, killer = True, first_failure(output)
                    break
                # A remembered test may since have been renamed or deleted (exit
                # code 4). Anywhere else that code means the sweep itself is wrong.
                if returncode not in NO_OBJECTION_CODES and batch != [remembered]:
                    raise RuntimeError(f"pytest exited {returncode} for {batch}")
        finally:
            write_source(source, original)
        if killed and killer:
            killers[name] = killer
        else:
            killers.pop(name, None)
        # Saved per mutant, so an interrupted run keeps what it learned.
        save_state(state)
        if not killed:
            survived.append(name)
        verdict = "KILLED" if killed else "SURVIVED"
        report(position, len(chosen), verdict, name, time.monotonic() - began, started)

    mutated_paths = sorted({relative for _, relative, _, _ in MUTANTS})
    dirty = subprocess.run(
        ["git", "status", "--short", *mutated_paths],
        cwd=RHYTHMIC,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if dirty:
        print(f"\nWARNING: working tree is not clean after the sweep:\n{dirty}")

    print_summary(ran - len(survived), survived, unapplied)
    if not selected and not survived and not unapplied:
        state["last_clean"] = _git("rev-parse", "HEAD")
        save_state(state)
    return 1 if survived or unapplied else 0


if __name__ == "__main__":
    sys.exit(main())
