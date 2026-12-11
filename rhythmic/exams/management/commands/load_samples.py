from decimal import Decimal

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import JudgeProfile, RosterEntry
from exams.models import (
    CategoryRequirement,
    ComponentPracticalItem,
    Cycle,
    Dimension,
    Exam,
    ExamComponent,
    ExamKind,
    GradeBandRow,
    MarkingScheme,
    MarkingTableRow,
)
from questions.models import Apparatus, Aspect, PracticalItem, Routine


def _load_apparatus():
    names = ["Rope", "Hoop", "Ball", "Clubs", "Ribbon"]
    apparatus = []

    for position, name in enumerate(names, start=1):
        apparatus.append(Apparatus.objects.create(name=name, position=position))

    return apparatus


def _load_exam():
    exam = Exam.objects.create(
        level=2,
        year=2099,
        kind=ExamKind.PRACTICAL,
        prep_seconds=60,
        lead_in_seconds=10,
        score_seconds=10,
        grace_seconds=15,
    )
    difference_steps = [
        Decimal("0.00"),
        Decimal("0.30"),
        Decimal("0.60"),
        Decimal("1.00"),
    ]
    components = {}

    for position, aspect in enumerate(
        [Aspect.DA, Aspect.DB, Aspect.AV, Aspect.EX],
        start=1,
    ):
        components[aspect] = ExamComponent.objects.create(
            exam=exam,
            aspect=aspect,
            position=position,
            name=aspect.label,
            marking_scheme=MarkingScheme.NUMERIC,
            difference_steps=difference_steps,
        )

    return components


DIFFICULTY_BANDS = [
    ("Fail", Decimal("0")),
    ("Pass", Decimal("50")),
    ("Good", Decimal("60")),
    ("Very Good", Decimal("70")),
    ("Excellent", Decimal("80")),
]

ARTISTRY_EXECUTION_BANDS = [
    ("Fail", Decimal("0")),
    ("Pass", Decimal("50")),
    ("Good", Decimal("65")),
    ("Very Good", Decimal("80")),
    ("Excellent", Decimal("90")),
]

ASPECT_BANDS = {
    Aspect.DA: DIFFICULTY_BANDS,
    Aspect.DB: DIFFICULTY_BANDS,
    Aspect.AV: ARTISTRY_EXECUTION_BANDS,
    Aspect.EX: ARTISTRY_EXECUTION_BANDS,
}

EXPERT_SCORES = {
    Aspect.DA: [
        Decimal("4.20"),
        Decimal("4.60"),
        Decimal("3.90"),
        Decimal("5.10"),
        Decimal("4.40"),
    ],
    Aspect.DB: [
        Decimal("3.30"),
        Decimal("3.70"),
        Decimal("2.90"),
        Decimal("3.50"),
        Decimal("3.10"),
    ],
    Aspect.AV: [
        Decimal("7.20"),
        Decimal("7.60"),
        Decimal("6.90"),
        Decimal("7.40"),
        Decimal("7.00"),
    ],
    Aspect.EX: [
        Decimal("8.10"),
        Decimal("7.80"),
        Decimal("8.30"),
        Decimal("7.90"),
        Decimal("8.00"),
    ],
}

CATEGORY_MINIMUMS = {
    1: ("Excellent", "Very Good", "Very Good"),
    2: ("Very Good", "Very Good", "Very Good"),
    3: ("Good", "Good", "Good"),
    4: ("Pass", "Pass", "Pass"),
}

SAMPLE_JUDGES = [
    (1, [1, 2]),
    (2, [1]),
]


def _load_tables(components):
    for aspect, component in components.items():
        MarkingTableRow.objects.create(
            component=component,
            expert_minimum=Decimal("0.00"),
            percentages=[
                Decimal("100"),
                Decimal("70"),
                Decimal("40"),
                Decimal("0"),
            ],
        )

        for name, minimum in ASPECT_BANDS[aspect]:
            GradeBandRow.objects.create(
                component=component,
                name=name,
                minimum=minimum,
            )


def _load_items(apparatus, components):
    routines = []

    for apparatus_item in apparatus:
        name = apparatus_item.name.lower()
        routines.append(
            Routine.objects.create(
                apparatus=apparatus_item,
                label=f"sample {name}",
                video=ContentFile(
                    b"placeholder, not a video",
                    name=f"sample-{name}.mp4",
                ),
                video_seconds=90,
            )
        )

    for aspect, component in components.items():
        paired = zip(routines, EXPERT_SCORES[aspect], strict=True)
        for position, (routine, expert_score) in enumerate(paired, start=1):
            practical_item = PracticalItem.objects.create(
                routine=routine,
                aspect=aspect,
                expert_score=expert_score,
            )
            ComponentPracticalItem.objects.create(
                component=component,
                practical_item=practical_item,
                position=position,
            )


def _load_cycle():
    cycle = Cycle.objects.create(
        name="Sample cycle",
        first_year=2097,
        last_year=2100,
    )

    dimensions = (
        Dimension.DIFFICULTY,
        Dimension.EXECUTION,
        Dimension.ARTISTRY,
    )

    for category, grades in CATEGORY_MINIMUMS.items():
        for dimension, minimum_grade in zip(dimensions, grades, strict=True):
            CategoryRequirement.objects.create(
                cycle=cycle,
                category=category,
                dimension=dimension,
                minimum_grade=minimum_grade,
            )


def _load_judges():
    for number, levels in SAMPLE_JUDGES:
        sagf_id = f"SAMPLE-{number:04d}"
        user = get_user_model().objects.create_user(
            username=f"sample-judge-{number}",
            email=f"judge-{number}@example.com",
        )
        JudgeProfile.objects.create(user=user, sagf_id=sagf_id)
        RosterEntry.objects.create(
            sagf_id=sagf_id,
            email=f"judge-{number}@example.com",
            year=2099,
            levels=levels,
        )


class Command(BaseCommand):
    help = "Load invented sample data."

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError(
                "load_samples requires DEBUG; set DJANGO_DEBUG=true in .env"
            )
        labels = []

        for app_label in ("questions", "exams", "accounts"):
            app_models = apps.get_app_config(app_label).get_models()

            for model in app_models:
                if model is get_user_model():
                    continue

                if model._default_manager.exists():
                    labels.append(model._meta.label)

        if labels:
            found = "\n".join(f"- {label}" for label in labels)
            raise CommandError(
                f"Database not empty; found rows in:\n{found}\nRun manage.py flush."
            )

        with transaction.atomic():
            self.stdout.write("Loading apparatus...")
            apparatus = _load_apparatus()

            self.stdout.write("Loading exam and components...")
            components = _load_exam()
            _load_tables(components)

            self.stdout.write("Loading routines and practical items...")
            _load_items(apparatus, components)

            self.stdout.write("Loading the cycle and category requirements...")
            _load_cycle()

            self.stdout.write("Loading sample judges...")
            _load_judges()

        self.stdout.write(
            self.style.SUCCESS(
                "Loaded invented sample data: "
                f"{Apparatus.objects.count()} apparatus, "
                f"{Exam.objects.count()} exam, "
                f"{ExamComponent.objects.count()} components, "
                f"{Routine.objects.count()} routines, "
                f"{PracticalItem.objects.count()} practical items, "
                f"{Cycle.objects.count()} cycle, "
                f"{CategoryRequirement.objects.count()} category requirements, "
                f"{JudgeProfile.objects.count()} judges."
            )
        )
