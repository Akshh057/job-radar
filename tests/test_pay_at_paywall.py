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
    monkeypatch.setenv("FREE_CONTACTS", "0")  # the lock once the free contact is used (tests/test_free_contact.py)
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


def test_job_page_offers_paying_and_no_trial_at_the_lock(dodo, client):
    make_student(email="pay@example.com", chat=None)
    jid = _hidden_job()
    login(client, "pay@example.com")
    html = client.get(f"/jobs/{jid}", headers={"cf-ipcountry": "IN"}).text
    assert 'action="/app/upgrade"' in html and 'value="pro_week"' in html
    assert "See the contact ·</span><span style=\"white-space:nowrap\">₹99 for 7 days</span>" in html
    assert "Or try it free" not in html and 'action="/app/settings/trial"' not in html
    assert f'name="next" value="/jobs/{jid}"' in html


def test_trial_at_the_lock_comes_back_with_the_setting(dodo, client, monkeypatch):
    monkeypatch.setenv("TRIAL_DAYS", "1")
    monkeypatch.setenv("TRIAL_AT_PAYWALL", "true")
    get_settings.cache_clear()
    make_student(email="trialon@example.com", chat=None)
    jid = _hidden_job()
    login(client, "trialon@example.com")
    html = client.get(f"/jobs/{jid}", headers={"cf-ipcountry": "IN"}).text
    assert html.index("See the contact") < html.index("Or try it free")


def test_signed_out_visitors_see_the_real_price(dodo, client):
    jid = _hidden_job()
    html = client.get(f"/jobs/{jid}", headers={"cf-ipcountry": "IN"}).text
    assert 'action="/pay/guest"' in html and "See the contact ·</span><span style=\"white-space:nowrap\">₹99 for 7 days</span>" in html
    assert "No account needed to pay" in html and "Or sign up free first" in html
    assert "New accounts get Pro free" not in html


def test_trial_can_be_offered_in_settings(dodo, client, monkeypatch):
    monkeypatch.setattr(get_settings(), "trial_days", 1)
    make_student(email="settrial@example.com", chat=None)
    login(client, "settrial@example.com")
    assert 'action="/app/settings/trial"' in client.get("/app/settings").text


def test_job_page_offer_is_in_dollars_outside_india(dodo, client):
    make_student(email="us@example.com", chat=None)
    jid = _hidden_job()
    login(client, "us@example.com")
    html = client.get(f"/jobs/{jid}", headers={"cf-ipcountry": "US"}).text
    assert 'value="pro_month_usd"' in html and "$10 for 30 days" in html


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
    monkeypatch.setenv("TRIAL_DAYS", "1")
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


# ---------------------------------------------------------------- contact hint and resume on the draft

from sonar.models import Application, Profile  # noqa: E402
from sonar.services import contact  # noqa: E402
from tests.test_web import make_pdf  # noqa: E402

RESUME = ("Asha Kapoor. B.Com 2026. Sales intern at Zomato: closed 40 restaurant partners in 8 weeks. "
          "Ran campus ambassador drive for 300 students. Skills: Excel, cold calling, CRM.")


def test_email_hint_shows_proof_not_the_address():
    assert contact.email_hint("kabir.m@swiggy.in") == "k•••••@swiggy.in"
    assert contact.email_hint("not an email") == "" and contact.email_hint("") == ""


def test_locked_job_shows_the_hint_and_never_the_address(dodo, client):
    jid = _hidden_job()
    html = client.get(f"/jobs/{jid}").text
    assert "k•••••@swiggy.in" in html and "kabir.m@swiggy.in" not in html


def test_resume_upload_from_a_draft_rewrites_it(dodo, client):
    uid = make_student(email="up@example.com", chat=None, resume_text="", skills=[])
    jid = make_job(url="https://www.linkedin.com/posts/up-1", direct_email="hr@acme.com")
    login(client, "up@example.com")
    client.post(f"/app/jobs/{jid}/apply")
    with session_scope() as s:
        app = s.query(Application).filter_by(user_id=uid).one()
        app_id, before = app.id, app.body
    assert "Happy to send my resume" in before
    page = client.get(f"/app/applications/{app_id}").text
    assert 'action="/app/resume/upload"' in page
    r = client.post("/app/resume/upload", data={"next": f"/app/applications/{app_id}", "app_id": str(app_id)},
                    files={"resume": ("cv.pdf", make_pdf(RESUME), "application/pdf")}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/app/applications/{app_id}"
    with session_scope() as s:
        p = s.get(Profile, uid)
        assert "Zomato" in p.resume_text and p.job_types and p.markets
        after = s.get(Application, app_id).body
    assert "Attached my resume" in after and after != before
    page = client.get(f"/app/applications/{app_id}").text
    assert "your resume is attached" in page and 'action="/app/resume/upload"' not in page
    assert client.get("/app", follow_redirects=False).status_code == 200  # no longer sent to the profile form


def test_resume_upload_rejects_non_pdf_and_scans(dodo, client):
    uid = make_student(email="bad@example.com", chat=None, resume_text="", skills=[])
    login(client, "bad@example.com")
    r = client.post("/app/resume/upload", data={"next": "/app/applications"},
                    files={"resume": ("cv.docx", b"PK\x03\x04 not a pdf", "application/octet-stream")},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/app/applications"
    r = client.post("/app/resume/upload", data={"next": "//evil.example"},
                    files={"resume": ("cv.pdf", make_pdf("hi"), "application/pdf")}, follow_redirects=False)
    assert r.headers["location"] == "/app"
    with session_scope() as s:
        assert not s.get(Profile, uid).resume_text


def test_resume_upload_cannot_touch_someone_elses_draft(dodo, client):
    other = make_student(email="other@example.com", chat=None, resume_text="", skills=[])
    jid = make_job(url="https://www.linkedin.com/posts/other-1", direct_email="hr@acme.com")
    with session_scope() as s:
        s.add(Application(user_id=other, job_id=jid, status="draft", to_email="hr@acme.com",
                          subject="s", body="untouched"))
    make_student(email="me@example.com", chat=None, resume_text="", skills=[])
    login(client, "me@example.com")
    with session_scope() as s:
        aid = s.query(Application).filter_by(user_id=other).one().id
    client.post("/app/resume/upload", data={"app_id": str(aid)},
                files={"resume": ("cv.pdf", make_pdf(RESUME), "application/pdf")})
    with session_scope() as s:
        assert s.get(Application, aid).body == "untouched"
