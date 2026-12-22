"""Asking for a job alert by email, confirming it, and stopping it (see sonar.services.job_alerts)."""

from __future__ import annotations

import logging
import re
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from sonar import payments
from sonar.db import get_db
from sonar.models import AlertSubscription
from sonar.queue import enqueue
from sonar.services import email_login, job_alerts, mailer
from sonar.web.deps import current_user, flash, render, templates
from sonar.web.ratelimit import email_code_limit, public_form_limit

router = APIRouter()
log = logging.getLogger("sonar.web.alerts")


def _offer(path: str) -> Optional[job_alerts.Watch]:
    """For the sign-up box in templates: the list this page can send, or None when email is off."""
    return job_alerts.watch(path) if mailer.enabled() else None


templates.env.globals.update(alerts_on=mailer.enabled, alert_offer=_offer, alert_path_for=job_alerts.for_job)


def _whose(request: Request, s: Session, user, t: str) -> str:
    """The email whose alerts this request may see: from a link in our email, or the signed-in person's own."""
    sub_id = job_alerts.read_manage_token(t)
    if sub_id is not None:
        sub = s.get(AlertSubscription, sub_id)
        if sub:
            return sub.email
    return (user.email or "").strip().lower() if user else ""


def _start_sending(s: Session) -> None:
    """The first email follows within a minute instead of at the next scheduled run."""
    enqueue(s, "job_alerts", {}, dedupe_key="periodic:job_alerts", max_attempts=2)


@router.post("/alerts", dependencies=[Depends(email_code_limit)])
def ask(request: Request, email: str = Form(""), path: str = Form(""), exp: str = Form(""), field: str = Form(""),
        website: str = Form(""), s: Session = Depends(get_db), user=Depends(current_user)):
    w = job_alerts.watch(path, exp=exp, field=field, s=s)
    if not w or not mailer.enabled():
        raise HTTPException(404)
    if website.strip():  # hidden box only a script fills in
        return RedirectResponse(w.path, 303)
    mine = (user.email or "").strip().lower() if user else ""
    try:
        addr = email_login.clean_email(email or mine)
        sub = job_alerts.ask(s, addr, w, verified=bool(mine) and addr == mine,
                             country=(request.headers.get("cf-ipcountry") or "").strip().upper(),
                             ref=request.session.get("ref", ""))
    except (email_login.CodeError, job_alerts.AlertError) as e:
        flash(request, str(e))
        return RedirectResponse(w.path, 303)
    if mine and addr == mine:
        _start_sending(s)
        request.session["ph_event"] = {"name": "alert_confirmed", "props": {"path": sub.keywords}}
        return RedirectResponse("/alerts?new=1", 303)
    request.session["alert_asked"] = {"email": addr, "label": w.label, "path": w.path}
    return RedirectResponse("/alerts/sent", 303)


@router.get("/alerts/sent")
def sent(request: Request, user=Depends(current_user)):
    asked = request.session.get("alert_asked")
    if not asked:
        return RedirectResponse("/alerts", 303)
    return render(request, "alerts.html", {"user": user, "view": "sent", "asked": asked})


@router.get("/alerts/confirm", dependencies=[Depends(public_form_limit)])
def confirm(request: Request, t: str = "", s: Session = Depends(get_db)):
    sub_id = job_alerts.read_confirm_token(t)
    sub = job_alerts.confirm(s, sub_id) if sub_id is not None else None
    if not sub:
        flash(request, "That link has expired. Ask for the alert again and we'll send a new one.")
        return RedirectResponse("/visa-sponsorship-jobs", 303)
    _start_sending(s)
    request.session.pop("alert_asked", None)
    request.session["ph_event"] = {"name": "alert_confirmed", "props": {"path": sub.keywords}}
    return RedirectResponse(f"/alerts?new=1&t={job_alerts.manage_token(sub.id)}", 303)


@router.get("/alerts")
def manage(request: Request, t: str = "", new: str = "", s: Session = Depends(get_db), user=Depends(current_user)):
    email = _whose(request, s, user, t)
    rows = [(job_alerts.manage_token(sub.id), sub, w) for sub, w in job_alerts.live(s, email)] if email else []
    return render(request, "alerts.html", {
        "user": user, "view": "manage", "email": email, "rows": rows, "new": bool(new and rows), "t": t,
        "pro_until": job_alerts.pro_until(s, email) if email else None})


@router.get("/alerts/stop")
def stop_page(request: Request, t: str = "", s: Session = Depends(get_db), user=Depends(current_user)):
    sub_id = job_alerts.read_manage_token(t)
    sub = s.get(AlertSubscription, sub_id) if sub_id is not None else None
    w = job_alerts.watch(sub.keywords, s=s) if sub else None
    return render(request, "alerts.html", {"user": user, "view": "stop", "t": t if sub else "", "stopped": bool(sub and sub.stopped_at),
                                           "label": w.label if w else "this list"})


@router.post("/alerts/stop", dependencies=[Depends(public_form_limit)])
def stop(request: Request, t: str = Form(""), every: str = Form(""), s: Session = Depends(get_db), user=Depends(current_user)):
    """The page's buttons, and mail apps' one-click unsubscribe (token in the address)."""
    sub_id = job_alerts.read_manage_token(t or request.query_params.get("t", ""))
    sub = s.get(AlertSubscription, sub_id) if sub_id is not None else None
    if not sub:
        raise HTTPException(404)
    job_alerts.stop(s, sub.email, None if every else sub.id)
    return render(request, "alerts.html", {"user": user, "view": "stop", "t": "", "stopped": True, "every": bool(every), "label": ""})


@router.post("/alerts/pro", dependencies=[Depends(public_form_limit)])
def pro(request: Request, plan: str = Form(...), t: str = Form(""), s: Session = Depends(get_db), user=Depends(current_user)):
    """Pay for Pro from the alerts page, with the alert's own address already filled in."""
    if plan not in payments.PRO_USD + payments.PRO_INR or not payments.enabled(plan):
        raise HTTPException(404)
    email = _whose(request, s, user, t)
    # Paying for the signed-in account only when it is the same person, so the Pro lands on the alert's address.
    buyer = user if user and (user.email or "").strip().lower() == email else None
    request.session["upgrade_next"] = "/alerts"
    back = "/alerts" + (f"?t={t}" if t and re.fullmatch(r"[\w.-]+", t) else "")
    from sonar.web.routes_payments import _return_url

    try:
        url = payments.start_checkout(s, plan, return_url=_return_url(), user=buyer, email=email)
    except payments.DodoError:
        log.exception("checkout from alerts failed")
        flash(request, "Checkout couldn't start just now. Please try again in a minute.")
        return RedirectResponse(back, 303)
    return RedirectResponse(url, 303)
