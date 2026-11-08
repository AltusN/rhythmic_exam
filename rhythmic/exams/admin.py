import csv

from django import forms
from django.contrib import admin, messages
from django.shortcuts import redirect, render
from django.urls import path
from django.utils import timezone
from django.views.decorators.http import require_POST
from simple_history.admin import SimpleHistoryAdmin

from exams.category_import import (
    CategoryChanged,
    confirm_categories,
    diff_categories,
    from_session,
    load_categories,
    parse_categories,
    to_session,
)
from exams.models import (
    CategoryRequirement,
    Certification,
    ComponentPracticalItem,
    ComponentQuestion,
    Cycle,
    Exam,
    ExamComponent,
    GradeBandRow,
    MarkingTableRow,
)
from exams.models.sitting import ComponentResult, Sitting, SittingItem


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
