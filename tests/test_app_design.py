"""Signed-in pages after the redesign: matches beside the job, status saves itself, prices you can buy."""

from fastapi.testclient import TestClient

from sonar import skills
from sonar.db import session_scope
from sonar.markets import is_foreign_regional_remote
from sonar.models import Application, Job, Match
from sonar.web.app import app
from tests.factories import make_job, make_student


def _login(email="riya@example.com"):
    c = TestClient(app)
    c.post("/auth/dev", data={"email": email, "name": "Riya", "role": "student", "next": "/app"}, follow_redirects=False)
    return c


def _match(uid, jid, score=80, status="new"):
    with session_scope() as s:
        s.add(Match(user_id=uid, job_id=jid, score=score, reasons=["core stack: python"], status=status))


def test_matches_show_logo_fit_and_open_beside_the_list():
    uid = make_student()
    _match(uid, make_job())
    page = _login().get("/app").text
    assert 'class="co-logo' in page and "80% fit" in page and "data-split" in page and "data-pane" in page
    assert "core stack: python" in page and "/static/jobs.js" in page


def test_one_opening_in_many_cities_is_one_match():
    uid = make_student()
    a, b = make_job(url="https://x.test/a", title="Backend Engineer"), make_job(url="https://x.test/b", title="Backend Engineer Two")
    _match(uid, a)
    _match(uid, b)
    with session_scope() as s:
        s.get(Job, b).is_repeat = True
    page = _login().get("/app").text
    assert f'id="job-{a}"' in page and f'id="job-{b}"' not in page and "1 open" in page


def test_application_status_saves_without_a_second_button():
    uid = make_student()
    jid = make_job()
    with session_scope() as s:
        s.add(Application(user_id=uid, job_id=jid, status="sent", to_email="a@b.com", subject="Hi", body="Hello"))
    c = _login()
    page = c.get("/app/applications").text
    assert "data-autosubmit" in page and "js-hide" in page and 'class="co-logo' in page
    with session_scope() as s:
        aid = s.query(Application).one().id
    assert c.post(f"/app/applications/{aid}/status", data={"status": "replied"}, follow_redirects=False).status_code == 303
    with session_scope() as s:
        assert s.get(Application, aid).status == "replied"


def test_empty_pages_say_what_to_do():
    make_student()
    c = _login()
    assert "No applications yet" in c.get("/app/applications").text
    assert "No referral asks yet" in c.get("/app/referrals").text
    assert "No saved jobs" in c.get("/app?show=saved").text


def test_pricing_can_be_bought(monkeypatch):
    from sonar import payments

    monkeypatch.setattr(payments, "enabled", lambda key: True)
    from sonar.web.deps import templates

    monkeypatch.setitem(templates.env.globals, "pay_enabled", lambda key: True)
    c = TestClient(app)
    usd = c.get("/pricing?currency=USD").text
    assert "$10 for 30 days" in usd and "$5 for 7 days" in usd and "$99 for 1 year" in usd and "₹99" not in usd
    assert 'action="/pay/guest"' in usd
    inr = c.get("/pricing?currency=INR").text
    assert "₹99 for 7 days" in inr and "₹299 for 30 days" in inr and "$10" not in inr
    make_student()
    assert 'action="/app/upgrade"' in _login().get("/pricing").text


def test_asia_only_is_not_offered_to_someone_in_the_us():
    assert is_foreign_regional_remote("Asia Only (Remote)", {"us", "global"})
    assert is_foreign_regional_remote("APAC (Remote)", {"europe"})
    assert not is_foreign_regional_remote("Asia (Remote)", {"india", "global"})
    assert not is_foreign_regional_remote("EMEA, APAC, USA (Remote)", {"us"})


def test_engineers_are_offered_engineering_skills():
    with session_scope() as s:
        assert "cold calling" not in skills.choices(s, tech=True)[:24]
        assert "python" in skills.choices(s, tech=True)[:5]
