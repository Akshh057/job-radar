"""Career-page jobs: the free plan opens a few company apply links a week, Pro opens them all."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from sonar import payments
from sonar.db import session_scope
from sonar.models import ApplyOpen, User
from sonar.settings import get_settings

from tests.factories import make_job, make_student
from tests.test_web import login

UA = {"user-agent": "Mozilla/5.0 (iPhone)"}


@pytest.fixture
def client():
    from sonar.web.app import create_app

    return TestClient(create_app(), headers=UA)


def _jobs(n):
    return [make_job(url=f"https://jobs.example.com/role-{i}", source="greenhouse", is_hidden=False, direct_email="",
                     apply_contact="", title=f"Engineer {i}", raw_text="Build things.") for i in range(n)]


def _go(c, jid):
    """What a person does: open the job page, then tap Apply."""
    c.get(f"/jobs/{jid}")
    return c.get(f"/jobs/{jid}/go", follow_redirects=False)


def test_visitor_opens_three_then_sees_the_offer(client, monkeypatch):
    monkeypatch.setattr(payments, "enabled", lambda k: True)
    ids = _jobs(4)
    page = client.get(f"/jobs/{ids[0]}").text
    assert "jobs.example.com" not in page and f"/jobs/{ids[0]}/go" in page and "3 of 3 free apply links" in page
    for i in range(3):
        r = _go(client, ids[i])
        assert r.status_code == 303 and r.headers["location"] == f"https://jobs.example.com/role-{i}"
    r = _go(client, ids[3])
    assert r.headers["location"] == f"/jobs/{ids[3]}#apply"
    page = client.get(f"/jobs/{ids[3]}").text
    assert "used your 3 free apply links" in page and "Keep applying" in page and "/pay/guest" in page
    assert "jobs.example.com" not in page and f"/jobs/{ids[3]}/go" not in page
    assert _go(client, ids[0]).headers["location"].startswith("https://")  # opened before: still open
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(ApplyOpen)) == 3


def test_links_come_back_after_a_week(client):
    ids = _jobs(4)
    for j in ids[:3]:
        _go(client, j)
    with session_scope() as s:
        first = s.scalar(select(func.min(ApplyOpen.id)))
        s.execute(update(ApplyOpen).where(ApplyOpen.id == first).values(
            created_at=datetime.now(timezone.utc) - timedelta(days=7, minutes=1)))
    assert _go(client, ids[3]).headers["location"].startswith("https://")


def test_signing_in_does_not_start_a_new_allowance_and_pro_has_none(client):
    ids = _jobs(5)
    for j in ids[:3]:
        _go(client, j)
    uid = make_student(email="free@example.com", name="Asha Rao")
    login(client, "free@example.com", name="Asha Rao")
    assert _go(client, ids[3]).headers["location"] == f"/jobs/{ids[3]}#apply"
    assert "used your 3 free apply links" in client.get(f"/jobs/{ids[3]}").text
    with session_scope() as s:
        u = s.get(User, uid)
        u.plan, u.plan_until = "unlimited", datetime.now(timezone.utc) + timedelta(days=30)
    for j in ids[3:]:
        assert _go(client, j).headers["location"].startswith("https://")
    page = client.get(f"/jobs/{ids[4]}").text
    assert "https://jobs.example.com/role-4" in page and "free apply links" not in page


def test_prefetch_and_crawlers_do_not_use_one_up(client):
    jid = _jobs(1)[0]
    assert client.get(f"/jobs/{jid}/go", headers={"sec-purpose": "prefetch"}).status_code == 204
    bot = client.get(f"/jobs/{jid}/go", headers={"user-agent": "Googlebot/2.1"}, follow_redirects=False)
    assert bot.headers["location"] == f"/jobs/{jid}#apply"
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(ApplyOpen)) == 0
    assert "Disallow: /jobs/*/go" in client.get("/robots.txt").text


def test_hidden_job_link_never_leaks_through_go(client):
    jid = make_job(url="https://www.linkedin.com/posts/kabir-1", is_hidden=True)
    assert _go(client, jid).headers["location"] == f"/jobs/{jid}"


def test_open_api_gives_the_counted_link(client):
    jid = _jobs(1)[0]
    assert client.get(f"/api/jobs/{jid}").json()["job"]["post_url"] == f"{get_settings().base_url}/jobs/{jid}/go"


def test_zero_turns_the_limit_off(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "free_apply_links_per_week", 0)
    jid = _jobs(1)[0]
    assert "https://jobs.example.com/role-0" in client.get(f"/jobs/{jid}").text


def test_a_script_cannot_collect_links_without_opening_a_job_page(client):
    """24 Dec 2026: 11,000 links read in a day, one per address, no cookies, past the limit each time."""
    ids = _jobs(5)
    for jid in ids:
        r = client.get(f"/jobs/{jid}/go", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == f"/jobs/{jid}#apply"
        assert "jobs.example.com" not in r.text
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(ApplyOpen)) == 0
    # A shared /go link lands on the job, and Apply works from there.
    assert "Apply on" in client.get(f"/jobs/{ids[0]}/go").text
    assert client.get(f"/jobs/{ids[0]}/go", follow_redirects=False).headers["location"].startswith("https://")
    # Keeping the cookie doesn't help either: it carries the same weekly allowance.
    got = [client.get(f"/jobs/{j}/go", follow_redirects=False).headers["location"] for j in ids[1:]]
    assert sum(u.startswith("https://") for u in got) == 2


def test_signed_in_person_needs_no_job_page_first(client):
    jid = _jobs(1)[0]
    make_student(email="free@example.com", name="Asha Rao")
    login(client, "free@example.com", name="Asha Rao")
    assert client.get(f"/jobs/{jid}/go", follow_redirects=False).headers["location"].startswith("https://")


def test_crawlers_get_no_visitor_id(client):
    jid = _jobs(1)[0]
    r = client.get(f"/jobs/{jid}", headers={"user-agent": "Googlebot/2.1"})
    assert r.status_code == 200 and "hs_session" not in r.headers.get("set-cookie", "")
