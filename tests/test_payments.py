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
    prod = payments.PRODUCTS[kind]
    with session_scope() as s:
        p = Payment(kind=kind, user_id=user_id, job_id=job_id, amount=prod.price_cents, currency=prod.currency)
        s.add(p)
        s.flush()
        return p.id


def _paid(ref, amount, pid="pay_abc123", currency="USD", status="succeeded"):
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
        pay, why = payments.confirm(s, _paid(ref, 1900))
        assert why == "" and pay.status == "paid"
    with session_scope() as s:
        u = s.get(User, uid)
        until = u.plan_until
        assert u.plan == "unlimited" and until > datetime.now(timezone.utc) + timedelta(days=29)
    with session_scope() as s:  # the webhook and the return page both confirm: no second grant
        assert payments.confirm(s, _paid(ref, 1900))[1] == ""
        assert s.get(User, uid).plan_until == until
    ref2 = _row("pro_week", user_id=uid)
    with session_scope() as s:
        payments.confirm(s, _paid(ref2, 900, pid="pay_second"))
    with session_scope() as s:
        assert s.get(User, uid).plan_until == until + timedelta(days=7)


def test_confirm_refuses_bad_payments(dodo):
    uid = make_student(chat=None)
    ref = _row("pro_month", user_id=uid)
    with session_scope() as s:
        assert payments.confirm(s, _paid(ref, 100))[1].startswith("paid 100")
        assert payments.confirm(s, _paid(ref, 1900, currency="INR"))[1] == "currency INR"
        assert payments.confirm(s, _paid(ref, 1900, status="failed"))[1] == "status failed"
        assert payments.confirm(s, {"status": "succeeded", "metadata": {}})[1] == "no payment_ref in metadata"
    with session_scope() as s:
        assert s.get(User, uid).plan == "free"


def test_boost_pins_job_then_expires(dodo):
    jid = make_job()
    ref = _row("boost", job_id=jid)
    with session_scope() as s:
        payments.confirm(s, _paid(ref, 4900))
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
    body = json.dumps({"type": "payment.succeeded", "data": _paid(ref, 4900)}).encode()
    assert client.post("/webhooks/dodo", content=body, headers={"webhook-id": "x"}).status_code == 401
    r = client.post("/webhooks/dodo", content=body, headers=sign(body))
    assert r.status_code == 200
    with session_scope() as s:
        assert s.get(Job, jid).is_featured


def test_boost_page_and_checkout(dodo, client, monkeypatch):
    jid = make_job()
    page = client.get(f"/boost/{jid}")
    assert page.status_code == 200 and "$49" in page.text
    sent = {}

    def fake(method, path, body=None):
        sent.update(method=method, path=path, body=body)
        return {"session_id": "cks_1", "checkout_url": "https://checkout.example/cks_1"}

    monkeypatch.setattr(payments, "_dodo", fake)
    r = client.post(f"/boost/{jid}", data={"email": "founder@startup.in"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "https://checkout.example/cks_1"
    assert sent["body"]["product_cart"] == [{"product_id": "pdt_boost", "quantity": 1}]
    assert sent["body"]["billing_currency"] == "USD"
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


def test_india_is_100_percent_free_and_hides_checkout(dodo, client):
    r = client.post(
        "/auth/dev",
        data={"email": "india@example.com", "name": "Riya", "role": "student", "next": "/app/settings"},
        headers={"CF-IPCountry": "IN"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    page = client.get("/app/settings", headers={"CF-IPCountry": "IN"})
    assert page.status_code == 200
    assert "100% free in India" in page.text
    assert "$9 for 7 days" not in page.text
    up = client.post("/app/upgrade", data={"plan": "pro_week"}, headers={"CF-IPCountry": "IN"}, follow_redirects=False)
    assert up.status_code == 303 and up.headers["location"] == "/app/settings"


def test_outside_india_gets_3_lifetime_sends_then_usd_pro(dodo, client, monkeypatch):
    from sonar.models import Profile, Task
    from sonar.services import actions, gmail, plans
    from tests.conftest import drain

    r = client.post(
        "/auth/dev",
        data={"email": "us@example.com", "name": "Alex", "role": "student", "next": "/app/settings"},
        headers={"CF-IPCountry": "US"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    page = client.get("/app/settings", headers={"CF-IPCountry": "US"})
    assert page.status_code == 200
    assert "0 of 3 free Gmail sends used" in page.text
    assert "$9 for 7 days" in page.text and "$19 for 30 days" in page.text
    assert "Try unlimited free" not in page.text

    with session_scope() as s:
        u = s.scalars(select(User).where(User.email == "us@example.com")).one()
        uid = u.id
        assert u.country == "US" and plans.is_paid_region(u) and plans.lifetime_limit(u) == 3
        assert "Pro pass" in plans.start_trial(u)
        assert plans.effective_plan(u) == "free"
        p = s.get(Profile, uid)
        p.roles, p.markets, p.cities = ["software"], ["us"], ["San Francisco"]
        p.job_types, p.skills, p.resume_text, p.apply_mode = ["full_time"], ["python"], "Alex. Python, React.", "ask"
        gmail.store_tokens(
            s, uid,
            {"access_token": "t", "refresh_token": "r", "expires_in": 3600,
             "scope": "openid email https://www.googleapis.com/auth/gmail.send"},
            "us@example.com",
        )

    sends = []
    monkeypatch.setattr(gmail, "send", lambda *a, **k: sends.append(a) or gmail.Sent(f"m{len(sends)}", f"t{len(sends)}"))

    jobs = [make_job(url=f"https://linkedin.com/posts/us-{i}", direct_email=f"hiring{i}@startup.com") for i in range(4)]
    for jid in jobs[:3]:
        with session_scope() as s:
            actions.apply_now(s, uid, jid, approved=True)
    drain()
    assert len(sends) == 3
    with session_scope() as s:
        assert s.get(User, uid).sends_used == 3

    # Clearing history must NOT reset the 3-send lifetime allowance.
    with session_scope() as s:
        for a in s.scalars(select(Application).where(Application.user_id == uid)).all():
            s.delete(a)
    with session_scope() as s:
        app, msg = actions.apply_now(s, uid, jobs[3], approved=True)
        assert app.status == "draft" and "$9" in msg and "$19" in msg
        # Even if manually queued, worker blocks it and does NOT defer to tomorrow.
        actions.approve_application(s, app.id, uid)
    drain()
    assert len(sends) == 3
    with session_scope() as s:
        a = s.scalars(select(Application).where(Application.user_id == uid, Application.job_id == jobs[3])).one()
        assert a.status == "draft" and "$9" in a.error
        assert not s.scalars(select(Task).where(Task.dedupe_key == f"send_app_later:{a.id}")).first()

    # Upgrading to USD Pro ($9 / 7 days) unlocks sending immediately.
    sent_dodo = {}
    monkeypatch.setattr(payments, "_dodo", lambda m, p, body=None: sent_dodo.update(body=body) or {
        "session_id": "cks_us", "checkout_url": "https://checkout.example/cks_us"
    })
    up = client.post("/app/upgrade", data={"plan": "pro_week"}, follow_redirects=False)
    assert up.status_code == 303 and up.headers["location"] == "https://checkout.example/cks_us"
    assert sent_dodo["body"]["billing_currency"] == "USD"
    assert sent_dodo["body"]["billing_address"] == {"country": "US"}

    with session_scope() as s:
        pay = s.scalar(select(Payment).where(Payment.user_id == uid))
        _, why = payments.confirm(s, _paid(pay.id, 900, pid="pay_us_1", currency="USD"))
        assert why == ""
        a = s.scalars(select(Application).where(Application.user_id == uid, Application.job_id == jobs[3])).one()
        actions.approve_application(s, a.id, uid)
    drain()
    assert len(sends) == 4


def test_outside_india_auto_apply_stops_at_3_lifetime_sends(monkeypatch):
    from sonar.models import Match, Profile, Task
    from sonar.services import actions, gmail
    from tests.conftest import drain

    sends = []
    monkeypatch.setattr(gmail, "send", lambda *a, **k: sends.append(a) or gmail.Sent(f"m{len(sends)}", f"t{len(sends)}"))
    uid = make_student(gmail=True, apply_mode="auto", auto_apply_min_score=80)
    with session_scope() as s:
        u = s.get(User, uid)
        u.country = "GB"
        p = s.get(Profile, uid)
        p.markets = ["europe"]
    for i in range(5):
        jid = make_job(url=f"https://linkedin.com/posts/uk-{i}", direct_email=f"lead{i}@ukstartup.co")
        with session_scope() as s:
            s.add(Match(user_id=uid, job_id=jid, score=95 - i, reasons=["exact fit"]))
    assert actions.run_auto_apply(uid) == 3
    drain()
    assert len(sends) == 3
    with session_scope() as s:
        assert not s.scalars(select(Task).where(Task.dedupe_key == f"auto_apply_morning:{uid}")).first()


