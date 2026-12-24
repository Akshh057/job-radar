"""Tailor my resume: only ever from the person's own resume, and it asks for one when there is none."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from sonar import ai
from sonar.channels import bot
from sonar.db import session_scope
from sonar.models import ChannelLink, OutboxMessage
from sonar.settings import get_settings

from tests.factories import make_job, make_student
from tests.test_web import login, make_pdf

RESUME = ("Neha Verma. Marketing Executive at BrightLeaf Foods. Ran Instagram ads on Rs 1.5 lakh a month, cost per lead "
          "fell from Rs 210 to Rs 140. Wrote newsletters to 12,000 subscribers.")
GOOD = "Ran Instagram ads on Rs 1.5 lakh a month, cutting cost per lead from Rs 210 to Rs 140."


@pytest.fixture
def client():
    from sonar.web.app import create_app

    return TestClient(create_app())


@pytest.fixture
def model(monkeypatch):
    """A stand-in AI. `calls` holds what it was asked; `bullets` is what it answers."""
    monkeypatch.setattr(get_settings(), "gemini_api_key", "fake")
    monkeypatch.setattr(get_settings(), "ai_rpm", 0)
    box = SimpleNamespace(calls=[], bullets=[GOOD], missing=["Excel"], headline="Marketing Executive")

    def generate(**kw):
        box.calls.append(kw)
        return SimpleNamespace(parsed=ai.TailoredResume(headline=box.headline, bullets=list(box.bullets), missing_skills=list(box.missing)))

    ai._resting.clear()
    ai.set_client(SimpleNamespace(models=SimpleNamespace(generate_content=generate)))
    yield box
    ai.set_client(None)


def _student(resume):
    return {"name": "Neha", "email": "", "resume_text": resume, "resume_path": "", "skills": [], "career_profile": {}}


JOB = {"title": "Marketing Intern", "company": "Swiggy", "raw_text": "Influencer outreach, Excel."}


def test_no_resume_never_reaches_the_ai(model):
    assert ai.tailor_resume(_student(""), JOB) is None and ai.tailor_resume(_student("  \n"), JOB) is None
    ask = ai.write_referral_ask(_student(""), JOB, {"name": "Priya Shah"})
    assert "Attached" not in ask.body and "share my resume" in ask.body
    assert model.calls == []


def test_uses_the_fast_model_and_keeps_figures(model):
    tr = ai.tailor_resume(_student(RESUME), JOB)
    assert tr.bullets == [GOOD]
    assert [c["model"] for c in model.calls] == [get_settings().ai_model_fast]


def test_a_bullet_with_a_figure_not_in_the_resume_is_dropped(model):
    model.bullets = [GOOD, "Grew sales by 45% in 3 months.", "Wrote newsletters to 12000 subscribers."]
    assert ai.tailor_resume(_student(RESUME), JOB).bullets == [GOOD, "Wrote newsletters to 12000 subscribers."]
    model.bullets = ["Grew sales by 45%."]
    assert ai.tailor_resume(_student(RESUME), JOB) is None


def test_only_lists_skills_the_post_really_asks_for(model):
    model.missing = ["Excel", "TikTok", "influencer outreach", "newsletters", "C++", ""]
    job = {**JOB, "raw_text": "Influencer outreach, Excel, newsletters. No C++ needed."}
    assert ai.tailor_resume(_student(RESUME), job).missing_skills == ["Excel", "influencer outreach", "C++"]


def test_a_skill_the_job_wants_is_never_claimed(model):
    """The live model wrote 'Instagram management and MS Excel analysis' for a resume with no Excel."""
    model.headline = "Marketing Executive experienced in Instagram ads and MS Excel analysis"
    model.missing = ["MS Excel"]
    model.bullets = [GOOD, "Tracked Instagram ads in MS Excel.", "Built dashboards in Python."]
    tr = ai.tailor_resume(_student(RESUME), JOB)
    assert tr.headline == "" and tr.bullets == [GOOD]
    model.headline = "Marketing Executive skilled in Instagram ads and newsletters"
    assert ai.tailor_resume(_student(RESUME), JOB).headline == model.headline


def test_padding_is_dropped_but_rewording_is_kept(model):
    ok = "Managed Instagram ads on Rs 1.5 lakh monthly, reducing cost per lead from Rs 210 to Rs 140."
    model.bullets = [ok, "Wrote newsletters to 12,000 subscribers, expanding brand reach and driving customer engagement."]
    assert ai.tailor_resume(_student(RESUME), JOB).bullets == [ok]


def test_page_asks_for_a_resume_then_shows_the_result(client, model):
    make_student(email="neha@example.com", name="Neha Verma", chat=None, resume_text="", skills=[])
    jid = make_job()
    login(client, "neha@example.com")
    page = client.get(f"/app/jobs/{jid}/tailor").text
    assert "Add your resume first" in page and f'value="/app/jobs/{jid}/tailor"' in page
    assert "Copy bullets" not in page and "Nothing added" not in page and model.calls == []
    r = client.post("/app/resume/upload", data={"next": f"/app/jobs/{jid}/tailor"},
                    files={"resume": ("cv.pdf", make_pdf(RESUME), "application/pdf")})
    assert str(r.url).endswith(f"/app/jobs/{jid}/tailor")
    assert "Resume added." in r.text and "under Matches" not in r.text
    assert "cutting cost per lead from Rs 210 to Rs 140" in r.text and "Copy bullets" in r.text
    assert "Add your resume first" not in r.text


def test_chat_button_asks_for_a_resume_too(model):
    uid = make_student(email="chat@example.com", resume_text="")
    jid = make_job()
    with session_scope() as s:
        link = s.scalars(select(ChannelLink).where(ChannelLink.user_id == uid)).one()
        bot._handle_button(s, link, uid, f"t:{jid}", "k1")
    with session_scope() as s:
        sent = s.scalars(select(OutboxMessage).where(OutboxMessage.user_id == uid)).one().payload
    assert "Add your resume first" in sent["text"] and f"/app/jobs/{jid}/tailor" in str(sent["links"])
    assert model.calls == []
