# Sign-in — design

2026-11-22. Brainstormed with Altus; his decisions are marked as his, mine as mine. This
is **Plan 2** of the two accounts plans, the one the judge-records design deferred
("sign-in: allauth, Google, matching the verified email against the roster").

It **amends** `2026-07-28-rhythmic-exam-rebuild-design.md` in two places. Officials keep a
password as well as Google, so the spec's "no passwords" holds for candidates only. And
"no match, no entry" applies to candidates; officials are matched as existing users. The
judge-records design's expectation that Plan 2 adds candidate self-enrolment is
**deferred** (see Non-goals).

## Intent

A judge signs in with Google, and the system matches their Google-verified email against
SAGF's roster and links them to their judge record. This is what makes a disputed result
defensible: the account that sat the exam is a verified address on the federation's own
list (original spec, "Identity binding").

There is no candidate screen yet; the exam screen is the React island, built last. So in
this plan a signed-in judge gets **a read-only page of their own sittings** (Altus). It
gives sign-in somewhere to land, and it proves the whole chain end to end: Google →
roster match → `JudgeProfile` → that profile's sittings. A wrong match shows up at once,
as the wrong judge's sittings.

## Goals

- **Google sign-in through `django-allauth`**, Authorization Code flow with PKCE. Google's
  token is verified and discarded, and the session is an ordinary Django session.
- **One sign-in rule** that decides who a verified email belongs to: an existing user, a
  judge on the roster, or nobody.
- **A "Your sittings" page** for a signed-in judge (Altus):

  | sitting status | the judge sees |
  |---|---|
  | `PENDING` | the exam, "enrolled" |
  | `IN_PROGRESS` | "in progress" |
  | `SUBMITTED` | "submitted, awaiting certification", with **no percentages and no grades** |
  | `CERTIFIED` | the **awarded category**, and the **four aspect results** behind it: aspect, percentage, grade (Altus) |

- **Officials sign in with Google, the admin password, or both** (Altus).
- **Judges sign in with Google only** (Altus, 2026-12-10), with no local password, signup or
  reset. Considered and declined for this rebuild: it needs an account before first sign-in
  and outgoing mail for verification. Enforced by `SOCIALACCOUNT_ONLY`; see the plan's
  Global Constraints for what the first real sign-in found.
- **An official is never a candidate, and never certifies their own sitting** (Altus),
  enforced in code (see Officials).

## Non-goals

- **Other providers.** Facebook especially: allauth treats its email as unverified by
  default (*"It is not clear from the Facebook documentation whether or not the fact that
  the account is verified implies that the e-mail address is verified as well"*), so
  adding it would first need email confirmation by this system. Deferred (agreed).
- **Email confirmation, or any outgoing email.**
- **Candidate self-enrolment.** Enrolling changes state, involves eligibility and needs its
  own refusal page. Officials keep enrolling judges in the admin (my proposal, agreed with
  the scope).
- **The exam screen**, and allauth's headless (JSON API) mode. Both belong to the React
  island.
- **A permissions model** (Groups). "Official" is `is_staff` in this plan; Groups can sit on
  top later.
- **Deployment**: HTTPS, production callback URLs, secrets management beyond `.env`.
- **Theory results.** Theory is never certified (`certify` refuses non-practical sittings),
  so a judge sees a theory sitting's status only, never its percentage. Theory decides
  nothing (`CLAUDE.md`), so this loses nothing (my call).

## Anti-goals

- **Trusting an email the provider has not verified.** That is the one way to sign in as
  someone else, and it undoes the reason for the roster match.
- **Any result visible before certification.** Officials review by candidate number, not
  name (§2.2.1). A candidate who can see their numbers before certification can lobby the
  official during an anonymous review.
- **One judge seeing another's sittings.**
- **An official sitting an exam, or certifying their own sitting.**
- **Open signup.** No account is ever created except by the sign-in rule's roster step.
- **A refusal that discloses the roster.** The refused page says the same thing whatever
  the reason, such as "not on the roster" or "ambiguous", so nobody can use sign-in to
  test whether an address belongs to a judge (my call).

## Constraints

- **`django-allauth` 65.22.1 or later**, which lists Django 6.1 support (checked on PyPI,
  2026-11-22). It goes in the `web` extra in `rhythmic/pyproject.toml`.
- **Google only, and only with a verified email.** The rule refuses when the provider has
  not marked the address verified (Google's ID token carries `email_verified`). This is
  written into the rule, not left to configuration, so that a second provider added later
  is refused by the rule rather than by someone remembering.
- **allauth's email authentication is enabled for Google only.** That's
  `SOCIALACCOUNT_EMAIL_AUTHENTICATION` per provider; its docs say to enable it *"only if
  you are using providers that can be fully trusted"*.
- **The client ID and secret come from the environment**: `.env`, with blank keys in
  `.env.example`. They are never committed. Configure the Google app in settings, not as a
  database row, so a fresh clone needs no admin step.
- **Email comparison is case-insensitive.** `RosterEntry` already stores emails lowercased;
  `User.email` may not be, so the rule compares lowercased values.
- **Tests never reach Google.** The rule is pure and tested with plain values. The adapter
  and the page are tested with Google's side replaced (see Testing).
- **No test is accepted until it has been shown red** (`CLAUDE.md`).

## Approaches

Three were considered (agreed: **A**).

- **A. allauth, with the match rule as a pure function.** allauth handles OAuth, PKCE,
  token verification and the session. We plug in through its social-account adapter, which
  loads rows and asks a pure function to decide. It's the same split as `eligibility.py` and
  `enrol`. **Chosen**: it's what the original spec named, and it keeps the decision that
  must hold up in a dispute (*who is this person?*) in a function tested exhaustively
  without a database.
- **B. Hand-rolled OAuth** with a library such as `authlib`. Every security-sensitive step
  would be our code and our tests. Rejected: it buys only one fewer dependency.
- **C. allauth headless mode**, a JSON API. Rejected for now: it serves the React island,
  which doesn't exist. It can be added beside A later without replacing it.

## The sign-in rule

A pure function in `accounts/` (my call: `accounts/signin.py`), importing no Django, like
`exams/eligibility.py`. It takes plain values loaded by the adapter, and returns one of
three decisions: **sign in as an existing user**, **link a judge profile**, or **refuse**.
Applied in this order:

0. **The email is not verified** → refuse.
1. **A user with this email exists** → sign in as them. This covers officials and returning
   judges. Officials are matched only here, so an official whose address is also on the
   roster is always signed in as the official.
2. **Otherwise, take the judge's latest roster entry** with this email: the highest
   `year` among entries with that email (Altus: "match against their latest roster
   entry").
   - **None** → refuse.
   - **Two or more with different `sagf_id`s in that latest year** → refuse (my call). The
     database doesn't stop two judges sharing an address, and picking one would sign
     someone in as another judge.
   - **One** → its `sagf_id` names the judge:
     - **No `JudgeProfile`** with that `sagf_id` → create the profile and a new user, and
       link them.
     - **A profile with no user** (the category import made it) → create a user and link
       it.
     - **A profile that already has a user** → sign in as that user, and update the
       user's email to the verified one (my call). This is how a judge whose roster email
       changed between years gets back in. The roster is SAGF's authority on which address
       belongs to which judge, which is the same trust the first link already relies on.
       **But if that user is staff → refuse**: an official is never a candidate.

**Why "latest" is safe (derived).** Sign-in decides identity, not eligibility. A judge
last on the 2020 roster can sign in and see their history, but `enrol` still checks the
roster for the *exam's* year, so they can't sit a 2027 exam. Matching the latest entry
never gives anyone more than their own records.

Creating the user and profile happens in one transaction, with the profile locked
(`select_for_update`, the `enrol` pattern), so two simultaneous first sign-ins can't
create two users for one judge.

**The rule is the only authority on who an email belongs to** (my call). allauth's own
email authentication, if the builder uses it at all, is only the mechanism that
*connects* a Google account to the user the rule chose. It is never a second decision
that could disagree with the rule. A returning user whose Google account is already
connected is recognised by allauth before any email matching; that is expected, and the
rule is not consulted again. Which of allauth's hooks runs when must be checked against
the installed version with a test, not assumed.

New candidate users get an **unusable password**. Django's admin login also refuses
non-staff, so a candidate has no password route at all.

## Officials

"Official" means **`is_staff`** (my call: certification happens in the admin, and only
staff can enter it).

- **Accounts are created by people**, not by sign-in: `createsuperuser`, or another
  official in the admin, with the official's Google address as the user's email. Their
  first Google sign-in matches step 1 and links the Google account (allauth's email
  authentication with auto-connect). **The password stays** because Google can only find
  an existing official, never create the first one, and because it's the way in if Google
  is unavailable (derived).
- **"An official is never a candidate"** (Altus), enforced at the three points where the
  two could meet:

  | where | rule |
  |---|---|
  | sign-in | step 1 matches officials first; the roster step refuses to sign anyone in as a staff user |
  | `enrol` | refuses a staff user, as a **non-overridable** refusal (a new `Refusal` member, added to `NON_OVERRIDABLE_REFUSALS`) |
  | `certify` | refuses when `official` is the sitting's judge |

  The `certify` guard is **Altus's first rule, as a last line**. If the other two ever
  leak, for example a judge made staff *after* enrolling, it still stops the case that
  loses a dispute. None of the three exists today (checked 2026-11-22: `certify` never
  compares the official with the judge, and `enrol` accepts any user).

## The "Your sittings" page

- **`login_required`.** Each signed-in judge sees **only their own** sittings: those whose
  `judge` is the signed-in user. Newest exam year first.
- **A staff user has no sittings** and is redirected to the admin (my call).
- A Django view and template in `accounts`, not React.
- The table at Goals decides what each status shows. A certified sitting shows the
  category as `Category.label` ("Category 4"), and its four `ComponentResult` rows in
  component order.
- **Sign-out** is available from the page (allauth's).

```
Your sittings — SAMPLE-0001

2099  Level 2  Practical   Certified    Category 4
                           DA  94.00  Excellent
                           DB  76.00  Very Good
                           AV  76.00  Good
                           EX  62.00  Pass
2099  Level 1  Theory      Submitted    awaiting certification
```

(The layout is the builder's. The content per status is fixed.)

## Testing

- **The rule, exhaustively, without a database:** every branch above as its own case, in
  the `eligibility` test style. Include the unverified email, a staff user reached through
  the roster step, and two `sagf_id`s sharing an email in the latest year but not in an
  earlier one.
- **The adapter, with a database and without Google:** allauth's social login is driven
  with Google's response replaced, so that the rows it writes are asserted: a new user, a
  linked profile, an updated email, nothing written on refusal. How to replace Google's
  side is the builder's choice; the constraint is no network.
- **The page is a rendered page, so `CLAUDE.md`'s rule applies:** run each assertion with
  the row absent first. In particular:
  - **"No results before certification" states the property, not a symptom.** Two
    submitted sittings with **different** results must render **identically**; then
    certify one and its numbers appear. A test that only checks `"94.00" not in body`
    misses every other way a number could leak.
  - **Another judge's sitting** is created alongside, and must be absent.
- **The guards:** `certify` with the judge as official refuses, and writes nothing.
  `enrol` refuses a staff user even with an override reason.

## Developer setup

Signing in for real needs a Google OAuth client: a Google Cloud project, an OAuth
consent screen, and a Web client whose redirect URI is the local callback. **Claude
documents this** in the readme or developer guide, with the exact callback URL taken
from the running app. Locally, a developer signs in as a judge by adding a `RosterEntry`
with their own Gmail address to their dev database. The sample judges' `example.com`
addresses can't sign in with Google.

## Left to the builder

- allauth's settings beyond those named here, and its URL prefix.
- The exact signature of the rule's function and its decision type, kept pure.
- How tests replace Google's side.
- The page's URL, template layout and wording; the refused page's wording, so long as it
  doesn't disclose the reason.
- The username given to a new candidate user. It must be unique and must not reveal the
  email.
- Task order. Suggested: the `certify` and `enrol` guards first (code Altus knows, and
  independent of allauth), then the rule, then allauth and the adapter, then the page.
