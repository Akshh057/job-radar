"""Starter: paid once, more contacts and apply links than Free, for good."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from sonar import payments
from sonar.db import session_scope
from sonar.models import User
from sonar.services import contact, mailer, plans

from tests.factories import make_job, make_student
from tests.test_web import login

IN = {"user-agent": "Mozilla/5.0 (iPhone)", "cf-ipcountry": "IN"}


@pytest.fixture
def client(monkeypatch):
    from sonar.web.app import create_app

    monkeypatch.setattr(payments, "enabled", lambda k: True)
    return TestClient(create_app(), headers=IN)


def _paid(s, kind, user_id=None, email="", pid="pay_1", amount=None):
    prod = payments.PRODUCTS[kind]
    pay = payments.Payment(kind=kind, user_id=user_id, email=email, amount=prod.amount, currency=prod.currency)
    s.add(pay)
    s.flush()
    return payments.confirm(s, {"status": "succeeded", "payment_id": pid, "currency": prod.currency,
                                "total_amount": prod.amount if amount is None else amount,
                                "metadata": {"payment_ref": str(pay.id)}, "customer": {"email": email}})


def test_prices():
    assert payments.price("starter") == "₹399" and payments.price("starter_usd") == "$4"


def test_paying_adds_contacts_and_links_and_never_ends():
    uid = make_student()
    with session_scope() as s:
        u = s.get(User, uid)
        before = contact.free_left(u)
        assert contact.link_limit(u) == 3
        pay, why = _paid(s, "starter", uid)
        assert pay.status == "paid" and why == ""
        assert contact.free_left(u) == before + 25 and contact.link_limit(u) == 25
        assert plans.effective_plan(u) == "free" and u.plan_until is None  # not Pro: alerts stay daily
        assert not contact.is_pro(u) and plans.describe(u).startswith("Starter")


def test_short_payment_grants_nothing():
    uid = make_student()
    with session_scope() as s:
        assert _paid(s, "starter", uid, amount=9900)[0] is None
        assert s.get(User, uid).starter_at is None


def test_pro_still_works_on_top():
    uid = make_student()
    with session_scope() as s:
        u = s.get(User, uid)
        _paid(s, "starter", uid)
        _paid(s, "pro_week", uid, pid="pay_2")
        assert contact.is_pro(u) and u.starter_at


def test_guest_gets_it_at_sign_in():
    with session_scope() as s:
        _paid(s, "starter_usd", email="late@example.com")
        u = User(email="late@example.com", name="Late")
        s.add(u)
        s.flush()
        assert payments.claim_guest_pro(s, u) == 0  # no Pro days
        assert u.starter_at and u.plan == "free"
        assert payments.claim_guest_pro(s, u) == 0


def _links(n):
    return [make_job(url=f"https://jobs.example.com/s-{i}", source="greenhouse", is_hidden=False, direct_email="",
                     apply_contact="", title=f"Engineer {i}", raw_text="Build things.") for i in range(n)]


def test_paywall_sells_it_and_owner_gets_25_links(client):
    ids = _links(5)
    for j in ids[:3]:
        client.get(f"/jobs/{j}")
        client.get(f"/jobs/{j}/go", follow_redirects=False)
    page = client.get(f"/jobs/{ids[3]}").text
    assert "₹399 once" in page and "₹99 for 7 days" in page and 'value="starter"' in page
    login(client, "s@example.com")
    with session_scope() as s:
        s.scalar(select(User)).starter_at = payments._now()
    page = client.get(f"/jobs/{ids[3]}").text
    assert "of 25 apply links left" in page and "₹399" not in page


def test_not_sold_twice(client, monkeypatch):
    login(client, "s@example.com")
    monkeypatch.setattr(payments, "start_checkout", lambda *a, **k: "https://pay.example/x")
    r = client.post("/app/upgrade", data={"plan": "starter"}, follow_redirects=False)
    assert r.headers["location"] == "https://pay.example/x"
    with session_scope() as s:
        s.scalar(select(User)).starter_at = payments._now()
    r = client.post("/app/upgrade", data={"plan": "starter"}, follow_redirects=False)
    assert r.headers["location"] == "/app/settings#plan"
    assert "₹399" not in client.get("/app/settings").text


def test_return_page_does_not_need_an_end_date(client, monkeypatch):
    login(client, "s@example.com")
    with session_scope() as s:
        uid = s.scalar(select(User.id))
        pay = payments.Payment(kind="starter", user_id=uid, amount=39900, currency="INR")
        s.add(pay)
        s.flush()
        ref = str(pay.id)
    monkeypatch.setattr(payments, "fetch_payment", lambda pid: {
        "status": "succeeded", "payment_id": pid, "currency": "INR", "total_amount": 39900, "metadata": {"payment_ref": ref}})
    r = client.get("/payments/return?payment_id=pay_9&status=succeeded")
    assert r.status_code == 200 and "Starter is yours for good" in r.text


def test_pricing_page_and_reminder(client):
    page = client.get("/pricing").text
    assert "Get Starter for ₹399" in page and "₹99" in page
    page = client.get("/pricing", headers={"cf-ipcountry": "US"}).text
    assert "Get Starter for $4" in page
    uid = make_student()
    with session_scope() as s:
        text, _ = mailer._reminder_text(s.get(User, uid), "starter", "https://x")
    assert "₹399, paid once" in text and "0 days" not in text
    assert mailer.read_pay_token(mailer.pay_token(1, "starter")) == (1, "starter")
