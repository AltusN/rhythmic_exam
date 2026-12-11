from decimal import Decimal

import pytest

from accounts.models import JudgeProfile
from exams.models import (
    CategoryRequirement,
    ComponentResult,
    Cycle,
    Dimension,
    Exam,
    ExamKind,
    Sitting,
    SittingItem,
    Status,
)
from exams.tables import grade_bands_as_json
from scoring import GradeBand
from tests.timings import TIMINGS

# Excellent is 80% for Difficulty and 90% for Artistry and Execution.
DIFFICULTY_BANDS = (
    GradeBand("Fail", Decimal("0")),
    GradeBand("Pass", Decimal("50")),
    GradeBand("Good", Decimal("60")),
    GradeBand("Very Good", Decimal("70")),
    GradeBand("Excellent", Decimal("80")),
)
ARTISTRY_EXECUTION_BANDS = (
    GradeBand("Fail", Decimal("0")),
    GradeBand("Pass", Decimal("50")),
    GradeBand("Good", Decimal("65")),
    GradeBand("Very Good", Decimal("80")),
    GradeBand("Excellent", Decimal("90")),
)

DIMENSIONS = (Dimension.DIFFICULTY, Dimension.EXECUTION, Dimension.ARTISTRY)

CATEGORY_MINIMUMS = {
    1: ("Excellent", "Very Good", "Very Good"),
    2: ("Very Good", "Very Good", "Very Good"),
    3: ("Good", "Good", "Good"),
    4: ("Pass", "Pass", "Pass"),
}


@pytest.fixture
def judge() -> JudgeProfile:
    return JudgeProfile.objects.create(user=None, sagf_id="SAGF-0001")


@pytest.fixture
def cycle() -> Cycle:
    return Cycle.objects.create(name="Cycle 1", first_year=2025, last_year=2028)


@pytest.fixture
def official(django_user_model):
    return django_user_model.objects.create_user(username="official", password="x")


@pytest.fixture
def sitting(django_user_model):
    candidate = django_user_model.objects.create_user(
        username="candidate", password="x"
    )
    exam = Exam.objects.create(level=1, year=2026, kind=ExamKind.PRACTICAL, **TIMINGS)
    return Sitting.objects.create(judge=candidate, exam=exam)


@pytest.fixture
def submitted_practical(django_user_model, cycle):
    candidate = django_user_model.objects.create_user(
        username="practical-candidate", password="x"
    )
    JudgeProfile.objects.create(user=candidate, sagf_id="SAGF-0002")
    exam = Exam.objects.create(level=1, year=2026, kind=ExamKind.PRACTICAL, **TIMINGS)
    sitting = Sitting.objects.create(
        judge=candidate, exam=exam, status=Status.SUBMITTED
    )

    aspects = [
        ("DA", "85.00", "Excellent", grade_bands_as_json(DIFFICULTY_BANDS)),
        ("DB", "75.00", "Very Good", grade_bands_as_json(DIFFICULTY_BANDS)),
        ("AV", "82.00", "Very Good", grade_bands_as_json(ARTISTRY_EXECUTION_BANDS)),
        ("EX", "85.00", "Very Good", grade_bands_as_json(ARTISTRY_EXECUTION_BANDS)),
    ]
    for item in enumerate(aspects, start=1):
        index, (code, score, grade, bands) = item
        SittingItem.objects.create(
            component_name=f"Component {code}",
            sitting=sitting,
            component_aspect=code,
            grade_bands=bands,
            position=index,
            component_position=index,
            question_snapshot={},
            marking_scheme="NUMERIC",
            marking_key={},
        )
        ComponentResult.objects.create(
            component_name=f"Component {code}",
            sitting=sitting,
            aspect=code,
            percentage=Decimal(score),
            grade_name=grade,
            component_position=index,
        )

    for category, minimums in CATEGORY_MINIMUMS.items():
        for dimension, grade in zip(DIMENSIONS, minimums, strict=True):
            CategoryRequirement.objects.create(
                cycle=cycle,
                category=category,
                dimension=dimension,
                minimum_grade=grade,
            )

    return sitting
