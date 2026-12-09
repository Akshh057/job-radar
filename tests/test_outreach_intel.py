"""Tests for unslop outbound writing, project-level CV proof-point matching,
manager_finder poster-name verification, source-grounded company_briefs,
and recently funded startup discovery + UI badges."""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from sonar import ai, career, ingest
from sonar.db import session_scope
from sonar.models import CompanyBrief, Job, Profile, User
from sonar.services import actions, company_intel, manager_finder
from sonar.settings import get_settings
from sonar.sources import boards, funded

from tests.factories import make_job


@pytest.fixture
def client():
    from sonar.web.app import create_app

    return TestClient(create_app())


# ---------------------------------------------------------------- 1. Unslop outbound writing


def test_clean_human_text_strips_markdown_and_ai_slop_punctuation():
    raw = (
        "## Quick note\n\n"
        "- Built **FastAPI** + *Postgres* queue at [Acme](https://acme.example)!\n"
        "I'm thrilled — let's chat; it's quick, right?"
    )
    out = ai.clean_human_text(raw)
    for bad in ("**", "*", "##", "[", "]", "(https://", ",", "'", "’", ";", "—", "–", "!"):
        assert bad not in out
    assert "Built FastAPI + Postgres queue at Acme" in out
    assert "I am thrilled" in out
    assert "let us chat" in out
    assert "right?" in out


def test_referral_followup_and_cold_kit_are_unslopped(monkeypatch):
    student = {
        "name": "Akshat Singh",
        "skills": ["python", "postgres"],
        "resume_text": (
            "EXPERIENCE\n"
            "- Built a Postgres job queue in Python processing 50k tasks a day with zero double sends\n"
        ),
    }
    job_dict = {
        "title": "Backend Engineer",
        "company": "Razorpay",
        "raw_text": "Hiring Backend Engineer with Python and Postgres",
        "post_url": "https://boards.greenhouse.io/razorpay/jobs/1",
    }
    ref = {"name": "Priya Nair", "headline": "Staff Engineer at Razorpay", "evidence": "Happy to refer"}

    em = ai.write_referral_ask(student, job_dict, ref, by_email=True)
    for text in (em.subject, em.body):
        for bad in (",", "'", "’", ";", "—", "–", "!", "**"):
            assert bad not in text
    assert "Hey Priya" in em.body
    assert "50k tasks a day" in em.body
    assert "would be grateful" not in em.body.lower()

    fu = ai.write_followup(student, job_dict, "Original body", 1)
    for bad in (",", "'", "’", ";", "—", "–", "!"):
        assert bad not in fu
    assert "Akshat" in fu

    jid = make_job(url="https://boards.greenhouse.io/razorpay/jobs/99", title="Backend Engineer", company="Razorpay")
    with session_scope() as s:
        kit = actions.cold_referral_kit(student, s.get(Job, jid))
    assert "linkedin.com/search/results/people" in kit["linkedin_url"]
    for bad in (",", "'", "’", ";", "—", "–", "!"):
        assert bad not in kit["message"]
    assert "50k tasks a day" in kit["message"]

    # AI path for referral & followup also runs clean_human_text (strips Markdown & punctuation).
    monkeypatch.setattr(get_settings(), "gemini_api_key", "fake")
    monkeypatch.setattr(get_settings(), "ai_rpm", 0)
    ai.set_client(SimpleNamespace(models=SimpleNamespace(
        generate_content=lambda **kw: SimpleNamespace(
            parsed=ai.Email(subject="**Referral**, please!", body="Hi Priya,\n\nI'm **Akshat** — let's connect!")
        )
    )))
    try:
        ai_ref = ai.write_referral_ask(student, job_dict, ref, by_email=True)
        ai_fu = ai.write_followup(student, job_dict, "Original", 1)
    finally:
        ai.set_client(None)
    for text in (ai_ref.subject, ai_ref.body, ai_fu):
        for bad in ("**", ",", "'", "—", "!"):
            assert bad not in text
    assert "I am Akshat" in ai_ref.body


# ---------------------------------------------------------------- 2. Project-level CV proof matching


def test_select_proof_points_matches_specific_role_without_vector_db():
    resume = (
        "Akshat Singh\n"
        "EXPERIENCE\n"
        "- Built a React and TypeScript design system used across 14 dashboards, cutting LCP by 42%\n"
        "- Engineered a distributed Go and Kafka payment ledger handling 80k requests per minute\n"
        "PROJECTS\n"
        "- Trained a PyTorch OCR pipeline on 10k invoices with 96% accuracy\n"
    )
    cp = career.analyze_resume(resume)
    assert len(cp["proof_points"]) >= 3

    be_job = {
        "title": "Backend Engineer",
        "company": "Kestrel Pay",
        "skills": ["go", "kafka"],
        "raw_text": "Building high throughput payment ledger services in Go and Kafka.",
    }
    fe_job = {
        "title": "Frontend Engineer",
        "company": "Pixel UI",
        "skills": ["react", "typescript"],
        "raw_text": "Owning our React TypeScript design system and web performance.",
    }

    be_pick = career.select_proof_points(cp["proof_points"], resume, be_job, limit=1)
    fe_pick = career.select_proof_points(cp["proof_points"], resume, fe_job, limit=1)
    assert "payment ledger" in be_pick[0]["summary"].lower()
    assert "design system" in fe_pick[0]["summary"].lower()

    # Template email anchors on the job-specific proof point.
    student = {"name": "Akshat Singh", "resume_text": resume, "skills": ["go", "react"], "career_profile": cp}
    be_email = ai.write_application(student, be_job)
    fe_email = ai.write_application(student, fe_job)
    assert "payment ledger" in be_email.body.lower()
    assert "design system" in fe_email.body.lower()


# ---------------------------------------------------------------- 3. manager_finder known poster names


def test_manager_finder_tries_job_poster_name_first(monkeypatch):
    public_calls = {"n": 0}
    monkeypatch.setattr(manager_finder, "resolve_company_domain", lambda *a, **k: "kestrel.ai")
    monkeypatch.setattr(
        manager_finder, "_public_find_person",
        lambda *a, **k: public_calls.__setitem__("n", public_calls["n"] + 1) or None,
    )
    monkeypatch.setattr(
        manager_finder, "verify_email",
        lambda email: ("valid", "smtp") if email == "sarah@kestrel.ai" else ("invalid", "smtp"),
    )

    # Generic / brand poster names are rejected.
    j_generic = make_job(
        url="https://www.ycombinator.com/companies/kestrel/jobs/generic",
        company="Kestrel",
        poster_name="Kestrel Hiring Team",
        direct_email="",
    )
    # Real YC founder / hiring manager name is tried directly without calling Google News.
    j_yc = make_job(
        url="https://www.ycombinator.com/companies/kestrel/jobs/be-1",
        company="Kestrel",
        poster_name="Sarah Chen",
        poster_title="YC W26",
        source="yc",
        direct_email="",
    )
    with session_scope() as s:
        assert manager_finder._person_from_job(s.get(Job, j_generic)) is None
        p = manager_finder._person_from_job(s.get(Job, j_yc))
        assert p and p["name"] == "Sarah Chen"

        hm = manager_finder.find_for_job(s, s.get(Job, j_yc))
        assert hm and hm.email == "sarah@kestrel.ai"
        assert hm.verify_status == "valid"
        assert hm.name == "Sarah Chen"
        assert hm.source == "job_poster:smtp"
        assert public_calls["n"] == 0


# ---------------------------------------------------------------- 4. Source-grounded CompanyBriefs


def test_company_brief_requires_source_url_and_auto_records_yc_ingest():
    with session_scope() as s:
        # Without source_url, funding claims are dropped (never invent/guess!).
        b_unverified = company_intel.upsert_brief(
            s, "GuessCo", product="Cloud analytics", funding_stage="Series A", funding_amount="$10M", source_url=""
        )
        assert b_unverified.product == "Cloud analytics"
        assert b_unverified.funding_stage == ""
        assert b_unverified.funding_amount == ""
        assert b_unverified.is_recently_funded is False

        # With source_url, funding claims are stored and normalised.
        b_ok = company_intel.upsert_brief(
            s, "Orbit AI",
            website="orbit.ai",
            product="Autonomous billing agents for SaaS finance teams",
            funding_stage="series a",
            funding_amount="$12 million",
            funding_date="Nov 2026",
            investors=["Peak XV", "Accel"],
            source_url="https://techcrunch.com/2026/11/orbit-ai-series-a",
        )
        assert b_ok.funding_stage == "Series A"
        assert b_ok.funding_amount == "$12M"
        assert b_ok.website == "https://orbit.ai"
        assert b_ok.is_recently_funded is True
        assert company_intel.badge_label(b_ok) == "Series A · $12M"

        # Cold email uses the verified funding hook cleanly.
        em = ai.write_application(
            {"name": "Riya", "resume_text": "Built Go billing APIs handling 30k invoices/day.", "skills": ["go"]},
            {"title": "Backend Engineer", "company": "Orbit AI", "raw_text": "Hiring backend engineer"},
            company_brief=company_intel.brief_to_dict(b_ok),
        )
        assert "12M" in em.body and "Series A" in em.body

    # YC job ingestion automatically saves a verified CompanyBrief.
    saved = ingest.ingest_raw({
        "listed": True,
        "structured": True,
        "source": "yc",
        "post_url": "https://www.ycombinator.com/companies/nova-db/jobs/123-swe",
        "title": "Software Engineer",
        "company": "NovaDB",
        "location": "Remote",
        "remote": True,
        "skills": ["rust", "postgres"],
        "raw_text": "Software Engineer at NovaDB (YC W26)",
        "summary": "Software Engineer at NovaDB (YC W26) — Serverless Postgres for AI agents",
        "yc_batch": "W26",
        "company_one_liner": "Serverless Postgres for AI agents",
    }, max_age_days=14)
    assert saved is True
    with session_scope() as s:
        brief = s.get(CompanyBrief, ai.normalise_company("NovaDB"))
        assert brief is not None
        assert brief.yc_batch == "W26"
        assert brief.product == "Serverless Postgres for AI agents"
        assert brief.is_recently_funded is True
        assert company_intel.badge_label(brief) == "YC W26"


# ---------------------------------------------------------------- 5. Funded discovery + UI routes


def test_funded_headline_parser_and_discovery_pipeline(monkeypatch):
    lead1 = funded.parse_funding_headline(
        "Bengaluru AI startup Kestrel Labs raises $6.5 million in seed funding led by Lightspeed - TechCrunch",
        "https://techcrunch.com/2026/12/kestrel-labs-seed",
        "Mon, 07 Dec 2026 10:00:00 GMT",
    )
    assert lead1 is not None
    assert lead1["company"] == "Kestrel Labs"
    assert lead1["funding_stage"] == "Seed"
    assert lead1["funding_amount"] == "$6.5M"
    assert "Lightspeed" in lead1["investors"]
    assert lead1["source_url"] == "https://techcrunch.com/2026/12/kestrel-labs-seed"

    # Reject non-funding / generic titles.
    assert funded.parse_funding_headline("Top 10 startups hiring in 2026", "https://example.com/1") is None

    # End-to-end discovery caches CompanyBrief + discovers ATS board + returns roles.
    monkeypatch.setattr(funded, "fetch_funded_leads", lambda **kw: [lead1])
    monkeypatch.setattr(manager_finder, "resolve_company_domain", lambda company, *a, **k: "kestrellabs.ai")
    monkeypatch.setattr(company_intel, "fetch_homepage_description", lambda domain, **k: "AI workflows for support teams")

    fake_posts = [{
        "listed": True, "entry": True, "source": "ashby",
        "post_url": "https://jobs.ashbyhq.com/kestrellabs/role-1",
        "title": "Founding Engineer", "company": "Kestrel Labs", "location": "Bengaluru",
        "raw_text": "Founding Engineer at Kestrel Labs", "poster_name": "Kestrel Labs",
        "poster_headline": "", "poster_url": "", "posted_at": None,
    }]
    monkeypatch.setattr(funded, "probe_ats_board", lambda company, domain="", **k: ("ashby:kestrellabs", fake_posts))

    res = funded.discover_funded_startups(limit=5)
    assert res["leads"] == 1
    assert res["briefs"] == 1
    assert res["boards"] == ["ashby:kestrellabs"]
    assert len(res["posts"]) == 1

    with session_scope() as s:
        b = s.get(CompanyBrief, ai.normalise_company("Kestrel Labs"))
        assert b is not None
        assert b.ats_board == "ashby:kestrellabs"
        assert b.product == "AI workflows for support teams"
        assert b.funding_stage == "Seed"
        assert b.funding_amount == "$6.5M"
        assert b.is_recently_funded is True


def test_funded_startups_page_filter_badges_and_job_detail_context(client):
    j_funded = make_job(
        url="https://jobs.ashbyhq.com/orbitai/be-1",
        title="Backend Engineer",
        company="Orbit AI",
        location="Bengaluru",
        source="ashby",
    )
    j_regular = make_job(
        url="https://boards.greenhouse.io/bigcorp/swe-1",
        title="Software Engineer",
        company="RegularCorp",
        location="Bengaluru",
        source="greenhouse",
    )
    with session_scope() as s:
        company_intel.upsert_brief(
            s,
            "Orbit AI",
            website="https://orbit.ai",
            product="Autonomous billing agents for SaaS finance teams",
            funding_stage="Seed",
            funding_amount="$5M",
            funding_date="Dec 2026",
            investors=["Peak XV"],
            source_url="https://news.example/orbit-seed",
        )

    # /funded-startups shows only funded/YC jobs and renders the verified badge.
    r = client.get("/funded-startups")
    assert r.status_code == 200
    assert "Orbit AI" in r.text
    assert "Seed · $5M" in r.text
    assert "RegularCorp" not in r.text

    # /jobs?funded=1 also filters cleanly.
    r2 = client.get("/jobs?funded=1")
    assert r2.status_code == 200
    assert "Orbit AI" in r2.text
    assert "RegularCorp" not in r2.text

    # /jobs/{id} renders verified company context + source URL link.
    jd = client.get(f"/jobs/{j_funded}/backend-engineer-orbit-ai")
    assert jd.status_code == 200
    assert "Autonomous billing agents for SaaS finance teams" in jd.text
    assert "Seed · $5M" in jd.text
    assert "https://news.example/orbit-seed" in jd.text

    # Regular job without a brief still renders cleanly with no broken card.
    jd2 = client.get(f"/jobs/{j_regular}/software-engineer-regularcorp")
    assert jd2.status_code == 200
    assert "Verified company context" not in jd2.text

    # Sitemap includes /funded-startups.
    sm = client.get("/sitemap.xml")
    assert "/funded-startups" in sm.text
