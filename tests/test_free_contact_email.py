"""One email, once, to people who signed up before the free contact existed."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from sonar.db import session_scope
from sonar.models import Application, ContactOpen, User
from sonar.services import free_contact_email as fce
from sonar.services import mailer
from sonar.settings import get_settings

from tests.factories import make_job, make_student

DAY = fce.LAUNCHED.replace(hour=6) + timedelta(days=1)


@pytest.fixture
def mail(monkeypatch):
    monkeypatch.setattr(fce, "GAP_SECONDS", 0)
    monkeypatch.setenv("FREE_CONTACTS", "1")
    monkeypatch.setenv("FREE_CONTACT_EMAILS_PER_DAY", "70")
    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setenv("EMAIL_FROM", "HiringSonar <hello@mail.example.com>")
    get_settings.cache_clear()
    sent = []
    monkeypatch.setattr(mailer, "send", lambda to, subject, text, **k: sent.append((to, subject, text, k)) or "id")
    yield sent
    get_settings.cache_clear()


def _person(email, days=1, **kw):
    uid = make_student(email=email, name=kw.pop("name", "Asha Rao"), chat=None)
    with session_scope() as s:
        u = s.get(User, uid)
        u.created_at = fce.LAUNCHED - timedelta(days=days)
        for k, v in kw.items():
            setattr(u, k, v)
    return uid


def test_newest_first_once_each_with_a_link_to_their_kind_of_job(mail):
    a, _ = _person("new@x.com", 1), _person("old@x.com", 9)
    jid = make_job(role_category="data", market="india")
    with session_scope() as s:
        s.add(Application(user_id=a, job_id=jid, status="draft"))
    assert fce.send_some(DAY) == 2 and fce.send_some(DAY) == 0
    assert [m[0] for m in mail] == ["new@x.com", "old@x.com"]
    text = mail[0][2]
    assert text.startswith("Hi Asha,") and "/hidden-jobs?role=data&market=india&utm_source=email" in text
    assert "/hidden-jobs?utm_source=email" in mail[1][2]
    assert "/email/unsubscribe?t=" in text and mail[0][3]["unsubscribe_url"] in text


def test_nobody_is_promised_one_once_it_is_off(mail, monkeypatch):
    monkeypatch.setattr(get_settings(), "free_contacts", 0)
    _person("new@x.com")
    assert fce.send_some(DAY) == 0 and mail == []


def test_who_never_gets_it(mail):
    _person("out@x.com", email_opt_out=True)
    _person("pro@x.com", plan="unlimited", plan_until=DAY + timedelta(days=9000))
    _person("later@x.com", days=-1)
    _person("firm@x.com", role="company")
    used = _person("used@x.com")
    jid = make_job()
    with session_scope() as s:
        s.add(ContactOpen(user_id=used, job_id=jid))
    assert fce.send_some(DAY) == 0 and mail == []


def test_daily_limit_night_and_off_switch(mail, monkeypatch):
    for i in range(4):
        _person(f"p{i}@x.com", i + 1)
    assert fce.send_some(DAY.replace(hour=20)) == 0  # 1:30am in India
    monkeypatch.setattr(get_settings(), "free_contact_emails_per_day", 3)
    assert [fce.send_some(DAY) for _ in range(2)] == [3, 0]
    assert fce.send_some(DAY + timedelta(days=1)) == 1
    _person("p9@x.com")
    monkeypatch.setattr(get_settings(), "free_contact_emails_per_day", 0)
    assert fce.send_some(DAY + timedelta(days=2)) == 0


def test_a_failed_send_is_tried_again(mail, monkeypatch):
    _person("a@x.com")
    ok = mailer.send
    monkeypatch.setattr(mailer, "send", lambda *a, **k: (_ for _ in ()).throw(mailer.MailError("down")))
    assert fce.send_some(DAY) == 0
    monkeypatch.setattr(mailer, "send", ok)
    assert fce.send_some(DAY) == 1


def test_hidden_jobs_page_filters_by_the_link(client=None):
    from sonar.web.app import create_app

    make_job(url="https://www.linkedin.com/posts/a-1", title="Data Analyst", role_category="data", is_hidden=True)
    make_job(url="https://www.linkedin.com/posts/a-2", title="Sales Lead", role_category="sales", is_hidden=True)
    html = TestClient(create_app()).get("/hidden-jobs?role=data&market=india&utm_source=email").text
    assert "Data Analyst" in html and "Sales Lead" not in html
