import pytest
from django.core.management import call_command
from django.db import IntegrityError, transaction

from exams.models import Exam, ExamKind
from questions.models import Routine
from tests.timings import TIMINGS


@pytest.mark.parametrize("field", list(TIMINGS))
@pytest.mark.django_db
def test_a_practical_exam_needs_all_four_timings(field):
    timings = TIMINGS | {field: None}
    with (
        pytest.raises(IntegrityError, match="ck_practical_exam_has_timings"),
        transaction.atomic(),
    ):
        Exam.objects.create(
            level=1,
            year=2026,
            kind=ExamKind.PRACTICAL,
            **timings,
        )


@pytest.mark.django_db
def test_a_theory_exam_needs_no_timings():
    exam = Exam.objects.create(
        level=1,
        year=2026,
        kind=ExamKind.THEORY,
        **dict.fromkeys(TIMINGS),
    )
    exam.refresh_from_db()
    assert exam.prep_seconds is None
    assert exam.lead_in_seconds is None
    assert exam.score_seconds is None
    assert exam.grace_seconds is None


@pytest.mark.django_db
def test_the_samples_carry_timings_and_lengths(settings, tmp_path):
    settings.DEBUG = True
    settings.MEDIA_ROOT = tmp_path

    assert not Routine.objects.exists()

    call_command("load_samples")

    exam = Exam.objects.get()

    assert exam.prep_seconds is not None
    assert exam.lead_in_seconds is not None
    assert exam.score_seconds is not None
    assert exam.grace_seconds is not None

    assert Routine.objects.count() == 5
    assert Routine.objects.filter(video_seconds__isnull=True).exists() is False
