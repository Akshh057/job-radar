"""Resume score, data export, clear history, match score, PWA, city reports, company pages."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from sonar import ai
from sonar.db import session_scope
from sonar.models import Application, Match, Profile, User

from tests.factories import make_job, make_student

STRONG = """Riya Sharma | riya@example.com | +91 98765 43210 | linkedin.com/in/riya | github.com/riya
Education: B.Com, Gargi College, 2026
Projects
- Built a SQL dashboard that cut the fest ticket queue from 40 minutes to 10 for 2,000 students.
- Analysed 12k survey responses in Python and increased sign-ups by 18%.
Experience
- Led a team of 4 and launched a referral drive; reduced cost per sign-up by 30%.
- Designed and wrote the weekly report; automated it with Sheets.
Skills: SQL, Python, Excel, Tableau
""" + " ".join(["Worked on coursework and college societies."] * 30)


@pytest.fixture
def client():
    from sonar.web.app import create_app

    return TestClient(create_app())


def login(client, email):
    client.post("/auth/dev", data={"email": email, "next": "/app"}, follow_redirects=False)


def test_rule_review_rewards_specific_resumes():
    strong = ai.rule_review(STRONG)
    weak = ai.rule_review("Riya Sharma. B.Com. Hardworking and a team player. " * 5)
    assert strong["score"] > weak["score"]
    assert strong["score"] >= 80
    assert any("email" in f["issue"].lower() for f in weak["fixes"])
    assert len(weak["fixes"]) <= 6 and weak["source"] == "rules"


def test_resume_page_scores_and_caches(client):
    make_student(email="riya@example.com", resume_text=STRONG)
    login(client, "riya@example.com")
    r = client.get("/app/resume")
    assert r.status_code == 200 and "out of 100" in r.text
    with session_scope() as s:
        p = s.scalar(select(Profile))
        assert p.resume_review["score"] >= 80 and p.resume_reviewed_at is not None


def test_export_contains_my_data_only(client):
    make_student(email="riya@example.com")
    make_student(email="other@example.com", name="Other Person", chat="2002")
    login(client, "riya@example.com")
    r = client.get("/app/settings/export")
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    data = r.json()
    assert data["account"]["email"] == "riya@example.com"
    assert "other@example.com" not in r.text and "Other Person" not in r.text


def test_clear_history_keeps_todays_sends_and_in_flight(client):
    uid = make_student(email="riya@example.com")
    old = make_job(url="https://x.com/a/status/1")
    today = make_job(url="https://x.com/a/status/2")
    inflight = make_job(url="https://x.com/a/status/3")
    now = datetime.now(timezone.utc)
    with session_scope() as s:
        s.add_all([
            Application(user_id=uid, job_id=old, status="sent", sent_at=now - timedelta(days=3)),
            Application(user_id=uid, job_id=today, status="sent", sent_at=now),
            Application(user_id=uid, job_id=inflight, status="queued"),
        ])
    login(client, "riya@example.com")
    client.post("/app/settings/clear-history", follow_redirects=False)
    with session_scope() as s:
        left = {a.job_id for a in s.scalars(select(Application))}
    assert left == {today, inflight}


def test_matches_show_fit_score(client):
    uid = make_student(email="riya@example.com")
    jid = make_job()
    with session_scope() as s:
        s.add(Match(user_id=uid, job_id=jid, score=85, reasons=["data"], status="new"))
    login(client, "riya@example.com")
    assert "85% fit" in client.get("/app").text


def test_installable_app(client):
    m = client.get("/manifest.webmanifest")
    assert m.status_code == 200 and m.json()["display"] == "standalone"
    for icon in m.json()["icons"]:
        assert client.get(icon["src"]).status_code == 200
    sw = client.get("/sw.js")
    assert sw.status_code == 200 and sw.headers["service-worker-allowed"] == "/"
    assert client.get("/offline").status_code == 200
    assert 'rel="manifest"' in client.get("/jobs").text


def test_city_report_and_company_pages(client):
    make_job(company="Kestrel Pay", cities=["Pune"], location="Pune", stipend_min=20000, url="https://x.com/k/status/1")
    make_job(company="Kestrel Pay", cities=["Pune"], location="Pune", stipend_min=30000, url="https://x.com/k/status/2")
    make_job(company="Kestrel Pay", cities=["Pune"], location="Pune", stipend_min=25000, url="https://x.com/k/status/3")
    r = client.get("/reports/fresher-hiring/pune")
    assert r.status_code == 200 and "Fresher hiring in Pune" in r.text and "₹25,000" in r.text
    assert client.get("/reports/fresher-hiring/atlantis").status_code == 404
    c = client.get("/hiring/kestrel-pay")
    assert c.status_code == 200 and "Jobs at Kestrel Pay" in c.text and "3 roles posted" in c.text
    assert client.get("/hiring/nobody-at-all").status_code == 404
    assert "/hiring/kestrel-pay" in client.get("/hiring").text
    sm = client.get("/sitemap.xml").text
    assert "/hiring/kestrel-pay" in sm and "/reports/fresher-hiring/pune" in sm


def test_changelog_page(client):
    r = client.get("/changelog")
    assert r.status_code == 200 and "Resume score" in r.text
    assert client.get("/changelog.md").headers["content-type"].startswith("text/markdown")


def test_resume_lives_in_db_and_is_attached():
    from sonar import resumes
    from sonar.services import gmail
    import email

    uid = make_student(email="riya@example.com")
    with session_scope() as s:
        ref = resumes.store(s, uid, b"%PDF-1.4 fake resume")
        assert ref == f"db:{uid}" and resumes.read(s, ref) == b"%PDF-1.4 fake resume"
        data = resumes.read(s, ref)
    raw = gmail.build_mime("me@example.com", "hr@example.com", "Hi", "Body", "", "Riya_Resume.pdf", attachment_data=data)
    msg = email.message_from_bytes(raw)
    parts = [p for p in msg.walk() if p.get_filename() == "Riya_Resume.pdf"]
    assert parts and parts[0].get_payload(decode=True) == b"%PDF-1.4 fake resume"
    with pytest.raises(ValueError):
        with session_scope() as s:
            resumes.store(s, uid, b"not a pdf")


def test_launch_checks_and_database_url():
    from sonar.settings import Settings

    dev = Settings(_env_file=None)
    assert any("SECRET_KEY" in p for p in dev.launch_problems())
    assert Settings(_env_file=None, database_url="postgres://u:p@h/db").database_url == "postgresql+psycopg://u:p@h/db"
    ready = Settings(_env_file=None, secret_key="x" * 48, encryption_key="k", base_url="https://hiringsonar.in",
                     google_client_id="id", google_client_secret="secret", support_email="help@hiringsonar.in",
                     gemini_api_key="g")
    assert ready.launch_problems() == []


def test_board_and_matching_respect_markets(client):
    from sonar import matching

    make_job(url="https://x.com/us/status/1", title="Marketing Intern Austin", market="us", cities=["Austin"],
             location="Austin, TX", remote=False)
    make_job(url="https://x.com/sr/status/1", title="Staff Engineer Bengaluru", company="Zeta", level="experienced")
    make_job(url="https://x.com/in/status/1", title="Growth Intern Pune", cities=["Pune"], location="Pune")
    # /jobs shows all markets by default, and filters cleanly by market
    all_page = client.get("/jobs").text
    assert "Growth Intern Pune" in all_page and "Marketing Intern Austin" in all_page and "Staff Engineer Bengaluru" in all_page
    india_page = client.get("/jobs?market=india").text
    assert "Growth Intern Pune" in india_page and "Marketing Intern Austin" not in india_page
    assert "Staff Engineer Bengaluru" not in client.get("/fresher-jobs").text

    # Default profile (no markets set) stays in India and blocks non-remote US roles
    uid = make_student(email="riya@example.com", cities=[])
    with session_scope() as s:
        p = s.get(Profile, uid)
        from sonar.models import Job
        us = s.scalar(select(Job).where(Job.title == "Marketing Intern Austin"))
        assert matching.score(us, p).blocked == "outside India"
        # Opting into US unlocks the Austin role
        p.markets = ["us"]
        assert not matching.score(us, p).blocked
