from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from exams.awards import Category
from exams.models.sitting import Sitting, Status

STATUS_WORDS = {
    Status.PENDING: "enrolled",
    Status.IN_PROGRESS: "in progress",
    Status.SUBMITTED: "awaiting certification",
    Status.CERTIFIED: "certified",
}


@login_required
def my_sittings(request):
    if request.user.is_staff:
        return redirect("admin:index")

    sittings = Sitting.objects.filter(judge=request.user).order_by("-exam__year")

    rows = []
    for s in sittings:
        row = {"sitting": s, "words": STATUS_WORDS[s.status]}
        if s.status == Status.CERTIFIED:
            row["category"] = Category(s.certification.category).label
            row["results"] = s.results.order_by("component_position")
        rows.append(row)
    return render(request, "accounts/my_sittings.html", {"rows": rows})
