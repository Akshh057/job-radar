"""Each free account opens FREE_CONTACTS hidden jobs' contacts (3), once ever, in place of a Pro trial.
Most tests here set it to 1, which is quicker to use up."""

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
    monkeypatch.setattr(get_settings(), "free_contacts", 1)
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


def test_off_goes_straight_to_the_price(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "free_contacts", 0)
    jid = _hidden_job()
    html = client.get(f"/jobs/{jid}").text
    assert "See the contact ·" in html and "contacts free" not in html and 'action="/pay/guest"' in html
    r = client.get(f"/jobs/{jid}/contact", follow_redirects=False)  # an old link: no sign-in for nothing
    assert r.headers["location"] == f"/jobs/{jid}#apply"


def test_three_contacts_then_the_price_and_no_trial(client, monkeypatch):
    from sonar.settings import Settings

    assert Settings.model_fields["free_contacts"].default == 3 and Settings.model_fields["trial_days"].default == 0
    monkeypatch.setattr(get_settings(), "free_contacts", 3)
    jobs = [_hidden_job(), *_more(5)]
    assert "Every account opens 3 contacts free." in client.get(f"/jobs/{jobs[0]}").text
    assert "A free account opens 3 contacts" in client.get(f"/login?next=/jobs/{jobs[0]}/contact").text
    make_student(email="free@example.com", name="Asha Rao")
    login(client, "free@example.com", name="Asha Rao")
    settings_page = client.get("/app/settings").text
    assert "3 hidden job contacts</strong> free" in settings_page and "/app/settings/trial" not in settings_page
    assert "You have 3 free contacts." in client.get(f"/jobs/{jobs[0]}").text
    html = client.get(f"/jobs/{jobs[0]}/contact").text
    assert "You can open 2 more." in html and "you have 2 free contacts left" in html
    assert "after_free_contact" not in html and "See all" not in html  # no price while some are left
    assert "You have 2 free contacts left." in client.get(f"/jobs/{jobs[1]}").text
    assert "You can open 1 more." in client.get(f"/jobs/{jobs[1]}/contact").text
    html = client.get(f"/jobs/{jobs[2]}/contact").text
    assert "That was your last free contact." in html and "after_free_contact" in html and "See all 3 contacts" in html
    html = client.get(f"/jobs/{jobs[3]}/contact").text
    assert "hire2@co2.in" not in html and "used your free contacts" in html and "See the contact ·" in html
    assert _opens() == 3
    client.post("/app/settings/trial")
    assert "hire2@co2.in" not in client.get(f"/jobs/{jobs[3]}").text  # an old trial form gives nothing


def test_pages_say_three_contacts_and_no_trial(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "free_contacts", 3)
    for page in ("/", "/pricing", "/pricing.md", "/help", "/changelog", "/llms.txt"):
        text = client.get(page).text
        assert "{free_contacts}" not in text and "{trial_days}" not in text and "0-day" not in text, page
        assert "3 hidden job contacts" in text or "3 in all" in text, page


def test_a_draft_opens_its_contact_and_comes_back(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "free_contacts", 3)
    make_student(email="free@example.com", name="Asha Rao")
    jid = _hidden_job()
    login(client, "free@example.com", name="Asha Rao")
    page = client.post(f"/app/jobs/{jid}/apply")
    assert "See the address free" in page.text and "kabir.m@swiggy.in" not in page.text
    aid = str(page.url).rstrip("/").split("/")[-1]
    r = client.get(f"/jobs/{jid}/contact?draft={aid}", follow_redirects=False)
    assert r.headers["location"] == f"/app/applications/{aid}"
    page = client.get(r.headers["location"]).text
    assert "kabir.m@swiggy.in" in page and "See the address free" not in page


def test_people_we_emailed_one_still_have_it(client, monkeypatch):
    from datetime import datetime, timezone

    from sonar.models import User

    monkeypatch.setattr(get_settings(), "free_contacts", 0)
    uid = make_student(email="told@example.com", name="Asha Rao")
    with session_scope() as s:
        s.get(User, uid).free_contact_email_at = datetime.now(timezone.utc)
    one, two = _hidden_job(), _second()
    login(client, "told@example.com", name="Asha Rao")
    assert "See this contact free" in client.get(f"/jobs/{one}").text
    assert "kabir.m@swiggy.in" in client.get(f"/jobs/{one}/contact").text
    assert _clean(client.get(f"/jobs/{two}/contact").text) == [] and _opens() == 1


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


def _more(n, **kw):
    return [make_job(url=f"https://www.linkedin.com/posts/more-{i}", title=f"Data Intern {i}", company=f"Co {i}",
                     poster_name=f"Poster{i} Name{i}", direct_email=f"hire{i}@co{i}.in", raw_text="Hiring now.", **kw)
            for i in range(n)]


def test_more_hidden_jobs_are_offered_right_after_the_free_contact(client):
    make_student(email="free@example.com", name="Asha Rao")
    jid = _hidden_job()
    _more(5)
    make_job(url="https://jobs.example.com/x", title="Portal Role", is_hidden=False, source="greenhouse")
    make_job(url="https://www.linkedin.com/posts/us", title="Role Abroad", market="us")
    login(client, "free@example.com", name="Asha Rao")
    before = client.get(f"/jobs/{jid}").text
    assert "more hidden jobs like this" not in before  # only once they've seen a contact work
    html = client.get(f"/jobs/{jid}/contact").text
    card = html.split('class="card jd-more"')[1].split("</section>")[0]
    assert "3 more hidden jobs like this" in card and "See all 3 contacts" in card and 'action="/app/upgrade"' in card
    assert card.count("<li>") == 3 and "h•••••@co" in card
    assert "hire" not in card and "Poster" not in card  # nothing about who posted them
    assert "₹399 once" in card and "25 more contacts and 25 apply links a week" in card  # Starter is what's offered here
    assert "Portal Role" not in card and "Role Abroad" not in card
    assert 'data-ph-surface="after_free_contact"' in card


def test_after_paying_the_same_card_shows_the_contacts(client):
    from datetime import datetime, timedelta, timezone

    from sonar.models import User

    uid = make_student(email="free@example.com", name="Asha Rao")
    jid = _hidden_job()
    _more(3)
    login(client, "free@example.com", name="Asha Rao")
    client.get(f"/jobs/{jid}/contact")
    with session_scope() as s:
        u = s.get(User, uid)
        u.plan, u.plan_until = "unlimited", datetime.now(timezone.utc) + timedelta(days=30)
    card = client.get(f"/jobs/{jid}").text.split('class="card jd-more"')[1].split("</section>")[0]
    assert "hire0@co0.in" in card and "See all" not in card and "paywall_viewed" not in card


def test_no_empty_offer_when_nothing_is_similar(client):
    make_student(email="free@example.com", name="Asha Rao")
    jid = _hidden_job()
    login(client, "free@example.com", name="Asha Rao")
    html = client.get(f"/jobs/{jid}/contact").text
    assert "jd-more" not in html and "Pro opens every other contact" in html
