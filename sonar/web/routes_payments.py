"""Checkout pages and the Dodo Payments webhook (see sonar.payments)."""

from __future__ import annotations

import json
import logging
import re

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from sonar import payments
from sonar.db import get_db
from sonar.models import Job, User
from sonar.settings import get_settings
from sonar.web.deps import current_user, flash, render, require_user, templates
from sonar.services import job_alerts, mailer
from sonar.web.ratelimit import public_form_limit

router = APIRouter()
log = logging.getLogger("sonar.web.payments")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
templates.env.globals.update(pay_enabled=payments.enabled, pay_price=payments.price,
                             pay_quick=payments.quick_offer, pay_once=payments.once_offer, pay_currency=payments.preferred_currency,
                             email_login_on=mailer.enabled)


def _return_url() -> str:
    return f"{get_settings().base_url}/payments/return"


def _safe_next(path: str) -> str:
    return path if path and path.startswith("/") and not path.startswith("//") else ""


@router.post("/app/upgrade")
def upgrade(request: Request, plan: str = Form(...), next: str = Form(""),
            user: User = Depends(require_user), s: Session = Depends(get_db)):
    if plan not in payments.FOR_SEEKERS or not payments.enabled(plan):
        raise HTTPException(404)
    if plan in payments.STARTER and user and user.starter_at:
        flash(request, "You already have Starter. It never ends, so there's nothing more to pay.")
        return RedirectResponse("/app/settings#plan", 303)
    if _safe_next(next):
        request.session["upgrade_next"] = next
    try:
        url = payments.start_checkout(s, plan, return_url=_return_url(), user=user)
    except payments.DodoError:
        log.exception("checkout failed")
        flash(request, "Checkout couldn't start just now. Please try again in a minute.")
        return RedirectResponse("/app/settings", 303)
    return RedirectResponse(url, 303)


@router.post("/pay/guest", dependencies=[Depends(public_form_limit)])
def pay_guest(request: Request, plan: str = Form(...), job_id: str = Form(""), s: Session = Depends(get_db),
              user=Depends(current_user)):
    """Pay at a job's contact lock before having an account. Dodo asks for the email; the Pro
    waits for whoever signs in with it. Paying never signs anyone in."""
    if plan not in payments.FOR_SEEKERS or not payments.enabled(plan):
        raise HTTPException(404)
    if plan in payments.STARTER and user and user.starter_at:
        flash(request, "You already have Starter. It never ends, so there's nothing more to pay.")
        return RedirectResponse("/app/settings#plan", 303)
    job = s.get(Job, job_id) if job_id else None
    back = f"/jobs/{job.id}" if job else "/jobs"
    request.session["upgrade_next"] = back
    try:
        url = payments.start_checkout(s, plan, return_url=_return_url(), user=user, job=job)
    except payments.DodoError:
        log.exception("guest checkout failed")
        flash(request, "Checkout couldn't start just now. Please try again in a minute.")
        return RedirectResponse(back, 303)
    return RedirectResponse(url, 303)


@router.get("/pay/again", dependencies=[Depends(public_form_limit)])
def pay_again(request: Request, t: str = "", s: Session = Depends(get_db)):
    """The link in the 'checkout still open' email: a fresh checkout for that person, no sign-in needed."""
    got = mailer.read_pay_token(t)
    user = s.get(User, got[0]) if got else None
    if not got or not user or not payments.enabled(got[1]):
        flash(request, "That link has expired. You can upgrade from Settings.")
        return RedirectResponse("/app/settings#plan", 303)
    if got[1] in payments.STARTER and user.starter_at:
        flash(request, "You already have Starter, so there's nothing more to pay.")
        return RedirectResponse("/app/settings#plan", 303)
    request.session["upgrade_next"] = "/app"
    try:
        url = payments.start_checkout(s, got[1], return_url=_return_url(), user=user)
    except payments.DodoError:
        log.exception("checkout from reminder failed")
        flash(request, "Checkout couldn't start just now. Please try again in a minute.")
        return RedirectResponse("/app/settings#plan", 303)
    return RedirectResponse(url, 303)


@router.get("/email/unsubscribe")
def unsubscribe_page(request: Request, t: str = ""):
    ok = mailer.read_unsubscribe_token(t) is not None
    return render(request, "unsubscribe.html", {"valid": ok, "token": t, "done": False})


@router.post("/email/unsubscribe", dependencies=[Depends(public_form_limit)])
def unsubscribe(request: Request, t: str = Form(""), s: Session = Depends(get_db)):
    """The page's button, and mail apps' one-click unsubscribe (token in the query string)."""
    uid = mailer.read_unsubscribe_token(t or request.query_params.get("t", ""))
    user = s.get(User, uid) if uid is not None else None
    if user:
        user.email_opt_out = True
        job_alerts.stop(s, (user.email or "").strip().lower())  # the page says we won't email again
    return render(request, "unsubscribe.html", {"valid": bool(user), "token": "", "done": bool(user)})


@router.get("/boost/{job_id}")
def boost_page(request: Request, job_id: str, s: Session = Depends(get_db), user=Depends(current_user)):
    job = s.get(Job, job_id)
    if not job:
        raise HTTPException(404)
    return render(request, "boost.html", {"user": user, "job": job, "price": payments.rupees("boost"),
                                          "enabled": payments.enabled("boost")})


@router.post("/boost/{job_id}", dependencies=[Depends(public_form_limit)])
def boost_checkout(request: Request, job_id: str, email: str = Form(""), s: Session = Depends(get_db),
                   user=Depends(current_user)):
    job = s.get(Job, job_id)
    if not job or not payments.enabled("boost"):
        raise HTTPException(404)
    email = email.strip()
    if not EMAIL.match(email):
        flash(request, "Enter the email address we should send the receipt to.")
        return RedirectResponse(f"/boost/{job.id}", 303)
    try:
        url = payments.start_checkout(s, "boost", return_url=_return_url(), user=user, job=job, email=email)
    except payments.DodoError:
        log.exception("checkout failed")
        flash(request, "Checkout couldn't start just now. Please try again in a minute.")
        return RedirectResponse(f"/boost/{job.id}", 303)
    return RedirectResponse(url, 303)


@router.get("/payments/return")
def payment_return(request: Request, payment_id: str = "", status: str = "", s: Session = Depends(get_db)):
    """Dodo sends the buyer here with ?payment_id=...&status=... We never trust the query
    string: the payment is fetched from Dodo and checked before anything is granted."""
    pay, reason = None, "no payment id"
    if payment_id:
        try:
            pay, reason = payments.confirm(s, payments.fetch_payment(payment_id))
        except payments.DodoError as e:
            reason = str(e)
    if pay and not reason:
        if pay.kind == "boost":
            flash(request, "Payment received. Your job is pinned at the top of HiringSonar for 30 days. "
                           "The receipt is on its way to your email.")
            return RedirectResponse(f"/jobs/{pay.job_id}" if pay.job_id else "/jobs", 303)
        request.session["ph_event"] = {"name": "payment_completed",
                                       "props": {"plan": pay.kind, "currency": pay.currency}}
        dest = _safe_next(request.session.pop("upgrade_next", "")) or "/app/settings"
        if pay.user_id and request.session.get("uid") == pay.user_id:
            flash(request, "Payment received. Starter is yours for good." if pay.kind in payments.STARTER else
                  f"Payment received. Pro is on until {s.get(User, pay.user_id).plan_until:%d %b}.")
            return RedirectResponse(dest, 303)
        # Paid without being signed in (or as someone else): sign in with the paid email to use it.
        request.session["guest_paid_email"] = pay.email  # the sign-in page says it was paid and prefills it
        return RedirectResponse(f"/login?next={dest}&ref=guest-paid", 303)
    log.info("payment return %s not granted: %s", payment_id, reason)
    flash(request, "The payment didn't go through, so nothing was charged. You can try again."
          if status in ("failed", "cancelled") else
          "We couldn't confirm the payment yet. If money left your account, it will show up here within a few "
          f"minutes; otherwise write to {get_settings().support_email}.")
    return RedirectResponse("/app/settings" if request.session.get("uid") else "/", 303)


@router.post("/webhooks/dodo")
async def dodo_webhook(request: Request, s: Session = Depends(get_db)):
    body = await request.body()
    h = request.headers
    if not payments.verify_webhook(body, h.get("webhook-id", ""), h.get("webhook-timestamp", ""),
                                   h.get("webhook-signature", "")):
        raise HTTPException(401)
    try:
        event = json.loads(body)
    except ValueError:
        raise HTTPException(400)
    if event.get("type") == "payment.succeeded":
        pay, reason = payments.confirm(s, event.get("data") or {})
        if reason:
            log.warning("dodo webhook not granted: %s", reason)
    return {"ok": True}
