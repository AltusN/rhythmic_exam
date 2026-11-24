import csv

from django import forms
from django.contrib import admin, messages
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path
from django.utils import timezone
from django.views.decorators.http import require_POST
from simple_history.admin import SimpleHistoryAdmin

from accounts.models import User
from exams.awards import Category
from exams.category_import import (
    CategoryChanged,
    confirm_categories,
    diff_categories,
    from_session,
    load_categories,
    parse_categories,
    to_session,
)
from exams.certification import OfficialIsTheCandidate, assess, certify
from exams.enrolment import EnrolmentRefused, enrol
from exams.models import (
    CategoryRequirement,
    Certification,
    ComponentPracticalItem,
    ComponentQuestion,
    Cycle,
    Exam,
    ExamComponent,
    ExamKind,
    GradeBandRow,
    MarkingTableRow,
    Status,
)
from exams.models.sitting import ComponentResult, Sitting, SittingItem
from questions.models import Aspect


class ExamComponentInline(admin.TabularInline):
    model = ExamComponent
    extra = 1


@admin.register(Exam)
class ExamAdmin(admin.ModelAdmin):
    inlines = [ExamComponentInline]


class ComponentQuestionInline(admin.TabularInline):
    model = ComponentQuestion
    extra = 1


class ComponentPracticalItemInline(admin.TabularInline):
    model = ComponentPracticalItem
    extra = 1


class MarkingTableRowInline(admin.TabularInline):
    model = MarkingTableRow
    extra = 1


class GradeBandRowInline(admin.TabularInline):
    model = GradeBandRow
    extra = 1


@admin.register(ExamComponent)
class ExamComponentAdmin(admin.ModelAdmin):
    inlines = [
        ComponentQuestionInline,
        ComponentPracticalItemInline,
        MarkingTableRowInline,
        GradeBandRowInline,
    ]


class CategoryRequirementInline(admin.TabularInline):
    model = CategoryRequirement
    extra = 1


@admin.register(Cycle)
class CycleAdmin(admin.ModelAdmin):
    list_display = ("name", "first_year", "last_year")
    inlines = [CategoryRequirementInline]


@admin.register(SittingItem)
class SittingItemAdmin(admin.ModelAdmin):
    # frozen at the sitting's start: an audit trail, not an editable record
    def has_change_permission(self, request, obj=None):
        return False

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ComponentResult)
class ComponentResultAdmin(admin.ModelAdmin):
    # written once at submission: an audit trail, not an editable record
    def has_change_permission(self, request, obj=None):
        return False

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Sitting)
class SittingAdmin(SimpleHistoryAdmin):
    # progresses only through start_sitting/submit_sitting, never a raw edit
    def has_change_permission(self, request, obj=None):
        return False

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_urls(self):
        return [
            path(
                "enrol/",
                self.admin_site.admin_view(self.enrol_view),
                name="exams_sitting_enrol",
            ),
            path(
                "review/",
                self.admin_site.admin_view(self.review_view),
                name="exams_sitting_review",
            ),
            path(
                "review/<int:pk>/certify/",
                self.admin_site.admin_view(self.certify_view),
                name="exams_sitting_certify",
            ),
        ] + super().get_urls()

    def enrol_view(self, request):
        refusals = []

        if request.method == "POST":
            form = EnrolmentForm(request.POST)
            if form.is_valid():
                try:
                    enrol(
                        judge=form.cleaned_data["judge"],
                        exam=form.cleaned_data["exam"],
                        official=request.user,
                        override_reason=form.cleaned_data["override_reason"],
                    )
                except EnrolmentRefused as refused:
                    refusals = refused.refusals
                else:
                    messages.success(request, "Enrolment successful.")
                    return redirect("admin:exams_sitting_changelist")
        else:
            form = EnrolmentForm()

        return render(
            request,
            "admin/exams/sitting/enrol.html",
            {
                **self.admin_site.each_context(request),
                "form": form,
                "refusals": refusals,
            },
        )

    def review_view(self, request):
        sittings = Sitting.objects.filter(
            status=Status.SUBMITTED, exam__kind=ExamKind.PRACTICAL
        )
        rows = []
        for sitting in sittings:
            assessment = assess(sitting)
            rows.append(
                {
                    "candidate_number": sitting.candidate_number,
                    "examination": assessment.examination,
                    "floor": assessment.bounds.floor,
                    "cap": assessment.bounds.cap,
                    "suggested": assessment.bounds.suggested,
                    "grades": [
                        assessment.results[aspect].grade for aspect in Aspect.values
                    ],
                }
            )
        return render(
            request,
            "admin/exams/sitting/review.html",
            {
                **self.admin_site.each_context(request),
                "rows": rows,
            },
        )

    def certify_view(self, request, pk):
        sitting = get_object_or_404(
            Sitting,
            pk=pk,
            status=Status.SUBMITTED,
            exam__kind=ExamKind.PRACTICAL,
        )
        assessment = assess(sitting)
        if request.method == "POST":
            form = CertificationForm(request.POST)
            if form.is_valid():
                if (
                    form.cleaned_data["shown_suggestion"]
                    != assessment.bounds.suggested.value
                ):
                    messages.error(
                        request,
                        f"The suggestion has changed to '{assessment.bounds.suggested.label}' since you opened the form. Please review the new suggestion before certifying.",
                    )
                    form = CertificationForm(
                        initial={
                            "category": assessment.bounds.suggested.value,
                            "shown_suggestion": assessment.bounds.suggested.value,
                        }
                    )
                else:
                    try:
                        certify(
                            sitting,
                            official=request.user,
                            category=Category(form.cleaned_data["category"]),
                            reason=form.cleaned_data["reason"],
                        )

                    except OfficialIsTheCandidate:
                        messages.error(
                            request,
                            "You cannot certify your own sitting.",
                        )
                    else:
                        messages.success(
                            request,
                            f"{sitting.judge.get_full_name()}'s certification successful.",
                        )
                        return redirect("admin:exams_sitting_review")
        else:
            form = CertificationForm(
                initial={
                    "category": assessment.bounds.suggested.value,
                    "shown_suggestion": assessment.bounds.suggested.value,
                }
            )
        return render(
            request,
            "admin/exams/sitting/certify.html",
            {
                **self.admin_site.each_context(request),
                "form": form,
                "candidate_number": sitting.candidate_number,
                "suggested": assessment.bounds.suggested,
            },
        )


@admin.register(Certification)
class CertificationAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def get_urls(self):
        return [
            path(
                "import/",
                self.admin_site.admin_view(self.import_view),
                name="exams_certification_import",
            ),
            path(
                "import/confirm/",
                self.admin_site.admin_view(require_POST(self.confirm_view)),
                name="exams_certification_confirm",
            ),
        ] + super().get_urls()

    def import_view(self, request):
        preview = None
        errors = []

        if request.method == "POST":
            form = CategoryImportForm(request.POST, request.FILES)
            if form.is_valid():
                categories_file = form.cleaned_data["categories"]
                cycle = form.cleaned_data["cycle"]
                lines = categories_file.read().decode("utf-8-sig").splitlines()
                rows = list(csv.DictReader(lines))
                parsed, errors = parse_categories(rows)
                if not errors:
                    preview = diff_categories(load_categories(cycle), parsed)
                    request.session["category_import_preview"] = {
                        "cycle": cycle.pk,
                        **to_session(parsed, preview),
                    }

        else:
            form = CategoryImportForm()
        return render(
            request,
            "admin/exams/certification/import.html",
            {
                **self.admin_site.each_context(request),
                "form": form,
                "preview": preview,
                "errors": errors,
            },
        )

    def confirm_view(self, request):
        data = request.session.pop("category_import_preview", None)
        if not data:
            messages.error(request, "No category import to confirm.")
            return redirect("admin:exams_certification_import")

        incoming, preview = from_session(data)
        cycle = Cycle.objects.get(pk=data["cycle"])
        try:
            confirm_categories(
                incoming,
                cycle=cycle,
                official=request.user,
                date=timezone.localdate(),
                preview=preview,
            )
        except CategoryChanged:
            messages.error(request, "The data has changed since the preview.")
            return redirect("admin:exams_certification_import")

        messages.success(request, "Category import confirmed.")
        return redirect("admin:exams_certification_changelist")


class CategoryImportForm(forms.Form):
    categories = forms.FileField()
    cycle = forms.ModelChoiceField(queryset=Cycle.objects.all())


class EnrolmentForm(forms.Form):
    judge = forms.ModelChoiceField(
        queryset=User.objects.filter(judge_profile__isnull=False)
    )
    exam = forms.ModelChoiceField(queryset=Exam.objects.all())
    override_reason = forms.CharField(widget=forms.Textarea, required=False)


class CertificationForm(forms.Form):
    category = forms.TypedChoiceField(
        choices=[(c.value, c.label) for c in Category], coerce=int
    )
    reason = forms.CharField(widget=forms.Textarea, required=False)
    shown_suggestion = forms.TypedChoiceField(
        widget=forms.HiddenInput,
        choices=[(c.value, c.label) for c in Category],
        coerce=int,
    )
