"""Paying at a job's contact lock before signing up: Pro waits for the paid email, and paying never signs anyone in."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from sonar import payments
from sonar.db import session_scope
from sonar.models import User
from sonar.payments import Payment
from sonar.settings import get_settings

from tests.factories import make_student
from tests.test_contact_paywall import _hidden_job
from tests.test_web import login


@pytest.fixture
def dodo(monkeypatch):
    monkeypatch.setenv("DODO_API_KEY", "test_key")
    monkeypatch.setenv("DODO_PRODUCT_PRO_WEEK", "pdt_week")
    monkeypatch.setenv("DODO_PRODUCT_PRO_MONTH_USD", "pdt_usd_month")
    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setenv("EMAIL_FROM", "HiringSonar <hello@mail.example.com>")
    get_settings.cache_clear()
    sent = {}

    def fake(method, path, body=None):
        sent.update(method=method, path=path, body=body)
        if method == "POST":
            return {"session_id": "cks_guest", "checkout_url": "https://checkout.example/cks_guest"}
        ref = sent["ref"]
        return {"payment_id": "pay_guest1", "status": "succeeded", "total_amount": 9900, "currency": "INR",
                "checkout_session_id": "cks_guest", "metadata": {"payment_ref": ref},
                "customer": {"email": sent.get("paid_email", "Buyer@Example.com")}}

    monkeypatch.setattr(payments, "_dodo", fake)
    yield sent
    get_settings.cache_clear()


@pytest.fixture
def client():
    from sonar.web.app import create_app

    return TestClient(create_app())


def _checkout(client, dodo, jid):
    r = client.post("/pay/guest", data={"plan": "pro_week", "job_id": jid}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "https://checkout.example/cks_guest"
    dodo["ref"] = dodo["body"]["metadata"]["payment_ref"]
    return dodo["ref"]


def test_guest_pays_then_signs_in_with_that_email(dodo, client):
    jid = _hidden_job()
    ref = _checkout(client, dodo, jid)
    assert dodo["body"]["customer"] is None  # Dodo asks for the email
    with session_scope() as s:
        pay = s.get(Payment, int(ref))
        assert pay.user_id is None and pay.job_id == jid
    r = client.get("/payments/return?payment_id=pay_guest1&status=succeeded", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(f"/login?next=/jobs/{jid}")
    page = client.get(r.headers["location"]).text
    assert "Paid. Now sign in to see it." in page and 'value="buyer@example.com"' in page
    with session_scope() as s:
        pay = s.get(Payment, int(ref))
        assert pay.status == "paid" and pay.email == "buyer@example.com" and pay.user_id is None
    # paying did not sign anyone in
    assert "Who posted it, and how to reach them" in client.get(f"/jobs/{jid}").text
    login(client, "buyer@example.com")
    with session_scope() as s:
        u = s.scalar(select(User).where(User.email == "buyer@example.com"))
        assert u.plan == "unlimited" and s.get(Payment, int(ref)).user_id == u.id
    assert "Who posted it, and how to reach them" not in client.get(f"/jobs/{jid}").text


def test_someone_else_signing_in_does_not_get_it(dodo, client):
    jid = _hidden_job()
    ref = _checkout(client, dodo, jid)
    client.get("/payments/return?payment_id=pay_guest1&status=succeeded")
    login(client, "other@example.com")
    with session_scope() as s:
        assert s.scalar(select(User).where(User.email == "other@example.com")).plan == "free"
        assert s.get(Payment, int(ref)).user_id is None


def test_paid_email_of_an_existing_account_gets_pro_but_no_sign_in(dodo, client):
    uid = make_student(email="have@example.com", chat=None)
    dodo["paid_email"] = "have@example.com"
    jid = _hidden_job()
    ref = _checkout(client, dodo, jid)
    r = client.get("/payments/return?payment_id=pay_guest1&status=succeeded", follow_redirects=False)
    assert r.headers["location"].startswith("/login?")
    with session_scope() as s:
        assert s.get(User, uid).plan == "unlimited" and s.get(Payment, int(ref)).user_id == uid
    assert "Who posted it, and how to reach them" in client.get(f"/jobs/{jid}").text  # still signed out
    login(client, "have@example.com")  # claiming again adds nothing: the row is already theirs
    with session_scope() as s:
        until = s.get(User, uid).plan_until
    login(client, "have@example.com")
    with session_scope() as s:
        assert s.get(User, uid).plan_until == until


def test_webhook_before_return_still_waits_for_sign_in(dodo, client):
    jid = _hidden_job()
    ref = _checkout(client, dodo, jid)
    with session_scope() as s:
        pay, why = payments.confirm(s, payments._dodo("GET", "/payments/pay_guest1"))
        assert why == "" and pay.user_id is None
    login(client, "buyer@example.com")
    with session_scope() as s:
        assert s.scalar(select(User).where(User.email == "buyer@example.com")).plan == "unlimited"


def test_guest_checkout_rejects_unknown_plans(dodo, client):
    assert client.post("/pay/guest", data={"plan": "boost"}).status_code == 404


def test_signed_in_lock_still_uses_the_account_checkout(dodo, client):
    make_student(email="in@example.com", chat=None)
    jid = _hidden_job()
    login(client, "in@example.com")
    html = client.get(f"/jobs/{jid}", headers={"cf-ipcountry": "IN"}).text
    assert 'action="/app/upgrade"' in html and 'action="/pay/guest"' not in html


def test_signing_in_with_another_email_says_where_the_pro_is(dodo, client):
    jid = _hidden_job()
    _checkout(client, dodo, jid)
    client.get("/payments/return?payment_id=pay_guest1&status=succeeded")
    r = client.post("/auth/dev", data={"email": "wrong@example.com", "next": f"/jobs/{jid}"})
    assert "Your payment is saved for buyer@example.com" in r.text
