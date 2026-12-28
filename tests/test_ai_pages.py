"""What AI search crawlers meet: no links to missing pages, every open job in a sitemap, slow pages kept ready."""

import re
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from sonar.scam import scam_reasons
from sonar.web.app import create_app
from tests.factories import make_job


@pytest.fixture
def client():
    return TestClient(create_app())


def _ago(days):
    return datetime.now(timezone.utc) - timedelta(days=days)


def test_reports_link_only_to_cities_that_have_a_page(client):
    make_job(url="https://x.co/1", cities=["Pune", "India", "Tirunelveli"])
    make_job(url="https://x.co/2", cities=["Austin", "Berlin", "USA"], market="us")
    for base, good in (("/reports/fresher-hiring", "pune"), ("/reports/us-new-grad-hiring", "austin")):
        links = set(re.findall(rf'href="({base}/[^"]+)"', client.get(base).text))
        assert links == {f"{base}/{good}"}
        assert all(client.get(u).status_code == 200 for u in links)
    assert client.get("/reports/fresher-hiring/austin").status_code == 404


def test_company_page_opens_for_jobs_still_open_after_two_months(client):
    make_job(url="https://x.co/1", company="Acme", posted_at=_ago(75), open_until=datetime.now(timezone.utc) + timedelta(days=3))
    page = client.get("/hiring/acme")
    assert page.status_code == 200 and "last 90 days" in page.text
    make_job(url="https://x.co/2", company="Newco", posted_at=_ago(3))
    assert "last 30 days" in client.get("/hiring/newco").text


def test_every_open_job_is_in_a_job_sitemap(client):
    shown = {make_job(url=f"https://x.co/{i}", title=f"Data Analyst {i}") for i in range(20)}
    closed = make_job(url="https://x.co/closed", open_until=_ago(1))
    repeat = make_job(url="https://x.co/repeat", is_repeat=True)
    assert "/sitemap-jobs.xml" in client.get("/robots.txt").text
    parts = re.findall(r"<loc>[^<]*(/sitemap-jobs-.\.xml)</loc>", client.get("/sitemap-jobs.xml").text)
    assert len(parts) == 16
    found = re.findall(r"/jobs/(\w+)/", "".join(client.get(p).text for p in parts))
    assert sorted(found) == sorted(shown) and not {closed, repeat} & set(found)
    assert client.get("/sitemap-jobs-z.xml").status_code == 404 and client.get("/sitemap-jobs-10.xml").status_code == 404
    main = client.get("/sitemap.xml").text
    assert repeat not in main and closed not in main


def test_an_employers_own_page_may_say_crypto_or_warn_about_deposits():
    warning = "Fake recruiters ask for a refundable security deposit. We never do."
    assert scam_reasons(warning) and not scam_reasons(warning, career_page=True)
    assert scam_reasons("Join our crypto team") and not scam_reasons("Join our crypto team", career_page=True)
    assert scam_reasons("Earn ₹5000 per day from home", career_page=True)


def test_report_data_is_kept_between_visits(client):
    make_job(url="https://x.co/1")
    first = client.get("/reports/fresher-hiring.json").json()
    assert first["totals"]["liveListings"] == 1
    assert client.get("/reports/fresher-hiring.json").json() == first
