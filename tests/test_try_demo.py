"""Zero-signup homepage demo (/try) and human no-slop email style."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from sonar import ai
from sonar.db import session_scope
from sonar.models import Profile, User

from tests.factories import make_job
from tests.test_web import make_pdf


@pytest.fixture
def client():
    from sonar.web.app import create_app

    return TestClient(create_app())


def test_clean_human_text_strips_apostrophes_commas_and_slop_punctuation():
    raw = "Hi Rahul,\n\nI'm Akshat — I've built a FastAPI queue, and I don't miss deadlines! Let's chat; it's quick."
    out = ai.clean_human_text(raw)
    for bad in (",", "'", "’", ";", "—", "–", "!"):
        assert bad not in out
    assert "I am Akshat" in out
    assert "I have built a FastAPI queue" in out
    assert "do not miss deadlines" in out
    assert "Let us chat" in out
    assert "it is quick" in out


def test_template_application_is_human_no_commas_no_apostrophes():
    student = {
        "name": "Akshat Singh",
        "skills": ["python", "fastapi", "postgres"],
        "resume_text": (
            "Akshat Singh\n"
            "- Built a live job scraper and queue in Python and Postgres handling 16k posts a week\n"
            "B.Tech CSE 2026"
        ),
    }
    job = {
        "title": "Backend Engineer",
        "company": "Razorpay",
        "poster_name": "Neha Rao",
        "raw_text": "Hiring Backend Engineer in Python and Postgres",
    }
    em = ai._template_application(student, job)
    for text in (em.subject, em.body):
        for bad in (",", "'", "’", ";", "—", "–", "!"):
            assert bad not in text
    assert "Hey Neha" in em.body
    assert "Built a live job scraper" in em.body
    assert "Razorpay" in em.body
    assert "Akshat" in em.body


def test_try_demo_with_text_matches_jobs_and_writes_nothing_to_db(client):
    j1 = make_job(
        url="https://linkedin.com/posts/razorpay-be-1",
        title="Backend Engineer",
        company="Razorpay",
        role_category="software",
        job_type="full_time",
        level="fresher",
        skills=["python", "fastapi", "postgres"],
        direct_email="neha@razorpay.com",
        poster_name="Neha Rao",
        is_hidden=True,
    )
    j2 = make_job(
        url="https://linkedin.com/posts/zepto-be-2",
        title="Python Developer",
        company="Zepto",
        role_category="software",
        job_type="full_time",
        level="fresher",
        skills=["python", "django"],
        direct_email="dev@zepto.in",
        poster_name="Arjun",
        is_hidden=True,
    )
    assert client.get("/").status_code == 200
    assert 'data-try-form' in client.get("/").text

    r = client.post("/try", data={
        "name": "Akshat",
        "market": "india",
        "about": "Python FastAPI Postgres. Built a payment queue handling 20k requests a day.",
    })
    assert r.status_code == 200
    data = r.json()
    assert len(data["matches"]) == 2
    assert data["email"]["job_id"] in (j1, j2)
    assert data["email"]["to_masked"].startswith("…@")
    assert "neha@razorpay.com" not in str(data)  # raw email stays hidden before login
    for bad in (",", "'", "’", ";", "—", "–", "!"):
        assert bad not in data["email"]["subject"]
        assert bad not in data["email"]["body"]
    assert "20k requests a day" in data["email"]["body"]

    # Clicking the second match rewrites the email for that job.
    other = j2 if data["email"]["job_id"] == j1 else j1
    r2 = client.post("/try", data={
        "name": "Akshat",
        "market": "india",
        "about": "Python FastAPI Postgres. Built a payment queue handling 20k requests a day.",
        "job_id": other,
    })
    assert r2.status_code == 200 and r2.json()["email"]["job_id"] == other

    # Zero database side effects.
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(User)) == 0
        assert s.scalar(select(func.count()).select_from(Profile)) == 0


def test_try_demo_accepts_pdf_and_rejects_empty(client):
    make_job(
        url="https://linkedin.com/posts/stripe-us-1",
        title="Backend Engineer",
        company="Stripe",
        market="us",
        location="San Francisco",
        cities=["San Francisco"],
        role_category="software",
        job_type="full_time",
        skills=["python", "go"],
        direct_email="hiring@stripe.com",
        is_hidden=True,
    )
    assert client.post("/try", data={"about": "hi"}).status_code == 400
    pdf = make_pdf("Sam Patel\nBackend Engineer. Built a Go and Python billing service for 50k users.")
    r = client.post(
        "/try",
        files={"resume": ("sam.pdf", pdf, "application/pdf")},
        data={"market": "us"},
    )
    assert r.status_code == 200
    em = r.json()["email"]
    assert "Stripe" in em["subject"]
    assert "Sam" in em["body"]
    assert "," not in em["body"] and "'" not in em["body"]
