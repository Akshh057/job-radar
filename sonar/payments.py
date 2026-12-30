"""Payments through Dodo Payments (merchant of record: it collects GST/VAT and pays out).

Everything is a one-time payment that never renews:
  pro_week_usd / pro_month_usd / pro_year_usd  Pro for 7 / 30 / 365 days, priced in US dollars (everyone outside India)
  pro_week / pro_month          Pro for 7 / 30 days, priced in rupees (India)
  starter / starter_usd         paid once, never ends: more contacts and apply links than Free (User.starter_at)
  boost                         a hirer pins one job for 30 days
Pro means instant alerts (free users get one daily digest) and unlimited tailored applications.
A product shows up only once its Dodo product id is set, so leaving the ids empty keeps it hidden.

Flow: we store a `payments` row (status "created"), open a Dodo checkout whose metadata
carries that row's id, and grant the purchase in `confirm()` once Dodo says the payment
succeeded. `confirm()` runs from the signed webhook and from the return page (after we
fetch the payment from Dodo ourselves); either may come first, and granting twice is a
no-op because the row remembers the Dodo payment id.

No SDK: three REST calls and the Standard Webhooks signature check.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx
from sqlalchemy import BigInteger, DateTime, ForeignKey, Integer, String, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from sonar.db import Base
from sonar.models import Job, User
from sonar.settings import get_settings

log = logging.getLogger("sonar.payments")
TS = DateTime(timezone=True)


@dataclass(frozen=True)
class Product:
    key: str
    name: str
    description: str
    amount: int  # smallest unit of `currency` (paise, cents), tax inclusive
    days: int
    currency: str = "INR"

    @property
    def price_paise(self) -> int:  # older name, kept for callers that still use it
        return self.amount


# Shown on Dodo's payment page: say what they tapped to get.
_PRO = ("See who posted each hidden job and how to reach them, open every apply link, and get new "
        "matches the minute they're posted, for {n}. One payment, never renews.")

_STARTER = ("25 more hidden job contacts and 25 apply links every week, on your account for good. "
            "Pay once: no subscription and no end date.")

PRODUCTS: dict[str, Product] = {
    "pro_week_usd": Product("pro_week_usd", "HiringSonar Pro, 7 days", _PRO.format(n="7 days"), 500, 7, "USD"),
    "pro_month_usd": Product("pro_month_usd", "HiringSonar Pro, 30 days", _PRO.format(n="30 days"), 1000, 30, "USD"),
    "pro_year_usd": Product("pro_year_usd", "HiringSonar Pro, 1 year", _PRO.format(n="a year"), 9900, 365, "USD"),
    "pro_week": Product("pro_week", "HiringSonar Pro, 7 days", _PRO.format(n="7 days"), 9900, 7),
    "pro_month": Product("pro_month", "HiringSonar Pro, 30 days", _PRO.format(n="30 days"), 29900, 30),
    "starter": Product("starter", "HiringSonar Starter, pay once", _STARTER, 39900, 0),
    "starter_usd": Product("starter_usd", "HiringSonar Starter, pay once", _STARTER, 400, 0, "USD"),
    "boost": Product("boost", "HiringSonar job boost, 30 days",
                     "Your job pinned at the top of HiringSonar and sent to matching job seekers for 30 days.",
                     249900, 30),
}
PRO_USD = ("pro_week_usd", "pro_month_usd", "pro_year_usd")
PRO_INR = ("pro_week", "pro_month")
STARTER = ("starter", "starter_usd")
FOR_SEEKERS = PRO_USD + PRO_INR + STARTER  # everything a job seeker can buy


def product_id(key: str) -> str:
    s = get_settings()
    return {"pro_week": s.dodo_product_pro_week, "pro_month": s.dodo_product_pro_month,
            "pro_week_usd": s.dodo_product_pro_week_usd, "pro_month_usd": s.dodo_product_pro_month_usd, "pro_year_usd": s.dodo_product_pro_year_usd,
            "starter": s.dodo_product_starter, "starter_usd": s.dodo_product_starter_usd,
            "boost": s.dodo_product_boost}.get(key, "")


def enabled(key: str) -> bool:
    return bool(get_settings().dodo_api_key and product_id(key))


def price(key: str) -> str:
    prod = PRODUCTS[key]
    whole, cents = divmod(prod.amount, 100)
    sign = "$" if prod.currency == "USD" else "₹"
    return f"{sign}{whole:,}" + (f".{cents:02d}" if cents else "")


rupees = price  # older name


def preferred_currency(request: Any, markets: Optional[list[str]] = None) -> str:
    """INR for India, USD elsewhere: ?currency= first, then Cloudflare's country, then the first market."""
    explicit = (request.query_params.get("currency") or "").strip().upper()
    if explicit in ("INR", "USD"):
        return explicit
    country = (request.headers.get("cf-ipcountry") or "").strip().upper()
    if country == "IN":
        return "INR"
    if country and country != "XX":
        return "USD"
    return "INR" if (markets or ["india"])[0] == "india" else "USD"


# The one plan offered right at the paywall: the cheapest way in, in the buyer's currency.
QUICK_PLAN = {"INR": "pro_week", "USD": "pro_month_usd"}


def quick_offer(request: Any) -> Optional[dict]:
    """The plan for a one-tap 'pay now' button, or None when checkout isn't set up for it."""
    cur = preferred_currency(request)
    key = QUICK_PLAN[cur]
    if not enabled(key):
        other = QUICK_PLAN["USD" if cur == "INR" else "INR"]
        if not enabled(other):
            return None
        key = other
    prod = PRODUCTS[key]
    offer = {"plan": key, "price": price(key), "days": prod.days, "period": f"{prod.days} days",
             "when": f"for {prod.days} days", "week": None}
    if key == "pro_month_usd" and enabled("pro_week_usd"):  # a smaller first step beside the month
        offer["week"] = {"plan": "pro_week_usd", "price": price("pro_week_usd")}
    return offer


def once_offer(request: Any, user: Any = None) -> Optional[dict]:
    """Starter in the buyer's currency, or None when it isn't for sale to them: not set up, already theirs, or on Pro."""
    from sonar.services import plans

    if isinstance(user, User) and (user.starter_at or user.role != "student" or plans.effective_plan(user) != "free"):
        return None
    key = "starter" if preferred_currency(request) == "INR" else "starter_usd"
    return {"plan": key, "price": price(key), "when": "once"} if enabled(key) else None


class Payment(Base):
    __tablename__ = "payments"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))  # a PRODUCTS key
    user_id: Mapped[Optional[int]] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="SET NULL"), index=True)
    job_id: Mapped[Optional[str]] = mapped_column(String(32), ForeignKey("jobs.id", ondelete="SET NULL"))
    email: Mapped[str] = mapped_column(String(320), default="")
    amount: Mapped[int] = mapped_column(Integer)  # expected, smallest unit
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    status: Mapped[str] = mapped_column(String(20), default="created")  # created | paid
    checkout_session_id: Mapped[str] = mapped_column(String(100), default="")
    dodo_payment_id: Mapped[Optional[str]] = mapped_column(String(100), unique=True)
    amount_paid: Mapped[Optional[int]] = mapped_column(Integer)
    active_until: Mapped[Optional[datetime]] = mapped_column(TS)  # boosts: when the pin ends
    created_at: Mapped[datetime] = mapped_column(TS, server_default=func.now())
    paid_at: Mapped[Optional[datetime]] = mapped_column(TS)
    reminded_at: Mapped[Optional[datetime]] = mapped_column(TS)  # one "checkout still open" email


class DodoError(Exception):
    pass


def _base() -> str:
    live = get_settings().dodo_environment == "live_mode"
    return "https://live.dodopayments.com" if live else "https://test.dodopayments.com"


def _dodo(method: str, path: str, body: Optional[dict] = None, empty_ok: bool = False) -> Any:
    key = get_settings().dodo_api_key
    if not key:
        raise DodoError("DODO_API_KEY is not set")
    r = httpx.request(method, _base() + path, json=body, timeout=20,
                      headers={"Authorization": f"Bearer {key}"})
    if r.status_code >= 400:
        raise DodoError(f"Dodo {method} {path} -> {r.status_code}: {r.text[:300]}")
    return {} if empty_ok and not r.content else r.json()


def start_checkout(s: Session, kind: str, *, return_url: str, user: Optional[User] = None,
                   job: Optional[Job] = None, email: str = "") -> str:
    """Create the payment row and a Dodo checkout; returns the URL to send the buyer to."""
    prod = PRODUCTS[kind]
    pid = product_id(kind)
    if not pid:
        raise DodoError(f"No Dodo product id for {kind}")
    pay = Payment(kind=kind, user_id=user.id if user else None, job_id=job.id if job else None,
                  email=(email or (user.email if user else "") or "")[:320], amount=prod.amount,
                  currency=prod.currency)
    s.add(pay)
    s.flush()
    customer = {"email": pay.email, "name": (user.name if user and user.name else pay.email)} if pay.email else None
    sess = _dodo("POST", "/checkouts", {
        "product_cart": [{"product_id": pid, "quantity": 1}],
        "customer": customer,
        "billing_currency": prod.currency,
        "billing_address": {"country": "IN" if prod.currency == "INR" else "US"},
        "feature_flags": {"allow_currency_selection": False, "allow_discount_code": True,
                          "allow_customer_editing_country": True},
        "metadata": {"payment_ref": str(pay.id), "kind": kind},
        "return_url": return_url,
    })
    url = sess.get("checkout_url")
    if not url:
        raise DodoError("Dodo returned no checkout URL")
    pay.checkout_session_id = sess.get("session_id", "")[:100]
    return url


def fetch_payment(payment_id: str) -> dict:
    if not re.fullmatch(r"pay_[A-Za-z0-9]+", payment_id or ""):
        raise DodoError("Not a Dodo payment id")
    return _dodo("GET", f"/payments/{payment_id}")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def confirm(s: Session, p: dict) -> tuple[Optional[Payment], str]:
    """Grant what a succeeded Dodo payment paid for. Returns (row, "" or the reason it didn't)."""
    if p.get("status") != "succeeded":
        return None, f"status {p.get('status')}"
    ref = str((p.get("metadata") or {}).get("payment_ref", ""))
    if not ref.isdigit():
        return None, "no payment_ref in metadata"
    pay = s.scalar(select(Payment).where(Payment.id == int(ref)).with_for_update())
    if not pay:
        return None, "payment row not found"
    pid = p.get("payment_id", "")
    if pay.dodo_payment_id:  # already granted (a webhook retry, or the return page after the webhook)
        return pay, "" if pay.dodo_payment_id == pid else "row already paid by another payment"
    if pay.checkout_session_id and p.get("checkout_session_id") and p["checkout_session_id"] != pay.checkout_session_id:
        return None, "checkout session mismatch"
    if p.get("currency") != pay.currency:
        return None, f"currency {p.get('currency')}"
    # A checkout opened before a price cut may be charged at the new, lower price: that is still paid in full.
    due = min(pay.amount, PRODUCTS[pay.kind].amount)
    if int(p.get("total_amount") or 0) < due:
        return None, f"paid {p.get('total_amount')} < price {due}"

    pay.status, pay.dodo_payment_id, pay.amount_paid, pay.paid_at = "paid", pid, int(p["total_amount"]), _now()
    prod = PRODUCTS[pay.kind]
    if pay.kind in FOR_SEEKERS and not pay.user_id:
        # Paid before signing up: the plan waits for whoever signs in with the email Dodo took.
        # Paying never signs anyone in; signing in (Google, or a code sent to that email) claims it.
        paid_email = str(((p.get("customer") or {}).get("email")) or "").strip().lower()
        if paid_email and not pay.email:
            pay.email = paid_email[:320]
        owner = s.scalar(select(User).where(func.lower(User.email) == pay.email.lower())) if pay.email else None
        if owner:
            pay.user_id = owner.id
    if pay.kind in FOR_SEEKERS and pay.user_id:
        user = s.get(User, pay.user_id)
        if user and pay.kind in STARTER:
            _grant_starter(user)
        elif user:
            _grant_pro(s, user, prod.days)
    elif pay.kind == "boost" and pay.job_id:
        job = s.get(Job, pay.job_id)
        if job:
            job.is_featured = True
            pay.active_until = _now() + timedelta(days=prod.days)
            from sonar.web import pagecache

            pagecache.drop(f"/jobs/{job.id}")
    log.info("payment %s (%s) granted", pay.id, pay.kind)
    return pay, ""


def _grant_pro(s: Session, user: User, days: int) -> None:
    start = user.plan_until if user.plan in ("trial", "unlimited") and user.plan_until and user.plan_until > _now() else _now()
    user.plan, user.plan_until = "unlimited", start + timedelta(days=days)
    from sonar.queue import enqueue

    enqueue(s, "notify_matches", {"user_id": user.id}, dedupe_key=f"notify_matches:{user.id}")


def _grant_starter(user: User) -> None:
    if user.starter_at:
        log.warning("user %s paid for Starter twice: refund one", user.id)
    user.starter_at = user.starter_at or _now()


def claim_guest_pro(s: Session, user: User) -> int:
    """Give a signed-in person the Pro or Starter they paid for before they had an account. Returns Pro days added."""
    if not user.email:
        return 0
    rows = s.scalars(select(Payment).where(
        Payment.status == "paid", Payment.user_id.is_(None), Payment.kind.in_(FOR_SEEKERS),
        func.lower(Payment.email) == user.email.lower()).with_for_update()).all()
    days = 0
    for pay in rows:
        pay.user_id = user.id
        if pay.kind in STARTER:
            _grant_starter(user)
        days += PRODUCTS[pay.kind].days
    if days:
        _grant_pro(s, user, days)  # the days start at sign-in, not at payment
    if rows:
        log.info("user %s claimed %s guest payment(s)", user.id, len(rows))
    return days


def expire_boosts(s: Session) -> int:
    """Unpin jobs whose paid boost has ended (and that no newer boost still covers)."""
    ended = s.scalars(select(Payment).where(Payment.kind == "boost", Payment.status == "paid",
                                            Payment.active_until < _now())).all()
    n = 0
    for pay in ended:
        live = s.scalar(select(func.count()).select_from(Payment).where(
            Payment.job_id == pay.job_id, Payment.kind == "boost", Payment.status == "paid",
            Payment.active_until >= _now()))
        job = s.get(Job, pay.job_id) if pay.job_id else None
        if job and job.is_featured and not live:
            job.is_featured = False
            n += 1
            from sonar.web import pagecache

            pagecache.drop(f"/jobs/{job.id}")
        pay.status = "ended"
    return n


# ---- webhook signature (Standard Webhooks: HMAC-SHA256 over "id.timestamp.body")

TOLERANCE_SECONDS = 300


def verify_webhook(body: bytes, wid: str, ts: str, sig_header: str, secret: Optional[str] = None,
                   now: Optional[float] = None) -> bool:
    secret = secret if secret is not None else get_settings().dodo_webhook_key
    if not (secret and wid and ts and sig_header):
        return False
    try:
        if abs((now or time.time()) - int(ts)) > TOLERANCE_SECONDS:
            return False
        key = base64.b64decode(secret.split("_", 1)[1] if secret.startswith("whsec_") else secret)
    except (ValueError, TypeError):
        return False
    want = base64.b64encode(hmac.new(key, f"{wid}.{ts}.".encode() + body, hashlib.sha256).digest()).decode()
    for part in sig_header.split():
        version, _, got = part.partition(",")
        if version == "v1" and hmac.compare_digest(got, want):
            return True
    return False


# ---- one-time setup: create the products in Dodo and print their ids

def create_products() -> list[str]:
    """Create any missing product (matched by metadata), bring old prices and descriptions up to date in Dodo, and
    return the .env lines to set."""
    existing = _dodo("GET", "/products?page_size=100").get("items", [])
    lines = []
    for key, prod in PRODUCTS.items():
        found = next((p for p in existing if (p.get("metadata") or {}).get("hiringsonar") == key), None)
        price = {"type": "one_time_price", "currency": prod.currency, "price": prod.amount, "discount": 0,
                 "purchasing_power_parity": False, "tax_inclusive": True}
        if not found:
            found = _dodo("POST", "/products", {
                "name": prod.name, "description": prod.description, "tax_category": "digital_products",
                "metadata": {"hiringsonar": key}, "price": price,
            })
        else:
            now = _dodo("GET", f"/products/{found['product_id']}")
            was = (now.get("price") or {}).get("price")
            change: dict = {}
            if was != prod.amount:
                change["price"] = price
                print(f"# {key}: price changed from {was} to {prod.amount}")
            if (now.get("description") or "") != prod.description:
                change["description"] = prod.description
                print(f"# {key}: description updated")
            if change:
                _dodo("PATCH", f"/products/{found['product_id']}", change, empty_ok=True)
        lines.append(f"DODO_PRODUCT_{key.upper()}={found['product_id']}")
    return lines
