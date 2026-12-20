"""Tests for US hidden-job supply, US SEO/GEO pages, global /hiring, country tracking, and IndexNow."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from sonar.db import session_scope
from sonar.models import User
from sonar.sources import queries
from sonar.web.app import create_app
from tests.factories import make_job


@pytest.fixture
def client():
    return TestClient(create_app())


def _add_job(url: str, *, title: str, company: str, market: str, cities: list[str],
             is_hidden: bool = False, direct_email: str = "", level: str = "fresher"):
    make_job(
        url=url,
        source="linkedin" if is_hidden else "greenhouse",
        title=title,
        company=company,
        market=market,
        cities=cities,
        role_category="software",
        job_type="full_time",
        level=level,
        is_hidden=is_hidden,
        direct_email=direct_email,
        apply_type="email" if direct_email else "link",
        posted_at=datetime.now(timezone.utc),
    )


def test_us_hidden_queries_cover_linkedin_and_x():
    li = queries.linkedin_queries()
    x = queries.x_queries()
    assert any('"san francisco"' in q and '"send your resume"' in q for q in li)
    assert any('"new grad"' in q for q in li)
    assert any('"san francisco"' in q for q in x)
    assert any('"founding engineer"' in q for q in x)
    assert any('"email me"' in q for q in x)


def test_us_seo_pages_reports_and_global_hiring(client):
    _add_job("https://x.com/founder/status/us1", title="New Grad Software Engineer",
             company="Anthropic Demo", market="us", cities=["San Francisco"],
             is_hidden=True, direct_email="founders@demo.ai")
    _add_job("https://x.com/founder/status/us2", title="Junior Backend Engineer",
             company="Anthropic Demo", market="us", cities=["San Francisco"],
             is_hidden=True, direct_email="founders@demo.ai")

    r_hidden = client.get("/us-hidden-jobs")
    assert r_hidden.status_code == 200
    assert "Anthropic Demo" in r_hidden.text

    r_ng = client.get("/new-grad-jobs")
    assert r_ng.status_code == 200
    assert "New Grad Software Engineer" in r_ng.text

    r_sf = client.get("/new-grad-jobs/san-francisco")
    assert r_sf.status_code == 200
    assert "San Francisco" in r_sf.text

    # Non-US city on /new-grad-jobs returns 404
    assert client.get("/new-grad-jobs/bengaluru").status_code == 404

    # US hiring report HTML + JSON
    r_rep = client.get("/reports/us-new-grad-hiring")
    assert r_rep.status_code == 200
    assert "US new grad" in r_rep.text
    assert "/reports/us-new-grad-hiring.json" in r_rep.text

    r_json = client.get("/reports/us-new-grad-hiring.json")
    assert r_json.status_code == 200
    data = r_json.json()
    assert data["window"] == "last 30 days, United States"
    assert data["totals"]["liveListings"] >= 2

    # /hiring now includes US companies too (not hardcoded India)
    r_hiring = client.get("/hiring")
    assert r_hiring.status_code == 200
    assert "Anthropic Demo" in r_hiring.text

    # Sitemap and llms.txt include US pages & comparison posts
    sm = client.get("/sitemap.xml").text
    assert "/us-hidden-jobs" in sm
    assert "/new-grad-jobs/san-francisco" in sm
    assert "/reports/us-new-grad-hiring" in sm
    assert "/blog/hiringsonar-vs-wellfound" in sm

    llms = client.get("/llms.txt").text
    assert "/us-hidden-jobs" in llms
    assert "/reports/us-new-grad-hiring.json" in llms


def test_us_blog_posts_render(client):
    for slug in ("hiringsonar-vs-wellfound", "hiringsonar-vs-jobright-simplify", "us-new-grad-hidden-startup-jobs-2026"):
        r = client.get(f"/blog/{slug}")
        assert r.status_code == 200, f"{slug} failed"


def test_signup_stores_cf_ipcountry(client):
    r = client.post(
        "/auth/dev",
        data={"email": "us-student@example.com", "name": "Alex"},
        headers={"CF-IPCountry": "US"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    with session_scope() as s:
        u = s.scalars(select(User).where(User.email == "us-student@example.com")).one()
        assert u.country == "US"


def test_job_page_shows_resume_cta_to_signed_in_user_without_resume(client):
    jid = make_job(url="https://x.com/founder/status/act1", title="Founding Engineer",
                   company="StartupX", market="us", cities=["San Francisco"],
                   is_hidden=True, direct_email="founders@startupx.com")
    client.post("/auth/dev", data={"email": "no-resume@example.com", "name": "Sam"},
                headers={"CF-IPCountry": "US"}, follow_redirects=False)
    html = client.get(f"/jobs/{jid}").text
    assert "Get roles like this automatically" in html
    assert "/app/profile#resume" in html


def test_hidden_jobs_api_supports_market_filter(client):
    make_job(url="https://x.com/founder/status/m_us", title="US Backend Engineer",
             company="USCo", market="us", cities=["New York"], field="tech",
             is_hidden=True, direct_email="hiring@usco.com", role_category="software")
    make_job(url="https://x.com/founder/status/m_in", title="India Backend Engineer",
             company="INCo", market="india", cities=["Bengaluru"], field="tech",
             is_hidden=True, direct_email="hiring@inco.com", role_category="software")
    res = client.get("/api/hidden-jobs.json?market=us&field=tech&days=7")
    assert res.status_code == 200
    jobs = res.json()["jobs"]
    assert jobs and all(j["market"] == "us" for j in jobs)

