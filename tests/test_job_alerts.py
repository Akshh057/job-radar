"""Job alerts by email: asked for on a list, confirmed once, weekly on Free, through the day on Pro, stopped in one click."""

import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from sonar import payments, quality
from sonar.db import session_scope
from sonar.models import AlertSubscription, Job, User
from sonar.services import job_alerts, mailer
from sonar.settings import get_settings
from tests.factories import make_job, make_student
from tests.test_web import login

NOON = datetime.now(timezone.utc).replace(hour=16, minute=0, second=0, microsecond=0)
SPONSORS = "/visa-sponsorship-jobs/software"


@pytest.fixture
def mail(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setenv("EMAIL_FROM", "HiringSonar <hello@mail.example.com>")
    monkeypatch.setenv("DODO_API_KEY", "k")
    monkeypatch.setenv("DODO_PRODUCT_PRO_WEEK_USD", "pdt_w")
    monkeypatch.setenv("DODO_PRODUCT_PRO_MONTH_USD", "pdt_m")
    get_settings.cache_clear()
    out = []
    monkeypatch.setattr(mailer, "send", lambda to, subject, text, **k: out.append({"to": to, "subject": subject, "text": text, **k}) or "id")
    yield out
    get_settings.cache_clear()


@pytest.fixture
def client():
    from sonar.web.app import create_app

    return TestClient(create_app())


def _job(n, company="Stripe", text="", title="Backend Engineer", created=None, **kw):
    fields = dict(title=title, company=company, source="greenhouse", is_hidden=False, market="us", role_category="software",
                  job_type="full_time", level="", location="New York", cities=["New York"], raw_text=text, summary="", direct_email="",
                  posted_at=NOON - timedelta(days=1), created_at=created or NOON - timedelta(hours=5))
    fields.update(kw)
    jid = make_job(url=f"https://boards.example/a{n}", **fields)
    with session_scope() as s:
        quality.backfill(s)
    return jid


def _link(text, path):
    u = urlsplit(re.search(rf"\S+{re.escape(path)}\S*", text).group(0))
    return f"{u.path}?{u.query}"


def _subscribe(client, mail, email="ana@example.com", path=SPONSORS, **data):
    r = client.post("/alerts", data={"email": email, "path": path, **data}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/alerts/sent"
    page = client.get(_link(mail[-1]["text"], "/alerts/confirm"))
    mail.clear()
    return page


def test_nothing_is_sent_until_the_link_is_opened(client, mail):
    _job(1)
    r = client.post("/alerts", data={"email": " Ana@Example.com ", "path": SPONSORS})
    assert "Check your inbox" in r.text and "ana@example.com" in r.text
    assert [m["to"] for m in mail] == ["ana@example.com"] and "/alerts/confirm?t=" in mail[0]["text"]
    assert job_alerts.send_due(NOON) == 0
    client.post("/alerts", data={"email": "ana@example.com", "path": SPONSORS})
    assert len(mail) == 1  # asked again straight away: the first link still works
    page = client.get(_link(mail[0]["text"], "/alerts/confirm")).text
    assert "Your alert is on" in page and "US software jobs at H-1B sponsors" in page and "$10 for 30 days" in page
    mail.clear()
    assert job_alerts.send_due(NOON) == 1
    m = mail[0]
    assert "Backend Engineer at Stripe" in m["text"] and "340 H-1B approved in 2026" in m["text"]
    assert "utm_source=email" in m["text"] and "/alerts/stop?t=" in m["unsubscribe_url"] and "Backend Engineer" in m["html"]
    assert "Pro sends new ones through the day" in m["text"] and "don't promise sponsorship" in m["text"]


def test_free_is_weekly_and_only_new_jobs(client, mail):
    _job(1)
    _subscribe(client, mail)
    assert job_alerts.send_due(NOON) == 1
    _job(2, "Databricks", created=NOON + timedelta(hours=2))
    assert job_alerts.send_due(NOON + timedelta(days=2)) == 0
    mail.clear()
    assert job_alerts.send_due(NOON + timedelta(days=5, hours=48)) == 1
    assert "Databricks" in mail[0]["text"] and "at Stripe" not in mail[0]["text"]


def test_pro_hears_within_the_day_but_not_at_night_or_twice_an_hour(client, mail):
    uid = make_student(email="ana@example.com")
    with session_scope() as s:
        u = s.get(User, uid)
        u.plan, u.plan_until = "unlimited", NOON + timedelta(days=30)
    _job(1)
    page = _subscribe(client, mail)
    assert "Pro is on until" in page.text and "$10 for 30 days" not in page.text
    assert job_alerts.send_due(NOON) == 1
    _job(2, "Databricks", created=NOON + timedelta(minutes=5))
    assert job_alerts.send_due(NOON + timedelta(minutes=30)) == 0
    assert job_alerts.send_due(NOON + timedelta(hours=14)) == 0  # 06:00 UTC
    mail.clear()
    assert job_alerts.send_due(NOON + timedelta(hours=1)) == 1
    assert mail[0]["subject"] == "Backend Engineer at Databricks" and "Pro sends" not in mail[0]["text"]
    assert job_alerts.send_due(NOON + timedelta(hours=2)) == 0  # nothing new


def test_pro_paid_for_as_a_guest_counts_before_signing_in(mail):
    with session_scope() as s:
        s.add(payments.Payment(kind="pro_week_usd", email="Ana@example.com", amount=500, currency="USD", status="paid",
                               paid_at=datetime.now(timezone.utc)))
    with session_scope() as s:
        assert job_alerts.pro_until(s, "ana@example.com") and not job_alerts.pro_until(s, "bo@example.com")


def test_one_click_stops_one_alert_and_the_page_can_stop_all(client, mail):
    _job(1)
    _subscribe(client, mail)
    _subscribe(client, mail, path="/hiring/stripe")
    assert job_alerts.send_due(NOON) == 2
    stop = _link(mail[0]["unsubscribe_url"], "/alerts/stop")
    assert "Stop this alert?" in client.get(stop).text
    with session_scope() as s:  # opening the link alone changes nothing: mail scanners open links
        assert not s.scalars(select(AlertSubscription).where(AlertSubscription.stopped_at.is_not(None))).all()
    assert "That alert is off" in client.post(stop, data={"List-Unsubscribe": "One-Click"}).text
    with session_scope() as s:
        assert len(job_alerts.live(s, "ana@example.com")) == 1
    client.post(stop, data={"every": "1"})
    with session_scope() as s:
        assert job_alerts.live(s, "ana@example.com") == []
    assert client.post("/alerts/stop?t=nope").status_code == 404


def test_signed_in_people_skip_the_confirmation(client, mail):
    make_student(email="riya@example.com")
    login(client, email="riya@example.com")
    r = client.post("/alerts", data={"email": "riya@example.com", "path": "/us-jobs"})
    assert "Your alert is on" in r.text and mail == []
    r = client.post("/alerts", data={"email": "someone@example.com", "path": "/us-jobs"})  # another address still has to confirm
    assert "Check your inbox" in r.text and mail[0]["to"] == "someone@example.com"


def test_a_strangers_inbox_cannot_be_filled(client, mail):
    paths = ["/us-jobs", "/europe-jobs", SPONSORS, "/us-hidden-jobs", "/new-grad-jobs", "/us-jobs/data", "/us-jobs/product"]
    for p in paths:
        client.post("/alerts", data={"email": "victim@example.com", "path": p})
    assert len(mail) == 5


def test_bad_input(client, mail):
    assert client.post("/alerts", data={"email": "a@b.com", "path": "/admin"}).status_code == 404
    assert client.post("/alerts", data={"email": "a@b.com", "path": "/india-jobs/nonsense"}).status_code == 404
    client.post("/alerts", data={"email": "not an email", "path": "/us-jobs"})
    client.post("/alerts", data={"email": "bot@example.com", "path": "/us-jobs", "website": "x"})
    assert mail == []


def test_india_lists_and_their_share_of_the_daily_emails(client, mail, monkeypatch):
    assert job_alerts.watch("/india-jobs/software").label == "India software jobs"
    assert job_alerts.watch("/jobs-in/pune/operations").label == "Operations jobs in Pune"
    monkeypatch.setattr(get_settings(), "alert_confirms_per_day", 2)
    india = {"cf-ipcountry": "IN"}
    for who in ("a@x.com", "b@x.com"):
        client.post("/alerts", data={"email": who, "path": "/jobs-in/pune"}, headers=india)
    client.post("/alerts", data={"email": "us@x.com", "path": "/us-jobs"}, headers={"cf-ipcountry": "US"})
    assert [m["to"] for m in mail] == ["a@x.com", "us@x.com"]


def test_india_gets_no_email_at_night():
    from sonar.models import AlertSubscription

    sent = NOON - timedelta(days=9)
    india = AlertSubscription(email="a@x.com", country="IN", last_sent_at=sent)
    us = AlertSubscription(email="b@x.com", country="US", last_sent_at=sent)
    night_in_india, night_in_ny = NOON.replace(hour=20), NOON.replace(hour=7)
    assert not job_alerts._due(india, True, night_in_india) and job_alerts._due(us, True, night_in_india)
    assert job_alerts._due(india, False, night_in_ny) and not job_alerts._due(us, False, night_in_ny)


def test_the_daily_cap_leaves_room_for_sign_in_codes(client, mail, monkeypatch):
    _job(1)
    _subscribe(client, mail)
    _subscribe(client, mail, email="bo@example.com")
    monkeypatch.setattr(get_settings(), "alert_emails_per_day", 1)
    assert job_alerts.send_due(NOON) == 1


@pytest.mark.parametrize("path,exp,label,address", [
    ("/visa-sponsorship-jobs", "", "US jobs at H-1B sponsors", "/visa-sponsorship-jobs"),
    ("/visa-sponsorship-jobs/software", "0-1", "US software jobs at H-1B sponsors, 0-1 years", "/visa-sponsorship-jobs/software?exp=0-1"),
    ("/visa-sponsorship-jobs/software/new-york", "", "Software jobs in New York at H-1B sponsors", "/visa-sponsorship-jobs/software/new-york"),
    ("/remote-jobs/data/us", "", "Remote data & analytics jobs open to people in the US", "/remote-jobs/data/us"),
    ("/jobs-in/london/product", "", "Product jobs in London", "/jobs-in/london/product"),
])
def test_lists_that_can_be_followed(path, exp, label, address):
    w = job_alerts.watch(path, exp=exp)
    assert (w.label.replace("–", "-"), w.path) == (label, address)


@pytest.mark.parametrize("path", ["", "/", "/jobs", "/jobs-in/nowhere", "/visa-sponsorship-jobs/nope", "/visa-sponsorship-jobs/new-york/software", "/a/b/c/d"])
def test_lists_that_cannot(path):
    assert job_alerts.watch(path) is None


def test_checkout_from_the_alerts_page_uses_the_alerts_address(client, mail, monkeypatch):
    got = {}
    monkeypatch.setattr(payments, "_dodo", lambda m, p, body=None: got.update(body) or {"session_id": "c", "checkout_url": "https://checkout.example/c"})
    page = _subscribe(client, mail)
    t = re.search(r'name="t" value="([^"]+)"', page.text).group(1)
    r = client.post("/alerts/pro", data={"plan": "pro_month_usd", "t": t}, follow_redirects=False)
    assert r.headers["location"] == "https://checkout.example/c" and got["customer"]["email"] == "ana@example.com"


def test_deleting_the_account_deletes_its_alerts(client, mail):
    make_student(email="riya@example.com")
    login(client, email="riya@example.com")
    client.post("/alerts", data={"email": "riya@example.com", "path": "/us-jobs"})
    assert "/us-jobs" in client.get("/app/settings/export").text
    client.post("/app/settings/delete", data={"confirm": "delete"})
    with session_scope() as s:
        assert s.scalars(select(AlertSubscription)).all() == []


def test_box_shows_only_when_email_is_on(client, mail, monkeypatch):
    _job(1)
    assert 'class="alert-box"' in client.get(SPONSORS).text
    monkeypatch.setattr(get_settings(), "resend_api_key", "")
    assert 'class="alert-box"' not in client.get(SPONSORS).text
