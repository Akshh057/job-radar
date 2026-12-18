"""Zero-signup homepage demo (/try): PDF-only, cached, rate-limited, and human no-slop email style."""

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


def test_homepage_makes_no_5_seconds_claim_and_asks_for_no_skills(client):
    # The homepage no longer carries the /try demo form (the sonar homepage, 2026-12-18); /try itself stays.
    html = client.get("/").text
    assert 'name="about"' not in html
    assert "Skills and one thing you built" not in html
    assert "in 5 seconds" not in html.lower()
    assert "data-try-copy" not in html


def test_try_demo_pdf_only_returns_all_emails_caches_and_writes_nothing_to_db(client):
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
    pdf = make_pdf(
        "Akshat Singh\n"
        "Backend Engineer - Python FastAPI Postgres.\n"
        "Built a payment queue handling 20k requests a day with zero double sends."
    )

    r = client.post(
        "/try",
        files={"resume": ("akshat.pdf", pdf, "application/pdf")},
        data={"name": "Akshat", "market": "india"},
    )
    assert r.status_code == 200
    data = r.json()
    assert len(data["matches"]) == 2
    assert set(data["emails"].keys()) == {j1, j2}
    assert data["email"]["job_id"] in (j1, j2)
    assert data["email"]["to_masked"].startswith("…@")
    assert "neha@razorpay.com" not in str(data)  # raw email stays hidden before login
    for em in data["emails"].values():
        for bad in (",", "'", "’", ";", "—", "–", "!"):
            assert bad not in em["subject"]
            assert bad not in em["body"]
    assert "20k requests a day" in data["email"]["body"]

    # Repeat call with the exact same PDF hits the server cache (instant, no extra AI or rate-limit burn).
    other = j2 if data["email"]["job_id"] == j1 else j1
    r2 = client.post(
        "/try",
        files={"resume": ("akshat.pdf", pdf, "application/pdf")},
        data={"name": "Akshat", "market": "india", "job_id": other},
    )
    assert r2.status_code == 200
    assert r2.json()["cached"] is True
    assert r2.json()["email"]["job_id"] == other

    # Zero database side effects.
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(User)) == 0
        assert s.scalar(select(func.count()).select_from(Profile)) == 0


def test_try_demo_rejects_missing_pdf_honeypot_non_pdf_and_enforces_rate_limit(client):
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
    # Missing PDF is rejected.
    assert client.post("/try", data={"market": "us"}).status_code == 400
    # Honeypot filled by a bot is rejected.
    valid_pdf = make_pdf("Sam Patel\nBackend Engineer. Built a Go and Python billing service for 50k users.")
    assert client.post(
        "/try",
        files={"resume": ("sam.pdf", valid_pdf, "application/pdf")},
        data={"market": "us", "website": "https://spam.example"},
    ).status_code == 400
    # Non-PDF bytes are rejected.
    assert client.post(
        "/try",
        files={"resume": ("fake.pdf", b"not a pdf at all", "application/pdf")},
        data={"market": "us"},
    ).status_code == 400

    # Strict per-IP anti-abuse rate limit: 3 distinct previews allowed per 10 min, 4th returns 429 JSON.
    for i in range(3):
        pdf_i = make_pdf(f"Sam Patel {i}\nBackend Engineer. Built a Go and Python billing service for {50 + i}k users.")
        res = client.post(
            "/try",
            files={"resume": (f"sam_{i}.pdf", pdf_i, "application/pdf")},
            data={"market": "us"},
        )
        assert res.status_code == 200
        assert "Stripe" in res.json()["email"]["subject"]

    pdf_4 = make_pdf("Sam Patel 4\nBackend Engineer. Built a Go and Python billing service for 99k users.")
    blocked = client.post(
        "/try",
        files={"resume": ("sam_4.pdf", pdf_4, "application/pdf")},
        data={"market": "us"},
    )
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers
    assert "Sign in free" in blocked.json()["error"]
