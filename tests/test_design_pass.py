"""The list, job and home pages after the December redesign: short facts, one line of filters, good jobs on the sonar."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from sonar import quality
from sonar.db import session_scope
from sonar.models import CompanyLogo, Job
from sonar.services import logos
from sonar.web.app import app
from sonar.web.deps import loc_short, pay_short
from tests.factories import make_job


@pytest.mark.parametrize("raw,short", [
    ("$176,000 – $231,000", "$176K–$231K"), ("$140,000 - $165,000 / yr", "$140K–$165K"), ("$21–35/hr", "$21–35/hr"),
    ("$150K - $200K · 0.50% - 1.00%", "$150K–$200K"), ("₹30,000 - ₹40,000", "₹30,000–₹40,000"), ("", "")])
def test_pay_is_short(raw, short):
    assert pay_short(raw) == short


@pytest.mark.parametrize("raw,remote,short", [
    ("San Francisco, CA; New York City, NY; Seattle", False, "San Francisco, CA +2"), ("United States (Remote)", True, "US (remote)"),
    ("Austria, Belgium, Bulgaria (Remote)", True, "Austria +2 (remote)"), ("Remote", True, "Remote"), ("", False, ""),
    ("Berlin, Berlin", False, "Berlin"), ("USA Only (Remote)", True, "US (remote)")])
def test_place_is_short(raw, remote, short):
    assert loc_short(raw, remote) == short


def test_pay_is_read_from_a_career_page():
    assert quality.pay_from_text("The base salary range is $176,000 - $231,000 USD per year.") == "$176,000 – $231,000"
    assert quality.pay_from_text("We raised $50,000 to $900,000,000") == ""
    assert quality.pay_from_text("Work with 200 - 400 people") == ""


def _job(n, title, company, **kw):
    fields = dict(source="greenhouse", is_hidden=False, market="us", role_category="software", job_type="full_time", level="",
                  remote=True, location="United States (Remote)", cities=[], raw_text="", summary="", direct_email="",
                  posted_at=datetime.now(timezone.utc) - timedelta(hours=1))
    fields.update(kw)
    return make_job(url=f"https://boards.example/d{n}", title=title, company=company, **fields)


def test_sonar_shows_us_and_europe_software_jobs_only():
    _job(1, "Backend Engineer", "Stripe", salary_range="$150,000 – $200,000")
    _job(2, "Data Engineer", "Ramp")
    _job(3, "Frontend Engineer", "Monzo", market="europe", location="United Kingdom (Remote)")
    _job(4, "Go-To-Market Co-Founder", "Grxwth", role_category="business", salary_range="Equity only")
    _job(5, "Backend Engineer", "Bangalore Co", market="india", location="Bengaluru")
    with session_scope() as s:
        quality.backfill(s)
    home = TestClient(app).get("/").text
    hero = home[home.index('<section class="sh"'):home.index("</section>")]
    assert "Stripe" in hero and "Ramp" in hero and "Monzo" in hero
    assert "Co-Founder" not in hero and "Bangalore Co" not in hero


def test_home_names_each_company_once():
    for i, name in enumerate(("OpenAI", "Openai", "Stripe", "Figma", "Ramp")):
        _job(10 + i, "Backend Engineer", name)
        with session_scope() as s:
            if not s.get(CompanyLogo, logos.key_for(name)):
                s.add(CompanyLogo(company_key=logos.key_for(name), company=name, image=b"x", mime="image/png"))
    logos.clear_cache()
    home = TestClient(app).get("/").text
    who = home[home.index('class="who-list"'):home.index("</ul>", home.index('class="who-list"'))]
    assert who.lower().count("<b>openai</b>") == 1
    logos.clear_cache()


def test_role_menu_takes_all_tech_and_clear_keeps_the_market():
    _job(20, "Backend Engineer", "Acme")
    _job(21, "Account Executive", "Beta", role_category="sales")
    with session_scope() as s:
        quality.backfill(s)
    c = TestClient(app)
    page = c.get("/jobs?role=tech&market=us").text
    assert "Backend Engineer" in page and "Account Executive" not in page
    assert '<option value="tech" selected>' in page and 'href="/jobs?market=us">Clear</a>' in page
    assert ">Clear</a>" not in c.get("/jobs?market=us").text


def test_any_list_can_be_narrowed_to_tech():
    _job(30, "Backend Engineer", "Acme")
    _job(31, "Account Executive", "Beta", role_category="sales")
    with session_scope() as s:
        quality.backfill(s)
    page = TestClient(app).get("/us-jobs?field=tech").text
    assert "Backend Engineer" in page and "Account Executive" not in page


def test_a_job_opened_beside_the_list_for_you_is_not_a_visit():
    jid = _job(40, "Backend Engineer", "Acme")
    c = TestClient(app, headers={"user-agent": "Mozilla/5.0 Chrome/131.0 Safari/537.36"})
    c.get(f"/jobs/{jid}?peek=1")
    with session_scope() as s:
        assert s.get(Job, jid).views_count == 0
    c.get(f"/jobs/{jid}")
    with session_scope() as s:
        assert s.get(Job, jid).views_count == 1
