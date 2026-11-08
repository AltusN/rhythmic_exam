from datetime import date

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from exams.awards import Category
from exams.category_import import CategoryChanges, CategoryRow, apply_categories
from exams.models import Certification, Cycle


def test_an_official_opens_the_import_page_and_sees_an_upload_form_with_cycle_chooser(
    admin_client,
):
    Cycle.objects.create(name="Cycle I", first_year=2025, last_year=2027)

    response = admin_client.get(reverse("admin:exams_certification_import"))
    assert response.status_code == 200
    assert b'name="categories"' in response.content
    assert b"Cycle I" in response.content


def test_the_import_page_rejects_a_signed_in_non_staff_user(client, django_user_model):
    user = django_user_model.objects.create_user(username="user", password="password")
    client.force_login(user)
    response = client.get(reverse("admin:exams_certification_import"))
    assert response.status_code == 302  # Redirect to login or insufficient permissions


def test_a_dry_run_writes_nothing(admin_client, judge, cycle, official):
    apply_categories(
        CategoryChanges(
            add=[CategoryRow(sagf_id=judge.sagf_id, category=Category.TWO)],
            supercedes=[],
        ),
        cycle=cycle,
        official=official,
        date=date(2026, 11, 4),
    )
    uploaded_file = SimpleUploadedFile(
        "categories.csv", b"sagf_id,category\nSAGF-0002,1\n"
    )

    response = admin_client.post(
        reverse("admin:exams_certification_import"),
        {"categories": uploaded_file, "cycle": cycle.pk},
    )

    assert response.status_code == 200
    assert list(Certification.objects.values_list("judge__sagf_id", "category")) == [
        ("SAGF-0001", 2)
    ]
    assert b"SAGF-0002" in response.content


def test_the_import_shows_the_superseded_preview(admin_client, judge, cycle, official):
    apply_categories(
        CategoryChanges(
            add=[CategoryRow(sagf_id=judge.sagf_id, category=Category.TWO)],
            supercedes=[],
        ),
        cycle=cycle,
        official=official,
        date=date(2026, 11, 4),
    )
    uploaded_file = SimpleUploadedFile(
        "categories.csv", b"sagf_id,category\nSAGF-0001,1\n"
    )

    response = admin_client.post(
        reverse("admin:exams_certification_import"),
        {"categories": uploaded_file, "cycle": cycle.pk},
    )

    assert response.status_code == 200
    assert "SAGF-0001: 2 → 1" in response.content.decode()


def test_an_error_is_shown_for_invalid_csv(admin_client, cycle):
    uploaded_file = SimpleUploadedFile(
        "categories.csv", b"sagf_id,category\nSAGF-0001,5\n"
    )

    response = admin_client.post(
        reverse("admin:exams_certification_import"),
        {"categories": uploaded_file, "cycle": cycle.pk},
    )

    assert response.status_code == 200
    assert b"Line 2: Invalid category: 5" in response.content
    assert response.context["preview"] is None
    assert reverse("admin:exams_certification_confirm").encode() not in response.content


def test_confirming_applies_the_import_as_the_official(
    admin_client, judge, cycle, official, monkeypatch
):
    cycle_2 = Cycle.objects.create(name="Cycle 2", first_year=2029, last_year=2032)
    apply_categories(
        CategoryChanges(
            add=[CategoryRow(sagf_id=judge.sagf_id, category=Category.TWO)],
            supercedes=[],
        ),
        cycle=cycle_2,
        official=official,
        date=date(2020, 11, 4),
    )
    uploaded = SimpleUploadedFile(
        "categories.csv", b"sagf_id,category\nSAGF-0002,3\nSAGF-0001,1\n"
    )

    response = admin_client.post(
        reverse("admin:exams_certification_import"),
        {"categories": uploaded, "cycle": cycle_2.pk},
    )
    assert response.status_code == 200

    confirm_url = reverse("admin:exams_certification_confirm")
    assert confirm_url.encode() in response.content

    monkeypatch.setattr(timezone, "localdate", lambda: date(2020, 2, 29))
    response = admin_client.post(confirm_url, follow=True)

    assert b"Category import confirmed." in response.content
    assert list(
        Certification.objects.order_by("pk").values_list(
            "judge__sagf_id", "cycle__name", "category", "certified_by__username"
        )
    ) == [
        ("SAGF-0001", "Cycle 2", 2, "official"),
        ("SAGF-0002", "Cycle 2", 3, "admin"),
        ("SAGF-0001", "Cycle 2", 1, "admin"),
    ]
    assert (
        Certification.objects.order_by("pk").last().reason
        == "Imported from the SAGF register, 2020-02-29"
    )


def test_confirming_a_stale_preview_changes_nothing(
    admin_client, judge, cycle, official
):
    apply_categories(
        CategoryChanges(
            add=[CategoryRow(sagf_id=judge.sagf_id, category=Category.TWO)],
            supercedes=[],
        ),
        cycle=cycle,
        official=official,
        date=date(2026, 11, 4),
    )
    uploaded = SimpleUploadedFile("categories.csv", b"sagf_id,category\nSAGF-0001,1\n")

    response = admin_client.post(
        reverse("admin:exams_certification_import"),
        {"categories": uploaded, "cycle": cycle.pk},
    )
    assert response.status_code == 200
    # move the database before the confirmation to simulate a stale preview
    apply_categories(
        CategoryChanges(
            add=[CategoryRow(sagf_id=judge.sagf_id, category=Category.THREE)],
            supercedes=[],
        ),
        cycle=cycle,
        official=official,
        date=date(2026, 11, 5),
    )
    confirm_url = reverse("admin:exams_certification_confirm")
    response = admin_client.post(confirm_url, follow=True)
    assert b"changed since the preview" in response.content
    # The original certifications should remain unchanged
    assert list(
        Certification.objects.order_by("pk").values_list(
            "judge__sagf_id", "cycle__name", "category", "certified_by__username"
        )
    ) == [
        ("SAGF-0001", "Cycle 1", 2, "official"),
        ("SAGF-0001", "Cycle 1", 3, "official"),
    ]


def test_confirming_with_nothing_waiting_says_so(admin_client):
    confirm_url = reverse("admin:exams_certification_confirm")
    response = admin_client.post(confirm_url, follow=True)
    assert b"No category import to confirm" in response.content


def test_the_confirm_url_refuses_a_get(admin_client, cycle):
    uploaded_file = SimpleUploadedFile(
        "categories.csv", b"sagf_id,category\nSAGF-0002,1\n"
    )

    response = admin_client.post(
        reverse("admin:exams_certification_import"),
        {"categories": uploaded_file, "cycle": cycle.pk},
    )

    confirm_url = reverse("admin:exams_certification_confirm")
    response = admin_client.get(confirm_url)
    assert list(Certification.objects.values_list("judge__sagf_id", flat=True)) == []
    assert response.status_code == 405


def test_confirming_twice_finds_nothing_the_second_time(admin_client, cycle):
    uploaded_file = SimpleUploadedFile(
        "categories.csv", b"sagf_id,category\nSAGF-0002,1\n"
    )
    response = admin_client.post(
        reverse("admin:exams_certification_import"),
        {"categories": uploaded_file, "cycle": cycle.pk},
    )
    assert response.status_code == 200

    confirm_url = reverse("admin:exams_certification_confirm")
    response = admin_client.post(confirm_url, follow=True)
    assert b"No category import to confirm" not in response.content

    # Try confirming again
    response = admin_client.post(confirm_url, follow=True)
    assert b"No category import to confirm" in response.content


def test_confirm_refuses_an_official_who_lost_staff(admin_client, admin_user, cycle):
    uploaded_file = SimpleUploadedFile(
        "categories.csv", b"sagf_id,category\nSAGF-0002,1\n"
    )
    response = admin_client.post(
        reverse("admin:exams_certification_import"),
        {"categories": uploaded_file, "cycle": cycle.pk},
    )
    assert response.status_code == 200

    # Remove staff status from the admin user
    admin_user.is_staff = False
    admin_user.save()

    confirm_url = reverse("admin:exams_certification_confirm")
    response = admin_client.post(confirm_url, follow=True)
    assert list(Certification.objects.values_list("judge__sagf_id", flat=True)) == []


def test_an_excel_csv_with_a_byte_order_mark_previews(admin_client, cycle):
    uploaded_file = SimpleUploadedFile(
        "categories.csv", b"\xef\xbb\xbfsagf_id,category\nSAGF-0002,1\n"
    )
    response = admin_client.post(
        reverse("admin:exams_certification_import"),
        {"categories": uploaded_file, "cycle": cycle.pk},
    )
    assert response.status_code == 200
    assert b"SAGF-0002" in response.content
