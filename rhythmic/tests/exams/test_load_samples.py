from pathlib import Path

import pytest
from django.core.management import CommandError, call_command

from accounts.models import RosterEntry
from exams.models import CategoryRequirement, Cycle, Exam
from questions.models import Apparatus, Routine


@pytest.fixture(autouse=True)
def sample_settings(settings, tmp_path):
    settings.DEBUG = True
    settings.MEDIA_ROOT = tmp_path


@pytest.mark.django_db
def test_the_samples_refuse_without_debug(settings):
    settings.DEBUG = False
    with pytest.raises(CommandError, match="DEBUG"):
        call_command("load_samples")

    assert Exam.objects.exists() is False


@pytest.mark.django_db
@pytest.mark.parametrize(
    "make_row",
    [
        lambda: RosterEntry.objects.create(
            sagf_id="EXISTING-0001",
            email="existing@example.com",
            year=2026,
            levels=[1],
        ),
        lambda: Apparatus.objects.create(name="Existing", position=9),
        lambda: Cycle.objects.create(
            name="Existing cycle",
            first_year=2026,
            last_year=2027,
        ),
    ],
    ids=["accounts", "questions", "exams"],
)
def test_the_samples_refuse_a_non_empty_database(make_row):
    make_row()

    with pytest.raises(CommandError, match="flush"):
        call_command("load_samples")

    assert Exam.objects.exists() is False


@pytest.mark.django_db
def test_a_superuser_does_not_count_as_data(django_user_model):
    django_user_model.objects.create_superuser(
        username="admin", email="admin@example.com", password="x"
    )

    call_command("load_samples")

    assert Exam.objects.exists() is True


@pytest.mark.django_db
def test_the_samples_load_on_an_empty_database(tmp_path):
    call_command("load_samples")

    apparatus = list(Apparatus.objects.values_list("name", flat=True))
    assert apparatus == ["Rope", "Hoop", "Ball", "Clubs", "Ribbon"]

    exam = Exam.objects.get()
    aspects = list(exam.components.values_list("aspect", flat=True))
    assert aspects == ["DA", "DB", "AV", "EX"]

    for component in exam.components.all():
        members = list(component.practical_item_members.all())

        apparatus_names = [
            member.practical_item.routine.apparatus.name for member in members
        ]
        assert apparatus_names == ["Rope", "Hoop", "Ball", "Clubs", "Ribbon"], (
            component.aspect
        )

        actual_aspects = [member.practical_item.aspect for member in members]
        assert actual_aspects == [component.aspect] * 5, component.aspect

    requirements = set(
        CategoryRequirement.objects.values_list(
            "category", "dimension", "minimum_grade"
        )
    )
    assert requirements == {
        (1, "DIFFICULTY", "Excellent"),
        (2, "DIFFICULTY", "Very Good"),
        (3, "DIFFICULTY", "Good"),
        (4, "DIFFICULTY", "Pass"),
        (1, "EXECUTION", "Very Good"),
        (2, "EXECUTION", "Very Good"),
        (3, "EXECUTION", "Good"),
        (4, "EXECUTION", "Pass"),
        (1, "ARTISTRY", "Very Good"),
        (2, "ARTISTRY", "Very Good"),
        (3, "ARTISTRY", "Good"),
        (4, "ARTISTRY", "Pass"),
    }

    routine = Routine.objects.get(apparatus__name="Rope")

    assert routine.video.path.startswith(str(tmp_path))
    assert Path(routine.video.path).is_file()


@pytest.mark.django_db
def test_a_failure_partway_leaves_nothing_behind(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(
        "exams.management.commands.load_samples._load_judges",
        boom,
    )

    with pytest.raises(RuntimeError, match="boom"):
        call_command("load_samples")

    assert Apparatus.objects.exists() is False
