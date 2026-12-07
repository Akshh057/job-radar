"""Auto-apply by Gmail: template fallback, Gmail gate, best-fit first under the cap, and what people see."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from sonar import ai
from sonar.db import session_scope
from sonar.models import Application, Match, OAuthToken, Profile, Task, User
from sonar.queue import enqueue
from sonar.security import encrypt
from sonar.services import actions, gmail
from sonar.settings import Settings, get_settings
from tests.conftest import drain
from tests.factories import make_job, make_student
from tests.test_web import client, login  # noqa: F401


def _match(uid: int, job_id: str, score: int, status: str = "new") -> None:
    with session_scope() as s:
        s.add(Match(user_id=uid, job_id=job_id, score=score, reasons=[], status=status))


def _fake_gmail(monkeypatch) -> list:
    sends = []
    monkeypatch.setattr(gmail, "send", lambda s, *a, **k: sends.append(a) or gmail.Sent(f"m{len(sends)}", "t1"))
    return sends


def test_quota_out_ai_still_sends_with_the_template_on_the_last_try(monkeypatch, sent_telegram):
    monkeypatch.setattr(Settings, "ai_enabled", property(lambda self: True))
    calls = []

    def out_of_quota(*a, **k):
        calls.append(1)
        raise RuntimeError("429 Too Many Requests")

    monkeypatch.setattr(ai, "_parse", out_of_quota)
    sends = _fake_gmail(monkeypatch)
    uid = make_student(gmail=True, apply_mode="auto", auto_apply_min_score=80)
    jid = make_job(direct_email="hr@swiggy.in")
    _match(uid, jid, 92)
    with session_scope() as s:
        actions.schedule_auto_apply(s, uid)
    drain()
    with session_scope() as s:
        app = s.scalars(select(Application).where(Application.user_id == uid)).one()
        assert app.status == "sent" and app.auto
        assert "resume is attached" in app.body  # the plain template
        assert not s.scalars(select(Task).where(Task.status == "dead")).all()
    assert len(calls) == 5 and len(sends) == 1  # four retries with the AI, then the template


def test_web_writer_never_raises_but_background_retries(monkeypatch):
    from sonar import queue

    monkeypatch.setattr(Settings, "ai_enabled", property(lambda self: True))
    monkeypatch.setattr(ai, "_parse", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("quota")))
    student, job = {"name": "Riya Sharma", "skills": [], "resume_text": "SQL"}, {"title": "Analyst", "company": "Acme"}
    try:
        ai.write_application(student, {**job, "raw_text": ""})
        raise AssertionError("a background task with retries left must raise")
    except RuntimeError:
        pass
    queue._running.final = True
    try:
        assert "Analyst" in ai.write_application(student, {**job, "raw_text": ""}).subject
    finally:
        queue._running.final = False


def test_auto_apply_without_gmail_writes_nothing_and_says_paused(client, monkeypatch):
    login(client, "auto@example.com")
    with session_scope() as s:
        uid = s.scalars(select(User.id).where(User.email == "auto@example.com")).one()
        s.add(Profile(user_id=uid, roles=["data"], cities=["Bengaluru"], job_types=["internship"], skills=["sql"],
                      resume_text="Riya. SQL, Python. B.Com 2026.", apply_mode="auto", auto_apply_min_score=0,
                      experience_years=0))
    jid = make_job(direct_email="hr@swiggy.in")
    _match(uid, jid, 95)
    with session_scope() as s:
        actions.schedule_auto_apply(s, uid)
    drain()
    with session_scope() as s:
        assert not s.scalars(select(Application).where(Application.user_id == uid)).all()
    page = client.get("/app").text
    assert "Auto-apply is paused: connect Gmail" in page and "/auth/gmail?next=/app" in page


def test_turning_auto_apply_on_without_gmail_asks_for_gmail(client):
    make_job()
    login(client, "turnon@example.com")
    with session_scope() as s:
        uid = s.scalars(select(User.id).where(User.email == "turnon@example.com")).one()
        s.add(Profile(user_id=uid, roles=["data"], cities=["Bengaluru"], job_types=["internship"], skills=["sql"],
                      resume_text="Riya. SQL, Python. B.Com 2026."))
    r = client.post("/app/profile", data={"roles": ["data"], "cities": ["Bengaluru"], "job_types": ["internship"],
                                          "min_stipend": "0", "skills": "sql", "apply_mode": "auto"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/auth/gmail?next=/app"
    assert "It needs Gmail" in client.get("/app/profile").text


def test_best_fit_first_under_the_cap_and_old_posts_dropped(monkeypatch):
    monkeypatch.setattr(get_settings(), "free_applies_per_day", 2)
    sends = _fake_gmail(monkeypatch)
    uid = make_student(gmail=True, apply_mode="auto", auto_apply_min_score=80)
    now = datetime.now(timezone.utc)
    early = make_job(url="https://linkedin.com/posts/a", title="Early okay fit", posted_at=now - timedelta(hours=5))
    best = make_job(url="https://linkedin.com/posts/b", title="Best fit", posted_at=now - timedelta(hours=1))
    good = make_job(url="https://linkedin.com/posts/c", title="Good fit", posted_at=now - timedelta(hours=2))
    stale = make_job(url="https://linkedin.com/posts/d", title="Old post", posted_at=now - timedelta(days=3))
    weak = make_job(url="https://linkedin.com/posts/e", title="Weak fit", posted_at=now)
    no_email = make_job(url="https://linkedin.com/posts/f", title="Link only", direct_email="")
    for jid, score in ((early, 82), (best, 97), (good, 90), (stale, 99), (weak, 60), (no_email, 99)):
        _match(uid, jid, score)

    assert actions.run_auto_apply(uid) == 2
    drain()
    with session_scope() as s:
        apps = {a.job.title: a for a in s.scalars(select(Application).where(Application.user_id == uid))}
        assert set(apps) == {"Best fit", "Good fit"}
        assert all(a.status == "sent" and a.auto for a in apps.values())
        # The one that didn't fit waits for tomorrow morning; the old post is never sent.
        morning = s.scalars(select(Task).where(Task.dedupe_key == f"auto_apply_morning:{uid}")).first()
        assert morning is not None
    assert len(sends) == 2


def test_auto_send_that_waited_too_long_is_not_sent_late(monkeypatch):
    monkeypatch.setattr(gmail, "send", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not send")))
    uid = make_student(gmail=True, apply_mode="auto")
    jid = make_job(posted_at=datetime.now(timezone.utc) - timedelta(days=3))
    with session_scope() as s:
        app = Application(user_id=uid, job_id=jid, status="queued", to_email="hr@swiggy.in",
                          subject="s", body="b", auto=True)
        s.add(app)
        s.flush()
        app_id = app.id
    actions.send_application(app_id)
    with session_scope() as s:
        app = s.get(Application, app_id)
        assert app.status == "draft" and "2 days" in app.error


def test_auto_sends_are_shown_and_messaged(client, monkeypatch, sent_telegram):
    _fake_gmail(monkeypatch)
    login(client, "shown@example.com")
    with session_scope() as s:
        uid = s.scalars(select(User.id).where(User.email == "shown@example.com")).one()
        s.add(Profile(user_id=uid, roles=["data"], cities=["Bengaluru"], job_types=["internship"], skills=["sql"],
                      resume_text="Riya. SQL, Python. B.Com 2026.", apply_mode="auto", auto_apply_min_score=80,
                      experience_years=0))
        s.add(OAuthToken(user_id=uid, provider="google", account_email="shown@gmail.com",
                         access_token_enc=encrypt("at"), refresh_token_enc=encrypt("rt"),
                         expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
                         scopes="openid email https://www.googleapis.com/auth/gmail.send"))
    from sonar.models import ChannelLink

    with session_scope() as s:
        s.add(ChannelLink(user_id=uid, channel="telegram", external_id="2002",
                          last_inbound_at=datetime.now(timezone.utc)))
    jid = make_job(direct_email="hr@swiggy.in")
    _match(uid, jid, 91)
    with session_scope() as s:
        enqueue(s, "auto_apply_user", {"user_id": uid})
    drain()
    msg = next(m for m in sent_telegram if "Auto-applied" in m["text"])
    assert "91% fit" in msg["text"]
    assert any(link["url"].startswith("https://mail.google.com/mail/?authuser=shown%40gmail.com#sent/")
               for link in msg["links"])
    page = client.get("/app").text
    assert "auto-applied" in page
    apps = client.get("/app/applications?show=auto").text
    assert "Sent automatically (1)" in apps and "Product Analyst Intern" in apps and "Auto-applied" in apps
