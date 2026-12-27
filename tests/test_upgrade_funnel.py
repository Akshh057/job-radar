"""Upgrade funnel improvements: PostHog funnel events, ?next= return after trial/checkout,
sidebar/mobile Upgrade CTA + trial countdown, single-currency regional pricing, and trial nudges."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from sonar import payments
from sonar.db import session_scope
from sonar.models import Match, User
from sonar.payments import Payment
from sonar.services import actions
from sonar.settings import get_settings

from tests.conftest import drain
from tests.factories import make_job, make_student
from tests.test_web import login


@pytest.fixture
def dodo_both(monkeypatch):
    monkeypatch.setenv("DODO_API_KEY", "test_key")
    monkeypatch.setenv("DODO_PRODUCT_PRO_MONTH_USD", "pdt_usd_month")
    monkeypatch.setenv("DODO_PRODUCT_PRO_YEAR_USD", "pdt_usd_year")
    monkeypatch.setenv("DODO_PRODUCT_PRO_WEEK", "pdt_inr_week")
    monkeypatch.setenv("DODO_PRODUCT_PRO_MONTH", "pdt_inr_month")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_single_currency_by_region_avoids_price_anchoring(dodo_both):
    from sonar.web.app import create_app

    client = TestClient(create_app())
    uid_us = make_student(email="us@example.com", markets=["us", "global"], chat=None)
    login(client, "us@example.com")
    html_us = client.get("/app/settings").text
    assert "$10 for 30 days" in html_us and "$99 for a year" in html_us
    assert "₹99 for 7 days" not in html_us and "₹299 for 30 days" not in html_us

    client_in = TestClient(create_app())
    make_student(email="in@example.com", markets=["india"], chat=None)
    login(client_in, "in@example.com")
    html_in = client_in.get("/app/settings").text
    assert "₹99 for 7 days" in html_in and "₹299 for 30 days" in html_in
    assert 'value="pro_month_usd"' not in html_in

    # Explicit ?currency=usd override works for India users too
    html_override = client_in.get("/app/settings?currency=usd").text
    assert 'value="pro_month_usd"' in html_override


def test_trial_and_checkout_return_to_the_locked_job(dodo_both, monkeypatch):
    from sonar.web.app import create_app

    client = TestClient(create_app())
    uid = make_student(email="back@example.com", markets=["us"], chat=None)
    jid = make_job(url="https://www.linkedin.com/posts/back-1", direct_email="founder@acme.com")
    login(client, "back@example.com")

    # Trial form on job page carries ?next=/jobs/{jid} and redirects right back
    job_html = client.get(f"/jobs/{jid}").text
    assert f'name="next" value="/jobs/{jid}"' in job_html
    assert 'data-ph-view="paywall_viewed"' in job_html

    r = client.post("/app/settings/trial", data={"next": f"/jobs/{jid}"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/jobs/{jid}"

    # Payment return also returns to upgrade_next stored at checkout start
    monkeypatch.setattr(payments, "_dodo", lambda m, p, b=None: {
        "checkout_url": "https://checkout.dodopayments.com/s/1", "session_id": "cks_ret1",
    })
    r_up = client.post("/app/upgrade", data={"plan": "pro_month_usd", "next": f"/jobs/{jid}"}, follow_redirects=False)
    assert r_up.status_code == 303 and "checkout.dodopayments.com" in r_up.headers["location"]
    with session_scope() as s:
        pay_id = s.scalars(select(Payment).where(Payment.user_id == uid)).one().id
    monkeypatch.setattr(payments, "fetch_payment", lambda pid: {
        "payment_id": "pay_ret1", "status": "succeeded", "total_amount": 1900, "currency": "USD",
        "checkout_session_id": "cks_ret1", "metadata": {"payment_ref": str(pay_id)},
    })
    r_ret = client.get("/payments/return?payment_id=pay_ret1", follow_redirects=False)
    assert r_ret.status_code == 303 and r_ret.headers["location"] == f"/jobs/{jid}"


def test_sidebar_upgrade_cta_trial_countdown_and_matches_lock_chip(monkeypatch):
    monkeypatch.setattr(get_settings(), "trial_days", 1)
    monkeypatch.setattr(get_settings(), "free_contacts", 0)
    from sonar.web.app import create_app

    client = TestClient(create_app())
    uid = make_student(email="cta@example.com", chat=None)
    jid = make_job(url="https://www.linkedin.com/posts/cta-1", direct_email="cto@acme.com")
    with session_scope() as s:
        s.add(Match(user_id=uid, job_id=jid, score=85, reasons=["python"], status="new"))
    login(client, "cta@example.com")

    html = client.get("/app").text
    assert "Upgrade to Pro" in html
    assert "Contact locked · Pro" in html

    # Starting trial switches sidebar CTA to a countdown
    client.post("/app/settings/trial", follow_redirects=False)
    html_trial = client.get("/app").text
    assert "Trial · 1d left" in html_trial
    assert "Upgrade to Pro" not in html_trial


def test_trial_ending_and_trial_ended_nudges_fire_once(sent_telegram):
    ending_uid = make_student(email="end1@example.com", chat="2001")
    ended_uid = make_student(email="end2@example.com", chat="2002")
    now = datetime.now(timezone.utc)
    with session_scope() as s:
        u1 = s.get(User, ending_uid)
        u1.plan, u1.plan_until, u1.trial_used = "trial", now + timedelta(hours=12), True
        u2 = s.get(User, ended_uid)
        u2.plan, u2.plan_until, u2.trial_used = "trial", now - timedelta(hours=2), True

    with session_scope() as s:
        actions.send_trial_nudges(s, at=now)
        actions.send_trial_nudges(s, at=now + timedelta(minutes=30))  # idempotency key deduplicates
    drain()
    assert len(sent_telegram) == 2
    by_chat = {m["to"]: m["text"] for m in sent_telegram}
    assert "ends tomorrow" in by_chat["2001"]
    assert "Pro trial ended" in by_chat["2002"]


def test_telegram_jobs_command_resends_and_buttons_are_contextual(sent_telegram):
    from sonar.channels import bot
    from sonar.channels.base import Inbound

    # 1. Welcome message does not promise Gmail sending
    bot.handle(Inbound("telegram", "9001", "Asha", text="/start"))
    drain()
    assert "gmail" not in sent_telegram[-1]["text"].lower()

    # 2. Free user gets clean locked buttons + Unlock contact link, and /jobs actually resends
    uid = make_student(email="tg@example.com", chat="9002")
    jid = make_job(url="https://www.linkedin.com/posts/tg-1", direct_email="hr@acme.com", is_hidden=True)
    board_jid = make_job(url="https://boards.greenhouse.io/acme/jobs/1", direct_email="", is_hidden=False, source="greenhouse")
    with session_scope() as s:
        s.add(Match(user_id=uid, job_id=jid, score=90, reasons=["python"], status="new"))
        s.add(Match(user_id=uid, job_id=board_jid, score=80, reasons=["python"], status="new"))
    with session_scope() as s:
        actions.notify_matches(s, uid)
    drain()
    first_batch = [m for m in sent_telegram if m["to"] == "9002"]
    assert len(first_batch) == 2
    locked_msg, board_msg = first_batch[0], first_batch[1]
    assert [b["label"] for b in locked_msg["buttons"]] == ["Write application", "Get a referral", "Skip"]
    assert {"label": "See the contact free", "url": f"{get_settings().base_url}/jobs/{jid}/contact"} in locked_msg["links"]
    assert [b["label"] for b in board_msg["buttons"]] == ["Get a referral", "Skip"]
    assert board_msg["links"][0]["label"] == "Open listing"

    # Typing /jobs must resend the matches instead of being dropped by outbox idempotency
    before = len(sent_telegram)
    bot.handle(Inbound("telegram", "9002", text="/jobs"))
    drain()
    resent = [m for m in sent_telegram[before:] if m["to"] == "9002" and "is hiring:" in m["text"]]
    assert len(resent) == 2


def test_ratelimit_client_ip_prefers_cf_connecting_ip():
    from types import SimpleNamespace
    from sonar.web.ratelimit import client_ip

    req = SimpleNamespace(headers={"cf-connecting-ip": "203.0.113.42"}, client=SimpleNamespace(host="172.70.0.1"))
    assert client_ip(req) == "203.0.113.42"
