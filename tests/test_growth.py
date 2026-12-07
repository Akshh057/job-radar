"""Invite a friend, and the founders' list of companies to contact."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from sonar.db import session_scope
from sonar.models import LeadOutreach, Match, User
from sonar.services import plans
from sonar.settings import get_settings

from tests.factories import make_job, make_student
from tests.test_web import make_pdf


@pytest.fixture
def client():
    from sonar.web.app import create_app

    return TestClient(create_app())


def login(client, email, name="Test User"):
    r = client.post("/auth/dev", data={"email": email, "name": name, "role": "student", "next": "/app"},
                    follow_redirects=False)
    assert r.status_code == 303


def upload_resume(client):
    pdf = make_pdf("Aman Gupta. BTech CSE 2026. Python, SQL, React. Built a campus food ordering app with 2,000 users.")
    r = client.post("/app/onboarding", files={"resume": ("cv.pdf", pdf, "application/pdf")},
                    data={"roles": ["data"], "job_types": ["internship"]}, follow_redirects=False)
    assert r.status_code == 303


# ---------------------------------------------------------------- invite a friend

def test_invited_friend_who_uploads_a_resume_earns_the_inviter_more_applications(client):
    login(client, "riya@example.com", "Riya Sharma")
    page = client.get("/app/settings")
    assert "Invite friends" in page.text
    with session_scope() as s:
        riya = s.scalars(select(User).where(User.email == "riya@example.com")).one()
        code, riya_id = riya.invite_code, riya.id
        assert code and plans.daily_limit(riya) == 10
    assert f"/i/{code}" in page.text

    friend = TestClient(client.app)
    assert friend.get(f"/i/{code}", follow_redirects=False).headers["location"] == "/"
    login(friend, "aman@example.com", "Aman Gupta")
    with session_scope() as s:
        aman = s.scalars(select(User).where(User.email == "aman@example.com")).one()
        assert aman.invited_by_id == riya_id and aman.ref_source == "invite"
        assert s.get(User, riya_id).bonus_applies == 0   # nothing until a resume is uploaded

    upload_resume(friend)
    upload_resume(friend)   # a second upload doesn't pay twice
    with session_scope() as s:
        riya = s.get(User, riya_id)
        assert riya.bonus_applies == get_settings().invite_bonus_applies
        assert plans.daily_limit(riya) == 10 + get_settings().invite_bonus_applies
    assert "1 friend joined" in client.get("/app/settings").text


def test_bonus_never_lifts_the_daily_safety_cap():
    with session_scope() as s:
        u = User(email="x@example.com", bonus_applies=500)
        assert plans.daily_limit(u) == get_settings().max_auto_applies_per_day


def test_unknown_invite_code_links_nobody(client):
    assert client.get("/i/nope", follow_redirects=False).status_code == 303
    login(client, "solo@example.com")
    with session_scope() as s:
        assert s.scalars(select(User).where(User.email == "solo@example.com")).one().invited_by_id is None


# ---------------------------------------------------------------- companies to contact

def test_leads_list_companies_hiring_freshers_with_matched_students_and_a_message(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_emails", "founder@example.com")
    swiggy = make_job("https://www.linkedin.com/posts/swiggy-1", poster_name="Neha Rao",
                      poster_url="https://www.linkedin.com/in/neha", poster_title="Talent at Swiggy")
    make_job("https://www.linkedin.com/posts/senior-1", company="Bigco", title="Staff Engineer",
             level="experienced", job_type="full_time")
    make_job("https://www.linkedin.com/posts/old-1", company="Oldco",
             created_at=datetime.now(timezone.utc) - timedelta(days=20))
    with session_scope() as s:
        for i in range(3):
            uid = make_student(email=f"s{i}@example.com", chat=str(2000 + i))
            s.add(Match(user_id=uid, job_id=swiggy, score=80, reasons=[]))

    login(client, "founder@example.com", "Akshat Singh")
    r = client.get("/admin/leads")
    assert r.status_code == 200
    assert "Swiggy" in r.text and "3 matched" in r.text
    assert "Hi Neha," in r.text and "3 job seekers on HiringSonar already match it" in r.text
    assert "Akshat, HiringSonar" in r.text and "mailto:hr@swiggy.in" in r.text
    assert "Bigco" not in r.text and "Oldco" not in r.text

    r = client.post("/admin/leads/mark", data={"company_key": "swiggy", "company": "Swiggy", "job_id": swiggy,
                                               "status": "contacted"}, follow_redirects=False)
    assert r.status_code == 303
    page = client.get("/admin/leads").text
    assert "Already handled" in page and "Mark contacted" not in page
    with session_scope() as s:
        assert s.get(LeadOutreach, "swiggy").status == "contacted"


def test_leads_page_is_admin_only(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_emails", "founder@example.com")
    login(client, "student@example.com")
    assert client.get("/admin/leads").status_code == 404
    assert client.post("/admin/leads/mark", data={"company_key": "x"}).status_code == 404
