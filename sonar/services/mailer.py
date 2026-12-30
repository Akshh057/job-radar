"""Emails from HiringSonar itself (not from a student's Gmail), sent through Resend.

Off until RESEND_API_KEY and EMAIL_FROM are set. Used for sign-in codes (sonar.services.email_login),
job alerts (sonar.services.job_alerts) and a single "your checkout is still open" note to someone
who started paying and didn't finish.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonar import payments
from sonar.models import User
from sonar.security import sign, unsign
from sonar.services.contact import is_pro
from sonar.settings import get_settings

log = logging.getLogger("sonar.mailer")
RESEND_URL = "https://api.resend.com/emails"
REMIND_AFTER = timedelta(hours=1)   # give them time to finish on their own first
REMIND_WITHIN = timedelta(hours=48)  # older than this, the moment has passed
PAY_LINK_AGE = 7 * 86400


class MailError(Exception):
    pass


def enabled() -> bool:
    st = get_settings()
    return bool(st.resend_api_key and st.email_from)


def send(to: str, subject: str, text: str, *, unsubscribe_url: str = "", html: str = "") -> str:
    """Send one email (plain text, plus HTML when given). Returns Resend's id."""
    st = get_settings()
    if not enabled():
        raise MailError("email not configured")
    body: dict = {"from": st.email_from, "to": [to], "subject": subject, "text": text}
    if html:
        body["html"] = html
    if st.support_email and not st.support_email.endswith("@example.com"):
        body["reply_to"] = st.support_email
    if unsubscribe_url:
        body["headers"] = {"List-Unsubscribe": f"<{unsubscribe_url}>",
                           "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"}
    try:
        r = httpx.post(RESEND_URL, json=body, timeout=20,
                       headers={"Authorization": f"Bearer {st.resend_api_key}"})
    except httpx.HTTPError as e:
        raise MailError(f"resend unreachable: {type(e).__name__}") from e
    if r.status_code >= 300:
        raise MailError(f"resend {r.status_code}: {r.text[:200]}")
    return (r.json() or {}).get("id", "")


def pay_token(user_id: int, kind: str) -> str:
    return sign("pay-again", {"u": user_id, "k": kind})


def read_pay_token(token: str) -> Optional[tuple[int, str]]:
    d = unsign("pay-again", token or "", PAY_LINK_AGE)
    if not isinstance(d, dict) or d.get("k") not in payments.FOR_SEEKERS:
        return None
    return int(d["u"]), d["k"]


def unsubscribe_token(user_id: int) -> str:
    return sign("unsubscribe", user_id)


def read_unsubscribe_token(token: str) -> Optional[int]:
    d = unsign("unsubscribe", token or "", 365 * 86400)
    return int(d) if isinstance(d, int) else None


def _reminder_text(user: User, kind: str, base: str) -> tuple[str, str]:
    prod = payments.PRODUCTS[kind]
    first = (user.name or "").split(" ")[0].strip() or "there"
    pay_url = f"{base}/pay/again?t={pay_token(user.id, kind)}"
    unsub = f"{base}/email/unsubscribe?t={unsubscribe_token(user.id)}"
    cfg = get_settings()
    what = (
        f"You started HiringSonar Starter ({payments.price(kind)}, paid once) but the payment didn't finish.\n\n"
        f"Starter opens {cfg.starter_contacts} more hidden job contacts and {cfg.starter_apply_links_per_week} apply links "
        "every week, and it never ends.\n\n"
    ) if kind in payments.STARTER else (
        f"You started HiringSonar Pro ({payments.price(kind)} for {prod.days} days) but the payment didn't finish.\n\n"
        "Pro shows the poster's name and email on every hidden job, so you can write to the person hiring "
        "instead of joining a pile of portal applications. It also sends new matches the minute they're posted.\n\n"
    )
    text = (
        f"Hi {first},\n\n"
        f"{what}"
        f"Pick up where you left off (UPI or card, one payment, never renews):\n{pay_url}\n\n"
        "If the payment failed or something looked off, just reply to this email and I'll sort it out.\n\n"
        "HiringSonar\n\n"
        f"You got this one email because you started a checkout. No more like it: {unsub}\n"
    )
    return text, unsub


def remind_abandoned_checkouts(s: Session, now: Optional[datetime] = None) -> int:
    """One email per person, ever-ish: a Pro checkout started 1-48h ago that never got paid."""
    if not enabled():
        return 0
    now = now or datetime.now(timezone.utc)
    P = payments.Payment
    rows = s.scalars(select(P).where(
        P.status == "created", P.user_id.is_not(None), P.reminded_at.is_(None),
        P.kind.in_(payments.FOR_SEEKERS),
        P.created_at <= now - REMIND_AFTER, P.created_at >= now - REMIND_WITHIN,
    ).order_by(P.created_at.desc())).all()
    base = get_settings().base_url.rstrip("/")
    sent, seen = 0, set()
    for pay in rows:
        if pay.user_id in seen:
            pay.reminded_at = now  # older tries of the same person: covered by the newest one
            continue
        seen.add(pay.user_id)
        user = s.get(User, pay.user_id)
        others = s.scalars(select(P).where(P.user_id == pay.user_id, P.id != pay.id)).all()
        if (not user or not user.email or user.email_opt_out or is_pro(user)
                or (pay.kind in payments.STARTER and user.starter_at)
                or any(o.status == "paid" or o.reminded_at for o in others)):
            pay.reminded_at = now  # paid since, opted out, or already reminded once: never email
            continue
        text, unsub = _reminder_text(user, pay.kind, base)
        try:
            send(user.email, f"Your HiringSonar {'Starter' if pay.kind in payments.STARTER else 'Pro'} checkout is still open", text, unsubscribe_url=unsub)
        except MailError as e:
            log.warning("checkout reminder for payment %s failed: %s", pay.id, e)
            continue  # try again next run, until the 48h window closes
        pay.reminded_at = now
        sent += 1
        s.flush()
    return sent
