"""Free users get one daily digest of matches; Pro and trial get each match the minute it's found.
Pro can be bought in US dollars as well as rupees."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from sonar import payments
from sonar.db import session_scope
from sonar.ingest import save_job
from sonar.models import Job, Match, User
from sonar.payments import Payment
from sonar.services import actions, plans
from sonar.settings import get_settings

from tests.conftest import drain
from tests.factories import make_job, make_student
from tests.test_web import login


def _new_job(**kw):
    with session_scope() as s:
        job = s.get(Job, make_job(**kw))
        payload = {c.name: getattr(job, c.name) for c in Job.__table__.columns if c.name != "search"}
        s.delete(job)
    save_job(payload)
    drain()


def _pro(uid, days=30):
    with session_scope() as s:
        u = s.get(User, uid)
        u.plan, u.plan_until = "unlimited", datetime.now(timezone.utc) + timedelta(days=days)


def _statuses():
    with session_scope() as s:
        return {m.user_id: m.status for m in s.scalars(select(Match))}


def test_free_match_waits_for_the_digest_and_pro_goes_out_now(sent_telegram):
    free = make_student()
    pro = make_student(email="p@x.com", chat="1002")
    _pro(pro)
    _new_job()
    assert _statuses() == {free: "new", pro: "notified"}
    assert [m["to"] for m in sent_telegram] == ["1002"]


def test_instant_setting_keeps_the_old_behaviour(sent_telegram, monkeypatch):
    monkeypatch.setenv("FREE_ALERTS", "instant")
    get_settings.cache_clear()
    try:
        free = make_student()
        _new_job()
        assert _statuses() == {free: "notified"}
    finally:
        get_settings.cache_clear()


def test_digest_goes_out_once_in_the_users_morning(sent_telegram):
    uid = make_student(markets=["india"])
    for n in range(7):
        _new_job(url=f"https://www.linkedin.com/posts/swiggy-activity-{n}", title=f"Product Analyst Intern {n}")
    assert set(_statuses().values()) == {"new"}

    evening = datetime.now(timezone.utc).replace(hour=15, minute=0)
    with session_scope() as s:
        assert actions.send_digests(s, at=evening) == 0  # 15:00 UTC is 8:30pm in India
    drain()
    assert sent_telegram == []

    morning = evening.replace(hour=plans.digest_hour(["india"]))
    with session_scope() as s:
        assert actions.send_digests(s, at=morning) == 1
    drain()
    texts = [m["text"] for m in sent_telegram]
    assert texts[0] == "Your daily matches: 7 new jobs. The best 5 are below."
    assert sum("is hiring:" in t for t in texts) == 5
    assert "+2 more matches waiting." in texts
    assert "With Pro you get each match the minute it's posted" in texts[-1]
    assert set(_statuses().values()) == {"notified"}
    with session_scope() as s:
        assert s.get(User, uid).last_digest_at == morning

    # A new match the same day waits for tomorrow's digest.
    _new_job(url="https://www.linkedin.com/posts/swiggy-activity-late", title="Data Analyst Intern")
    with session_scope() as s:
        assert actions.send_digests(s, at=morning + timedelta(minutes=30)) == 0
        assert actions.send_digests(s, at=morning + timedelta(days=1)) == 1


def test_digest_skips_pro_paused_and_people_with_nothing_new(sent_telegram):
    pro = make_student(markets=["india"])
    paused = make_student(email="q@x.com", chat="1002", markets=["india"])
    make_student(email="r@x.com", chat="1003", markets=["india"], roles=["design"], skills=["figma"])
    _new_job()
    _pro(pro)
    with session_scope() as s:
        s.get(User, paused).alerts_paused = True
    at = datetime.now(timezone.utc).replace(hour=plans.digest_hour(["india"]))
    with session_scope() as s:
        assert len(s.scalars(select(Match)).all()) == 2  # the Pro and the paused user matched
        assert actions.send_digests(s, at=at) == 0


def test_digest_hour_follows_the_first_market():
    assert plans.digest_hour(["india", "us"]) == 3
    assert plans.digest_hour(["us"]) == 13
    assert plans.digest_hour([]) == plans.digest_hour(["global"])


def test_paying_or_starting_the_trial_sends_waiting_matches(sent_telegram):
    uid = make_student()
    _new_job()
    assert _statuses() == {uid: "new"}
    with session_scope() as s:
        p = Payment(kind="pro_month_usd", user_id=uid, amount=1900, currency="USD")
        s.add(p)
        s.flush()
        pay, why = payments.confirm(s, {"payment_id": "pay_usd1", "status": "succeeded", "total_amount": 1900,
                                        "currency": "USD", "metadata": {"payment_ref": str(p.id)}})
        assert why == ""
        assert plans.instant_alerts(s.get(User, uid))
    drain()
    assert _statuses() == {uid: "notified"}


def test_starting_trial_in_bot_sends_waiting_matches(sent_telegram, monkeypatch):
    monkeypatch.setattr(get_settings(), "trial_days", 1)
    from sonar.channels import bot
    from sonar.channels.base import Inbound

    uid = make_student(chat="1001")
    _new_job()
    assert _statuses() == {uid: "new"}
    bot.handle(Inbound("telegram", "1001", data="tr:"))
    drain()
    assert _statuses() == {uid: "notified"}
    assert any("is hiring:" in m["text"] for m in sent_telegram)


# ---------------------------------------------------------------- USD checkout


@pytest.fixture
def dodo_usd(monkeypatch):
    monkeypatch.setenv("DODO_API_KEY", "test_key")
    monkeypatch.setenv("DODO_PRODUCT_PRO_MONTH_USD", "pdt_usd_month")
    monkeypatch.setenv("DODO_PRODUCT_PRO_YEAR_USD", "pdt_usd_year")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_usd_prices_and_hidden_until_configured(dodo_usd):
    assert payments.price("pro_month_usd") == "$10" and payments.price("pro_year_usd") == "$99"
    assert payments.price("pro_month") == "₹299"
    assert payments.enabled("pro_year_usd") and not payments.enabled("pro_month")
    for key in payments.PRODUCTS:
        assert "gmail" not in payments.PRODUCTS[key].description.lower()


def test_no_keys_means_no_buttons():
    get_settings.cache_clear()
    assert not any(payments.enabled(k) for k in payments.PRODUCTS)


def test_usd_checkout_charges_dollars_and_a_year_lasts_a_year(dodo_usd, monkeypatch):
    calls = []

    def fake(method, path, body=None):
        calls.append((method, path, body))
        return {"checkout_url": "https://test.checkout.dodopayments.com/s/1", "session_id": "cks_1"}

    monkeypatch.setattr(payments, "_dodo", fake)
    uid = make_student(chat=None)
    with session_scope() as s:
        url = payments.start_checkout(s, "pro_year_usd", return_url="https://x/r", user=s.get(User, uid))
        pay = s.scalars(select(Payment)).one()
        assert url.startswith("https://test.checkout") and (pay.amount, pay.currency) == (9900, "USD")
        ref = pay.id
    body = calls[0][2]
    assert body["billing_currency"] == "USD" and body["product_cart"][0]["product_id"] == "pdt_usd_year"

    paid = {"payment_id": "pay_y1", "status": "succeeded", "total_amount": 9900, "currency": "USD",
            "checkout_session_id": "cks_1", "metadata": {"payment_ref": str(ref)}}
    with session_scope() as s:
        assert payments.confirm(s, {**paid, "currency": "INR"})[1] == "currency INR"  # dollars or nothing
        pay, why = payments.confirm(s, paid)
        assert why == ""
        left = s.get(User, uid).plan_until - datetime.now(timezone.utc)
        assert timedelta(days=364) < left <= timedelta(days=365)


def test_settings_shows_the_digest_and_usd_buttons(dodo_usd):
    from sonar.web.app import create_app

    uid = make_student(chat=None)
    client = TestClient(create_app())
    with session_scope() as s:
        email = s.get(User, uid).email
    login(client, email)
    html = client.get("/app/settings").text
    assert "one digest a day" in html
    assert 'value="pro_month_usd"' in html and "$10 for 30 days" in html and "$99 for a year" in html
    assert 'value="pro_week"' not in html  # the rupee passes have no product ids here
