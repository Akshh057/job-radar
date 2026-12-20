"""Paying is offered right at the contact lock, and drafts without a resume stay honest."""

import pytest
from fastapi.testclient import TestClient

from sonar import ai
from sonar.db import session_scope
from sonar.models import User
from sonar.settings import get_settings

from tests.factories import make_job, make_student
from tests.test_contact_paywall import _hidden_job
from tests.test_web import login


@pytest.fixture
def dodo(monkeypatch):
    monkeypatch.setenv("DODO_API_KEY", "test_key")
    monkeypatch.setenv("DODO_PRODUCT_PRO_WEEK", "pdt_week")
    monkeypatch.setenv("DODO_PRODUCT_PRO_MONTH", "pdt_month")
    monkeypatch.setenv("DODO_PRODUCT_PRO_MONTH_USD", "pdt_usd_month")
    monkeypatch.setenv("DODO_PRODUCT_PRO_YEAR_USD", "pdt_usd_year")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def client():
    from sonar.web.app import create_app

    return TestClient(create_app())


def test_job_page_offers_paying_first_and_the_trial_second(dodo, client):
    make_student(email="pay@example.com", chat=None)
    jid = _hidden_job()
    login(client, "pay@example.com")
    html = client.get(f"/jobs/{jid}", headers={"cf-ipcountry": "IN"}).text
    assert 'action="/app/upgrade"' in html and 'value="pro_week"' in html
    assert "See the contact · ₹99 for 7 days" in html
    assert html.index("See the contact") < html.index("Or try it free")
    assert f'name="next" value="/jobs/{jid}"' in html


def test_job_page_offer_is_in_dollars_outside_india(dodo, client):
    make_student(email="us@example.com", chat=None)
    jid = _hidden_job()
    login(client, "us@example.com")
    html = client.get(f"/jobs/{jid}", headers={"cf-ipcountry": "US"}).text
    assert 'value="pro_month_usd"' in html and "$19 for 30 days" in html


def test_no_trial_button_once_the_trial_is_used(dodo, client):
    uid = make_student(email="used@example.com", chat=None)
    with session_scope() as s:
        s.get(User, uid).trial_used = True
    jid = _hidden_job()
    login(client, "used@example.com")
    html = client.get(f"/jobs/{jid}", headers={"cf-ipcountry": "IN"}).text
    assert "See the contact" in html and "Or try it free" not in html


def test_without_checkout_set_up_the_trial_stays_the_main_button(client, monkeypatch):
    monkeypatch.setenv("DODO_API_KEY", "")
    get_settings.cache_clear()
    make_student(email="nopay@example.com", chat=None)
    jid = _hidden_job()
    login(client, "nopay@example.com")
    html = client.get(f"/jobs/{jid}").text
    get_settings.cache_clear()
    assert "See the contact" not in html and "Try Pro free" in html


def test_checkout_from_the_job_page_returns_to_the_job(dodo, client, monkeypatch):
    from sonar import payments

    monkeypatch.setattr(payments, "_dodo", lambda *a, **k: {"checkout_url": "https://checkout.example/x",
                                                             "session_id": "cs_1"})
    make_student(email="go@example.com", chat=None)
    jid = _hidden_job()
    login(client, "go@example.com")
    r = client.post("/app/upgrade", data={"plan": "pro_week", "next": f"/jobs/{jid}"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "https://checkout.example/x"


def test_draft_without_resume_does_not_claim_one(dodo, client):
    make_student(email="nores@example.com", chat=None, resume_text="", skills=[])
    jid = make_job(url="https://www.linkedin.com/posts/nores-1", direct_email="hr@acme.com")
    login(client, "nores@example.com")
    r = client.post(f"/app/jobs/{jid}/apply")
    html = r.text
    assert "your resume is attached" not in html
    assert "Add your resume" in html
    assert "Attached my resume" not in html and "I build and ship" not in html


def test_template_without_resume_is_honest_and_with_resume_unchanged():
    job = {"title": "Sales Intern", "company": "Acme", "raw_text": "We are hiring", "skills": []}
    bare = ai._template_application({"name": "Asha K", "resume_text": "", "skills": []}, job)
    assert "Attached my resume" not in bare.body and "Happy to send my resume" in bare.body
    full = ai._template_application({"name": "Asha K", "resume_text": "Asha. Sold 200 units.", "skills": []}, job)
    assert "Attached my resume" in full.body


def test_writer_skips_the_ai_without_a_resume(monkeypatch):
    monkeypatch.setattr(ai, "_parse", lambda *a, **k: (_ for _ in ()).throw(AssertionError("AI called")))
    job = {"title": "Sales Intern", "company": "Acme", "raw_text": "We are hiring", "skills": []}
    out = ai.write_application({"name": "Asha", "resume_text": "  ", "skills": []}, job)
    assert "Acme" in out.body
