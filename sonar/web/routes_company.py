"""Partner companies pick students directly (exclusive interviews).

Privacy line: before a student books, a company sees first name, college, grad year,
skills and the AI summary. Email and resume unlock only after the student books a slot.
"""

from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonar import ai
from sonar.ai import ROLE_CATEGORIES
from sonar.db import get_db
from sonar.markets import ALL_CITIES
from sonar.models import Company, InterviewInvite, Opening, Profile, Screening, User
from sonar.services import actions, recruiting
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
def new_opening(request: Request, user: User = Depends(require_company), s: Session = Depends(get_db)):
    if not _company(s, user):
        return RedirectResponse("/company/setup", 303)
    return render(request, "company_brief.html", {"user": user})


@router.post("/openings/new")
def create_opening(request: Request, brief: str = Form(...), assessment: bool = Form(False),
                   user: User = Depends(require_company), s: Session = Depends(get_db)):
    c = _company(s, user)
    if not c:
        return RedirectResponse("/company/setup", 303)
    if len(brief.strip()) < 20:
        flash(request, "Tell us a bit more: what the person will do, and what good looks like.")
        return RedirectResponse("/company/openings/new", 303)
    o = recruiting.opening_from_brief(s, c, brief)
    if assessment:
        o.steps = ["interview", "assessment"]
    return RedirectResponse(f"/company/openings/{o.id}/profile", 303)


@router.get("/openings/{opening_id}/profile")
def profile_page(request: Request, opening_id: int, user: User = Depends(require_company), s: Session = Depends(get_db)):
    o = _own_opening(s, user, opening_id)
    return render(request, "company_profile.html", {"user": user, "o": o, "roles": ROLE_CATEGORIES,
                                                    "cities": sorted(ALL_CITIES)})


def _lines(text: str, limit: int, width: int = 500) -> list[str]:
    return [x.strip()[:width] for x in text.splitlines() if x.strip()][:limit]


@router.post("/openings/{opening_id}/profile")
def profile_save(
    request: Request, opening_id: int, title: str = Form(...), role_category: str = Form("other"),
    job_type: str = Form("internship"), cities: list[str] = Form([]), remote: bool = Form(False),
    skills: str = Form(""), must_haves: str = Form(""), nice_to_haves: str = Form(""), questions: str = Form(""),
    rubric: str = Form(""), task_title: str = Form(""), task_prompt: str = Form(""), task_look_for: str = Form(""),
    assessment: bool = Form(False), pass_score: int = Form(60), stipend_min: int | None = Form(None),
    stipend_max: int | None = Form(None), user: User = Depends(require_company), s: Session = Depends(get_db),
):
    o = _own_opening(s, user, opening_id)
    qs = _lines(questions, 8)
    rub = []
    for line in _lines(rubric, 6):
        name, _, good = line.partition(":")
        rub.append({"name": name.strip()[:80], "good": good.strip()[:300] or name.strip()})
    if len(qs) < 2 or not rub:
        flash(request, "Add at least two questions and one rubric line.")
        return RedirectResponse(f"/company/openings/{o.id}/profile", 303)
    locked = s.scalars(select(Screening.id).where(Screening.opening_id == o.id,
                                                  Screening.stage != "invited")).first() is not None
    o.title = title.strip()[:300]
    o.role_category = role_category if role_category in ROLE_CATEGORIES else "other"
    o.job_type = job_type if job_type in ("internship", "full_time") else "internship"
    o.cities = [x for x in cities if x in ALL_CITIES]
    o.remote = remote
    o.skills = [x.strip().lower() for x in skills.split(",") if x.strip()][:15]
    o.stipend_min, o.stipend_max = stipend_min, stipend_max
    o.steps = ["interview", "assessment"] if assessment else ["interview"]
    o.pass_score = max(0, min(100, pass_score))
    prof = dict(o.profile or {})
    prof.update({"title": o.title, "must_haves": _lines(must_haves, 6), "nice_to_haves": _lines(nice_to_haves, 6),
                 "rubric": rub, "task": {"title": task_title.strip()[:200], "prompt": task_prompt.strip()[:3000],
                                         "look_for": task_look_for.strip()[:1000]}})
    # Questions can't change once anyone has started, or scores stop being comparable.
    if not locked:
        prof["questions"] = qs
    elif qs != prof.get("questions"):
        flash(request, "Candidates have already answered, so the questions stay the same for everyone.")
    o.profile = prof
    o.profile_confirmed = True
    return RedirectResponse(f"/company/openings/{o.id}", 303)


@router.get("/openings/{opening_id}")
def opening(request: Request, opening_id: int, user: User = Depends(require_company), s: Session = Depends(get_db)):
    o = _own_opening(s, user, opening_id)
    if not o.profile_confirmed and o.profile:
        return RedirectResponse(f"/company/openings/{o.id}/profile", 303)
    pipeline = s.scalars(select(Screening).where(Screening.opening_id == o.id)).all()
    in_pipeline = {sc.user_id for sc in pipeline if sc.user_id}
    pipeline.sort(key=lambda sc: (sc.stage == "rejected", -(sc.total_score if sc.total_score is not None else -1),
                                  sc.created_at))
    invited = {i.user_id: i for i in s.scalars(select(InterviewInvite).where(InterviewInvite.opening_id == o.id))}
    cands = []
    for p, score, reasons in actions.candidates_for_opening(s, o):
        if p.user_id in in_pipeline:
            continue
        u = p.user
        cands.append({"p": p, "first": (u.name or "Student").split(" ")[0] if u else "Student", "score": score,
                      "reasons": reasons, "invite": invited.get(p.user_id)})
    counts = {st: sum(1 for sc in pipeline if sc.stage == st) for st in recruiting.STAGES}
    default_slots = [(datetime.now(IST) + timedelta(days=d)).replace(hour=h, minute=0, second=0, microsecond=0)
                     for d, h in ((1, 11), (1, 16), (2, 11))]
    return render(request, "company_opening.html", {
        "user": user, "o": o, "cands": cands, "pipeline": pipeline, "counts": counts,
        "link": recruiting.link, "first_name": recruiting.first_name,
        "uploaded": [sc for sc in pipeline if sc.source == "uploaded" and sc.stage == "invited"],
        "default_slots": [d.strftime("%Y-%m-%dT%H:%M") for d in default_slots]})


@router.post("/openings/{opening_id}/screen")
def screen_network(request: Request, opening_id: int, student_ids: list[int] = Form([]),
                   user: User = Depends(require_company), s: Session = Depends(get_db)):
    o = _own_opening(s, user, opening_id)
    fit = {p.user_id: sc for p, sc, _ in actions.candidates_for_opening(s, o, limit=500)}
    ids = [i for i in student_ids if i in fit]  # only students who actually fit this opening
    n = recruiting.invite_network(s, o, ids, fit)
    flash(request, f"Sent the AI interview to {n} candidate{'s' if n != 1 else ''}. Scores appear here as they finish.")
    return RedirectResponse(f"/company/openings/{o.id}", 303)


@router.post("/openings/{opening_id}/upload")
def upload(request: Request, opening_id: int, candidates: str = Form(""), user: User = Depends(require_company),
           s: Session = Depends(get_db)):
    o = _own_opening(s, user, opening_id)
    added, skipped = recruiting.upload_candidates(s, o, candidates[:200_000])
    flash(request, f"Added {added}." + (f" Skipped {skipped} (no email, or already added)." if skipped else "")
          + " Send each person their interview link below.")
    return RedirectResponse(f"/company/openings/{o.id}#uploaded", 303)


@router.get("/openings/{opening_id}/links.csv")
def links_csv(opening_id: int, user: User = Depends(require_company), s: Session = Depends(get_db)):
    o = _own_opening(s, user, opening_id)
    rows = s.scalars(select(Screening).where(Screening.opening_id == o.id, Screening.source == "uploaded")).all()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["name", "email", "interview_link", "stage", "score"])
    for sc in rows:
        w.writerow([sc.name, sc.email, recruiting.link(sc), sc.stage, sc.total_score if sc.total_score is not None else ""])
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="opening-{o.id}-links.csv"'})


def _own_screening(s: Session, user: User, screening_id: int) -> Screening:
    sc = s.get(Screening, screening_id)
    c = _company(s, user)
    if not sc or not c or sc.opening.company_id != c.id:
        raise HTTPException(404)
    return sc


@router.get("/screenings/{screening_id}")
def screening_report(request: Request, screening_id: int, user: User = Depends(require_company),
                     s: Session = Depends(get_db)):
    sc = _own_screening(s, user, screening_id)
    show_identity = recruiting.can_see_identity(s, sc)
    invite = None
    if sc.user_id:
        invite = s.scalars(select(InterviewInvite).where(InterviewInvite.opening_id == sc.opening_id,
                                                         InterviewInvite.user_id == sc.user_id)).first()
    draft = ""
    if sc.stage != "rejected":
        report = sc.task_report if sc.task_report.get("improve") else sc.interview_report
        draft = ai.write_rejection_feedback(sc.opening.profile, report)
    default_slots = [(datetime.now(IST) + timedelta(days=d)).replace(hour=h, minute=0, second=0, microsecond=0)
                     for d, h in ((1, 11), (1, 16), (2, 11))]
    return render(request, "company_screening.html", {
        "user": user, "sc": sc, "o": sc.opening, "p": s.get(Profile, sc.user_id) if sc.user_id else None,
        "show_identity": show_identity, "first": recruiting.first_name(sc), "invite": invite, "draft": draft,
        "link": recruiting.link(sc), "default_slots": [d.strftime("%Y-%m-%dT%H:%M") for d in default_slots]})


@router.post("/screenings/{screening_id}/decide")
def screening_decide(request: Request, screening_id: int, decision: str = Form(...), feedback: str = Form(""),
                     interview_score: str = Form(""), task_score: str = Form(""),
                     user: User = Depends(require_company), s: Session = Depends(get_db)):
    sc = _own_screening(s, user, screening_id)
    if decision == "shortlist":
        recruiting.shortlist(s, sc)
    elif decision == "reject":
        recruiting.reject(s, sc, feedback)
    elif decision == "score":
        def num(x):
            return int(x) if x.strip().isdigit() else None
        recruiting.set_manual_score(s, sc, num(interview_score), num(task_score))
    flash(request, "Saved.")
    return RedirectResponse(f"/company/screenings/{sc.id}", 303)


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
    flash(request, "Invite sent. The candidate picks a slot from their chat.")
    return RedirectResponse(f"/company/openings/{o.id}", 303)


@router.post("/invites/{invite_id}/outcome")
def outcome(request: Request, invite_id: int, outcome: str = Form(...), feedback: str = Form(""),
            back: str = Form(""), user: User = Depends(require_company), s: Session = Depends(get_db)):
    inv = s.get(InterviewInvite, invite_id)
    c = _company(s, user)
    if not inv or not c or inv.opening.company_id != c.id:
        raise HTTPException(404)
    dest = back if back.startswith("/") and not back.startswith("//") else f"/company/openings/{inv.opening_id}"
    if outcome == "not_selected" and len(feedback.strip()) < 15:
        flash(request, "Tell the candidate why in a sentence or two. They see exactly what you write.")
        return RedirectResponse(dest, 303)
    actions.record_outcome(s, inv, outcome, feedback)
    flash(request, "Saved. The candidate has been told.")
    return RedirectResponse(dest, 303)


@router.get("/invites/{invite_id}/resume")
def resume(invite_id: int, user: User = Depends(require_company), s: Session = Depends(get_db)):
    inv = s.get(InterviewInvite, invite_id)
    c = _company(s, user)
    if not inv or not c or inv.opening.company_id != c.id or inv.status != "booked":
        raise HTTPException(404)
    from sonar import resumes

    p = s.get(Profile, inv.user_id)
    data = resumes.read(s, p.resume_path) if p else None
    if not data:
        raise HTTPException(404)
    name = (inv.user.name or "resume").replace('"', "")
    return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="{name}.pdf"'})
