import pytest
from django.urls import reverse
from django.utils.html import escape

from accounts.models import JudgeProfile
from exams.eligibility import Refusal
from exams.models import Exam, ExamKind, Sitting


@pytest.mark.django_db
def test_the_enrolment_form_lists_refusals(admin_client, cycle, django_user_model):
    candidate = django_user_model.objects.create_user(
        username="candidate", password="password"
    )
    JudgeProfile.objects.create(user=candidate, sagf_id="SAGF-0001")
    exam = Exam.objects.create(level=1, year=2026, kind=ExamKind.THEORY)

    url = reverse("admin:exams_sitting_enrol")
    response = admin_client.get(url)
    assert response.status_code == 200
    expected = escape(Refusal.NOT_ON_ROSTER.value).encode()
    assert expected not in response.content
    assert b'name="judge"' in response.content

    response = admin_client.post(url, {"judge": candidate.pk, "exam": exam.pk})
    assert expected in response.content
    assert Sitting.objects.count() == 0


@pytest.mark.django_db
def test_the_enrolment_form_overrides_with_a_reason(
    admin_client, admin_user, cycle, django_user_model
):
    candidate = django_user_model.objects.create_user(
        username="candidate", password="password"
    )
    JudgeProfile.objects.create(user=candidate, sagf_id="SAGF-0001")
    exam = Exam.objects.create(level=1, year=2026, kind=ExamKind.THEORY)

    url = reverse("admin:exams_sitting_enrol")
    admin_client.post(
        url,
        {
            "judge": candidate.pk,
            "exam": exam.pk,
            "override_reason": "a reason to override",
        },
    )
    sitting = Sitting.objects.get(judge=candidate, exam=exam)
    assert sitting.override_by_id == admin_user.pk
    assert sitting.override_reason == "a reason to override"


@pytest.mark.parametrize(
    "url_name", ["admin:exams_sitting_enrol", "admin:exams_sitting_review"]
)
@pytest.mark.django_db
def test_certification_views_require_staff(url_name, client, django_user_model):
    user = django_user_model.objects.create_user(username="user", password="password")
    client.force_login(user)
    url = reverse(url_name)
    response = client.get(url)
    assert response.status_code == 302  # Redirect to login or insufficient permissions


@pytest.mark.django_db
def test_posting_an_enrolment_from_a_user_with_no_profile(
    admin_client, cycle, django_user_model
):
    candidate = django_user_model.objects.create_user(
        username="candidate", password="password"
    )
    exam = Exam.objects.create(level=1, year=2026, kind=ExamKind.THEORY)
    url = reverse("admin:exams_sitting_enrol")
    response = admin_client.post(url, {"judge": candidate.pk, "exam": exam.pk})

    assert Sitting.objects.count() == 0
    assert "judge" in response.context["form"].errors
