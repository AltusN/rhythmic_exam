from allauth.account.adapter import DefaultAccountAdapter
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Max
from django.shortcuts import render

from accounts.models import JudgeProfile, RosterEntry
from accounts.signin import (
    LinkNewUser,
    ProfileFacts,
    Refused,
    SignInAs,
    UserFacts,
    decide,
)


class AccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request):
        return False


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    def is_open_for_signup(self, request, sociallogin):
        return False

    def pre_social_login(self, request, sociallogin):
        if sociallogin.is_existing:
            return

        verified = [
            address.email.lower()
            for address in sociallogin.email_addresses
            if address.verified
        ]
        email = verified[0] if verified else None

        user_facts = None
        sagf_ids = set()
        profile_facts = None

        User = get_user_model()

        if email is not None:
            try:
                user = User.objects.get(email__iexact=email)
                user_facts = UserFacts(
                    user_id=user.pk,
                    is_staff=user.is_staff,
                )
            except User.DoesNotExist:
                pass

            newest = RosterEntry.objects.filter(email__iexact=email).aggregate(
                year=Max("year")
            )["year"]
            if newest is not None:
                sagf_ids = set(
                    RosterEntry.objects.filter(
                        email__iexact=email,
                        year=newest,
                    ).values_list("sagf_id", flat=True)
                )

            if len(sagf_ids) == 1:
                (sagf_id,) = sagf_ids
                profile = JudgeProfile.objects.filter(sagf_id=sagf_id).first()
                if profile is not None:
                    linked = None
                    if profile.user is not None:
                        linked = UserFacts(
                            user_id=profile.user.pk,
                            is_staff=profile.user.is_staff,
                        )
                    profile_facts = ProfileFacts(user=linked)

        decision = decide(
            verified=email is not None,
            user_with_email=user_facts,
            latest_roster_sagf_ids=sagf_ids,
            profile=profile_facts,
        )

        if isinstance(decision, Refused):
            raise ImmediateHttpResponse(
                render(
                    request,
                    "accounts/signin_refused.html",
                    status=403,
                )
            )
        if isinstance(decision, SignInAs):
            user = User.objects.get(pk=decision.user_id)
            if decision.update_email:
                user.email = email
                user.save()
            sociallogin.connect(request, user)
            return

        if isinstance(decision, LinkNewUser):
            with transaction.atomic():
                if decision.create_profile:
                    profile = JudgeProfile.objects.create(sagf_id=decision.sagf_id)
                else:
                    profile = JudgeProfile.objects.select_for_update().get(
                        sagf_id=decision.sagf_id
                    )

                user = User.objects.create_user(
                    username=decision.sagf_id,
                    email=email,
                )
                profile.user = user
                profile.save()

                sociallogin.connect(request, user)
