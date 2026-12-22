"""Each free account opens one hidden job's contact, so people see that it works before paying."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from sonar import payments
from sonar.db import session_scope
from sonar.models import ContactOpen
from sonar.settings import get_settings

from tests.factories import make_job, make_student
from tests.test_contact_paywall import POST, _clean, _hidden_job
from tests.test_web import login


@pytest.fixture
def client(monkeypatch):
    from sonar.web.app import create_app

    monkeypatch.setattr(payments, "enabled", lambda k: True)
    return TestClient(create_app(), headers={"user-agent": "Mozilla/5.0 (iPhone)", "cf-ipcountry": "IN"})


def _second():
    return make_job(url="https://www.linkedin.com/posts/kabir-activity-2", title="Ops Intern", poster_name="Kabir Mehta",
                    direct_email="kabir.m@swiggy.in", raw_text=POST)


def _opens():
    with session_scope() as s:
        return s.scalar(select(func.count()).select_from(ContactOpen))


def test_signed_out_is_sent_to_sign_in_and_back(client):
    jid = _hidden_job()
    html = client.get(f"/jobs/{jid}").text
    assert _clean(html) == [] and f'href="/jobs/{jid}/contact"' in html and "See this contact free" in html
    assert "Or see every contact ·" in html and 'action="/pay/guest"' in html  # paying stays one tap away
    r = client.get(f"/jobs/{jid}/contact", follow_redirects=False)
    assert r.headers["location"] == f"/login?next=/jobs/{jid}/contact&ref=job-contact"
    page = client.get(r.headers["location"]).text
    assert "Sign in to see who posted it" in page and _clean(page) == []
    assert _opens() == 0


def test_one_contact_free_then_the_price(client):
    make_student(email="free@example.com", name="Asha Rao")
    one, two = _hidden_job(), _second()
    login(client, "free@example.com", name="Asha Rao")
    assert _clean(client.get(f"/jobs/{one}").text) == []
    html = client.get(f"/jobs/{one}/contact").text
    assert "kabir.m@swiggy.in" in html and "Kabir Mehta" in html and "This one's free." in html
    client.get(f"/jobs/{one}/contact")  # again: still one
    html = client.get(f"/jobs/{two}/contact").text
    assert _clean(html) == [] and "used your free contact" in html and "See the contact ·" in html
    assert "See this contact free" not in html
    assert "kabir.m@swiggy.in" in client.get(f"/jobs/{one}").text  # stays open
    assert _opens() == 1


def test_someone_elses_free_contact_stays_theirs(client):
    make_student(email="free@example.com", name="Asha Rao")
    jid = _hidden_job()
    login(client, "free@example.com", name="Asha Rao")
    client.get(f"/jobs/{jid}/contact")
    client.cookies.clear()
    assert _clean(client.get(f"/jobs/{jid}").text) == []
    assert _clean(client.get(f"/api/jobs/{jid}").text) == []


def test_prefetch_and_crawlers_use_nothing(client):
    make_student(email="free@example.com")
    jid = _hidden_job()
    bot = {"user-agent": "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"}
    r = client.get(f"/jobs/{jid}/contact", headers=bot, follow_redirects=False)
    assert r.status_code == 303  # not a stored copy of the job page
    assert "/jobs/*/contact" in client.get("/robots.txt").text
    login(client, "free@example.com")
    assert client.get(f"/jobs/{jid}/contact", headers={"sec-purpose": "prefetch"}).status_code == 204
    assert _opens() == 0


def test_it_can_be_switched_off(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "free_contacts", 0)
    make_student(email="free@example.com")
    jid = _hidden_job()
    assert "See this contact free" not in client.get(f"/jobs/{jid}").text
    login(client, "free@example.com")
    assert _clean(client.get(f"/jobs/{jid}/contact").text) == [] and _opens() == 0


def test_us_job_shows_its_h1b_record_in_search_results(client):
    jid = make_job(url="https://jobs.example.com/1", title="Data Engineer", company="Stripe", is_hidden=False,
                   source="greenhouse", market="us", h1b=229, summary="Build pipelines.")
    html = client.get(f"/jobs/{jid}").text
    assert 'content="Stripe had 229 H-1B petitions approved in fiscal 2026. Build pipelines."' in html


def test_clicks_are_sent_through_the_loaded_library(client, monkeypatch):
    """The queue `ph` is replaced when PostHog loads: clicks sent to it were lost (no checkout_started ever arrived)."""
    monkeypatch.setattr(get_settings(), "posthog_key", "phc_test")
    js = client.get("/pricing").text.split('addEventListener("click"')[1].split("var loaded")[0]
    assert js.count("w.posthog.capture(") == 2 and "ph.capture(" not in js.replace("posthog.capture(", "")
