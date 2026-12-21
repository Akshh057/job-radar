"""One email to people who started paying for Pro and didn't finish."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from sonar import payments
from sonar.db import session_scope
from sonar.models import User
from sonar.services import mailer
from sonar.settings import get_settings

from tests.factories import make_student

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def mail(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setenv("EMAIL_FROM", "HiringSonar <hello@mail.example.com>")
    monkeypatch.setenv("DODO_API_KEY", "test_key")
    monkeypatch.setenv("DODO_PRODUCT_PRO_WEEK", "pdt_week")
    get_settings.cache_clear()
    sent = []
    monkeypatch.setattr(mailer, "send", lambda to, subject, text, **k: sent.append((to, subject, text, k)) or "id1")
    yield sent
    get_settings.cache_clear()


def _checkout(uid, hours_ago, status="created", kind="pro_week"):
    with session_scope() as s:
        p = payments.Payment(kind=kind, user_id=uid, email="x@example.com", amount=9900, currency="INR",
                             status=status, created_at=NOW - timedelta(hours=hours_ago))
        s.add(p)
        s.flush()
        return p.id


def _run():
    with session_scope() as s:
        return mailer.remind_abandoned_checkouts(s, now=NOW)


def test_sends_one_reminder_with_pay_and_unsubscribe_links(mail):
    uid = make_student(email="abandon@example.com", name="Yogi V", chat=None)
    _checkout(uid, 3)
    _checkout(uid, 2)  # tapped twice: still one email
    assert _run() == 1
    to, subject, text, k = mail[0]
    assert to == "abandon@example.com" and "still open" in subject
    assert "Hi Yogi" in text and "₹99 for 7 days" in text and "/pay/again?t=" in text
    assert "/email/unsubscribe?t=" in k["unsubscribe_url"]
    assert _run() == 0 and len(mail) == 1  # never twice


def test_waits_an_hour_and_gives_up_after_two_days(mail):
    a = make_student(email="tooearly@example.com", chat=None)
    b = make_student(email="toolate@example.com", chat=None)
    _checkout(a, 0.5)
    _checkout(b, 50)
    assert _run() == 0 and mail == []


def test_no_email_to_payers_pro_users_or_opt_outs(mail):
    paid = make_student(email="paid@example.com", chat=None)
    _checkout(paid, 5, status="paid")
    _checkout(paid, 3)
    out = make_student(email="optout@example.com", chat=None)
    pro = make_student(email="pro@example.com", chat=None)
    with session_scope() as s:
        s.get(User, out).email_opt_out = True
        u = s.get(User, pro)
        u.plan, u.plan_until = "unlimited", datetime.now(timezone.utc) + timedelta(days=5)
    _checkout(out, 3)
    _checkout(pro, 3)
    assert _run() == 0 and mail == []


def test_off_without_a_resend_key(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    get_settings.cache_clear()
    uid = make_student(email="nokey@example.com", chat=None)
    _checkout(uid, 3)
    assert not mailer.enabled() and _run() == 0
    get_settings.cache_clear()


def test_pay_again_link_starts_a_checkout_without_sign_in(mail, monkeypatch):
    from sonar.web.app import create_app

    uid = make_student(email="again@example.com", chat=None)
    calls = []
    monkeypatch.setattr(payments, "_dodo", lambda m, path, body=None: calls.append(body) or
                        {"checkout_url": "https://checkout.example/x", "session_id": "cks_1"})
    c = TestClient(create_app())
    r = c.get(f"/pay/again?t={mailer.pay_token(uid, 'pro_week')}", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "https://checkout.example/x"
    assert calls[0]["customer"]["email"] == "again@example.com"
    bad = c.get("/pay/again?t=forged", follow_redirects=False)
    assert bad.headers["location"].startswith("/app/settings") and len(calls) == 1


def test_unsubscribe_page_and_one_click(mail):
    from sonar.web.app import create_app

    uid = make_student(email="unsub@example.com", chat=None)
    c = TestClient(create_app())
    tok = mailer.unsubscribe_token(uid)
    assert "Stop emails from HiringSonar?" in c.get(f"/email/unsubscribe?t={tok}").text
    with session_scope() as s:
        assert not s.get(User, uid).email_opt_out  # opening the link alone changes nothing
    r = c.post(f"/email/unsubscribe?t={tok}", data={"List-Unsubscribe": "One-Click"})
    assert "unsubscribed" in r.text
    with session_scope() as s:
        assert s.get(User, uid).email_opt_out
    assert "doesn't work" in c.get("/email/unsubscribe?t=nope").text


def test_send_calls_resend_with_reply_to_and_unsubscribe_headers(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setenv("EMAIL_FROM", "HiringSonar <hello@mail.example.com>")
    monkeypatch.setenv("SUPPORT_EMAIL", "help@hiringsonar.com")
    get_settings.cache_clear()
    seen = {}

    class R:
        status_code = 200

        def json(self):
            return {"id": "em_1"}

    def fake_post(url, json, timeout, headers):
        seen.update(url=url, body=json, auth=headers["Authorization"])
        return R()

    monkeypatch.setattr(mailer.httpx, "post", fake_post)
    assert mailer.send("a@example.com", "Hi", "Body", unsubscribe_url="https://x/u") == "em_1"
    get_settings.cache_clear()
    assert seen["url"] == mailer.RESEND_URL and seen["auth"] == "Bearer re_test"
    assert seen["body"]["reply_to"] == "help@hiringsonar.com"
    assert seen["body"]["headers"]["List-Unsubscribe"] == "<https://x/u>"
