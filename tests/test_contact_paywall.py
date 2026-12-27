"""Post-only jobs: the job is open to everyone, the poster's name and contact are Pro."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from sonar.db import session_scope
from sonar.models import Application, Match, User
from sonar.services import actions, contact
from sonar.settings import get_settings

from tests.conftest import drain
from tests.factories import make_job, make_student
from tests.test_web import login

POST = ("Hi all, I'm Kabir Mehta, hiring a Product Analyst Intern at Swiggy. Stipend ₹40,000 a month. "
        "Mail kabir.m@swiggy.in or DM @kabir_m, call +91 98765 43210, or fill https://forms.gle/abc123. "
        "Kabir will reply within a day.")
SECRETS = ("kabir.m@swiggy.in", "Kabir", "@kabir_m", "98765", "forms.gle", "linkedin.com/posts/kabir")


def _hidden_job():
    return make_job(url="https://www.linkedin.com/posts/kabir-activity-1", poster_name="Kabir Mehta",
                    poster_title="Head of Analytics", poster_url="https://www.linkedin.com/in/kabir",
                    direct_email="kabir.m@swiggy.in", apply_contact="kabir.m@swiggy.in", raw_text=POST,
                    summary="Kabir Mehta is hiring an analyst intern; mail kabir.m@swiggy.in.")


def _clean(text):
    return [s for s in SECRETS if s in text]


def _pro(uid):
    with session_scope() as s:
        u = s.get(User, uid)
        u.plan, u.plan_until = "unlimited", datetime.now(timezone.utc) + timedelta(days=30)


@pytest.fixture
def client():
    from sonar.web.app import create_app

    return TestClient(create_app())


def test_redact_takes_out_every_way_to_reach_the_poster():
    out = contact.redact(POST, "Kabir Mehta")
    assert _clean(out) == []
    assert "₹40,000" in out and "Product Analyst Intern at Swiggy" in out
    assert contact.EMAIL_HIDDEN in out and contact.LINK_HIDDEN in out and contact.PHONE_HIDDEN in out


def test_signed_out_and_crawlers_see_the_job_but_not_the_contact(client):
    jid = _hidden_job()
    for ua in ("Mozilla/5.0", "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"):
        html = client.get(f"/jobs/{jid}", headers={"user-agent": ua}).text
        assert "Product Analyst Intern" in html and "₹40,000" in html
        assert _clean(html) == [], ua  # page, JSON-LD and the post's text
        assert "See this contact free" in html and "Their email, straight from the post" in html


def test_free_user_sees_the_lock_and_pro_sees_the_contact(client):
    uid = make_student(email="free@example.com", name="Asha Rao")
    jid = _hidden_job()
    login(client, "free@example.com", name="Asha Rao")
    html = client.get(f"/jobs/{jid}").text
    assert _clean(html) == [] and "You have 3 free contacts." in html and "Write my application" in html
    _pro(uid)
    html = client.get(f"/jobs/{jid}").text
    assert "kabir.m@swiggy.in" in html and "Kabir Mehta" in html and "linkedin.com/posts/kabir" in html


def test_careers_page_jobs_stay_open(client):
    url = "https://boards.greenhouse.io/stripe/jobs/9"
    jid = make_job(url=url, title="Backend Engineer", is_hidden=False, source="greenhouse", apply_contact=url,
                   direct_email="", poster_name="")
    html = client.get(f"/jobs/{jid}").text
    # The whole job is open; its link is counted (tests/test_apply_limit.py).
    assert f"/jobs/{jid}/go" in html and "Sign up to see the contact" not in html


def test_api_and_homepage_leave_out_the_contact(client):
    jid = _hidden_job()
    assert _clean(client.get(f"/api/jobs/{jid}").text) == []
    assert _clean(client.get("/api/jobs").text) == []
    data = client.get(f"/api/jobs/{jid}").json()["job"]
    assert data["direct_email"] == data["poster_name"] == data["post_url"] == ""
    assert _clean(client.get("/").text) == []


def test_free_alert_links_to_our_page_and_pro_alert_to_the_post(sent_telegram):
    free = make_student()
    pro = make_student(email="p@x.com", chat="1002")
    _pro(pro)
    jid = _hidden_job()
    with session_scope() as s:
        for uid in (free, pro):
            s.add(Match(user_id=uid, job_id=jid, score=80, reasons=["data"], status="new"))
    with session_scope() as s:
        actions.notify_matches(s, free)
        actions.notify_matches(s, pro)
    drain()
    by_chat = {m["to"]: m for m in sent_telegram}
    assert _clean(by_chat["1001"]["text"]) == []
    assert by_chat["1001"]["links"][0]["url"].endswith(f"/jobs/{jid}")
    assert by_chat["1002"]["links"][0]["url"] == "https://www.linkedin.com/posts/kabir-activity-1"


def test_free_users_draft_hides_the_address(client):
    uid = make_student(email="free@example.com", name="Asha Rao")
    jid = _hidden_job()
    login(client, "free@example.com", name="Asha Rao")
    with session_scope() as s:
        a = Application(user_id=uid, job_id=jid, status="draft", to_email="kabir.m@swiggy.in",
                        subject="Application", body="Hello")
        s.add(a)
        s.flush()
        aid = a.id
    html = client.get(f"/app/applications/{aid}").text
    assert _clean(html) == [] and "Pro shows the address" in html and "mail.google.com" not in html
    matches = client.get("/app").text
    assert _clean(matches) == []


def test_the_paywall_can_be_turned_off(client, monkeypatch):
    monkeypatch.setenv("CONTACT_PAYWALL", "false")
    get_settings.cache_clear()
    try:
        jid = _hidden_job()
        assert "kabir.m@swiggy.in" in client.get(f"/jobs/{jid}").text
    finally:
        get_settings.cache_clear()


def test_find_hiring_manager_email_is_pro(client, monkeypatch):
    from sonar.services import manager_finder

    calls = []
    monkeypatch.setattr(manager_finder, "find_for_job", lambda s, job, **k: calls.append(job.id))
    uid = make_student(email="free@example.com", name="Asha Rao")
    url = "https://boards.greenhouse.io/razorpay/jobs/1"
    jid = make_job(url=url, title="Platform Engineer", company="Razorpay", direct_email="", is_hidden=False,
                   source="greenhouse", apply_type="link", apply_contact=url)
    login(client, "free@example.com", name="Asha Rao")
    r = client.post(f"/app/jobs/{jid}/find-manager", follow_redirects=False)
    assert r.headers["location"] == "/app/settings#plan" and calls == []  # no lookup at all on free
    with session_scope() as s:
        assert s.scalars(select(Application)).first() is None
        a = Application(user_id=uid, job_id=jid, status="manual")
        s.add(a)
        s.flush()
        aid = a.id
    html = client.get(f"/app/applications/{aid}").text
    assert "Find hiring manager email (Pro)" in html and "/find-manager" not in html
    _pro(uid)
    assert "/find-manager" in client.get(f"/app/applications/{aid}").text


def test_export_bot_and_referral_kit_do_not_leak_contact(client):
    from sonar.models import Job

    uid = make_student(email="free@example.com", name="Asha Rao")
    jid = _hidden_job()
    manual_jid = make_job(url="https://www.linkedin.com/posts/kabir-manual-2", poster_name="Kabir Mehta",
                          direct_email="", apply_type="dm", apply_contact="DM @kabir_m", is_hidden=True)
    login(client, "free@example.com", name="Asha Rao")

    with session_scope() as s:
        a = Application(user_id=uid, job_id=jid, status="draft", to_email="kabir.m@swiggy.in",
                        subject="Application", body="Hello")
        s.add(a)
        s.flush()
        _, draft_msg = actions.apply_now(s, uid, jid, approved=False)
        _, manual_msg = actions.apply_now(s, uid, manual_jid, approved=False)
        kit = actions.cold_referral_kit({"name": "Asha Rao", "skills": ["python"]}, contact.view(s.get(Job, jid), s.get(User, uid)))

    assert "kabir.m@swiggy.in" not in draft_msg
    assert "linkedin.com/posts/kabir" not in manual_msg and "@kabir_m" not in manual_msg
    assert f"/jobs/{manual_jid}" in manual_msg
    assert "linkedin.com/posts/kabir" not in kit["message"]

    export_text = client.get("/app/settings/export").text
    assert "kabir.m@swiggy.in" not in export_text
    assert "linkedin.com/posts/kabir" not in export_text
