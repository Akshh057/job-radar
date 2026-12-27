from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonar import ai, career, matching
from sonar import fields as job_fields
from sonar import tracks as kinds
from sonar.ai import ROLE_CATEGORIES
from sonar.channels.bot import connect_code
from sonar.db import get_db
from sonar.markets import ALL_CITIES, CITIES_BY_MARKET, MARKET_LABELS, MARKETS, effective_markets
from sonar.models import (
    AlertSubscription, Application, ApplyOpen, ContactOpen, ChannelLink, InterviewInvite, Job, Match, Profile, ReferralRequest, ResumeFile, SavedJob, Screening,
    Task, User,
)
from sonar.queue import enqueue
from sonar import skills as skill_list
from sonar.resumes import MAX_BYTES, pdf_text, store
from sonar.services import actions, gmail, invites, plans
from sonar.services.outbox import notify
from sonar.settings import get_settings
from sonar.web.deps import flash, render, require_user, status_word, templates

router = APIRouter(prefix="/app")
templates.env.globals.update(followup_due=actions.followup_due)

WEB_AI_SECONDS = 12  # longest a page waits for the AI before using a plain fallback
TRACKER_STATES = ["manual", "draft", "queued", "sent", "replied", "interview", "offer", "rejected", "failed"]


def _profile(s: Session, user: User) -> Profile:
    p = s.get(Profile, user.id)
    if not p:
        p = Profile(user_id=user.id, roles=[], cities=[], job_types=["internship", "full_time"], skills=[])
        s.add(p)
        s.flush()
    return p


def _ctx(s: Session, user: User, **kw) -> dict:
    """What every signed-in page needs: the counts in the side menu and the person's plan line."""
    counts = dict(s.execute(select(Match.status, func.count()).where(Match.user_id == user.id)
                            .group_by(Match.status)).all())
    apps = dict(s.execute(select(Application.status, func.count()).where(Application.user_id == user.id)
                          .group_by(Application.status)).all())
    name = (user.name or user.email or "").strip()
    initials = "".join(w[0] for w in name.replace("@", " ").split()[:2]).upper() or "?"
    plan = plans.effective_plan(user)
    trial_days_left = 0
    if plan == "trial" and user.plan_until:
        secs = (user.plan_until - datetime.now(timezone.utc)).total_seconds()
        trial_days_left = max(1, int((secs + 86399) // 86400)) if secs > 0 else 0
    shell = {
        "initials": initials, "name": user.name or user.email.split("@")[0],
        "open": s.scalar(select(func.count()).select_from(Match).join(Job, Job.id == Match.job_id).where(
            Match.user_id == user.id, Match.status.in_(("new", "notified")), Job.is_repeat.is_(False))) or 0,
        "apps": sum(apps.values()), "replies": sum(apps.get(k, 0) for k in ("replied", "interview", "offer")),
        "sent_today": actions.sent_today(s, user.id), "daily_limit": plans.daily_limit(user),
        "plan": plan, "trial_days_left": trial_days_left,
    }
    return {"user": user, "nav_counts": counts, "shell": shell, **kw}


@router.get("")
def matches(request: Request, show: str = "open", sort: str = "newest", email_only: bool = False, n: int = 50,
            user: User = Depends(require_user), s: Session = Depends(get_db)):
    if user.role == "company":
        return RedirectResponse("/company", 303)
    p = _profile(s, user)
    if not p.resume_text:
        return RedirectResponse("/app/profile", 303)
    saved_ids = set(s.scalars(select(SavedJob.job_id).where(SavedJob.user_id == user.id)))
    limit = max(25, min(n, 1000))  # "Show more" adds 50 at a time
    sort = sort if sort in ("newest", "fit") else "newest"
    if show == "saved":
        q = (select(Match, Job).join(SavedJob, SavedJob.job_id == Job.id)
             .outerjoin(Match, (Match.job_id == Job.id) & (Match.user_id == user.id))
             .where(SavedJob.user_id == user.id))
        if email_only:
            q = q.where(Job.direct_email != "")
        rows = s.execute(q.order_by(SavedJob.created_at.desc()).limit(limit)).all()
    else:
        statuses = {"open": ["new", "notified"], "applied": ["applied", "referral"], "skipped": ["skipped"]}.get(show, ["new", "notified"])
        # Newest day first and the best fits of that day on top; "Best fit" ignores the day.
        order = ((Match.score.desc(), Job.posted_at.desc()) if sort == "fit"
                 else (func.date_trunc("day", Job.posted_at).desc(), Match.score.desc(), Job.posted_at.desc()))
        query = (select(Match, Job).join(Job, Job.id == Match.job_id)
                 .where(Match.user_id == user.id, Match.status.in_(statuses)))
        if show == "open":  # the same opening in five cities is one match
            query = query.where(Job.is_repeat.is_(False))
        if email_only:
            query = query.where(Job.direct_email != "")
        query = query.order_by(*order).limit(limit)
        rows = s.execute(query).all()
        # Re-match on the open list now and then (cheap, no model calls), so profiles saved before a
        # matching change, or jobs whose labels were corrected, show up without a profile save.
        last = request.session.get("matched_at", 0)
        now = datetime.now(timezone.utc).timestamp()
        if show == "open" and now - last > 600:
            request.session["matched_at"] = now
            if not rows and not email_only and matching.match_user(s, user.id):  # first visit: worth the second it takes
                rows = s.execute(query).all()
            elif rows:  # otherwise refresh in the background instead of slowing this page
                enqueue(s, "match_user", {"user_id": user.id}, dedupe_key=f"match_user:{user.id}")
    invites = s.scalars(select(InterviewInvite).where(InterviewInvite.user_id == user.id,
                                                      InterviewInvite.status == "sent")).all()
    screenings = s.scalars(select(Screening).where(Screening.user_id == user.id,
                                                   Screening.stage.in_(["invited", "interviewing", "task_sent"]))).all()
    has_chat = s.scalar(select(func.count()).select_from(ChannelLink).where(ChannelLink.user_id == user.id))
    st = get_settings()
    tg_connect_url = (f"https://t.me/{st.telegram_bot_username}?start={connect_code(user.id)}"
                      if st.telegram_bot_username and not has_chat else "")
    new_today = s.scalar(select(func.count()).select_from(Match).where(
        Match.user_id == user.id, Match.created_at >= datetime.now(timezone.utc) - timedelta(hours=24))) or 0
    # Never a blank or near-blank page: with few open matches, show what the filters removed and the closest posts.
    why = matching.explain(s, p, exclude={j.id for _, j in rows}) if show == "open" and not email_only and len(rows) < 5 else None
    return render(request, "app_matches.html", _ctx(
        s, user, rows=rows, show=show, sort=sort, email_only=email_only, limit=limit, invites=invites,
        screenings=screenings, has_chat=bool(has_chat), tg_connect_url=tg_connect_url, saved_ids=saved_ids,
        gmail_ok=gmail.gmail_connected(s, user.id), why=why, p=p, backfill_days=matching.BACKFILL_DAYS,
        auto_today=actions.auto_sent_today(s, user.id) if p.apply_mode == "auto" else None,
        sent_today=actions.sent_today(s, user.id), daily_limit=plans.daily_limit(user), plan=plans.effective_plan(user),
        new_today=new_today, field_label=job_fields.LABELS.get(p.job_field, ""), market_names=[MARKET_LABELS[m] for m in effective_markets(p)]))


_EU_ISO = {"GB", "IE", "DE", "FR", "NL", "ES", "SE", "PL", "CH", "IT", "PT", "AT", "BE", "DK", "NO", "FI", "CZ"}


def _default_markets_for(request: Request, user: User, p: Profile) -> list[str]:
    """Use the user's saved markets if set; otherwise pre-select based on CF-IPCountry / user.country."""
    if p.markets:
        return effective_markets(p)
    cc = ((request.headers.get("cf-ipcountry") or "").strip().upper() or (user.country or "").strip().upper())
    if cc == "US":
        return ["us", "global"]
    if cc in _EU_ISO:
        return ["europe", "global"]
    if cc == "IN":
        return ["india"]
    return effective_markets(p)


@router.get("/profile")
@router.get("/onboarding")  # the old address, still linked from chat messages and emails
def onboarding(request: Request, user: User = Depends(require_user), s: Session = Depends(get_db)):
    p = _profile(s, user)
    resume_file = s.get(ResumeFile, user.id)
    matching.person_tracks(p)  # show what we read from the resume, ready to change
    cp = career.profile_for(p)
    return render(request, "onboarding.html", _ctx(
        s, user, p=p, cp=cp, roles=ROLE_CATEGORIES, markets=MARKETS, market_labels=MARKET_LABELS,
        picked_markets=_default_markets_for(request, user, p), cities_by_market=CITIES_BY_MARKET,
        skill_choices=skill_list.choices(s, tech=p.job_field == job_fields.TECH or bool(p.roles) and set(p.roles) <= job_fields.TECH_CATEGORIES), track_labels=kinds.LABELS, field_labels=job_fields.LABELS,
        resume_uploaded_at=resume_file.uploaded_at if resume_file else None,
        gmail_ok=gmail.gmail_connected(s, user.id),
        domain_labels=career.DOMAIN_LABELS, work_theme_labels=career.WORK_THEME_LABELS))


@router.post("/profile")
@router.post("/onboarding")
def onboarding_save(
    request: Request,
    resume: Optional[UploadFile] = File(None),
    name: str = Form(""),
    college: str = Form(""),
    degree: str = Form(""),
    job_field: str = Form(""),
    roles: list[str] = Form([]),
    tracks: list[str] = Form([]),
    hidden_words: str = Form(""),
    markets: list[str] = Form([]),
    cities: list[str] = Form([]),
    job_types: list[str] = Form([]),
    remote_ok: bool = Form(False),
    needs_visa: bool = Form(False),
    min_stipend: str = Form("0"),
    experience: str = Form(""),
    skills: str = Form(""),
    apply_mode: str = Form("ask"),
    visible_to_companies: bool = Form(False),
    user: User = Depends(require_user),
    s: Session = Depends(get_db),
):
    p = _profile(s, user)
    if name.strip():
        user.name = name.strip()[:200]
    new_resume = False
    if resume is not None and resume.filename:
        data = resume.file.read(MAX_BYTES + 1)  # never hold more than the limit in memory
        try:
            path = store(s, user.id, data)
            text = pdf_text(data)
        except ValueError as e:
            flash(request, str(e))
            return RedirectResponse("/app/profile#resume", 303)
        if len(text) < 80:
            flash(request, "Couldn't read text from that PDF. Export it from Word/Google Docs (not a scan) and try again.")
            return RedirectResponse("/app/profile#resume", 303)
        p.resume_path, p.resume_text = path, text
        p.resume_summary = ""
        p.career_profile = career.analyze_resume(text)
        p.resume_review, p.resume_reviewed_at = {}, None
        new_resume = True
        invites.reward_inviter(s, user)
    elif not p.resume_text:
        flash(request, "Upload your resume (PDF) to continue.")
        return RedirectResponse("/app/profile#resume", 303)

    p.college, p.degree = college.strip()[:200], degree.strip()[:200]  # both optional
    p.job_field = job_field if job_field in job_fields.LABELS else ""
    p.roles = [r for r in roles if r in ROLE_CATEGORIES]
    p.tracks = [t for t in tracks if t in kinds.TRACKS]  # empty: worked out from the resume again
    p.hidden_words = [w.strip().lower() for w in hidden_words.split(",") if w.strip()][:30]
    p.markets = [m for m in markets if m in MARKETS] or _default_markets_for(request, user, p)
    p.cities = [c for c in cities if c in ALL_CITIES]
    p.job_types = [j for j in job_types if j in ("internship", "full_time")] or ["internship", "full_time"]
    p.remote_ok = remote_ok
    p.needs_visa = needs_visa
    if experience.isdigit():
        p.experience_years = min(int(experience), 40)
    # The box shows Indian grouping (1,00,000), so keep only the digits.
    p.min_stipend = min(int("".join(ch for ch in min_stipend if ch.isdigit())[:9] or 0), 10_000_000)
    p.skills = [x.strip().lower() for x in skills.split(",") if x.strip()][:25]
    p.apply_mode = "auto" if apply_mode == "auto" else "ask"
    p.visible_to_companies = visible_to_companies
    # Match now, so the next page already has jobs (no model calls: a query plus arithmetic).
    # A new resume is also read by the AI in the background, which fills empty fields and matches again.
    s.flush()
    found = matching.match_user(s, user.id)
    if new_resume:
        # 12 tries back off to an hour apart, so a day's Gemini quota running out doesn't lose the read.
        enqueue(s, "parse_resume", {"user_id": user.id}, dedupe_key=f"parse_resume:{user.id}", max_attempts=12)
    # First setup with a chat linked: tell them in the chat (once), so the bot isn't silent.
    notify(s, user.id, f"setup-done:{user.id}",
           f"You're all set. {found} {'job fits' if found == 1 else 'jobs fit'} you from the last "
           f"{matching.BACKFILL_DAYS} days; your top ones are coming here now." if found
           else "You're all set. I'll message you here as soon as a job fits you.")
    if p.apply_mode == "auto" and not gmail.gmail_connected(s, user.id):
        # Auto-apply sends from their Gmail: ask for it right now, not after drafts pile up.
        flash(request, "Saved. Auto-apply sends from your own Gmail, so connect it now. "
                       "Until you do, auto-apply is paused.")
        return RedirectResponse("/auth/gmail?next=/app", 303)
    if p.apply_mode == "auto":
        actions.schedule_auto_apply(s, user.id)
    flash(request, f"Saved. {found} new {'match' if found == 1 else 'matches'} from the last "
                   f"{matching.BACKFILL_DAYS} days." if found else "Saved. We'll keep looking as new posts come in.")
    return RedirectResponse("/app", 303)


@router.post("/resume/upload")
def resume_upload(request: Request, resume: UploadFile = File(...), next: str = Form(""), app_id: int = Form(0),
                  user: User = Depends(require_user), s: Session = Depends(get_db)):
    """Add the resume from wherever the person is (a draft, a job), without the full profile form.
    With app_id, that draft is rewritten from the resume, so the email is about them."""
    back = _safe_next(next) or "/app"
    data = resume.file.read(MAX_BYTES + 1)
    try:
        path = store(s, user.id, data)
        text = pdf_text(data)
    except ValueError as e:
        flash(request, str(e))
        return RedirectResponse(back, 303)
    except Exception:  # a broken PDF the reader can't open
        flash(request, "Couldn't open that PDF. Export it again from Word or Google Docs and try again.")
        return RedirectResponse(back, 303)
    if len(text) < 80:
        flash(request, "Couldn't read text from that PDF. Export it from Word/Google Docs (not a scan) and try again.")
        return RedirectResponse(back, 303)
    p = _profile(s, user)
    p.resume_path, p.resume_text = path, text
    p.resume_summary = ""
    p.career_profile = career.analyze_resume(text)
    p.resume_review, p.resume_reviewed_at = {}, None
    if not p.markets:
        p.markets = _default_markets_for(request, user, p)
    if not p.job_types:
        p.job_types = ["internship", "full_time"]
    invites.reward_inviter(s, user)
    s.flush()
    matching.match_user(s, user.id)
    enqueue(s, "parse_resume", {"user_id": user.id}, dedupe_key=f"parse_resume:{user.id}", max_attempts=12)
    rewrote = False
    app = s.get(Application, app_id) if app_id else None
    if app and app.user_id == user.id and app.status in ("draft", "failed") and app.job and app.to_email:
        try:
            from sonar.services import company_intel

            brief = company_intel.brief_for_job(s, app.job)
            with ai.time_limit(WEB_AI_SECONDS):
                email = ai.write_application(actions._student(s, user.id), actions._job(app.job), company_brief=brief)
            app.subject, app.body = email.subject[:300], email.body
            rewrote = True
        except Exception:
            import logging

            logging.getLogger("sonar.web").warning("draft rewrite after resume upload failed", exc_info=True)
    flash(request, "Resume added. Your email is rewritten from it." if rewrote else
          "Resume added." if back.endswith("/tailor") else
          "Resume added. Your matches are ready under Matches.")
    return RedirectResponse(back, 303)


@router.post("/jobs/{job_id}/apply")
def apply(request: Request, job_id: str, send: bool = Form(False), user: User = Depends(require_user), s: Session = Depends(get_db)):
    if not s.get(Job, job_id):
        _404()
    gmail_ok = gmail.gmail_connected(s, user.id)
    with ai.time_limit(WEB_AI_SECONDS):
        app, msg = actions.apply_now(s, user.id, job_id, approved=send and gmail_ok)
    if app.status == "manual":
        flash(request, "Added to your tracker. Submit on the company's page, then tap I've applied.")
    elif send and not gmail_ok and app.status == "draft":
        flash(request, "Your email is ready. Connect Gmail and we'll send it from your own address.")
    elif app.status == "queued":
        from sonar.services import contact

        to = app.to_email if contact.unlocked(user, s.get(Job, job_id)) else "the poster"
        flash(request, f"Sending to {to} from your Gmail. This page updates when it's out.")
    return RedirectResponse(f"/app/applications/{app.id}", 303)


@router.post("/jobs/{job_id}/find-manager")
def find_manager(request: Request, job_id: str, user: User = Depends(require_user), s: Session = Depends(get_db)):
    """Look up (or reuse cached) verified hiring-manager email for a link-only job."""
    from sonar.services import manager_finder

    from sonar.services import contact

    job = s.get(Job, job_id)
    if not job:
        _404()
    if not contact.is_pro(s.get(User, user.id)):  # a Pro feature: no lookup, nothing found is shown
        flash(request, "Finding the hiring manager's email is part of Pro. "
                       + ("Try Pro free from Settings." if plans.trial_open(user) else "Get Pro from Settings."))
        return RedirectResponse("/app/settings#plan", 303)
    app = s.scalars(select(Application).where(Application.user_id == user.id, Application.job_id == job_id)).first()
    if not app:
        app = actions.prepare_application(s, user.id, job_id)
    if app.status not in ("manual", "draft"):
        return RedirectResponse(f"/app/applications/{app.id}", 303)
    hm = manager_finder.find_for_job(s, job)
    if not hm or hm.verify_status != "valid" or not hm.email:
        if hm and hm.name:
            flash(request, f"Found {hm.name} ({hm.title or job.company}) but could not verify their work email. Apply on their site instead.")
        else:
            flash(request, f"Could not find a verified hiring manager email for {job.company or 'this company'}. Apply on their site instead.")
        return RedirectResponse(f"/app/applications/{app.id}", 303)
    if not manager_finder.manager_available(s, hm.email):
        flash(request, "This manager already received several outreach emails this week. Apply on their site so your application stands out.")
        return RedirectResponse(f"/app/applications/{app.id}", 303)
    from sonar.services import company_intel

    student = actions._student(s, user.id)
    jdict = {**actions._job(job), "poster_name": hm.name or job.poster_name, "direct_email": hm.email}
    brief = company_intel.brief_for_job(s, job)
    with ai.time_limit(WEB_AI_SECONDS):
        draft = ai.write_application(student, jdict, company_brief=brief)
    app.to_email = hm.email
    app.subject = draft.subject[:300]
    app.body = draft.body
    app.status = "draft"
    app.error = ""
    who = f"{hm.name} ({hm.title})" if hm.name and hm.title else (hm.name or hm.email)
    flash(request, f"Verified email found for {who}. Review the draft and send from your Gmail.")
    return RedirectResponse(f"/app/applications/{app.id}", 303)


@router.post("/jobs/{job_id}/save")
def save_job(request: Request, job_id: str, back: str = Form("/app"), user: User = Depends(require_user),
             s: Session = Depends(get_db)):
    if not s.get(Job, job_id):
        _404()
    exists = s.get(SavedJob, (user.id, job_id))
    if exists:
        s.delete(exists)
    else:
        s.execute(insert(SavedJob).values(user_id=user.id, job_id=job_id).on_conflict_do_nothing())
    return RedirectResponse(back if back.startswith("/") and not back.startswith("//") else "/app", 303)


@router.post("/jobs/{job_id}/referral")
def referral(request: Request, job_id: str, user: User = Depends(require_user), s: Session = Depends(get_db)):
    with ai.time_limit(WEB_AI_SECONDS):
        msg = actions.request_referral(s, user.id, job_id)
    job = s.get(Job, job_id)
    if not (job and msg == actions.SEARCHING_MSG.format(company=job.company)):
        flash(request, msg)  # a search in progress already has its own card on the page
    return RedirectResponse("/app/referrals", 303)


@router.post("/jobs/{job_id}/skip")
def skip(request: Request, job_id: str, back: str = Form("/app"), user: User = Depends(require_user),
         s: Session = Depends(get_db)):
    m = s.scalars(select(Match).where(Match.user_id == user.id, Match.job_id == job_id)).first()
    job = s.get(Job, job_id)
    if m:
        m.status = "skipped"
    saved = s.get(SavedJob, (user.id, job_id))
    if saved:
        s.delete(saved)  # skipping a saved job means you're done with it
    if job and (m or saved):
        flash(request, f"Skipped {job.title}. Changed your mind? It's under Skipped.")
    return RedirectResponse(back if back.startswith("/") and not back.startswith("//") else "/app", 303)


@router.post("/jobs/{job_id}/unskip")
def unskip(request: Request, job_id: str, user: User = Depends(require_user), s: Session = Depends(get_db)):
    m = s.scalars(select(Match).where(Match.user_id == user.id, Match.job_id == job_id)).first()
    if m and m.status == "skipped":
        m.status = "notified"  # back in Open without a second chat alert
        flash(request, f"{m.job.title} is back in your matches.")
    return RedirectResponse("/app?show=skipped", 303)


@router.get("/jobs/{job_id}/tailor")
def tailor(request: Request, job_id: str, user: User = Depends(require_user), s: Session = Depends(get_db)):
    job = s.get(Job, job_id) or _404()
    student = actions._student(s, user.id)
    has_resume = ai.has_resume(student)
    tr = None
    if has_resume:
        with ai.time_limit(WEB_AI_SECONDS):
            tr = ai.tailor_resume(student, actions._job(job))
    return render(request, "tailor.html", _ctx(s, user, job=job, tr=tr, has_resume=has_resume))


@router.get("/applications")
def applications(request: Request, show: str = "all", user: User = Depends(require_user), s: Session = Depends(get_db)):
    all_apps = s.scalars(select(Application).where(Application.user_id == user.id)
                         .order_by(Application.created_at.desc())).all()
    by_state: dict[str, list] = {}
    for a in all_apps:
        by_state.setdefault(a.status, []).append(a)
    sent = sum(len(by_state.get(k, [])) for k in ("sent", "replied", "interview", "offer", "rejected"))
    replied = sum(len(by_state.get(k, [])) for k in ("replied", "interview", "offer"))
    due_count = sum(1 for a in all_apps if actions.followup_due(a))
    show = show if show in ("all", "followup", "drafts", "applied", "interviews", "auto") else "all"
    auto_count = sum(1 for a in all_apps if a.auto)
    if show == "auto":
        apps = [a for a in all_apps if a.auto]
    elif show == "followup":
        apps = [a for a in all_apps if actions.followup_due(a)]
    elif show == "drafts":
        apps = [a for a in all_apps if a.status in ("draft", "failed", "manual")]
    elif show == "applied":
        apps = [a for a in all_apps if a.status in ("queued", "sending", "sent", "replied")]
    elif show == "interviews":
        apps = [a for a in all_apps if a.status in ("interview", "offer")]
    else:
        apps = all_apps
    return render(request, "app_applications.html", _ctx(
        s, user, apps=apps, total_apps=len(all_apps), by_state=by_state, states=TRACKER_STATES,
        sent=sent, replied=replied, due_count=due_count, show=show, auto_count=auto_count,
        auto_mode=_profile(s, user).apply_mode == "auto"))


@router.get("/applications/{app_id}")
def application_detail(request: Request, app_id: int, user: User = Depends(require_user), s: Session = Depends(get_db)):
    app = s.get(Application, app_id)
    if not app or app.user_id != user.id:
        _404()
    has_resume = bool((_profile(s, user).resume_text or "").strip())
    return render(request, "app_application.html", _ctx(
        s, user, app=app, gmail_ok=gmail.gmail_connected(s, user.id), states=TRACKER_STATES,
        has_resume=has_resume))


@router.get("/applications/{app_id}/status")
def application_poll(app_id: int, user: User = Depends(require_user), s: Session = Depends(get_db)):
    """Polled by the application detail page while an email is queued/sending."""
    app = s.get(Application, app_id)
    if not app or app.user_id != user.id:
        _404()
    return {"status": app.status}


@router.post("/applications/{app_id}/edit")
def application_edit(request: Request, app_id: int, subject: str = Form(...), body: str = Form(...),
                     action: str = Form("save"), user: User = Depends(require_user), s: Session = Depends(get_db)):
    app = s.get(Application, app_id)
    if not app or app.user_id != user.id:
        _404()
    if app.status in ("draft", "failed"):
        app.subject, app.body = subject[:300], body
        if app.status == "failed":
            app.status = "draft"
            app.error = ""
        if action == "send":
            if not gmail.gmail_connected(s, user.id):
                flash(request, "Draft saved. Connect Gmail first to send from your address.")
            else:
                actions.approve_application(s, app.id, user.id)
                from sonar.services import contact

                to = app.to_email if contact.unlocked(user, app.job) else "the poster"
                flash(request, f"Sending to {to} from your Gmail. This page updates when it's out.")
        else:
            flash(request, "Draft saved.")
    return RedirectResponse(f"/app/applications/{app_id}", 303)


@router.post("/applications/{app_id}/status")
def application_status(request: Request, app_id: int, status: str = Form(...), back: str = Form("/app/applications"),
                       user: User = Depends(require_user), s: Session = Depends(get_db)):
    """People record outcomes we can't see: applied on the company's site, an interview call, an offer."""
    app = s.get(Application, app_id)
    if not app or app.user_id != user.id:
        _404()
    allowed = {"sent", "replied", "interview", "offer", "rejected"} | ({"manual"} if not app.gmail_message_id else set())
    if status in allowed and app.status not in ("queued", "sending", "draft", "failed") and status != app.status:
        app.status = status
        if status in ("sent", "replied", "interview", "offer") and app.sent_at is None:
            app.sent_at = datetime.now(timezone.utc)
        if status != "sent":
            app.next_followup_at = None
        flash(request, f"Marked as {status_word(status).lower()}: {app.job.title}.")
    return RedirectResponse(back if back.startswith("/") and not back.startswith("//") else "/app/applications", 303)


@router.post("/applications/{app_id}/followup")
def application_followup(request: Request, app_id: int, back: str = Form("/app/applications"),
                         user: User = Depends(require_user), s: Session = Depends(get_db)):
    """We can't see replies (gmail.send only), so each follow-up waits for the person's tap."""
    flash(request, actions.request_followup(s, app_id, user.id))
    return RedirectResponse(back if back.startswith("/") and not back.startswith("//") else "/app/applications", 303)


@router.post("/applications/{app_id}/delete")
def application_delete(request: Request, app_id: int, back: str = Form("/app/applications"),
                       user: User = Depends(require_user), s: Session = Depends(get_db)):
    """Remove a single application from the tracker (and cancel its send task if still queued)."""
    app = s.get(Application, app_id)
    if not app or app.user_id != user.id:
        _404()
    dest = back if back.startswith("/") and not back.startswith("//") else "/app/applications"
    if app.status == "sending":
        flash(request, "This email is being sent right now. Wait a moment and try again.")
        return RedirectResponse(f"/app/applications/{app.id}", 303)
    title = app.job.title if app.job else "application"
    if app.status == "queued":
        s.execute(delete(Task).where(
            Task.status == "queued",
            Task.dedupe_key.in_([f"send_app:{app.id}", f"send_app_later:{app.id}"]),
        ))
    s.delete(app)
    flash(request, f"Deleted application for {title}.")
    return RedirectResponse(dest, 303)


@router.get("/referrals")
def referrals(request: Request, user: User = Depends(require_user), s: Session = Depends(get_db)):
    reqs = s.scalars(select(ReferralRequest).where(ReferralRequest.user_id == user.id)
                     .order_by(ReferralRequest.created_at.desc())).all()
    return render(request, "app_referrals.html", _ctx(s, user, reqs=reqs, searches=_referrer_searches(s, user, reqs),
                                                      gmail_ok=gmail.gmail_connected(s, user.id)))


def _referrer_searches(s: Session, user: User, reqs: list) -> list[dict]:
    """Referrer searches still running or that found nobody, so web-only users see the outcome
    (chat users also get a message). Finished tasks are cleaned up after 3 days."""
    have = {r.job_id for r in reqs}
    student = actions._student(s, user.id)
    out = []
    for t in s.scalars(select(Task).where(Task.kind == "find_referrers", Task.payload["user_id"].as_integer() == user.id)
                       .order_by(Task.created_at.desc()).limit(20)):
        job = s.get(Job, t.payload.get("job_id", ""))
        if not job or job.id in have or any(o["job"].id == job.id for o in out):
            continue
        state = {"queued": "searching", "running": "searching", "done": "none"}.get(t.status, "failed")
        from sonar.services import contact

        kit = actions.cold_referral_kit(student, contact.view(job, user))
        out.append({"job": job, "state": state, "started_at": t.created_at.isoformat() if t.created_at else "",
                    "kit": kit})
    return out


@router.get("/referrals/searching")
def referrals_searching(user: User = Depends(require_user), s: Session = Depends(get_db)):
    """Polled by the referrals page while a search runs, so it can refresh itself when done."""
    n = s.scalar(select(func.count()).select_from(Task).where(
        Task.kind == "find_referrers", Task.payload["user_id"].as_integer() == user.id,
        Task.status.in_(("queued", "running"))))
    return {"searching": n or 0}


@router.post("/referrals/{req_id}/send")
def referral_send(request: Request, req_id: int, subject: str = Form(""), message: str = Form(""),
                  user: User = Depends(require_user), s: Session = Depends(get_db)):
    req = s.get(ReferralRequest, req_id)
    if req and req.user_id == user.id and req.status == "draft":
        if subject.strip():
            req.subject = subject.strip()[:300]
        if message.strip():
            req.message = message.strip()[:5000]
    flash(request, actions.approve_referral(s, req_id, user.id))
    return RedirectResponse("/app/referrals", 303)


@router.get("/interviews/{invite_id}")
def interview(request: Request, invite_id: int, user: User = Depends(require_user), s: Session = Depends(get_db)):
    inv = s.get(InterviewInvite, invite_id)
    if not inv or inv.user_id != user.id:
        _404()
    from datetime import timedelta, timezone

    return render(request, "app_interview.html", _ctx(s, user, inv=inv, ist=timezone(timedelta(hours=5, minutes=30))))


@router.post("/interviews/{invite_id}/book")
def interview_book(request: Request, invite_id: int, slot: int = Form(...), user: User = Depends(require_user), s: Session = Depends(get_db)):
    flash(request, actions.book_slot(s, invite_id, user.id, slot))
    return RedirectResponse(f"/app/interviews/{invite_id}", 303)


@router.post("/interviews/{invite_id}/decline")
def interview_decline(invite_id: int, user: User = Depends(require_user), s: Session = Depends(get_db)):
    inv = s.get(InterviewInvite, invite_id)
    if inv and inv.user_id == user.id and inv.status == "sent":
        inv.status = "declined"
    return RedirectResponse("/app", 303)


def _preferred_currency(request: Request, markets: list[str]) -> str:
    from sonar import payments

    return payments.preferred_currency(request, markets)


def _safe_next(path: str) -> str:
    return path if path and path.startswith("/") and not path.startswith("//") else ""


@router.get("/settings")
def settings_page(request: Request, user: User = Depends(require_user), s: Session = Depends(get_db)):
    st = get_settings()
    chats = s.scalars(select(ChannelLink).where(ChannelLink.user_id == user.id)).all()
    tg_url = f"https://t.me/{st.telegram_bot_username}?start={connect_code(user.id)}" if st.telegram_bot_username else ""
    p = _profile(s, user)
    mkts = effective_markets(p)
    return render(request, "app_settings.html", _ctx(
        s, user, chats=chats, tg_url=tg_url, gmail_ok=gmail.gmail_connected(s, user.id),
        p=p, market_names=[MARKET_LABELS[m] for m in mkts],
        field_label=job_fields.LABELS.get(p.job_field, "All jobs"),
        plan=plans.effective_plan(user), plan_text=plans.describe(user),
        show_currency=_preferred_currency(request, mkts),
        upgrade_next=_safe_next(request.query_params.get("next", "")),
        sent_today=actions.sent_today(s, user.id), daily_limit=plans.daily_limit(user),
        invite_url=f"{st.base_url.rstrip('/')}/i/{invites.code_for(s, user)}", invite=invites.stats(s, user)))


# ---------------------------------------------------------------- resume score

@router.get("/resume")
def resume_page(request: Request, user: User = Depends(require_user), s: Session = Depends(get_db)):
    p = _profile(s, user)
    if not p.resume_text:
        return RedirectResponse("/app/profile#resume", 303)
    if not p.resume_review:
        _review(p)
    return render(request, "app_resume.html", _ctx(s, user, p=p, review=p.resume_review))


@router.post("/resume/review")
def resume_rereview(request: Request, user: User = Depends(require_user), s: Session = Depends(get_db)):
    p = _profile(s, user)
    if p.resume_text:
        _review(p)
        flash(request, "Scored again.")
    return RedirectResponse("/app/resume", 303)


def _review(p: Profile) -> None:
    with ai.time_limit(WEB_AI_SECONDS):  # too slow: the rule-based review answers instead
        p.resume_review = ai.review_resume(p.resume_text, p.roles)
    p.resume_reviewed_at = datetime.now(timezone.utc)


@router.get("/resume/file")
def resume_file(user: User = Depends(require_user), s: Session = Depends(get_db)):
    """Your own resume PDF, to check which one we send."""
    row = s.get(ResumeFile, user.id)
    if not row:
        return RedirectResponse("/app/profile#resume", 303)
    return Response(row.data, media_type="application/pdf",
                    headers={"Content-Disposition": 'inline; filename="resume.pdf"', "Cache-Control": "private, no-store"})


# ---------------------------------------------------------------- your data

@router.get("/settings/export")
def export_data(user: User = Depends(require_user), s: Session = Depends(get_db)):
    """Everything we hold about the student, as one JSON file."""
    from sonar.services import contact

    p = s.get(Profile, user.id)

    def iso(d):
        return d.isoformat() if d else None

    def job(j: Job) -> dict:
        return {"id": j.id, "title": j.title, "company": j.company, "location": j.location,
                "post_url": contact.view(j, user).post_url}

    data = {
        "exported_at": iso(datetime.now(timezone.utc)),
        "account": {"name": user.name, "email": user.email, "plan": user.plan, "created_at": iso(user.created_at)},
        "profile": None if not p else {
            "college": p.college, "degree": p.degree, "grad_year": p.grad_year, "roles": p.roles, "markets": p.markets,
            "cities": p.cities,
            "job_types": p.job_types, "remote_ok": p.remote_ok, "min_stipend": p.min_stipend, "skills": p.skills,
            "apply_mode": p.apply_mode, "visible_to_companies": p.visible_to_companies,
            "resume_text": p.resume_text, "resume_summary": p.resume_summary, "career_profile": p.career_profile, "resume_review": p.resume_review},
        "matches": [{"job": job(j), "score": m.score, "reasons": m.reasons, "status": m.status}
                    for m, j in s.execute(select(Match, Job).join(Job, Job.id == Match.job_id)
                                          .where(Match.user_id == user.id))],
        "applications": [{"job": job(a.job), "status": a.status,
                          "to": a.to_email if contact.unlocked(user, a.job) else "",
                          "subject": a.subject, "body": a.body,
                          "sent_at": iso(a.sent_at), "followups_sent": a.followups_sent}
                         for a in s.scalars(select(Application).where(Application.user_id == user.id))],
        "referral_requests": [{"job": job(r.job), "referrer": r.referrer.name, "status": r.status, "message": r.message}
                              for r in s.scalars(select(ReferralRequest).where(ReferralRequest.user_id == user.id))],
        "saved_jobs": [job(j) for j in s.scalars(select(Job).join(SavedJob, SavedJob.job_id == Job.id)
                                                 .where(SavedJob.user_id == user.id))],
        "apply_links_opened": [{"job": job(j), "opened_at": iso(at)} for j, at in s.execute(
            select(Job, ApplyOpen.created_at).join(ApplyOpen, ApplyOpen.job_id == Job.id)
            .where(ApplyOpen.user_id == user.id).order_by(ApplyOpen.created_at))],
        "contacts_opened_free": [{"job": job(j), "opened_at": iso(at)} for j, at in s.execute(
            select(Job, ContactOpen.created_at).join(ContactOpen, ContactOpen.job_id == Job.id)
            .where(ContactOpen.user_id == user.id).order_by(ContactOpen.created_at))],
        "email_alerts": [{"list": a.keywords, "confirmed_at": iso(a.confirmed_at), "stopped_at": iso(a.stopped_at)}
                         for a in s.scalars(select(AlertSubscription).where(
                             AlertSubscription.email == (user.email or "").strip().lower()))],
        "chats": [{"channel": c.channel, "connected_at": iso(c.created_at)}
                  for c in s.scalars(select(ChannelLink).where(ChannelLink.user_id == user.id))],
    }
    return JSONResponse(data, headers={"Content-Disposition": 'attachment; filename="hiringsonar-my-data.json"'})


@router.post("/settings/clear-history")
def clear_history(request: Request, user: User = Depends(require_user), s: Session = Depends(get_db)):
    """Removes past applications. Keeps anything still sending and today's sends (they count
    toward the daily limit). The jobs stay out of your open matches, so nothing is sent twice."""
    from sonar.services.actions import now

    today = now().replace(hour=0, minute=0, second=0, microsecond=0)
    res = s.execute(delete(Application).where(
        Application.user_id == user.id, Application.status.notin_(["queued", "sending"]),
        (Application.sent_at.is_(None)) | (Application.sent_at < today)))
    flash(request, f"Cleared {res.rowcount} past application{'s' if res.rowcount != 1 else ''} from your history.")
    return RedirectResponse("/app/settings", 303)


@router.post("/settings/trial")
def start_trial(request: Request, next: str = Form(""), user: User = Depends(require_user), s: Session = Depends(get_db)):
    u = s.get(User, user.id)
    was_free = plans.effective_plan(u) == "free"
    flash(request, plans.start_trial(u))
    if plans.effective_plan(u) == "trial":  # matches waiting for the daily digest go out now
        from sonar.queue import enqueue

        enqueue(s, "notify_matches", {"user_id": u.id}, dedupe_key=f"notify_matches:{u.id}")
        if was_free:
            request.session["ph_event"] = {"name": "trial_started", "props": {"next": _safe_next(next) or "/app/settings"}}
    return RedirectResponse(_safe_next(next) or "/app/settings", 303)


@router.post("/settings/delete")
def delete_account(request: Request, confirm: str = Form(""), user: User = Depends(require_user),
                   s: Session = Depends(get_db)):
    """Self-serve deletion: profile, resume file, matches, applications, tokens, chats.
    Rows cascade from users; the resume file is removed from disk."""
    if confirm.strip().lower() != "delete":
        flash(request, "Type delete to confirm.")
        return RedirectResponse("/app/settings", 303)
    p = s.get(Profile, user.id)
    path = p.resume_path if p else ""
    s.execute(delete(AlertSubscription).where(AlertSubscription.email == (user.email or "").strip().lower()))
    s.execute(delete(User).where(User.id == user.id))
    s.flush()
    if path:
        import os
        try:
            os.remove(path)
        except OSError:
            pass
    request.session.clear()
    flash(request, "Your account and data are deleted.")
    return RedirectResponse("/", 303)


@router.post("/settings/pause")
def pause(paused: bool = Form(False), user: User = Depends(require_user), s: Session = Depends(get_db)):
    s.get(User, user.id).alerts_paused = paused
    return RedirectResponse("/app/settings", 303)


def _404():
    raise HTTPException(404, "Not found")
