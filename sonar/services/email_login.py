"""Sign in with a 6-digit code sent by email: the way in when Google sign-in fails or isn't wanted."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from sonar.models import LoginCode
from sonar.services import mailer
from sonar.settings import get_settings

EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[A-Za-z]{2,}$")
CODE_LIFE = timedelta(minutes=10)
MAX_TRIES = 5
MAX_CODES_PER_WINDOW = 3  # per email, per 10 minutes


class CodeError(Exception):
    pass


def enabled() -> bool:
    return mailer.enabled()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(email: str, code: str) -> str:
    key = get_settings().secret_key.encode()
    return hmac.new(key, f"login:{email}:{code}".encode(), hashlib.sha256).hexdigest()


def clean_email(raw: str) -> str:
    email = (raw or "").strip().lower()
    if not EMAIL.match(email) or len(email) > 320:
        raise CodeError("That doesn't look like an email address.")
    return email


def send_code(s: Session, raw_email: str) -> str:
    """Make and email a code. Returns the cleaned email."""
    email = clean_email(raw_email)
    now = _now()
    s.execute(delete(LoginCode).where(LoginCode.expires_at < now - timedelta(days=1)))
    recent = s.scalar(select(func.count()).select_from(LoginCode).where(
        LoginCode.email == email, LoginCode.created_at > now - CODE_LIFE)) or 0
    if recent >= MAX_CODES_PER_WINDOW:
        raise CodeError("We just sent you a few codes. Check your inbox (and spam), or try again in 10 minutes.")
    code = f"{secrets.randbelow(10**6):06d}"
    s.add(LoginCode(email=email, code_hash=_hash(email, code), expires_at=now + CODE_LIFE, created_at=now))
    s.flush()
    text = (f"Your HiringSonar sign-in code is {code}\n\n"
            "Type it on the page you came from. It works for 10 minutes.\n\n"
            "If you didn't ask for this, ignore this email. Nobody can sign in without the code.\n")
    try:
        mailer.send(email, f"{code} is your HiringSonar code", text)
    except mailer.MailError as e:
        raise CodeError("We couldn't send the email just now. Try again, or continue with Google.") from e
    return email


def check_code(s: Session, email: str, raw_code: str) -> bool:
    """True once, for the right code. Wrong tries count against every live code for that email."""
    code = re.sub(r"\D", "", raw_code or "")
    rows = s.scalars(select(LoginCode).where(LoginCode.email == email, LoginCode.expires_at > _now())
                     .with_for_update()).all()
    if not rows or len(code) != 6:
        for r in rows:
            r.attempts += 1
        return False
    want = _hash(email, code)
    for r in rows:
        if r.attempts < MAX_TRIES and hmac.compare_digest(r.code_hash, want):
            s.execute(delete(LoginCode).where(LoginCode.email == email))
            return True
    for r in rows:
        r.attempts += 1
    return False
