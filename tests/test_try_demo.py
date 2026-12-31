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
    html = client.get("/").text
    assert "data-try-form" in html and "data-try-loading" in html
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


def test_try_demo_never_matches_teaching_or_non_tech_open_roles_for_edtech_software_engineer(client):
    from sonar import career, matching
    from sonar.models import Job, Profile

    j_tech = make_job(
        url="https://linkedin.com/posts/cisco-swe-1",
        title="IT Software Engineer",
        company="Cisco",
        location="Bengaluru",
        cities=["Bengaluru"],
        role_category="software",
        job_type="full_time",
        level="experienced",
        skills=["react", "node.js", "typescript"],
        direct_email="jobs@talentjobora.com",
        is_hidden=True,
    )
    j_tech_board = make_job(
        url="https://careers.acme.in/fullstack-2",
        title="Senior Full-Stack Engineer",
        company="Acme Fintech",
        location="Bengaluru",
        cities=["Bengaluru"],
        role_category="software",
        job_type="full_time",
        level="experienced",
        skills=["typescript", "react", "golang"],
        direct_email="",
        is_hidden=False,
    )
    j_teaching = make_job(
        url="https://linkedin.com/posts/brightpath-teaching-1",
        title="Teaching and Non-Teaching Positions",
        company="Bright Path Education Solution",
        location="Delhi",
        cities=["Delhi"],
        field="tech",  # even a stale DB row misclassified as tech must be blocked
        role_category="other",
        job_type="full_time",
        level="",
        skills=[],
        direct_email="hr@brightpath.in",
        raw_text="Hiring teachers and non-teaching staff for Delhi school campus. Curriculum planning and tutoring.",
        is_hidden=True,
    )
    j_open = make_job(
        url="https://linkedin.com/posts/brightpath-open-2",
        title="Open role",
        company="Bright Path Education Solution",
        location="Noida",
        cities=["Noida"],
        role_category="other",
        job_type="full_time",
        level="",
        skills=[],
        direct_email="careers@brightpath.in",
        raw_text="Multiple openings at Bright Path Education Solution Noida campus. Send your CV.",
        is_hidden=True,
    )

    resume_text = (
        "Akshat Singh\n"
        "Full-Stack Engineer - React, SvelteKit, TypeScript.\n"
        "Summary: Full-stack engineer with 4+ years building fast web products in fintech, edtech and video.\n"
        "Founding Engineer, PrepAngel (May 2022 - present): Built an exam-prep platform with SvelteKit, "
        "React, Node.js, Golang and Postgres.\n"
        "Skills: TypeScript, React, SvelteKit, Node.js, Golang, PostgreSQL, AWS."
    )

    # Even with job_field="" (All jobs), a tech-only profile must block non-tech "other" jobs.
    cp = career.analyze_resume(resume_text)
    p = Profile(
        user_id=0,
        roles=(cp.get("roles") or [])[:4],
        tracks=(cp.get("tracks") or [])[:4],
        markets=["india"],
        job_types=["internship", "full_time"],
        remote_ok=True,
        job_field="",
        skills=cp.get("core_skills") or [],
        experience_years=4,
        resume_text=resume_text,
        career_profile=cp,
    )
    with session_scope() as s:
        assert matching.score(s.get(Job, j_teaching), p).blocked == "not a tech role"
        assert matching.score(s.get(Job, j_open), p).blocked == "not a tech role"

    pdf = make_pdf(resume_text)
    r = client.post(
        "/try",
        files={"resume": ("akshat.pdf", pdf, "application/pdf")},
        data={"name": "Akshat", "market": "india"},
    )
    assert r.status_code == 200
    match_ids = [m["id"] for m in r.json()["matches"]]
    assert j_teaching not in match_ids
    assert j_open not in match_ids
    assert j_tech in match_ids
    assert j_tech_board in match_ids



def test_match_page_counts_every_job_that_fits_and_offers_the_plan_paid_once(client, monkeypatch):
    from sonar import payments

    monkeypatch.setattr(payments, "enabled", lambda key: True)
    for i in range(6):
        make_job(url=f"https://boards.greenhouse.io/co{i}/jobs/{i}", title=f"Backend Engineer {'ABCDEF'[i]}", company=f"Company {'ABCDEF'[i]}",
                 role_category="software", job_type="full_time", level="fresher", skills=["python", "fastapi", "postgres"],
                 direct_email="hr@co0.com" if i == 0 else "", is_hidden=i == 0)
    page = client.get("/match")
    assert page.status_code == 200 and "data-try-form" in page.text and page.text.count("<h1") == 1
    pdf = make_pdf("Riya Shah\nBackend Engineer - Python FastAPI Postgres.\nBuilt a payment queue handling 20k requests a day.")

    def ask(country):
        r = client.post("/try", files={"resume": ("r.pdf", pdf, "application/pdf")}, data={"market": "any"}, headers={"cf-ipcountry": country})
        assert r.status_code == 200, r.text
        return r.json()

    d = ask("IN")
    assert (d["total"], d["with_email"], len(d["matches"]), len(d["more"])) == (6, 1, 3, 3)
    assert d["offer"]["plan"] == "starter" and "hr@co0.com" not in str(d)
    again = ask("NG")  # the stored answer, with the price for this visitor's country
    assert again["cached"] and again["offer"]["plan"] == "starter_usd"
    assert "/match" in client.get("/sitemap.xml").text or "/match" in client.get("/sitemap-pages.xml").text


def test_job_page_points_signed_out_visitors_to_the_resume_check(client):
    job = make_job(url="https://boards.greenhouse.io/zed/jobs/9", title="Data Analyst", company="Zed", role_category="data")
    assert 'href="/match"' in client.get(f"/jobs/{job}").text
