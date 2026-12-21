"""Sign in with a 6-digit code sent by email."""

import re

import pytest
from fastapi.testclient import TestClient

from sonar.db import session_scope
from sonar.models import LoginCode, User
from sonar.services import email_login, mailer
from sonar.settings import get_settings

from tests.factories import make_student


@pytest.fixture
def sent(monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "re_test")
    monkeypatch.setenv("EMAIL_FROM", "HiringSonar <hello@mail.example.com>")
    get_settings.cache_clear()
    out = []
    monkeypatch.setattr(mailer, "send", lambda to, subject, text, **k: out.append((to, subject, text)) or "id")
    yield out
    get_settings.cache_clear()


@pytest.fixture
def client():
    from sonar.web.app import create_app

    return TestClient(create_app())


def _code(sent):
    return re.search(r"\b(\d{6})\b", sent[-1][1]).group(1)


def test_login_page_offers_email_when_mail_is_set_up(sent, client):
    assert "Email me a code" in client.get("/login?next=/jobs/abc123").text


def test_no_email_option_without_mail(client, monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "")
    get_settings.cache_clear()
    html = client.get("/login").text
    get_settings.cache_clear()
    assert "Email me a code" not in html


def test_new_person_signs_in_with_a_code_and_returns_to_the_job(sent, client):
    r = client.post("/auth/email", data={"email": " New.Person@Example.com ", "next": "/jobs/abc123"},
                    follow_redirects=False)
    assert r.headers["location"] == "/login/code"
    assert sent[0][0] == "new.person@example.com"
    assert "new.person@example.com" in client.get("/login/code").text
    r = client.post("/auth/email/verify", data={"code": _code(sent)}, follow_redirects=False)
    assert r.headers["location"] == "/jobs/abc123"
    with session_scope() as s:
        u = s.query(User).filter_by(email="new.person@example.com").one()
        assert u.role == "student" and u.name == "New Person"
        assert s.query(LoginCode).filter_by(email="new.person@example.com").count() == 0  # used up
    assert client.get("/app/settings", follow_redirects=False).status_code == 200


def test_existing_google_user_gets_their_own_account(sent, client):
    uid = make_student(email="riya@example.com", chat=None)
    client.post("/auth/email", data={"email": "riya@example.com"})
    client.post("/auth/email/verify", data={"code": _code(sent)})
    with session_scope() as s:
        assert s.query(User).filter_by(email="riya@example.com").count() == 1
    r = client.get("/app/settings")
    assert r.status_code == 200 and uid


def test_wrong_codes_fail_and_lock_after_five(sent, client):
    client.post("/auth/email", data={"email": "lock@example.com"})
    good = _code(sent)
    bad = "000000" if good != "000000" else "111111"
    for _ in range(5):
        r = client.post("/auth/email/verify", data={"code": bad}, follow_redirects=False)
        assert r.headers["location"] == "/login/code"
    r = client.post("/auth/email/verify", data={"code": good}, follow_redirects=False)
    assert r.headers["location"] == "/login/code"  # the right code is dead now too
    assert client.get("/app/settings", follow_redirects=False).status_code in (302, 303, 307)


def test_codes_are_hashed_and_limited_per_email(sent):
    with session_scope() as s:
        for _ in range(3):
            email_login.send_code(s, "busy@example.com")
        with pytest.raises(email_login.CodeError):
            email_login.send_code(s, "busy@example.com")
        rows = s.query(LoginCode).filter_by(email="busy@example.com").all()
        codes = [re.search(r"\d{6}", t[1]).group(0) for t in sent]
        assert all(r.code_hash not in codes and len(r.code_hash) == 64 for r in rows)


def test_bad_email_and_offsite_next_are_refused(sent, client):
    r = client.post("/auth/email", data={"email": "not-an-email", "next": "/app"}, follow_redirects=False)
    assert r.headers["location"].startswith("/login") and sent == []
    client.post("/auth/email", data={"email": "ok@example.com", "next": "//evil.com"})
    r = client.post("/auth/email/verify", data={"code": _code(sent)}, follow_redirects=False)
    assert r.headers["location"] == "/app"


def test_verify_without_a_pending_email_goes_to_login(client):
    r = client.post("/auth/email/verify", data={"code": "123456"}, follow_redirects=False)
    assert r.headers["location"] == "/login"
