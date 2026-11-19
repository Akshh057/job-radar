"""Invite a friend.

Every student gets a share link (/i/<code>). A friend who signs up through it is linked to
the inviter, and when that friend uploads a resume the inviter earns INVITE_BONUS_APPLIES
extra free applications a day, once per friend. The plan's safety cap still applies.
"""

from __future__ import annotations

import secrets
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonar.models import User
from sonar.settings import get_settings


def code_for(s: Session, user: User) -> str:
    """The student's invite code, created the first time it's needed."""
    if not user.invite_code:
        while True:
            code = secrets.token_urlsafe(6).replace("-", "x").replace("_", "y")
            if not s.scalar(select(func.count()).select_from(User).where(User.invite_code == code)):
                break
        user.invite_code = code
        s.flush()
    return user.invite_code


def inviter_for(s: Session, code: Optional[str]) -> Optional[User]:
    if not code:
        return None
    return s.scalars(select(User).where(User.invite_code == code)).first()


def link_new_user(s: Session, user: User, code: Optional[str]) -> None:
    """Call once, right after a new account is created from a session that came through /i/<code>."""
    inviter = inviter_for(s, code)
    if inviter and inviter.id != user.id and user.invited_by_id is None:
        user.invited_by_id = inviter.id


def reward_inviter(s: Session, user: User) -> Optional[User]:
    """The friend uploaded a resume: credit their inviter, once. Returns the inviter if credited."""
    if not user.invited_by_id or user.invite_rewarded:
        return None
    inviter = s.get(User, user.invited_by_id)
    user.invite_rewarded = True
    if not inviter:
        return None
    inviter.bonus_applies = (inviter.bonus_applies or 0) + get_settings().invite_bonus_applies
    return inviter


def stats(s: Session, user: User) -> dict:
    joined = s.scalar(select(func.count()).select_from(User).where(User.invited_by_id == user.id)) or 0
    counted = s.scalar(select(func.count()).select_from(User).where(
        User.invited_by_id == user.id, User.invite_rewarded.is_(True))) or 0
    return {"joined": joined, "counted": counted, "bonus": user.bonus_applies or 0}
