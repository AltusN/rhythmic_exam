import pytest

from accounts.signin import (
    LinkNewUser,
    ProfileFacts,
    Refused,
    SignInAs,
    UserFacts,
    decide,
)

# No django_db marker anywhere in this file: this rule is pure, takes plain facts,
# and performs no database queries. A test here that needs the database means the
# query leaked into accounts.signin.decide.

BASE = {
    "verified": True,
    "user_with_email": None,
    "latest_roster_sagf_ids": ["SAMPLE-0001"],
    "profile": None,
}


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, LinkNewUser("SAMPLE-0001", create_profile=True)),
        (
            {"profile": ProfileFacts(user=None)},
            LinkNewUser("SAMPLE-0001", create_profile=False),
        ),
        (
            {"profile": ProfileFacts(UserFacts(7, False))},
            SignInAs(7, update_email=True),
        ),
        (
            {"profile": ProfileFacts(UserFacts(7, True))},
            Refused.OFFICIAL,
        ),
        (
            {"user_with_email": UserFacts(3, False)},
            SignInAs(3, update_email=False),
        ),
        (
            {"user_with_email": UserFacts(3, True)},
            SignInAs(3, update_email=False),
        ),
        (
            {
                "user_with_email": UserFacts(3, True),
                "profile": ProfileFacts(UserFacts(7, False)),
            },
            SignInAs(3, update_email=False),
        ),
        ({"verified": False}, Refused.UNVERIFIED),
        (
            {
                "verified": False,
                "user_with_email": UserFacts(3, True),
            },
            Refused.UNVERIFIED,
        ),
        (
            {"latest_roster_sagf_ids": []},
            Refused.NOT_ON_ROSTER,
        ),
        (
            {"latest_roster_sagf_ids": ["SAMPLE-0001", "SAMPLE-0002"]},
            Refused.AMBIGUOUS,
        ),
    ],
    ids=[
        "new-judge-no-profile",
        "category-import-made-profile",
        "email-changed",
        "official-through-roster",
        "returning-judge",
        "official",
        "official-also-on-roster",
        "unverified",
        "unverified-existing-user",
        "not-on-roster",
        "ambiguous",
    ],
)
def test_decide(changes, expected):
    assert decide(**{**BASE, **changes}) == expected
