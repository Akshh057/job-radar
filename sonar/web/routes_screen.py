"""Candidate side of the AI interview. The token in the URL is the only credential,
so these pages work from a chat link or an email without signing in."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonar.db import get_db
from sonar.models import Screening
from sonar.services import recruiting
from sonar.web.deps import render

router = APIRouter(prefix="/screen")


def _screening(s: Session, token: str, lock: bool = False) -> Screening:
    if not token or len(token) > 64:
        raise HTTPException(404)
    q = select(Screening).where(Screening.token == token)
    if lock:
        q = q.with_for_update()
    sc = s.scalars(q).first()
    if not sc or (sc.opening.status != "open" and sc.stage in ("invited", "interviewing")):
        raise HTTPException(404)
    return sc


@router.get("/{token}")
def screen(request: Request, token: str, start: bool = False, s: Session = Depends(get_db)):
    sc = _screening(s, token)
    qs = recruiting.questions(sc)
    ctx = {"sc": sc, "o": sc.opening, "token": token, "total": len(qs), "robots": "noindex"}
    if sc.stage == "invited" and not start:
        return render(request, "screen_intro.html", ctx)
    if sc.stage in ("invited", "interviewing"):
        idx = len(sc.answers)
        return render(request, "screen_question.html", {**ctx, "idx": idx, "question": qs[idx]})
    if sc.stage == "task_sent":
        return render(request, "screen_task.html", ctx)
    return render(request, "screen_done.html", ctx)


@router.post("/{token}/answer")
def answer(token: str, idx: int = Form(...), answer: str = Form(""), secs: int = Form(0), pasted: bool = Form(False),
           s: Session = Depends(get_db)):
    sc = _screening(s, token, lock=True)
    if answer.strip():
        recruiting.record_answer(s, sc, idx, answer, secs, pasted)
    return RedirectResponse(f"/screen/{token}", 303)


@router.post("/{token}/task")
def task(token: str, answer: str = Form(""), s: Session = Depends(get_db)):
    sc = _screening(s, token, lock=True)
    recruiting.submit_task(s, sc, answer)
    return RedirectResponse(f"/screen/{token}", 303)
