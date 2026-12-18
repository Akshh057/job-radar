"""Dodo payments: webhook signatures, granting Pro and boosts, and applying without Gmail."""

import base64
import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from sonar import payments
from sonar.db import session_scope
from sonar.models import Application, Job, User
from sonar.payments import Payment
from sonar.settings import get_settings

from tests.factories import make_job, make_student

SECRET = "whsec_" + base64.b64encode(b"test-signing-key-32-bytes-long!!").decode()


def sign(body: bytes, wid="msg_1", ts=None, secret=SECRET):
    ts = str(int(ts if ts is not None else time.time()))
    key = base64.b64decode(secret.split("_", 1)[1])
    sig = base64.b64encode(hmac.new(key, f"{wid}.{ts}.".encode() + body, hashlib.sha256).digest()).decode()
    return {"webhook-id": wid, "webhook-timestamp": ts, "webhook-signature": f"v1,{sig}"}


@pytest.fixture
def dodo(monkeypatch):
    monkeypatch.setenv("DODO_API_KEY", "test_key")
    monkeypatch.setenv("DODO_WEBHOOK_KEY", SECRET)
    monkeypatch.setenv("DODO_PRODUCT_PRO_WEEK", "pdt_week")
    monkeypatch.setenv("DODO_PRODUCT_PRO_MONTH", "pdt_month")
    monkeypatch.setenv("DODO_PRODUCT_BOOST", "pdt_boost")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def client():
    from sonar.web.app import create_app

    return TestClient(create_app())


def _row(kind, user_id=None, job_id=None):
    with session_scope() as s:
        p = Payment(kind=kind, user_id=user_id, job_id=job_id, amount=payments.PRODUCTS[kind].price_paise)
        s.add(p)
        s.flush()
        return p.id


def _paid(ref, amount, pid="pay_abc123", currency="INR", status="succeeded"):
    return {"payment_id": pid, "status": status, "total_amount": amount, "currency": currency,
            "metadata": {"payment_ref": str(ref)}}


def test_webhook_signature():
    body = b'{"type":"payment.succeeded"}'
    h = sign(body)
    assert payments.verify_webhook(body, h["webhook-id"], h["webhook-timestamp"], h["webhook-signature"], SECRET)
    assert not payments.verify_webhook(body + b" ", h["webhook-id"], h["webhook-timestamp"], h["webhook-signature"], SECRET)
    old = sign(body, ts=time.time() - 3600)
    assert not payments.verify_webhook(body, old["webhook-id"], old["webhook-timestamp"], old["webhook-signature"], SECRET)
    assert not payments.verify_webhook(body, h["webhook-id"], h["webhook-timestamp"], h["webhook-signature"], "")


def test_pro_grant_is_idempotent_and_stacks(dodo):
    uid = make_student(chat=None)
    ref = _row("pro_month", user_id=uid)
    with session_scope() as s:
        pay, why = payments.confirm(s, _paid(ref, 29900))
        assert why == "" and pay.status == "paid"
    with session_scope() as s:
        u = s.get(User, uid)
        until = u.plan_until
        assert u.plan == "unlimited" and until > datetime.now(timezone.utc) + timedelta(days=29)
    with session_scope() as s:  # the webhook and the return page both confirm: no second grant
        assert payments.confirm(s, _paid(ref, 29900))[1] == ""
        assert s.get(User, uid).plan_until == until
    ref2 = _row("pro_week", user_id=uid)
    with session_scope() as s:
        payments.confirm(s, _paid(ref2, 9900, pid="pay_second"))
    with session_scope() as s:
        assert s.get(User, uid).plan_until == until + timedelta(days=7)


def test_confirm_refuses_bad_payments(dodo):
    uid = make_student(chat=None)
    ref = _row("pro_month", user_id=uid)
    with session_scope() as s:
        assert payments.confirm(s, _paid(ref, 100))[1].startswith("paid 100")
        assert payments.confirm(s, _paid(ref, 29900, currency="USD"))[1] == "currency USD"
        assert payments.confirm(s, _paid(ref, 29900, status="failed"))[1] == "status failed"
        assert payments.confirm(s, {"status": "succeeded", "metadata": {}})[1] == "no payment_ref in metadata"
    with session_scope() as s:
        assert s.get(User, uid).plan == "free"


def test_boost_pins_job_then_expires(dodo):
    jid = make_job()
    ref = _row("boost", job_id=jid)
    with session_scope() as s:
        payments.confirm(s, _paid(ref, 249900))
    with session_scope() as s:
        assert s.get(Job, jid).is_featured
        s.get(Payment, ref).active_until = datetime.now(timezone.utc) - timedelta(minutes=1)
    with session_scope() as s:
        assert payments.expire_boosts(s) == 1
    with session_scope() as s:
        assert not s.get(Job, jid).is_featured


def test_webhook_route_grants(dodo, client):
    jid = make_job()
    ref = _row("boost", job_id=jid)
    body = json.dumps({"type": "payment.succeeded", "data": _paid(ref, 249900)}).encode()
    assert client.post("/webhooks/dodo", content=body, headers={"webhook-id": "x"}).status_code == 401
    r = client.post("/webhooks/dodo", content=body, headers=sign(body))
    assert r.status_code == 200
    with session_scope() as s:
        assert s.get(Job, jid).is_featured


def test_boost_page_and_checkout(dodo, client, monkeypatch):
    jid = make_job()
    page = client.get(f"/boost/{jid}")
    assert page.status_code == 200 and "₹2,499" in page.text
    sent = {}

    def fake(method, path, body=None):
        sent.update(method=method, path=path, body=body)
        return {"session_id": "cks_1", "checkout_url": "https://checkout.example/cks_1"}

    monkeypatch.setattr(payments, "_dodo", fake)
    r = client.post(f"/boost/{jid}", data={"email": "founder@startup.in"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "https://checkout.example/cks_1"
    assert sent["body"]["product_cart"] == [{"product_id": "pdt_boost", "quantity": 1}]
    with session_scope() as s:
        pay = s.scalar(select(Payment).where(Payment.job_id == jid))
        assert pay.checkout_session_id == "cks_1" and sent["body"]["metadata"]["payment_ref"] == str(pay.id)


def test_checkout_hidden_without_keys(client):
    jid = make_job()
    assert "Boosts open soon" in client.get(f"/boost/{jid}").text
    assert client.post(f"/boost/{jid}", data={"email": "a@b.co"}).status_code == 404


def test_send_it_yourself(client):
    from tests.test_web import login

    login(client, "self@example.com")
    jid = make_job()
    with session_scope() as s:
        uid = s.scalar(select(User.id).where(User.email == "self@example.com"))
        u = s.get(User, uid)  # Pro sees the poster's address on post-only jobs
        u.plan, u.plan_until = "unlimited", datetime.now(timezone.utc) + timedelta(days=30)
        a = Application(user_id=uid, job_id=jid, status="draft", to_email="hr@swiggy.in",
                        subject="Application", body="Hello")
        s.add(a)
        s.flush()
        aid = a.id
    page = client.get(f"/app/applications/{aid}")
    assert "Open in Gmail" in page.text and "mail.google.com/mail/?view=cm" in page.text
    r = client.post(f"/app/applications/{aid}/sent-myself", data={"subject": "New subject", "body": "Hi there"},
                    follow_redirects=False)
    assert r.status_code == 303
    with session_scope() as s:
        a = s.get(Application, aid)
        assert a.status == "sent" and a.subject == "New subject" and a.sent_at
