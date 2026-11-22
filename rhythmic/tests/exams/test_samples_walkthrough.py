from decimal import Decimal

import pytest
from django.core.management import call_command

from exams.awards import Category
from exams.certification import assess
from exams.eligibility import Refusal
from exams.enrolment import EnrolmentRefused, enrol
from exams.freeze import start_sitting
from exams.marking import record_response, submit_sitting
from exams.models import Exam

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def sample_settings(settings, tmp_path):
    settings.DEBUG = True
    settings.MEDIA_ROOT = tmp_path


RESPONSES = [
    "4,2",
    "4.60",
    "3.90",
    "5.10",
    "4.80",
    "3.30",
    "4.10",
    "2.50",
    "3.90",
    "2.70",
    "7.20",
    "8.00",
    "6.50",
    "7.80",
    "6.60",
    "8.10",
    "8.20",
    "7.90",
    "7.50",
    "eight",
]


def test_a_sample_judge_sits_the_sample_exam(django_user_model):
    official = django_user_model.objects.create_superuser(
        username="admin", email="admin@example.com", password="x"
    )

    call_command("load_samples")

    exam = Exam.objects.get()
    judge = django_user_model.objects.get(username="sample-judge-1")
    sitting = enrol(judge, exam, official=official)
    start_sitting(sitting)

    for item, response in zip(sitting.items.all(), RESPONSES, strict=True):
        record_response(item, response)

    submit_sitting(sitting)

    results = list(sitting.results.values_list("aspect", "percentage", "grade_name"))
    assert results == [
        ("DA", Decimal("94.00"), "Excellent"),
        ("DB", Decimal("76.00"), "Very Good"),
        ("AV", Decimal("76.00"), "Good"),
        ("EX", Decimal("62.00"), "Pass"),
    ]

    assert assess(sitting).examination == Category.FOUR


def test_the_second_sample_judge_is_refused_for_the_level(django_user_model):
    official = django_user_model.objects.create_superuser(
        username="admin", email="admin@example.com", password="x"
    )

    call_command("load_samples")

    exam = Exam.objects.get()
    judge = django_user_model.objects.get(username="sample-judge-2")
    with pytest.raises(EnrolmentRefused) as refused:
        enrol(judge, exam, official=official)
    assert refused.value.refusals == [Refusal.LEVEL_NOT_PERMITTED]
