"""Student plans.

free       a daily allowance of applications sent through us (FREE_APPLIES_PER_DAY),
           plus INVITE_BONUS_APPLIES for each invited friend who uploaded a resume
trial      unlimited for TRIAL_DAYS, started by the student, once, no card; it just expires
unlimited  paid later; same as trial until plan_until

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


def daily_limit(user: User) -> int:
    s = get_settings()
    if effective_plan(user) == "free":
        return min(s.free_applies_per_day + (user.bonus_applies or 0), s.max_auto_applies_per_day)
    return s.max_auto_applies_per_day


def start_trial(user: User) -> str:
    if effective_plan(user) != "free":
        return f"You're already on unlimited until {user.plan_until:%d %b}."
    if user.trial_used:
        return "You've already used your free trial."
    days = get_settings().trial_days
    user.plan = "trial"
    user.plan_until = _now() + timedelta(days=days)
    user.trial_used = True
    return f"Unlimited applications are on for {days} days, until {user.plan_until:%d %b}. No card, and it just ends."


def describe(user: User) -> str:
    plan = effective_plan(user)
    if plan == "free":
        return f"Free: {daily_limit(user)} applications a day"
    return f"{plan.title()} until {user.plan_until:%d %b}"
