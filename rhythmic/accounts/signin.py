import enum
from collections.abc import Collection
from dataclasses import dataclass


@dataclass(frozen=True)
class UserFacts:
    user_id: int
    is_staff: bool


@dataclass(frozen=True)
class ProfileFacts:
    user: UserFacts | None  # None: a profile the category import made


@dataclass(frozen=True)
class SignInAs:
    user_id: int
    update_email: bool  # True only via the roster: the judge's email changed


@dataclass(frozen=True)
class LinkNewUser:
    sagf_id: str
    create_profile: bool  # True when no JudgeProfile has this sagf_id


class Refused(enum.Enum):
    UNVERIFIED = "unverified"
    NOT_ON_ROSTER = "not on roster"
    AMBIGUOUS = "ambiguous"
    OFFICIAL = "official"


def decide(
    *,
    verified: bool,
    user_with_email: UserFacts | None,
    latest_roster_sagf_ids: Collection[str],
    profile: ProfileFacts | None,
) -> SignInAs | LinkNewUser | Refused:
    if not verified:
        return Refused.UNVERIFIED
    if user_with_email is not None:
        return SignInAs(user_with_email.user_id, update_email=False)
    if not latest_roster_sagf_ids:
        return Refused.NOT_ON_ROSTER
    if len(latest_roster_sagf_ids) > 1:
        return Refused.AMBIGUOUS
    (sagf_id,) = latest_roster_sagf_ids
    if profile is None:
        return LinkNewUser(sagf_id, create_profile=True)
    if profile.user is None:
        return LinkNewUser(sagf_id, create_profile=False)
    if profile.user.is_staff:
        return Refused.OFFICIAL

    return SignInAs(profile.user.user_id, update_email=True)
