import re
from decimal import Decimal

import pytest
from django.urls import reverse

from exams.awards import Category
from exams.freeze import start_sitting
from exams.marking import submit_sitting
from exams.models import (
    Certification,
    ComponentQuestion,
    Exam,
    ExamComponent,
    ExamKind,
    GradeBandRow,
    MarkingScheme,
    Sitting,
    SittingItem,
    Source,
    Status,
)
from exams.models.definition import Cycle
from exams.models.sitting import ComponentResult
from questions.models import Apparatus, Aspect, Option, PracticalItem, Question, Routine
from tests.timings import TIMINGS


@pytest.fixture
def certification(admin_client, judge, official, cycle):
    return Certification.objects.create(
        judge=judge,
        cycle=cycle,
        category=Category.TWO,
        source=Source.IMPORTED,
        reason="Imported from register",
        certified_by=official,
    )


@pytest.mark.django_db
def test_the_exam_changelist_renders_an_exam(admin_client):
    url = reverse("admin:exams_exam_changelist")
    response = admin_client.get(url)

    assert "2029" not in response.content.decode()

    Exam.objects.create(level=7, year=2029, kind=ExamKind.THEORY)

    response = admin_client.get(url)
    assert "2029 - Level 7 - THEORY" in response.content.decode()


@pytest.mark.django_db
def test_the_exam_change_page_has_a_component_inline(admin_client):
    exam = Exam.objects.create(level=1, year=2026, kind=ExamKind.THEORY)

    url = reverse("admin:exams_exam_change", args=[exam.pk])
    response = admin_client.get(url)

    # the management form's hidden input, keyed by ExamComponent.exam's related_name
    assert 'name="components-TOTAL_FORMS"' in response.content.decode()


@pytest.mark.django_db
def test_a_practical_component_takes_members_through_the_admin(admin_client):
    apparatus = Apparatus.objects.create(name="Rope", position=1)
    routine = Routine.objects.create(
        apparatus=apparatus, label="R1", video="blocks/rope.mp4"
    )
    practical_item = PracticalItem.objects.create(
        routine=routine, aspect=Aspect.DA, expert_score=Decimal("8.50")
    )
    exam = Exam.objects.create(level=1, year=2026, kind=ExamKind.PRACTICAL, **TIMINGS)
    component = ExamComponent.objects.create(
        exam=exam,
        name="Compnent DA",
        position=1,
        marking_scheme=MarkingScheme.NUMERIC,
        aspect=Aspect.DA,
        difference_steps=[Decimal("0.10"), Decimal("1.00")],
    )
    url = reverse("admin:exams_examcomponent_change", args=[component.pk])

    data = {
        # the components own form
        "exam": exam.pk,
        "name": "Compnent DA",
        "position": 1,
        "marking_scheme": MarkingScheme.NUMERIC,
        "aspect": Aspect.DA,
        "difference_steps": "0.10, 1.00",
        "question_members-TOTAL_FORMS": "0",
        "question_members-INITIAL_FORMS": "0",
        "question_members-MIN_NUM_FORMS": "0",
        "question_members-MAX_NUM_FORMS": "1000",
        # the inline under test
        "practical_item_members-TOTAL_FORMS": "1",
        "practical_item_members-INITIAL_FORMS": "0",
        "practical_item_members-MIN_NUM_FORMS": "0",
        "practical_item_members-MAX_NUM_FORMS": "1000",
        "practical_item_members-0-practical_item": practical_item.pk,
        "practical_item_members-0-position": "1",
        # the other three inlines, present but empty
        "marking_rows-TOTAL_FORMS": "0",
        "marking_rows-INITIAL_FORMS": "0",
        "marking_rows-MIN_NUM_FORMS": "0",
        "marking_rows-MAX_NUM_FORMS": "1000",
        "grade_bands-TOTAL_FORMS": "0",
        "grade_bands-INITIAL_FORMS": "0",
        "grade_bands-MIN_NUM_FORMS": "0",
        "grade_bands-MAX_NUM_FORMS": "1000",
        "_save": "Save",
    }

    response = admin_client.post(url, data)
    assert response.status_code == 302
    assert (
        component.practical_item_members.filter(practical_item=practical_item).count()
        == 1
    )


def test_a_sitting_item_cannot_be_changed_through_the_admin(
    admin_client, django_user_model
):
    judge = django_user_model.objects.create_user(username="Judge Judy", password="x")
    exam = Exam.objects.create(kind=ExamKind.THEORY, level=1, year=2026)
    sitting = Sitting.objects.create(judge=judge, exam=exam)
    item = SittingItem.objects.create(
        sitting=sitting,
        component_name="Component A",
        component_position=1,
        marking_scheme=MarkingScheme.CHOICE,
        grade_bands=[{"minimum": 0, "name": "Pass"}],
        position=1,
        question_snapshot={"reference": "original"},
        marking_key={"correct_option": "1"},
    )

    url = reverse("admin:exams_sittingitem_change", args=[item.pk])
    # every field non-empty: Django treats {} and [] as "required" failures,
    # so an empty payload would pass even without the read-only guard
    admin_client.post(
        url,
        {
            "sitting": sitting.pk,
            "component_name": "Tampered",
            "component_position": 1,
            "marking_scheme": MarkingScheme.CHOICE,
            "position": 1,
            "question_snapshot": '{"reference": "tampered"}',
            "marking_key": '{"correct_option": "2"}',
            "grade_bands": '[{"minimum": 0, "name": "Pass"}]',
            "response": '{"answer": "1"}',
            "percentage": "50.00",
            "_save": "Save",
        },
    )

    fresh = SittingItem.objects.get(pk=item.pk)
    assert fresh.component_name == "Component A"
    assert fresh.question_snapshot == {"reference": "original"}


def test_a_sitting_item_cannot_be_deleted_through_the_admin(
    admin_client, django_user_model
):
    judge = django_user_model.objects.create_user(username="Judge Judy", password="x")
    exam = Exam.objects.create(kind=ExamKind.THEORY, level=1, year=2026)
    sitting = Sitting.objects.create(judge=judge, exam=exam)
    item = SittingItem.objects.create(
        sitting=sitting,
        component_name="Component A",
        component_position=1,
        marking_scheme=MarkingScheme.CHOICE,
        grade_bands=[{"minimum": 0, "name": "Pass"}],
        position=1,
        question_snapshot={"reference": "original"},
        marking_key={"correct_option": "1"},
    )

    url = reverse("admin:exams_sittingitem_delete", args=[item.pk])
    admin_client.post(url, {"post": "yes"})

    assert SittingItem.objects.filter(pk=item.pk).exists()


@pytest.mark.django_db
def test_the_sitting_history_page_shows_the_previous_status(
    admin_client, django_user_model
):
    judge = django_user_model.objects.create_user(username="Judge Judy", password="x")
    exam = Exam.objects.create(kind=ExamKind.THEORY, level=1, year=2026)
    sitting = Sitting.objects.create(judge=judge, exam=exam)

    sitting.status = Status.IN_PROGRESS
    sitting.save()

    url = reverse("admin:exams_sitting_history", args=[sitting.pk])
    response = admin_client.get(url)

    assert "PENDING" in response.content.decode()


@pytest.mark.django_db
def test_a_component_result_cannot_be_changed_through_the_admin(
    admin_client, django_user_model
):
    judge = django_user_model.objects.create_user(username="Judge Judy", password="x")
    exam = Exam.objects.create(kind=ExamKind.THEORY, level=1, year=2026)
    sitting = Sitting.objects.create(judge=judge, exam=exam)
    result = ComponentResult.objects.create(
        sitting=sitting,
        component_name="Component A",
        component_position=1,
        percentage=Decimal("80.00"),
        grade_name="Excellent",
    )

    url = reverse("admin:exams_componentresult_change", args=[result.pk])
    admin_client.post(
        url,
        {
            "sitting": sitting.pk,
            "component_name": "Tampered",
            "component_position": 1,
            "percentage": "0.00",
            "grade_name": "Fail",
            "_save": "Save",
        },
    )

    fresh = ComponentResult.objects.get(pk=result.pk)
    assert fresh.component_name == "Component A"
    assert fresh.percentage == Decimal("80.00")


@pytest.mark.parametrize(
    "url_name",
    [
        "admin:exams_exam_changelist",
        "admin:exams_examcomponent_changelist",
        "admin:exams_sittingitem_changelist",
        "admin:exams_sitting_changelist",
        "admin:exams_componentresult_changelist",
    ],
)
def test_admin_pages_require_login(client, url_name):
    url = reverse(url_name)
    response = client.get(url)
    assert response.status_code == 302
    assert "/admin/login/" in response.url


@pytest.mark.django_db
def test_a_sitting_cannot_be_changed_through_the_admin(admin_client, django_user_model):
    judge = django_user_model.objects.create_user(username="Judge Judy", password="x")
    exam = Exam.objects.create(kind=ExamKind.THEORY, level=1, year=2026)
    component = ExamComponent.objects.create(
        exam=exam,
        name="Theory Component",
        position=1,
        marking_scheme=MarkingScheme.CHOICE,
        aspect="",
        difference_steps=[],
    )
    for name, minimum in (
        ("Fail", Decimal("0.00")),
        ("Pass", Decimal("50.00")),
    ):
        GradeBandRow.objects.create(component=component, name=name, minimum=minimum)
    question = Question.objects.create(reference="RG-2026-001")
    Option.objects.create(question=question, position=1, is_correct=False)
    Option.objects.create(question=question, position=2, is_correct=True)
    ComponentQuestion.objects.create(component=component, question=question, position=1)

    sitting = Sitting.objects.create(judge=judge, exam=exam)
    start_sitting(sitting)
    submit_sitting(sitting)

    url = reverse("admin:exams_sitting_change", args=[sitting.pk])
    # DateTimeField renders as a split widget: one key for the date, one for the time
    # A 403 is the one response only the lock produces: a form that fails validation
    # re-renders with 200 and ALSO leaves the row unchanged, so the data assertion
    # below cannot tell the two apart on its own. That happened on 2026-09-25, when
    # Sitting gained a required candidate_number this payload lacked and the test went
    # green against an editable admin.
    response = admin_client.post(
        url,
        {
            "judge": sitting.judge.pk,
            "exam": sitting.exam.pk,
            "status": Status.IN_PROGRESS,
            "started_at_0": "",
            "started_at_1": "",
            "submitted_at_0": "",
            "submitted_at_1": "",
            "candidate_number": sitting.candidate_number,
            "override_by": "",
            "override_reason": "",
            "_save": "Save",
        },
    )
    assert response.status_code == 403

    sitting.refresh_from_db()
    assert sitting.status == Status.SUBMITTED


@pytest.mark.django_db
def test_a_component_result_cannot_be_deleted_through_the_admin(
    admin_client, django_user_model
):
    judge = django_user_model.objects.create_user(username="Judge Judy", password="x")
    exam = Exam.objects.create(kind=ExamKind.THEORY, level=1, year=2026)
    component = ExamComponent.objects.create(
        exam=exam,
        name="Theory Component",
        position=1,
        marking_scheme=MarkingScheme.CHOICE,
        aspect="",
        difference_steps=[],
    )
    for name, minimum in (
        ("Fail", Decimal("0.00")),
        ("Pass", Decimal("50.00")),
    ):
        GradeBandRow.objects.create(component=component, name=name, minimum=minimum)
    question = Question.objects.create(reference="RG-2026-001")
    Option.objects.create(question=question, position=1, is_correct=False)
    Option.objects.create(question=question, position=2, is_correct=True)
    ComponentQuestion.objects.create(component=component, question=question, position=1)

    sitting = Sitting.objects.create(judge=judge, exam=exam)
    start_sitting(sitting)
    submit_sitting(sitting)
    # get() raises if submit_sitting produced no result, so the setup checks itself
    result = sitting.results.get()

    url = reverse("admin:exams_componentresult_delete", args=[result.pk])
    admin_client.post(url, {"post": "yes"})

    assert ComponentResult.objects.filter(pk=result.pk).exists()


@pytest.mark.django_db
def test_a_sitting_cannot_be_deleted_through_the_admin(admin_client, django_user_model):
    judge = django_user_model.objects.create_user(username="Judge Judy", password="x")
    exam = Exam.objects.create(kind=ExamKind.THEORY, level=1, year=2026)
    sitting = Sitting.objects.create(judge=judge, exam=exam)

    url = reverse("admin:exams_sitting_delete", args=[sitting.pk])
    admin_client.post(url, {"post": "yes"})

    assert Sitting.objects.filter(pk=sitting.pk).exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "url_name",
    [
        "admin:exams_sittingitem_add",
        "admin:exams_componentresult_add",
        "admin:exams_sitting_add",
    ],
)
def test_sitting_records_cannot_be_added_through_the_admin(admin_client, url_name):
    url = reverse(url_name)
    response = admin_client.get(url)

    assert response.status_code == 403


def test_certification_cannot_be_added_through_the_admin(admin_client):
    url = reverse("admin:exams_certification_add")
    response = admin_client.get(url)

    assert response.status_code == 403


def test_certification_cannot_be_changed_through_the_admin(admin_client, certification):

    url = reverse("admin:exams_certification_change", args=[certification.pk])
    response = admin_client.post(url)

    assert response.status_code == 403


def test_certification_cannot_be_deleted_through_the_admin(admin_client, certification):

    url = reverse("admin:exams_certification_delete", args=[certification.pk])
    response = admin_client.post(url, {"post": "yes"})

    assert response.status_code == 403


@pytest.mark.django_db
def test_the_review_list_hides_the_judge(admin_client, submitted_practical):
    sitting = submitted_practical
    sitting.judge.username = "peanuts"
    sitting.judge.first_name = "Zedebee"
    sitting.judge.last_name = "Quibble-Farnsworth"
    sitting.judge.email = "zedebee@example.com"
    sitting.judge.save()

    url = reverse("admin:exams_sitting_review")
    response = admin_client.get(url)

    assert response.status_code == 200
    sagf_id = sitting.judge.judge_profile.sagf_id
    body = response.content.decode()
    candidate = Sitting.objects.get(pk=sitting.pk).candidate_number

    assert "Zedebee" not in body
    assert "Quibble-Farnsworth" not in body
    assert "zedebee@example.com" not in body
    assert "peanuts" not in body
    assert sagf_id not in body
    assert candidate in body


@pytest.mark.django_db
def test_the_review_list_shows_the_assessment(admin_client, submitted_practical):
    sitting = submitted_practical

    url = reverse("admin:exams_sitting_review")
    # Update the AV component result to "Pass" before fetching the review page so that the columns can differ
    ComponentResult.objects.filter(sitting=sitting, aspect="AV").update(
        grade_name="Pass"
    )
    response = admin_client.get(url)

    assert response.status_code == 200
    body = response.content.decode()
    body = re.search(r'<table id="review">(.*?)</table>', body, re.S).group(1)
    cells = re.findall(r"<td>(.*?)</td>", body)
    candidate = Sitting.objects.get(pk=sitting.pk).candidate_number

    assert cells == [
        candidate,
        "Excellent",
        "Very Good",
        "Pass",
        "Very Good",
        "Category 4",
        "-",
        "Category 3",
        "Category 4",
    ]


@pytest.mark.django_db
def test_the_review_list_shows_only_submitted_practicals(
    admin_client, submitted_practical, django_user_model
):
    sitting = submitted_practical

    other_user = django_user_model.objects.create_user(
        username="other-candidate", password="x"
    )

    pending = Sitting.objects.create(
        judge=other_user,
        exam=sitting.exam,
        status=Status.PENDING,
    )

    theory_exam = Exam.objects.create(
        level=sitting.exam.level,
        year=sitting.exam.year,
        kind=ExamKind.THEORY,
    )
    submitted_theory = Sitting.objects.create(
        judge=other_user,
        exam=theory_exam,
        status=Status.SUBMITTED,
    )

    url = reverse("admin:exams_sitting_review")
    response = admin_client.get(url)

    body = response.content.decode()
    included = Sitting.objects.get(pk=sitting.pk).candidate_number
    pending_number = Sitting.objects.get(pk=pending.pk).candidate_number
    theory_number = Sitting.objects.get(pk=submitted_theory.pk).candidate_number

    assert response.status_code == 200
    assert included in body
    assert pending_number not in body
    assert theory_number not in body


@pytest.mark.django_db
def test_the_name_appears_once_certified(admin_client, submitted_practical):
    sitting = submitted_practical
    sitting.judge.first_name = "Zoomba"
    sitting.judge.last_name = "Boombadil"
    sitting.judge.username = "peanuts"
    sitting.judge.save()

    url = reverse("admin:exams_sitting_certify", args=[sitting.pk])
    candidate_number = Sitting.objects.get(pk=sitting.pk).candidate_number
    response = admin_client.get(url)
    assert response.status_code == 200
    assert "Boombadil" not in response.content.decode()
    assert candidate_number in response.content.decode()

    response = admin_client.post(
        url,
        {"category": Category.THREE.value, "reason": "", "shown_suggestion": 3},
        follow=True,
    )
    assert response.status_code == 200

    body = response.content.decode()
    assert "Boombadil" in body

    cert = Certification.objects.get(sitting=sitting)
    assert cert.category == Category.THREE


@pytest.mark.django_db
def test_certifying_records_a_departure_with_its_reason(
    admin_client, submitted_practical
):
    sitting = submitted_practical
    url = reverse("admin:exams_sitting_certify", args=[sitting.pk])
    response = admin_client.post(
        url,
        {
            "category": Category.FOUR.value,
            "reason": "Panel decision",
            "shown_suggestion": 3,
        },
        follow=True,
    )
    assert response.status_code == 200

    cert = Certification.objects.get(sitting=sitting)
    assert cert.category == Category.FOUR
    assert cert.reason == "Panel decision"


@pytest.mark.django_db
def test_the_certify_form_opens_on_the_suggestion(admin_client, submitted_practical):
    sitting = submitted_practical
    url = reverse("admin:exams_sitting_certify", args=[sitting.pk])
    response = admin_client.get(url)
    assert response.status_code == 200
    body = response.content.decode()
    assert '<option value="3" selected>' in body
    cat_3 = re.search(r'<p id="suggestion">(.*?)</p>', body, re.S).group(1).strip()
    assert cat_3 == "Category 3"
    assert 'name="shown_suggestion" value="3"' in body


@pytest.mark.django_db
def test_certify_requires_staff(client, submitted_practical):
    sitting = submitted_practical
    url = reverse("admin:exams_sitting_certify", args=[sitting.pk])
    client.force_login(sitting.judge)
    response = client.get(url)
    assert response.status_code == 302


@pytest.mark.django_db
def test_only_a_submitted_practical_can_be_certified(
    admin_client, django_user_model, submitted_practical
):
    sitting = submitted_practical

    other_user = django_user_model.objects.create_user(
        username="other-candidate", password="x"
    )

    pending = Sitting.objects.create(
        judge=other_user,
        exam=sitting.exam,
        status=Status.PENDING,
    )

    theory_exam = Exam.objects.create(
        level=sitting.exam.level,
        year=sitting.exam.year,
        kind=ExamKind.THEORY,
    )
    submitted_theory = Sitting.objects.create(
        judge=other_user,
        exam=theory_exam,
        status=Status.SUBMITTED,
    )

    url = reverse("admin:exams_sitting_certify", args=[pending.pk])
    response = admin_client.get(url)
    assert response.status_code == 404

    url = reverse("admin:exams_sitting_certify", args=[submitted_theory.pk])
    response = admin_client.get(url)
    assert response.status_code == 404


@pytest.mark.django_db
def test_a_stale_suggestion_is_not_certified(
    admin_client, submitted_practical, official
):
    sitting = submitted_practical

    previous = Cycle.objects.create(
        name="Previous Cycle", first_year=2021, last_year=2024
    )
    profile = submitted_practical.judge.judge_profile

    Certification.objects.create(
        judge=profile,
        cycle=previous,
        source=Source.IMPORTED,
        category=1,
        certified_by=official,
        reason="barnicals",
    )

    url = reverse("admin:exams_sitting_certify", args=[sitting.pk])
    data = {"category": 3, "reason": "", "shown_suggestion": 3}
    response = admin_client.post(url, data)
    assert response.status_code == 200

    assert Certification.objects.filter(sitting=sitting).exists() is False

    body = response.content.decode()
    assert 'name="shown_suggestion" value="1"' in body
    cat_1 = re.search(r'<p id="suggestion">(.*?)</p>', body, re.S).group(1).strip()
    assert cat_1 == "Category 1"


@pytest.mark.django_db
def test_the_admin_refuses_an_official_certifying_their_own_sitting(
    client, submitted_practical
):
    sitting = submitted_practical
    url = reverse("admin:exams_sitting_certify", args=[sitting.pk])
    data = {"category": 3, "reason": "", "shown_suggestion": 3}
    sitting.judge.is_staff = True
    sitting.judge.save()
    client.force_login(sitting.judge)

    response = client.post(url, data)
    assert response.status_code == 200

    body = response.content.decode()
    assert "You cannot certify your own sitting" in body
    assert Certification.objects.filter(sitting=sitting).exists() is False
