from decimal import Decimal

import pytest
from django.urls import reverse

from accounts.models import JudgeProfile
from exams.models import ComponentResult, Exam, ExamKind, Sitting, Status
from exams.models.certification import Certification, Source
from exams.models.definition import Cycle
from tests.timings import TIMINGS


@pytest.fixture
def judge_a(django_user_model):
    return django_user_model.objects.create_user(
        username="judgeA", password="password", is_staff=False
    )


@pytest.fixture
def judge_b(django_user_model):
    return django_user_model.objects.create_user(
        username="judgeB", password="password", is_staff=False
    )


@pytest.mark.django_db
def test_signed_out_visitors_are_sent_to_sign_in(client):
    url = reverse("my_sittings")
    response = client.get(url)
    assert response.status_code == 302
    assert response.url.startswith(reverse("account_login"))


@pytest.mark.django_db
def test_staff_are_sent_to_the_admin(client, django_user_model):
    staff_user = django_user_model.objects.create_user(
        username="staff", password="password", is_staff=True
    )
    client.force_login(staff_user)
    url = reverse("my_sittings")
    response = client.get(url)
    assert response.status_code == 302
    assert response.url == reverse("admin:index")


@pytest.mark.django_db
def test_a_judge_sees_only_their_own_sittings(client, judge_a, judge_b):
    Sitting.objects.create(
        exam=Exam.objects.create(
            level=1, year=2097, kind=ExamKind.PRACTICAL, **TIMINGS
        ),
        judge=judge_a,
    )
    Sitting.objects.create(
        exam=Exam.objects.create(
            level=1, year=2098, kind=ExamKind.PRACTICAL, **TIMINGS
        ),
        judge=judge_b,
    )

    client.force_login(judge_a)
    url = reverse("my_sittings")
    response = client.get(url)
    assert response.status_code == 200
    body = response.content.decode()
    assert "2097" in body
    assert "2098" not in body


STATUS_WORDS = {
    Status.PENDING: "enrolled",
    Status.IN_PROGRESS: "in progress",
    Status.SUBMITTED: "awaiting certification",
}


@pytest.mark.parametrize(
    ("status", "words"),
    list(STATUS_WORDS.items()),
    ids=["pending", "in_progress", "submitted"],
)
@pytest.mark.django_db
def test_each_status_reads_as_the_spec_says(client, judge_a, status, words):
    Sitting.objects.create(
        exam=Exam.objects.create(
            level=1, year=2099, kind=ExamKind.PRACTICAL, **TIMINGS
        ),
        judge=judge_a,
        status=status,
    )
    client.force_login(judge_a)
    url = reverse("my_sittings")
    response = client.get(url)
    assert response.status_code == 200
    body = response.content.decode()
    assert words in body
    for other in STATUS_WORDS.values():
        if other != words:
            assert other not in body


@pytest.mark.django_db
def test_no_result_is_shown_before_certification(client, judge_a, judge_b):
    exam = Exam.objects.create(level=1, year=2100, kind=ExamKind.PRACTICAL, **TIMINGS)
    sitting_a = Sitting.objects.create(
        exam=exam, judge=judge_a, status=Status.SUBMITTED
    )
    sitting_b = Sitting.objects.create(
        exam=exam, judge=judge_b, status=Status.SUBMITTED
    )
    ComponentResult.objects.create(
        sitting=sitting_a,
        component_name="Component DA",
        component_position=1,
        aspect="DA",
        percentage=Decimal("94"),
        grade_name="Excellent",
    )
    ComponentResult.objects.create(
        sitting=sitting_b,
        component_name="Component DA",
        component_position=1,
        aspect="DA",
        percentage=Decimal("51"),
        grade_name="Pass",
    )

    url = reverse("my_sittings")

    client.force_login(judge_a)
    table_a = (
        client.get(url).content.decode().split('id="sittings"')[1].split("</table>")[0]
    )

    client.force_login(judge_b)
    table_b = (
        client.get(url).content.decode().split('id="sittings"')[1].split("</table>")[0]
    )

    assert table_a == table_b
    assert table_a.count("2100") == 1
    assert table_b.count("2100") == 1


@pytest.mark.django_db
def test_a_certified_sitting_shows_its_category_and_aspects(
    django_user_model, client, judge_a
):
    exam = Exam.objects.create(level=1, year=2101, kind=ExamKind.PRACTICAL, **TIMINGS)
    sitting = Sitting.objects.create(exam=exam, judge=judge_a, status=Status.CERTIFIED)

    profile = JudgeProfile.objects.create(user=judge_a, sagf_id="SAGF-0001")

    cycle = Cycle.objects.create(name="Cycle 1", first_year=2097, last_year=2101)

    official = django_user_model.objects.create_user(
        username="official", password="password", is_staff=True
    )

    Certification.objects.create(
        judge=profile,
        cycle=cycle,
        sitting=sitting,
        certified_by=official,
        source=Source.EXAM,
        category=4,
        examination_category=2,
        suggested_category=3,
        reason="Experience cap",
    )

    aspect_results = [
        (3, "AV", "55.00", "Pass"),
        (1, "DA", "94.00", "Excellent"),
        (4, "EX", "40.00", "Fail"),
        (2, "DB", "76.00", "Very Good"),
    ]

    for position, aspect, percentage, grade in aspect_results:
        ComponentResult.objects.create(
            sitting=sitting,
            component_name=f"Component {position}",
            component_position=position,
            aspect=aspect,
            percentage=Decimal(percentage),
            grade_name=grade,
        )

    client.force_login(judge_a)
    response = client.get(reverse("my_sittings"))
    body = response.content.decode()
    assert "Category 4" in body
    assert "Category 3" not in body
    assert "Category 2" not in body

    positions = [body.index(p) for p in ("94.00", "76.00", "55.00", "40.00")]

    assert positions == sorted(positions)

    for _, aspect, _, grade in aspect_results:
        assert aspect in body
        assert grade in body


@pytest.mark.django_db
def test_newest_exam_comes_first(client, judge_a):
    exam_old = Exam.objects.create(
        level=1, year=2097, kind=ExamKind.PRACTICAL, **TIMINGS
    )
    exam_new = Exam.objects.create(
        level=1, year=2098, kind=ExamKind.PRACTICAL, **TIMINGS
    )

    Sitting.objects.create(exam=exam_old, judge=judge_a, status=Status.PENDING)
    Sitting.objects.create(exam=exam_new, judge=judge_a, status=Status.PENDING)

    client.force_login(judge_a)
    response = client.get(reverse("my_sittings"))
    body = response.content.decode()

    first_occurrence = body.index("2098")
    second_occurrence = body.index("2097")
    assert first_occurrence < second_occurrence


@pytest.mark.django_db
def test_the_page_offers_sign_out(client, judge_a):
    client.force_login(judge_a)
    response = client.get(reverse("my_sittings"))
    body = response.content.decode()

    assert f'action="{reverse("account_logout")}"' in body
    assert 'name="csrfmiddlewaretoken"' in body
