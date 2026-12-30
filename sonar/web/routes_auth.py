from __future__ import annotations

import re
import secrets
from typing import Optional

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonar.channels.bot import read_link_token
from sonar.db import get_db
from sonar.models import ChannelLink, Job, Profile, User
from sonar import payments
from sonar.services import applies, email_login, gmail, invites
from sonar.settings import get_settings
from sonar.web.deps import current_user, flash, render, require_user
from sonar.web.ratelimit import email_code_limit, signin_limit

router = APIRouter()


def _safe_next(n: Optional[str]) -> str:
    return n if n and n.startswith("/") and not n.startswith("//") else "/app"


def _safe_role(role: Optional[str]) -> str:
    return role if role in ("student", "company") else "student"


def _link_pending_chat(request: Request, s: Session, user: User, token: Optional[str]) -> None:
    data = read_link_token(token) if token else None
    if not data:
        return
    link = s.scalars(select(ChannelLink).where(
        ChannelLink.channel == data["c"], ChannelLink.external_id == data["x"])).first()
    if link and link.user_id in (None, user.id):
        newly = link.user_id is None
        link.user_id = user.id
        if newly:  # say hello in the chat they came from, so it isn't silent until the first match
            s.flush()
            from sonar.queue import enqueue
            from sonar.services.outbox import notify

            p = s.get(Profile, user.id)
            if p and p.resume_text:
                notify(s, user.id, f"connected:{link.id}", "Connected. I'll message you here when a job fits you.")
                enqueue(s, "notify_matches", {"user_id": user.id}, dedupe_key=f"notify_matches:{user.id}")
            else:
                notify(s, user.id, f"connected:{link.id}",
                       "Connected. One last step on the site: upload your resume and pick what you want. "
                       "Your first matches land here right after.")


@router.get("/login")
def login_page(request: Request, next: str = "/app", role: str = "student", user=Depends(current_user),
               s: Session = Depends(get_db)):
    if user:
        return RedirectResponse(_safe_next(next), 303)
    nxt = _safe_next(next)
    m = re.match(r"^/jobs/([A-Za-z0-9]{6,32})", nxt)
    job = s.get(Job, m.group(1)) if m else None  # signing in to apply: keep the job in view
    return render(request, "login.html", {"next": nxt, "role": _safe_role(role), "job": job,
                                          "to_contact": bool(job and job.is_hidden and nxt.endswith("/contact")),
                                          "paid_email": request.session.get("guest_paid_email", "")})


@router.get("/i/{code}")
def invite_landing(request: Request, code: str, s: Session = Depends(get_db)):
    """A friend's invite link: remember who sent it, then show the homepage."""
    if invites.inviter_for(s, code[:16]):
        request.session["invite"] = code[:16]
        request.session.setdefault("ref", "invite")
    return RedirectResponse("/", 303)


@router.get("/start")
def start_from_chat(request: Request, t: str, user=Depends(current_user), s: Session = Depends(get_db)):
    """Landing for the link the bot sends to new chats."""
    if not read_link_token(t):
        raise HTTPException(400, "This link expired. Message the bot again for a new one.")
    if user:  # already signed in on this browser: link the chat now, no login round trip
        _link_pending_chat(request, s, user, t)
        p = s.get(Profile, user.id)
        flash(request, "Telegram connected. New matches will come to your chat.")
        return RedirectResponse("/app" if p and p.resume_text else "/app/onboarding", 303)
    request.session["chat_link"] = t
    return RedirectResponse("/login?next=/app/onboarding", 303)


@router.get("/auth/google", dependencies=[Depends(signin_limit)])
def google_start(request: Request, next: str = "/app", role: str = "student"):
    st = get_settings()
    clean_role = _safe_role(role)
    if not st.google_enabled:
        return RedirectResponse(f"/auth/dev?next={_safe_next(next)}&role={clean_role}", 303)
    state = secrets.token_urlsafe(24)
    request.session["oauth"] = {"state": state, "next": _safe_next(next), "role": clean_role, "gmail": False}
    return RedirectResponse(gmail.auth_url(state, login_hint=request.session.get("guest_paid_email", "")), 303)


@router.get("/auth/gmail", dependencies=[Depends(signin_limit)])
def gmail_start(request: Request, next: str = "/app/settings", user: User = Depends(require_user)):
    """Second consent: send mail only (gmail.send). We never read the mailbox."""
    if not get_settings().google_enabled:
        flash(request, "Google isn't configured on this server yet (GOOGLE_CLIENT_ID).")
        return RedirectResponse("/app/settings", 303)
    state = secrets.token_urlsafe(24)
    request.session["oauth"] = {"state": state, "next": _safe_next(next), "role": user.role, "gmail": True}
    return RedirectResponse(gmail.auth_url(state, gmail=True, login_hint=user.email or ""), 303)


@router.get("/auth/google/callback", dependencies=[Depends(signin_limit)])
def google_callback(request: Request, code: str = "", state: str = "", error: str = "", s: Session = Depends(get_db)):
    flow = request.session.pop("oauth", None)
    if error or not flow or not secrets.compare_digest(flow["state"], state):
        flash(request, "Google sign-in was cancelled. Try again.")
        return RedirectResponse("/login", 303)
    tok = gmail.exchange_code(code)
    info = gmail.userinfo(tok["access_token"])
    if not info.get("email_verified", True):
        raise HTTPException(400, "Google email not verified")
    user = s.scalars(select(User).where(User.google_sub == info["sub"])).first() \
        or s.scalars(select(User).where(User.email == info["email"].lower())).first()
    cc = (request.headers.get("cf-ipcountry") or "").strip().upper()[:8]
    if not user:
        user = User(email=info["email"].lower(), name=info.get("name", ""), role=_safe_role(flow.get("role")),
                    ref_source=request.session.get("ref", ""), country=cc)
        s.add(user)
        s.flush()
        invites.link_new_user(s, user, request.session.get("invite"))
    elif cc and not user.country:
        user.country = cc
    user.google_sub = info["sub"]
    s.flush()
    if flow.get("gmail") or "gmail.send" in tok.get("scope", ""):
        gmail.store_tokens(s, user.id, tok, info["email"])
        p = s.get(Profile, user.id)
        if p and p.apply_mode == "auto":  # auto-apply was waiting on Gmail: send to the fresh strong matches now
            from datetime import timedelta

            from sonar.services import actions

            actions.schedule_auto_apply(s, user.id, timedelta(0))
    chat_token = request.session.get("chat_link")
    _link_pending_chat(request, s, user, chat_token)
    _after_sign_in(request, s, user)
    if flow.get("gmail"):
        flash(request, f"Gmail connected. Applications will go out from {info['email']}.")
    return RedirectResponse("/company" if user.role == "company" and flow["next"] == "/app" else flow["next"], 303)


def _after_sign_in(request: Request, s: Session, user: User) -> None:
    """Start the signed-in session, and hand over any Pro paid for before signing up."""
    paid_email = request.session.get("guest_paid_email", "")
    had_starter = bool(user.starter_at)
    claimed = payments.claim_guest_pro(s, user)
    applies.clear_session(request.session)
    request.session["uid"] = user.id
    if claimed:
        flash(request, f"Pro is on until {user.plan_until:%d %b}. Thanks for paying.")
    elif user.starter_at and not had_starter:
        flash(request, "Starter is on, and it's yours for good. Thanks for paying.")
    elif paid_email and paid_email.lower() != (user.email or "").lower():
        request.session["guest_paid_email"] = paid_email
        flash(request, f"Your payment is saved for {paid_email}. Sign out and sign in with that email to use it.")


@router.get("/auth/dev")
def dev_login_page(request: Request, next: str = "/app", role: str = "student"):
    if get_settings().is_prod:
        raise HTTPException(404)
    return render(request, "dev_login.html", {"next": _safe_next(next), "role": _safe_role(role)})


@router.post("/auth/dev", dependencies=[Depends(signin_limit)])
def dev_login(request: Request, email: str = Form(...), name: str = Form(""), role: str = Form("student"),
              next: str = Form("/app"), s: Session = Depends(get_db)):
    """Development only: sign in as any email without Google."""
    if get_settings().is_prod:
        raise HTTPException(404)
    email = email.strip().lower()
    user = s.scalars(select(User).where(User.email == email)).first()
    cc = (request.headers.get("cf-ipcountry") or "").strip().upper()[:8]
    if not user:
        user = User(email=email, name=name.strip() or email.split("@")[0].title(),
                    role=role if role in ("student", "company") else "student",
                    ref_source=request.session.get("ref", ""), country=cc)
        s.add(user)
        s.flush()
        invites.link_new_user(s, user, request.session.get("invite"))
    elif cc and not user.country:
        user.country = cc
    _link_pending_chat(request, s, user, request.session.get("chat_link"))
    _after_sign_in(request, s, user)
    dest = _safe_next(next)
    return RedirectResponse("/company" if user.role == "company" and dest == "/app" else dest, 303)


@router.post("/auth/email", dependencies=[Depends(signin_limit), Depends(email_code_limit)])
def email_start(request: Request, email: str = Form(""), next: str = Form("/app"), role: str = Form("student"),
                s: Session = Depends(get_db)):
    """Email a 6-digit code; the code page keeps where they were going."""
    dest, clean_role = _safe_next(next), _safe_role(role)
    if not email_login.enabled():
        return RedirectResponse(f"/login?next={dest}", 303)
    try:
        addr = email_login.send_code(s, email)
    except email_login.CodeError as e:
        flash(request, str(e))
        return RedirectResponse(f"/login?next={dest}&role={clean_role}", 303)
    request.session["email_login"] = {"email": addr, "next": dest, "role": clean_role}
    return RedirectResponse("/login/code", 303)


@router.get("/login/code")
def email_code_page(request: Request, s: Session = Depends(get_db)):
    pending = request.session.get("email_login")
    if not pending:
        return RedirectResponse("/login", 303)
    m = re.match(r"^/jobs/([A-Za-z0-9]{6,32})", pending["next"])
    job = s.get(Job, m.group(1)) if m else None
    return render(request, "login_code.html", {"email": pending["email"], "next": pending["next"],
                                               "role": pending["role"], "job": job})


@router.post("/auth/email/verify", dependencies=[Depends(signin_limit)])
def email_verify(request: Request, code: str = Form(""), s: Session = Depends(get_db)):
    pending = request.session.get("email_login")
    if not pending:
        return RedirectResponse("/login", 303)
    email = pending["email"]
    if not email_login.check_code(s, email, code):
        flash(request, "That code didn't match. Check the latest email, or send a new code.")
        return RedirectResponse("/login/code", 303)
    user = s.scalars(select(User).where(User.email == email)).first()
    cc = (request.headers.get("cf-ipcountry") or "").strip().upper()[:8]
    if not user:
        user = User(email=email, name=email.split("@")[0].replace(".", " ").title()[:200],
                    role=_safe_role(pending.get("role")), ref_source=request.session.get("ref", ""), country=cc)
        s.add(user)
        s.flush()
        invites.link_new_user(s, user, request.session.get("invite"))
    elif cc and not user.country:
        user.country = cc
    _link_pending_chat(request, s, user, request.session.get("chat_link"))
    dest = pending["next"]
    _after_sign_in(request, s, user)
    return RedirectResponse("/company" if user.role == "company" and dest == "/app" else dest, 303)


@router.post("/logout")
def logout(request: Request):
    applies.clear_session(request.session)
    return RedirectResponse("/", 303)
