"""Applying without the Gmail permission: the person opens our drafted email in their own
Gmail (or any mail app), attaches their resume, sends it, and tells us it went out."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from sonar.db import get_db
from sonar.models import Application, ResumeFile, User
from sonar.web.deps import flash, require_user

router = APIRouter(prefix="/app")


@router.get("/resume/file")
def my_resume(request: Request, user: User = Depends(require_user), s: Session = Depends(get_db)):
    f = s.get(ResumeFile, user.id)
    if not f:
        flash(request, "Upload your resume first; then you can download it to attach.")
        return RedirectResponse("/app/resume", 303)
    name = "".join(c for c in (user.name or "resume") if c.isalnum() or c in " -_").strip().replace(" ", "_") or "resume"
    return Response(f.data, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}_Resume.pdf"'})


@router.post("/applications/{app_id}/sent-myself")
def sent_myself(request: Request, app_id: int, subject: str = Form(""), body: str = Form(""),
                user: User = Depends(require_user), s: Session = Depends(get_db)):
    app = s.get(Application, app_id)
    if not app or app.user_id != user.id:
        raise HTTPException(404)
    if app.status in ("draft", "failed"):
        if subject.strip() and body.strip():
            app.subject, app.body = subject[:300], body
        app.status, app.sent_at = "sent", datetime.now(timezone.utc)
        flash(request, "Marked as applied. Good luck! Mark replies here so your tracker stays right.")
    return RedirectResponse(f"/app/applications/{app.id}", 303)
