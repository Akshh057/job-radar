"""The homepage: a sonar hero over real, fresh jobs from career pages and social posts, never job-board feeds."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from tests.factories import make_job
from tests.test_web import client  # noqa: F401


def _remote_us(url, title, **kw):
    kw.setdefault("company", "Ferngrove")
    return make_job(url=url, title=title, remote=True, market="us", location="United States",
                    job_type="full_time", level="senior", **kw)


def test_home_shows_posts_and_career_pages_not_board_feeds(client):
    _remote_us("https://linkedin.com/posts/h1", "Founding Frontend Engineer")
    _remote_us("https://boards.greenhouse.io/acme/jobs/1", "Platform Engineer", company="Acme",
               source="greenhouse", is_hidden=False)
    _remote_us("https://himalayas.app/jobs/b1", "Board Only Analyst", company="Spiralyze",
               source="himalayas", is_hidden=False)

    home = client.get("/").text
    assert "Founding Frontend Engineer" in home
    assert "Platform Engineer" in home
    assert "Board Only Analyst" not in home


def test_remote_jobs_for_us_and_worldwide_lead(client):
    for i in range(10):
        _remote_us(f"https://linkedin.com/posts/r{i}", f"Remote Role {i}", company=f"Co {i}")
    make_job(url="https://linkedin.com/posts/blr", title="Bengaluru Office Role", market="india", remote=False,
             posted_at=datetime.now(timezone.utc))

    home = client.get("/").text
    assert "Newest remote jobs" in home
    assert "Remote Role 0" in home
    assert "Bengaluru Office Role" not in home


def test_falls_back_to_any_fresh_job_when_few_are_remote(client):
    make_job(url="https://linkedin.com/posts/blr2", title="Bengaluru Office Role", market="india", remote=False)
    home = client.get("/").text
    assert "Bengaluru Office Role" in home
    assert "Newest jobs" in home


def test_pay_is_shown_or_said_to_be_missing(client):
    _remote_us("https://linkedin.com/posts/p1", "Paid Role", salary_range="$120,000 – $150,000")
    _remote_us("https://linkedin.com/posts/p2", "Unpaid Listing Role",
               posted_at=datetime.now(timezone.utc) - timedelta(minutes=9))
    home = client.get("/").text
    assert "$120,000 – $150,000" in home
    assert "Pay not listed" in home


def test_search_goes_to_the_jobs_page(client):
    home = client.get("/").text
    assert 'action="/jobs"' in home and 'name="q"' in home and 'name="market"' in home
    assert 'href="/jobs?market=global"' in home


def test_old_jobs_stay_off_the_page(client):
    _remote_us("https://linkedin.com/posts/old", "Stale Role", posted_at=datetime.now(timezone.utc) - timedelta(days=12))
    assert "Stale Role" not in client.get("/").text


def test_every_section_is_visible_without_script(client):
    _remote_us("https://linkedin.com/posts/v1", "SDE 2", company="Northwind")
    home = client.get("/").text
    assert ' rv"' not in home and ' rv ' not in home and 'class="rv' not in home
