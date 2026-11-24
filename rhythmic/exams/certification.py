from dataclasses import dataclass

from django.db import transaction

from accounts.models import JudgeProfile, User
from exams.awards import (
    AspectResult,
    Bounds,
    Category,
    PriorCertification,
    award_bounds,
    dimension_grades,
    examination_category,
)
from exams.models import Certification, Cycle, ExamKind, Sitting, Source, Status
from exams.tables import grade_bands_from_json
from questions.models import Aspect


class SittingNotSubmitted(Exception):
    pass


class OfficialIsTheCandidate(Exception):
    pass


class NotAPracticalSitting(Exception):
    pass


class ResultsIncomplete(Exception):
    pass


@dataclass(frozen=True)
class Assessment:
    results: dict[str, AspectResult]
    examination: Category
    bounds: Bounds
    cycle: Cycle
    profile: JudgeProfile


def assess(sitting: Sitting) -> Assessment:
    if sitting.exam.kind != ExamKind.PRACTICAL:
        raise NotAPracticalSitting()

    missing = set(Aspect.values) - set(sitting.results.values_list("aspect", flat=True))
    if missing:
        raise ResultsIncomplete(
            f"Missing results for aspects: {', '.join(sorted(missing))}"
        )

    results = {}
    for result in sitting.results.all():
        item = sitting.items.filter(component_aspect=result.aspect).first()
        bands = tuple(grade_bands_from_json(item.grade_bands))
        results[result.aspect] = AspectResult(
            percentage=result.percentage, grade=result.grade_name, bands=bands
        )

    dimensions = dimension_grades(results)

    cycle = Cycle.objects.for_year(sitting.exam.year)

    requirements = {
        (row.category, row.dimension): row.minimum_grade
        for row in cycle.category_requirements.all()
    }

    examination = examination_category(dimensions, requirements)

    profile = sitting.judge.judge_profile
    history = [
        PriorCertification(
            cycle_first_year=prior.cycle.first_year,
            category=Category(prior.category),
        )
        for prior in profile.certifications.select_related("cycle").order_by("pk")
    ]
    previous = (
        Cycle.objects.filter(last_year__lt=cycle.first_year)
        .order_by("-first_year")
        .first()
    )

    return Assessment(
        results=results,
        examination=examination,
        bounds=award_bounds(
            examination=examination,
            history=history,
            cycle_first_year=cycle.first_year,
            previous_cycle_first_year=previous.first_year if previous else None,
        ),
        cycle=cycle,
        profile=profile,
    )


def certify(sitting: Sitting, *, official: User, category: Category, reason: str = ""):
    with transaction.atomic():
        # Read the record from the database to ensure we have the latest state
        sitting = Sitting.objects.select_for_update().get(pk=sitting.pk)
        # a judge cannot be an officiating official for themselves
        if sitting.judge_id == official.pk:
            raise OfficialIsTheCandidate()
        if sitting.status != Status.SUBMITTED:
            raise SittingNotSubmitted()

        assessment = assess(sitting)

        certification = Certification.objects.create(
            judge=assessment.profile,
            cycle=assessment.cycle,
            sitting=sitting,
            source=Source.EXAM,
            category=category,
            examination_category=assessment.examination,
            suggested_category=assessment.bounds.suggested,
            floor=assessment.bounds.floor,
            cap=assessment.bounds.cap,
            reason=reason.strip(),
            certified_by=official,
        )

        sitting.status = Status.CERTIFIED
        sitting.save(update_fields=["status"])

        return certification
