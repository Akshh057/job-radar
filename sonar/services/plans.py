"""Student plans.

free       a daily allowance of applications sent through us (FREE_APPLIES_PER_DAY),
           plus INVITE_BONUS_APPLIES for each invited friend who uploaded a resume
trial      unlimited for TRIAL_DAYS, started by the student, once, no card; it just expires (0 = no trial)
starter    not a `plan` value: User.starter_at. Paid once, never ends: Free with more contacts and apply
           links (contact.contact_limit, contact.link_limit). Buying Pro works on top of it
unlimited  paid; same as trial until plan_until

Alerts: trial and unlimited get each match the minute it's found. Free gets one daily
digest (FREE_ALERTS=digest, the default), sent in the morning where their jobs are.

Every plan still has the MAX_AUTO_APPLIES_PER_DAY safety cap so a student's Gmail
never looks like a spammer.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sonar.models import User
from sonar.settings import get_settings


def _now() -> datetime:
    return datetime.now(timezone.utc)


def effective_plan(user: User) -> str:
    if user.plan in ("trial", "unlimited") and user.plan_until and user.plan_until > _now():
        return user.plan
    return "free"


def instant_alerts(user: User) -> bool:
    return effective_plan(user) != "free" or get_settings().free_alerts != "digest"


# Hour (UTC) the daily digest goes out, by the first market someone picked: about 8-9am there.
DIGEST_HOUR_UTC = {"india": 3, "europe": 7, "us": 13, "global": 13}


def digest_hour(markets: list[str] | None) -> int:
    for m in markets or []:
        if m in DIGEST_HOUR_UTC:
            return DIGEST_HOUR_UTC[m]
    return DIGEST_HOUR_UTC["global"]


def daily_limit(user: User) -> int:
    s = get_settings()
    if effective_plan(user) == "free":
        return min(s.free_applies_per_day + (user.bonus_applies or 0), s.max_auto_applies_per_day)
    return s.max_auto_applies_per_day


def trial_open(user: User) -> bool:
    return get_settings().trial_days > 0 and not user.trial_used


def start_trial(user: User) -> str:
    if effective_plan(user) != "free":
        return f"You're already on unlimited until {user.plan_until:%d %b}."
    if get_settings().trial_days <= 0:
        n = get_settings().free_contacts
        return ("There's no Pro trial any more." + (f" Every free account opens {n} hidden job contacts instead." if n else ""))
    if user.trial_used:
        return "You've already used your free trial."
    days = get_settings().trial_days
    user.plan = "trial"
    user.plan_until = _now() + timedelta(days=days)
    user.trial_used = True
    return (f"Instant alerts and unlimited applications are on for {days} days, until {user.plan_until:%d %b}. "
            "No card, and it just ends.")


def describe(user: User) -> str:
    plan = effective_plan(user)
    if plan == "free":
        if user.starter_at:
            s = get_settings()
            return (f"Starter, yours for good: {s.starter_contacts} extra hidden job contacts, {s.starter_apply_links_per_week} "
                    f"apply links a week and {daily_limit(user)} applications a day")
        return f"Free: {daily_limit(user)} applications a day"
    return f"{plan.title()} until {user.plan_until:%d %b}"
