"""Student plans and regional pricing.

India is 100% free:
  free       daily allowance of applications sent through us (FREE_APPLIES_PER_DAY),
             plus INVITE_BONUS_APPLIES for each invited friend who uploaded a resume
  trial      unlimited for TRIAL_DAYS, started by the student, once, no card; it just expires

Outside India (US, UK/Europe, rest of world):
  free       a lifetime allowance of free Gmail sends (GLOBAL_FREE_APPLIES = 3)
  unlimited  one-time USD Pro pass ($9 / 7 days or $19 / 30 days) until plan_until

Every plan still keeps MAX_AUTO_APPLIES_PER_DAY as a Gmail safety cap so an account
never looks like a spammer.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import inspect as sa_inspect

from sonar.markets import effective_markets
from sonar.models import Profile, User
from sonar.settings import get_settings


def _now() -> datetime:
    return datetime.now(timezone.utc)


def request_country(request) -> str:
    """Two-letter ISO country code from Cloudflare / proxy headers, or '' when absent."""
    if request is None:
        return ""
    headers = getattr(request, "headers", None)
    if not headers:
        return ""
    for name in ("cf-ipcountry", "x-country-code"):
        val = (headers.get(name) or "").strip().upper()
        if len(val) == 2 and val.isalpha() and val not in ("XX", "T1"):
            return val
    return ""


def _loaded_profile(user: User, profile: Optional[Profile]) -> Optional[Profile]:
    if profile is not None:
        return profile
    try:
        state = sa_inspect(user)
        if "profile" not in state.unloaded:
            return user.profile
    except Exception:
        pass
    return None


def is_paid_region(user: User, profile: Optional[Profile] = None) -> bool:
    """True for users outside India (charged in USD after their lifetime free sends).

    Uses User.country (captured from Cloudflare CF-IPCountry) when known. When unknown
    (e.g. local dev or legacy accounts before their next visit), falls back to whether
    the profile targets any non-India market; accounts with no markets default to India.
    """
    code = (getattr(user, "country", "") or "").strip().upper()
    if code:
        return code != "IN"
    p = _loaded_profile(user, profile)
    if p is not None:
        markets = effective_markets(p)
        if any(m != "india" for m in markets):
            return True
    return False


def is_india(user: User, profile: Optional[Profile] = None) -> bool:
    return not is_paid_region(user, profile)


def effective_plan(user: User, profile: Optional[Profile] = None) -> str:
    if user.plan == "unlimited" and user.plan_until and user.plan_until > _now():
        return "unlimited"
    if user.plan == "trial" and user.plan_until and user.plan_until > _now() and is_india(user, profile):
        return "trial"
    return "free"


def lifetime_limit(user: User, profile: Optional[Profile] = None) -> Optional[int]:
    """Lifetime free Gmail send limit for non-India free users, or None when daily limits apply."""
    if is_paid_region(user, profile) and effective_plan(user, profile) == "free":
        return get_settings().global_free_applies
    return None


def daily_limit(user: User, profile: Optional[Profile] = None) -> int:
    s = get_settings()
    if effective_plan(user, profile) != "free":
        return s.max_auto_applies_per_day
    if is_paid_region(user, profile):
        return s.global_free_applies
    return min(s.free_applies_per_day + (user.bonus_applies or 0), s.max_auto_applies_per_day)


def start_trial(user: User, profile: Optional[Profile] = None) -> str:
    if is_paid_region(user, profile):
        from sonar import payments

        return (
            f"Your account includes {get_settings().global_free_applies} free Gmail sends. "
            f"Get a Pro pass ({payments.price_label('pro_week')} for 7 days or "
            f"{payments.price_label('pro_month')} for 30 days) for unlimited sends."
        )
    if effective_plan(user, profile) != "free":
        return f"You're already on unlimited until {user.plan_until:%d %b}."
    if user.trial_used:
        return "You've already used your free trial."
    days = get_settings().trial_days
    user.plan = "trial"
    user.plan_until = _now() + timedelta(days=days)
    user.trial_used = True
    return f"Unlimited applications are on for {days} days, until {user.plan_until:%d %b}. No card, and it just ends."


def describe(user: User, profile: Optional[Profile] = None, *, sent_total: Optional[int] = None) -> str:
    plan = effective_plan(user, profile)
    if plan == "unlimited":
        return f"Pro until {user.plan_until:%d %b}"
    if plan == "trial":
        return f"Trial until {user.plan_until:%d %b}"
    cap = lifetime_limit(user, profile)
    if cap is not None:
        if sent_total is not None:
            return f"Free: {min(sent_total, cap)} of {cap} free Gmail sends used"
        return f"Free: {cap} Gmail sends total"
    return f"Free in India: {daily_limit(user, profile)} applications a day"
