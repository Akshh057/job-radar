"""Company AI recruiting: brief -> profile -> AI interview -> task -> shortlist / feedback."""

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from sonar import ai
from sonar.db import session_scope
from sonar.models import CompanyLead, Screening
from sonar.settings import get_settings

from tests.conftest import drain
from tests.factories import make_student
from tests.test_web import client, login, make_opening  # noqa: F401  (fixture)


class FakeGemini:
    """Returns a queued structured result per call."""

    def __init__(self, results):
        self.results = list(results)
        self.models = SimpleNamespace(generate_content=self._gen)

    def _gen(self, **kw):
        return SimpleNamespace(parsed=self.results.pop(0))


@pytest.fixture
def ai_on(monkeypatch):
    monkeypatch.setattr(get_settings(), "gemini_api_key", "k")
    monkeypatch.setattr(get_settings(), "ai_rpm", 0)
    yield
    ai.set_client(None)


def grade(overall, improve=("Use numbers from your projects",)):
    return ai.InterviewGrade(
        criteria=[ai.CriterionScore(name="Evidence", score=4, evidence="Cited a dashboard project")],
        overall=overall, summary="Solid.", strengths=["Clear SQL example"], improve=list(improve), red_flags=[])


def company_with_opening(client, assessment=False):
    login(client, "hr@acme.example", role="company", name="Acme HR")
    client.post("/company/setup", data={"name": "Acme"})
    r = make_opening(client, assessment=assessment)
    return int(r.headers["location"].rsplit("/", 1)[1])


def answer_all(client, token, n=2, pasted=False):
    for i in range(n):
        client.post(f"/screen/{token}/answer", data={"idx": i, "answer": f"Answer {i} with a real example.",
                                                    "secs": 95, "pasted": "true" if pasted and i == 0 else ""})


def test_full_pipeline_network_student(client, sent_telegram, ai_on):
    sid = make_student(email="riya@example.com", resume_summary="Built SQL dashboards.")
    oid = company_with_opening(client, assessment=True)
    page = client.get(f"/company/openings/{oid}")
    assert "Riya" in page.text and "riya@example.com" not in page.text

    client.post(f"/company/openings/{oid}/screen", data={"student_ids": [sid]})
    drain()
    assert "wants to interview you" in sent_telegram[-1]["text"]
    with session_scope() as s:
        sc = s.scalars(select(Screening)).one()
        token, sc_id = sc.token, sc.id

    ai.set_client(FakeGemini([grade(78), ai.TaskGrade(score=82, summary="Good.", strengths=[], improve=[])]))
    assert "Start the interview" in client.get(f"/screen/{token}").text
    answer_all(client, token, pasted=True)
    # A replayed first answer must not change anything.
    client.post(f"/screen/{token}/answer", data={"idx": 0, "answer": "rewritten", "secs": 1})
    drain()
    with session_scope() as s:
        sc = s.get(Screening, sc_id)
        assert sc.interview_score == 78 and sc.stage == "task_sent"
        assert sc.answers[0]["pasted"] is True and sc.answers[0]["a"].startswith("Answer 0")
    assert "One task to go" in client.get(f"/screen/{token}").text
    client.post(f"/screen/{token}/task", data={"answer": "SELECT ... three queries with joins and reasoning."})
    drain()
    with session_scope() as s:
        sc = s.get(Screening, sc_id)
        assert sc.task_score == 82 and sc.stage == "shortlisted" and sc.total_score == 80
    assert any("shortlist" in m["text"] for m in sent_telegram)

    report = client.get(f"/company/screenings/{sc_id}").text
    assert "Cited a dashboard project" in report and "pasted" in report
    assert "riya@example.com" not in report  # still private until the final round is booked


def test_below_bar_gets_feedback_on_reject(client, sent_telegram, ai_on):
    sid = make_student(email="arun@example.com")
    oid = company_with_opening(client)
    client.post(f"/company/openings/{oid}/screen", data={"student_ids": [sid]})
    with session_scope() as s:
        sc = s.scalars(select(Screening)).one()
        token, sc_id = sc.token, sc.id
    ai.set_client(FakeGemini([grade(40, improve=["Answer the question asked"])]))
    answer_all(client, token)
    drain()
    with session_scope() as s:
        assert s.get(Screening, sc_id).stage == "interviewed"  # below pass mark: waits for the company
    draft = client.get(f"/company/screenings/{sc_id}").text
    assert "Answer the question asked" in draft  # AI feedback pre-filled for the company
    client.post(f"/company/screenings/{sc_id}/decide", data={"decision": "reject", "feedback": ""})
    drain()
    assert "Answer the question asked" in sent_telegram[-1]["text"]
    assert "Answer the question asked" in client.get(f"/screen/{token}").text


def test_uploaded_applicants_and_no_ai_fallback(client):
    oid = company_with_opening(client)
    client.post(f"/company/openings/{oid}/upload",
                data={"candidates": "Asha Rao, asha@example.com\nnot-an-email\nasha@example.com\nbob@example.com"})
    with session_scope() as s:
        rows = s.scalars(select(Screening).order_by(Screening.id)).all()
        assert [r.email for r in rows] == ["asha@example.com", "bob@example.com"] and rows[0].name == "Asha Rao"
        token, sc_id = rows[0].token, rows[0].id
    assert "asha@example.com" in client.get(f"/company/openings/{oid}/links.csv").text
    answer_all(client, token)
    drain()
    with session_scope() as s:
        sc = s.get(Screening, sc_id)
        assert sc.stage == "interviewed" and sc.interview_score is None  # AI off: score by hand
    client.post(f"/company/screenings/{sc_id}/decide", data={"decision": "score", "interview_score": "70"})
    with session_scope() as s:
        assert s.get(Screening, sc_id).stage == "shortlisted"
    assert "asha@example.com" in client.get(f"/company/screenings/{sc_id}").text  # their own applicant


def test_other_company_cannot_see_pipeline(client):
    oid = company_with_opening(client)
    client.post(f"/company/openings/{oid}/upload", data={"candidates": "x@example.com"})
    with session_scope() as s:
        sc_id = s.scalars(select(Screening)).one().id
    client.post("/logout")
    login(client, "hr@other.example", role="company")
    client.post("/company/setup", data={"name": "Other"})
    assert client.get(f"/company/openings/{oid}").status_code == 404
    assert client.get(f"/company/screenings/{sc_id}").status_code == 404
    assert client.get("/screen/not-a-real-token").status_code == 404


def test_questions_lock_once_someone_starts(client):
    oid = company_with_opening(client)
    client.post(f"/company/openings/{oid}/upload", data={"candidates": "x@example.com"})
    with session_scope() as s:
        token = s.scalars(select(Screening)).one().token
    client.post(f"/screen/{token}/answer", data={"idx": 0, "answer": "First answer here.", "secs": 30})
    data = {"title": "Growth Associate", "questions": "Totally new question?\nAnother?",
            "rubric": "Evidence: examples", "pass_score": "60"}
    client.post(f"/company/openings/{oid}/profile", data=data)
    with session_scope() as s:
        sc = s.scalars(select(Screening)).one()
        assert sc.opening.profile["questions"][0] == "Tell us about a project."


def test_company_lead_form(client):
    assert "Talk to us" in client.get("/for-companies").text
    client.post("/for-companies/talk", data={"name": "Asha", "email": "asha@acme.example", "company": "Acme",
                                             "need": "screen_pile", "hires": "6–20"})
    with session_scope() as s:
        assert s.scalars(select(CompanyLead)).one().need == "screen_pile"
