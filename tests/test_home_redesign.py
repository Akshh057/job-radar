"""The homepage: the sonar hero over the live site's sections, fed by career pages and social posts, never job-board feeds."""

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


def test_sonar_cards_favour_remote_us_jobs_with_pay(client):
    for i in range(4):
        _remote_us(f"https://linkedin.com/posts/r{i}", f"Remote Role {i}", company=f"Co {i}")
    _remote_us("https://linkedin.com/posts/paid", "Paid Remote Role", company="Paidco",
               salary_range="$120,000 – $150,000", posted_at=datetime.now(timezone.utc) - timedelta(hours=3))
    make_job(url="https://linkedin.com/posts/blr", title="Bengaluru Office Role", market="india", remote=False,
             posted_at=datetime.now(timezone.utc))

    home = client.get("/").text
    start = home.index('<section class="sh"')
    hero = home[start:home.index("</section>", start)]
    assert "Paid Remote Role" in hero and "$120,000 – $150,000" in hero
    assert "Bengaluru Office Role" not in hero


def test_the_live_sites_sections_sit_under_the_hero(client):
    _remote_us("https://linkedin.com/posts/s1", "Growth Lead", raw_text="We are hiring a growth lead, DM me")
    home = client.get("/").text
    assert home.index('<section class="sh"') < home.index('id="try"')
    for part in ("data-try-form", "Finds hidden jobs", "One post, three minutes.", "Picked up this week",
                 "Start free.", "What job seekers ask us.", "Someone is posting your next job right"):
        assert part in home, part


def test_home_makes_no_send_from_gmail_claim(client):
    _remote_us("https://linkedin.com/posts/g1", "Growth Lead", raw_text="We are hiring a growth lead, DM me")
    home = client.get("/").text
    assert "gmail" not in home.lower()
    assert "data-mail" not in home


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
