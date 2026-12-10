from urllib.parse import parse_qs, urlsplit

import pytest
from allauth.core import context
from allauth.socialaccount.adapter import get_adapter
from allauth.socialaccount.helpers import complete_social_login
from allauth.socialaccount.models import SocialAccount
from django.contrib.auth.middleware import AuthenticationMiddleware
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory
from django.urls import reverse

from accounts.models import JudgeProfile, RosterEntry

REFUSALS = [
    ([], True),
    (["SAMPLE-0001"], False),
    (["SAMPLE-0001", "SAMPLE-0002"], True),
]


def sign_in_with_google(email, *, verified=True, uid="google-1"):
    request = RequestFactory().get("/accounts/google/login/callback/")
    for middleware in (SessionMiddleware, AuthenticationMiddleware, MessageMiddleware):
        middleware(lambda r: None).process_request(request)
    with context.request_context(request):
        provider = get_adapter().get_provider(request, "google")
        sociallogin = provider.sociallogin_from_response(
            request, {"sub": uid, "email": email, "email_verified": verified}
        )
        sociallogin.state = {"process": "login", "next": "/"}
        response = complete_social_login(request, sociallogin)
    return request, response


@pytest.mark.django_db
def test_a_new_judge_gets_a_user_and_a_profile(django_user_model):
    entry = RosterEntry.objects.create(
        sagf_id="SAGF-0001", email="judge@example.com", year=2026, levels=[1]
    )
    request, response = sign_in_with_google(entry.email, uid="google-1")
    user = django_user_model.objects.get(pk=request.user.pk)
    assert user.judge_profile.sagf_id == entry.sagf_id
    assert user.has_usable_password() is False
    social = SocialAccount.objects.get(provider="google", uid="google-1")
    assert social.user_id == user.pk
    assert user.email == entry.email


@pytest.mark.django_db
def test_a_judge_from_the_category_import_is_linked(django_user_model):
    entry = RosterEntry.objects.create(
        sagf_id="SAGF-0001", email="judge@example.com", year=2026, levels=[1]
    )
    judge = JudgeProfile.objects.create(sagf_id=entry.sagf_id)
    request, response = sign_in_with_google(entry.email, uid="google-2")
    user = django_user_model.objects.get(pk=request.user.pk)
    judge.refresh_from_db()
    assert judge.user_id == user.pk


@pytest.mark.django_db
def test_the_latest_roster_entry_decides(django_user_model):
    correct_entry = RosterEntry.objects.create(
        sagf_id="SAMPLE-B", email="judge@example.com", year=2026, levels=[1]
    )
    RosterEntry.objects.create(
        sagf_id="SAMPLE-A", email="judge@example.com", year=2025, levels=[1]
    )
    request, response = sign_in_with_google(correct_entry.email, uid="google-3")
    user = django_user_model.objects.get(pk=request.user.pk)
    assert user.judge_profile.sagf_id == "SAMPLE-B"


@pytest.mark.django_db
def test_a_judge_whose_email_changed_keeps_their_account(django_user_model):
    original_user = django_user_model.objects.create_user(
        username="original", email="old@example.com", password="password"
    )
    entry = RosterEntry.objects.create(
        sagf_id="SAMPLE-0001", email="new@example.com", year=2026, levels=[1]
    )
    JudgeProfile.objects.create(user=original_user, sagf_id=entry.sagf_id)
    request, response = sign_in_with_google("new@example.com", uid="google-4")
    assert request.user.pk == original_user.pk
    original_user.refresh_from_db()
    assert original_user.email == "new@example.com"
    account = SocialAccount.objects.get(provider="google", uid="google-4")
    assert account.user_id == original_user.pk


@pytest.mark.django_db
def test_an_official_on_the_roster_signs_in_as_the_official(django_user_model):
    staff_user = django_user_model.objects.create_user(
        username="staff",
        email="Official@Example.com",
        password="password",
        is_staff=True,
    )
    entry = RosterEntry.objects.create(
        sagf_id="OFFICIAL-0001", email="official@example.com", year=2026, levels=[1]
    )
    request, response = sign_in_with_google(entry.email, uid="google-5")
    assert request.user.pk == staff_user.pk
    assert JudgeProfile.objects.exists() is False


@pytest.mark.parametrize(
    ("sagf_ids", "verified"),
    REFUSALS,
    ids=["not-on-roster", "unverified", "ambiguous"],
)
@pytest.mark.django_db
def test_a_refused_sign_in_writes_nothing(django_user_model, sagf_ids, verified):
    for sagf_id in sagf_ids:
        RosterEntry.objects.create(
            sagf_id=sagf_id, email="refused@example.com", year=2026, levels=[1]
        )
    request, response = sign_in_with_google(
        "refused@example.com", uid="google-6", verified=verified
    )
    assert response.status_code == 403
    assert django_user_model.objects.count() == 0
    assert SocialAccount.objects.exists() is False
    assert request.user.is_authenticated is False


@pytest.mark.django_db
def test_every_refusal_reads_the_same(django_user_model):
    bodies = []

    for i, (sagf_ids, verified) in enumerate(REFUSALS):
        email = f"refused-{i}@example.com"
        uid = f"google-refusal-{i}"

        for j in range(len(sagf_ids)):
            RosterEntry.objects.create(
                sagf_id=f"SAMPLE-{i:04d}-{j:04d}",
                email=email,
                year=2026,
                levels=[1],
            )

        _, response = sign_in_with_google(
            email,
            uid=uid,
            verified=verified,
        )
        assert response.status_code == 403
        bodies.append(response.content)

    staff_user = django_user_model.objects.create_user(
        username="official",
        email="official@example.com",
        password="password",
        is_staff=True,
    )
    profile = JudgeProfile.objects.create(
        user=staff_user,
        sagf_id="OFFICIAL-0001",
    )
    RosterEntry.objects.create(
        sagf_id=profile.sagf_id,
        email="roster@example.com",
        year=2026,
        levels=[1],
    )

    _, response = sign_in_with_google(
        "roster@example.com",
        uid="google-official",
    )
    assert response.status_code == 403
    bodies.append(response.content)

    assert len(bodies) == len(REFUSALS) + 1
    assert len(set(bodies)) == 1


@pytest.mark.django_db
def test_a_returning_judge_is_found_by_their_google_account(django_user_model):
    entry = RosterEntry.objects.create(
        sagf_id="SAMPLE-0001",
        email="judge@example.com",
        year=2026,
        levels=[1],
    )

    request, _ = sign_in_with_google(
        entry.email,
        uid="google-7",
    )
    first_pk = request.user.pk
    user = django_user_model.objects.get(pk=first_pk)
    assert user.judge_profile.sagf_id == entry.sagf_id

    request, _ = sign_in_with_google(
        "unknown@example.com",
        uid="google-7",
    )

    assert request.user.pk == first_pk
    assert django_user_model.objects.count() == 1
    assert SocialAccount.objects.count() == 1
    assert JudgeProfile.objects.count() == 1


@pytest.mark.django_db
def test_local_signup_is_closed(client, django_user_model):
    client.post(
        "/accounts/signup/",
        {
            "username": "local",
            "email": "local@example.com",
            "password1": "Plum-Kettle-4821",
            "password2": "Plum-Kettle-4821",
        },
    )

    assert django_user_model.objects.count() == 0


@pytest.mark.django_db
def test_a_failed_link_leaves_nothing_behind(django_user_model, monkeypatch):
    entry = RosterEntry.objects.create(
        sagf_id="SAMPLE-0001", email="judge@example.com", year=2026, levels=[1]
    )
    JudgeProfile.objects.create(sagf_id=entry.sagf_id)

    def fail(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(JudgeProfile, "save", fail)

    with pytest.raises(RuntimeError, match="boom"):
        sign_in_with_google(entry.email)

    assert django_user_model.objects.count() == 0


@pytest.mark.django_db
def test_google_is_asked_for_the_email(client):
    response = client.post(reverse("google_login"))
    assert response.status_code == 302
    params = parse_qs(urlsplit(response["Location"]).query)
    assert "email" in params["scope"][0]


@pytest.mark.django_db
def test_signing_out_lands_on_the_sign_in_page(client):
    response = client.get(reverse("account_logout"), follow=True)
    assert response.status_code == 200
    assert response.redirect_chain[-1][0] == reverse("account_login")


@pytest.mark.django_db
def test_there_is_not_password_reset(client):
    response = client.get("/accounts/password/reset/")
    assert response.status_code == 404
