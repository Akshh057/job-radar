"""Hiring-manager email finder, public GitHub feed API + README renderer, and SEO checks."""

import importlib.util
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from sonar.db import session_scope
from sonar.models import Application, HiringManager, Job, User
from sonar.services import manager_finder
from sonar.settings import get_settings

from tests.factories import make_job
from tests.test_web import login


@pytest.fixture
def client():
    from sonar.web.app import create_app

    return TestClient(create_app())


def test_domain_resolution_skips_ats_and_extracts_company_domain():
    assert manager_finder._base_domain("boards.greenhouse.io") == ""
    assert manager_finder._base_domain("jobs.lever.co") == ""
    assert manager_finder._base_domain("careers.stripe.com") == "stripe.com"
    assert manager_finder.resolve_company_domain("Stripe", "https://careers.stripe.com/jobs/123") == "stripe.com"


def test_candidate_email_patterns():
    cands = manager_finder.candidate_emails("Rahul Sharma", "razorpay.com")
    assert cands == [
        "rahul@razorpay.com",
        "rahul.sharma@razorpay.com",
        "rsharma@razorpay.com",
        "rahulsharma@razorpay.com",
    ]


def test_manager_finder_caches_once_per_company_and_team_and_flips_manual_app(client, monkeypatch):
    calls = {"person": 0, "verify": 0}

    monkeypatch.setattr(manager_finder, "resolve_company_domain", lambda *a, **k: "razorpay.com")

    def fake_person(company, team):
        calls["person"] += 1
        return {"name": "Rahul Sharma", "title": "Engineering Manager", "linkedin_url": "", "email": "", "verify_status": "", "source": "public"}

    def fake_verify(email):
        calls["verify"] += 1
        return ("valid", "smtp") if email == "rahul.sharma@razorpay.com" else ("invalid", "smtp")

    monkeypatch.setattr(manager_finder, "_public_find_person", fake_person)
    monkeypatch.setattr(manager_finder, "verify_email", fake_verify)

    j1 = make_job(
        url="https://boards.greenhouse.io/razorpay/jobs/1",
        title="Backend Engineer",
        company="Razorpay",
        role_category="software",
        direct_email="",
        apply_contact="https://boards.greenhouse.io/razorpay/jobs/1",
    )
    j2 = make_job(
        url="https://boards.greenhouse.io/razorpay/jobs/2",
        title="Platform Engineer",
        company="Razorpay",
        role_category="software",
        direct_email="",
        apply_contact="https://boards.greenhouse.io/razorpay/jobs/2",
    )

    with session_scope() as s:
        hm1 = manager_finder.find_for_job(s, s.get(Job, j1))
        assert hm1 and hm1.email == "rahul.sharma@razorpay.com" and hm1.verify_status == "valid"
        assert calls["person"] == 1
        # Second job at the same company + team reuses the cached row with ZERO new lookups.
        hm2 = manager_finder.find_for_job(s, s.get(Job, j2))
        assert hm2.id == hm1.id and calls["person"] == 1

    # End-to-end web button: flips manual link-only application to a human draft addressed to Rahul.
    login(client, "dev@example.com", name="Akshat Singh")
    with session_scope() as s:  # finding the hiring manager is a Pro feature
        from datetime import datetime as _dt, timedelta as _td, timezone as _tz

        u = s.scalar(select(User).where(User.email == "dev@example.com"))
        u.plan, u.plan_until = "unlimited", _dt.now(_tz.utc) + _td(days=30)
    r = client.post(f"/app/jobs/{j1}/find-manager", follow_redirects=False)
    assert r.status_code == 303
    with session_scope() as s:
        app = s.scalars(select(Application).where(Application.job_id == j1)).one()
        assert app.status == "draft"
        assert app.to_email == "rahul.sharma@razorpay.com"
        assert "Hey Rahul" in app.body
        for bad in (",", "'", "’", "—", "!"):
            assert bad not in app.body
        assert "10 min chat" not in app.body.lower()


def test_manager_finder_rejects_catchall_and_enforces_weekly_cap(monkeypatch):
    monkeypatch.setattr(manager_finder, "resolve_company_domain", lambda *a, **k: "catchall.co")
    monkeypatch.setattr(
        manager_finder, "_public_find_person",
        lambda *a, **k: {"name": "Priya Nair", "title": "CTO", "linkedin_url": "", "email": "", "verify_status": "", "source": "public"},
    )
    monkeypatch.setattr(manager_finder, "verify_email", lambda email: ("catchall", "smtp"))

    jid = make_job(url="https://jobs.lever.co/catchall/1", company="CatchAllCo", direct_email="")
    with session_scope() as s:
        hm = manager_finder.find_for_job(s, s.get(Job, jid))
        assert hm.verify_status == "catchall" and hm.email == ""

    # Weekly anti-spam cap.
    monkeypatch.setattr(get_settings(), "max_sends_per_manager_week", 2)
    with session_scope() as s:
        u = User(email="spamtest@example.com", name="T")
        s.add(u)
        s.flush()
        for i in range(2):
            j = make_job(url=f"https://jobs.lever.co/cap/{i}", company="CapCo", direct_email="")
            s.add(Application(
                user_id=u.id, job_id=j, status="sent", to_email="lead@capco.com",
                subject="s", body="b", gmail_message_id=f"gm_{i}", sent_at=datetime.now(timezone.utc),
            ))
        s.flush()
        assert not manager_finder.manager_available(s, "lead@capco.com")
        assert manager_finder.manager_available(s, "other@capco.com")


def test_hidden_jobs_json_feed_and_github_readme_renderer(client):
    make_job(
        url="https://linkedin.com/posts/fresh-1",
        title="SDE Intern",
        company="Zepto",
        market="india",
        location="Bengaluru",
        direct_email="secret-founder@zepto.in",
        is_hidden=True,
    )
    make_job(
        url="https://x.com/founder/status/123",
        title="Founding Engineer",
        company="Linear",
        market="us",
        location="San Francisco",
        direct_email="founder@linear.app",
        is_hidden=True,
    )
    r = client.get("/api/hidden-jobs.json")
    assert r.status_code == 200
    payload = r.json()
    assert payload["count"] == 2
    assert "secret-founder@zepto.in" not in r.text
    assert "founder@linear.app" not in r.text
    assert all("?ref=github-repo" in j["url"] for j in payload["jobs"])

    script_path = Path(__file__).resolve().parent.parent / "deploy" / "github-repo" / "update_readme.py"
    spec = importlib.util.spec_from_file_location("update_readme", script_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    md = mod.render_markdown(payload)
    assert "Zepto" in md and "Linear" in md and "Direct Gmail" in md


def test_seo_canonical_og_robots_and_sitemap_lastmod(client, monkeypatch):
    import json as _json
    from sonar.services import google_indexing

    jid = make_job(
        url="https://linkedin.com/posts/seo-1",
        title="Backend Engineer",
        company="Stripe",
        min_years=2,
        direct_email="hiring@stripe.com",
    )
    monkeypatch.setattr(get_settings(), "google_site_verification", "gsc-verify-token-123")
    monkeypatch.setattr(get_settings(), "indexnow_key", "hs-indexnow-key-999")

    home = client.get("/")
    assert home.status_code == 200
    assert '<link rel="canonical" href="http://localhost:8000/">' in home.text
    assert 'property="og:title"' in home.text
    assert 'meta name="google-site-verification" content="gsc-verify-token-123"' in home.text
    assert '"@type":"FAQPage"' in home.text

    # Job page emits rich Google-for-Jobs JobPosting JSON-LD.
    jp = client.get(f"/jobs/{jid}/backend-engineer-stripe")
    assert jp.status_code == 200
    assert '"@type": "JobPosting"' in jp.text
    assert '"directApply": true' in jp.text
    assert '"monthsOfExperience": 24' in jp.text
    assert '"@type": "PropertyValue"' in jp.text

    # Listing page title includes live count and freshness for higher Google CTR.
    jl = client.get("/jobs")
    from sonar.web.routes_public import month_year

    assert jl.status_code == 200 and f"({month_year()})" in jl.text

    # IndexNow key file served only for the configured key.
    assert client.get("/hs-indexnow-key-999.txt").text == "hs-indexnow-key-999"
    assert client.get("/wrong-key.txt").status_code == 404

    # Comparison and guide posts render and appear in sitemap.xml.
    assert client.get("/blog/hiringsonar-vs-hopin-jobs").status_code == 200
    assert client.get("/blog/how-to-email-hiring-manager-directly").status_code == 200

    robots = client.get("/robots.txt").text
    assert "Disallow: /try" in robots and "Disallow: /admin" in robots

    sm = client.get("/sitemap.xml").text
    assert f"/jobs/{jid}/" in sm and "<lastmod>" in sm
    assert "/blog/hiringsonar-vs-hopin-jobs" in sm

    # Google Indexing API JWT signing + publish flow with a real ephemeral RSA key.
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = priv.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    sa = {"client_email": "idx@test.iam.gserviceaccount.com", "private_key": pem}
    tok = google_indexing._signed_jwt(sa, now=1700000000)
    assert len(tok.split(".")) == 3

    calls = []

    class FakeResp:
        def __init__(self, status_code=200, body=None):
            self.status_code = status_code
            self._body = body or {}
            self.text = _json.dumps(self._body)

        def raise_for_status(self):
            pass

        def json(self):
            return self._body

    monkeypatch.setattr(google_indexing, "_load_sa", lambda: sa)
    monkeypatch.setattr(google_indexing, "_cached_token", ("", 0.0))
    monkeypatch.setattr(get_settings(), "base_url", "https://hiringsonar.com")
    monkeypatch.setattr(
        google_indexing.httpx,
        "post",
        lambda url, **kw: calls.append((url, kw)) or FakeResp(200, {"access_token": "ya29.fake", "expires_in": 3600}),
    )
    res = google_indexing.notify_job_url("https://hiringsonar.com/jobs/abc/test")
    assert res == {"google": True, "indexnow": True}
    assert any("indexing.googleapis.com" in u for u, _ in calls)
    assert any("api.indexnow.org" in u for u, _ in calls)
