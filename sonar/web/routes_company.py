"""Partner companies pick students directly (exclusive interviews).

Privacy line: before a student books, a company sees first name, college, grad year,
skills and the AI summary. Email and resume unlock only after the student books a slot.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonar.ai import ROLE_CATEGORIES
from sonar.db import get_db
from sonar.ingest import INDIAN_CITIES
from sonar.models import Company, InterviewInvite, Opening, Profile, User
from sonar.services import actions
from sonar.web.deps import flash, render, require_company

router = APIRouter(prefix="/company")
IST = timezone(timedelta(hours=5, minutes=30))


def _company(s: Session, user: User) -> Company | None:
    return s.scalars(select(Company).where(Company.owner_user_id == user.id)).first()


def _own_opening(s: Session, user: User, opening_id: int) -> Opening:
    o = s.get(Opening, opening_id)
    c = _company(s, user)
    if not o or not c or o.company_id != c.id:
        raise HTTPException(404)
    return o


@router.get("")
def dashboard(request: Request, user: User = Depends(require_company), s: Session = Depends(get_db)):
    c = _company(s, user)
    if not c:
        return RedirectResponse("/company/setup", 303)
    openings = s.scalars(select(Opening).where(Opening.company_id == c.id).order_by(Opening.created_at.desc())).all()
    invites = s.scalars(
        select(InterviewInvite).join(Opening).where(Opening.company_id == c.id)
        .order_by(InterviewInvite.created_at.desc()).limit(100)
    ).all()
    return render(request, "company_dash.html", {"user": user, "c": c, "openings": openings, "invites": invites})


@router.get("/setup")
def setup(request: Request, user: User = Depends(require_company), s: Session = Depends(get_db)):
    return render(request, "company_setup.html", {"user": user, "c": _company(s, user)})


@router.post("/setup")
def setup_save(request: Request, name: str = Form(...), website: str = Form(""), about: str = Form(""),
               user: User = Depends(require_company), s: Session = Depends(get_db)):
    c = _company(s, user) or Company(owner_user_id=user.id, name="")
    c.name, c.website, c.about = name.strip()[:200], website.strip()[:300], about.strip()[:2000]
    s.add(c)
    return RedirectResponse("/company", 303)


@router.get("/openings/new")
def new_opening(request: Request, user: User = Depends(require_company)):
    return render(request, "company_opening_new.html", {
        "user": user, "roles": ROLE_CATEGORIES, "cities": sorted(INDIAN_CITIES)})


@router.post("/openings/new")
def create_opening(
    request: Request, title: str = Form(...), description: str = Form(""), role_category: str = Form("other"),
    job_type: str = Form("internship"), cities: list[str] = Form([]), remote: bool = Form(False),
    skills: str = Form(""), stipend_min: int | None = Form(None), stipend_max: int | None = Form(None),
    user: User = Depends(require_company), s: Session = Depends(get_db),
):
    c = _company(s, user)
    if not c:
        return RedirectResponse("/company/setup", 303)
    o = Opening(
        company_id=c.id, title=title.strip()[:300], description=description.strip(),
        role_category=role_category if role_category in ROLE_CATEGORIES else "other",
        job_type=job_type if job_type in ("internship", "full_time") else "internship",
        cities=[x for x in cities if x in INDIAN_CITIES], remote=remote,
        skills=[x.strip().lower() for x in skills.split(",") if x.strip()][:15],
        stipend_min=stipend_min, stipend_max=stipend_max,
    )
    s.add(o)
    s.flush()
    return RedirectResponse(f"/company/openings/{o.id}", 303)


@router.get("/openings/{opening_id}")
def opening(request: Request, opening_id: int, user: User = Depends(require_company), s: Session = Depends(get_db)):
    o = _own_opening(s, user, opening_id)
    invited = {i.user_id: i for i in s.scalars(select(InterviewInvite).where(InterviewInvite.opening_id == o.id))}
    cands = []
    for p, score, reasons in actions.candidates_for_opening(s, o):
        u = s.get(User, p.user_id)
        cands.append({"p": p, "first": (u.name or "Student").split(" ")[0], "score": score,
                      "reasons": reasons, "invite": invited.get(p.user_id)})
    default_slots = [(datetime.now(IST) + timedelta(days=d)).replace(hour=h, minute=0, second=0, microsecond=0)
                     for d, h in ((1, 11), (1, 16), (2, 11))]
    return render(request, "company_opening.html", {
        "user": user, "o": o, "cands": cands,
        "default_slots": [d.strftime("%Y-%m-%dT%H:%M") for d in default_slots]})


@router.post("/openings/{opening_id}/invite")
def invite(request: Request, opening_id: int, student_id: int = Form(...), slots: list[str] = Form([]),
           note: str = Form(""), meeting_link: str = Form(""), user: User = Depends(require_company),
           s: Session = Depends(get_db)):
    o = _own_opening(s, user, opening_id)
    p = s.get(Profile, student_id)
    if not p or not p.visible_to_companies:
        raise HTTPException(404)
    parsed = []
    for x in slots:
        if x.strip():
            dt = datetime.fromisoformat(x).replace(tzinfo=IST)
            if dt > datetime.now(IST):
                parsed.append(dt.astimezone(timezone.utc))
    if not parsed:
        flash(request, "Add at least one future slot.")
        return RedirectResponse(f"/company/openings/{o.id}", 303)
    actions.invite(s, o, student_id, parsed[:3], note.strip()[:500], meeting_link.strip()[:500])
    flash(request, "Invite sent. The student picks a slot from their chat.")
    return RedirectResponse(f"/company/openings/{o.id}", 303)


@router.get("/invites/{invite_id}/resume")
def resume(invite_id: int, user: User = Depends(require_company), s: Session = Depends(get_db)):
    inv = s.get(InterviewInvite, invite_id)
    c = _company(s, user)
    if not inv or not c or inv.opening.company_id != c.id or inv.status != "booked":
        raise HTTPException(404)
    p = s.get(Profile, inv.user_id)
    if not p or not p.resume_path or not os.path.exists(p.resume_path):
        raise HTTPException(404)
    return FileResponse(p.resume_path, media_type="application/pdf", filename=f"{inv.user.name or 'resume'}.pdf")
