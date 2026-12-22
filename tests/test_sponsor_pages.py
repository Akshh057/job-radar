"""Pages people and search engines land on: one per sponsor, one per role and city, and the list of sponsors."""

import pytest
from fastapi.testclient import TestClient

from sonar import quality
from sonar.db import session_scope
from sonar.web.app import app
from tests.factories import make_job


def _job(n, company="Stripe", text="", city="New York", role="software", title="Backend Engineer", **kw):
    fields = dict(title=f"{title} {n}", company=company, source="greenhouse", is_hidden=False, market="us", role_category=role,
                  job_type="full_time", level="", location=city, cities=[city], raw_text=text, summary="", direct_email="")
    fields.update(kw)
    return make_job(url=f"https://boards.example/s{n}", **fields)


@pytest.fixture
def c():
    return TestClient(app)


def _tidy():
    with session_scope() as s:
        quality.backfill(s)


def test_a_sponsors_page_answers_the_question(c):
    _job(1)
    _job(2, text="We do not sponsor visas for this role.")
    _job(3, text="We sponsor visas.")
    _tidy()
    page = c.get("/hiring/stripe").text
    assert "<title>Does Stripe sponsor H-1B? 340 approved in 2026, 3 open US jobs" in page
    assert "340 H-1B petitions approved" in page and "Past approvals don’t promise sponsorship for one job" in page
    assert "<dt>For people joining</dt><dd>229</dd>" in page  # 152 new + 77 from another employer
    assert "<dt>Offer sponsorship</dt><dd>1</dd>" in page and "<dt>Rule it out</dt><dd>1</dd>" in page
    assert "freshers" not in page


def test_a_company_we_cannot_match_gets_no_claim(c):
    _job(1, "Tinyco")
    _tidy()
    page = c.get("/hiring/tinyco").text
    assert "Jobs at Tinyco" in page and "couldn’t match Tinyco to a USCIS record" in page and "approved" not in page.split("<main")[1].split("</main>")[0]


def test_a_sponsor_with_no_open_job_keeps_its_page(c):
    from datetime import datetime, timedelta, timezone

    _job(1, posted_at=datetime.now(timezone.utc) - timedelta(days=90))
    _tidy()
    page = c.get("/hiring/stripe")
    assert page.status_code == 200 and "No open roles right now" in page.text
    assert c.get("/hiring/nobody-at-all").status_code == 404


def test_role_and_city_pages(c):
    for n in range(12):
        _job(n, company=["Stripe", "Databricks", "Figma"][n % 3])
    _job(50, "Silentco")
    _job(51, text="We do not sponsor visas.")
    _job(52, city="Austin", role="data", title="Data Analyst")
    _tidy()
    page = c.get("/visa-sponsorship-jobs/software/new-york").text
    assert "Software jobs in New York at H-1B sponsors" in page and "Silentco" not in page and 'content="noindex' not in page
    assert '<span class="h1-count">12</span>' in page
    assert 'content="noindex' in c.get("/visa-sponsorship-jobs/data/austin").text  # one job: too thin
    assert c.get("/visa-sponsorship-jobs/entry-level").status_code == 200
    for bad in ("/visa-sponsorship-jobs/nope", "/visa-sponsorship-jobs/software/pune", "/visa-sponsorship-jobs/new-york/software"):
        assert c.get(bad).status_code == 404
    sm = c.get("/sitemap.xml").text
    assert "/visa-sponsorship-jobs/software/new-york<" in sm and "/h1b-sponsors<" in sm and "/hiring/stripe<" in sm
    assert "/visa-sponsorship-jobs/data/austin<" not in sm
    h1b = c.get("/sitemap-h1b.xml").text
    assert "/hiring/stripe</loc><lastmod>" in h1b and "/h1b-sponsors<" in h1b and "/jobs/" not in h1b
    assert "/sitemap-h1b.xml" in c.get("/robots.txt").text


def test_list_of_sponsors(c):
    _job(1)
    _job(2, "Silentco")
    _job(3, "Databricks")
    _tidy()
    page = c.get("/h1b-sponsors").text
    table = page[page.index("sp-rows"):page.index("</table>")]
    assert table.index("Databricks") < table.index("Stripe") and "Silentco" not in table and "/hiring/stripe" in table
