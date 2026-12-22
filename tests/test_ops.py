"""Duplicate jobs, sign-in rate limits, the admin page and SmartRecruiters boards."""

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from sonar.db import session_scope
from sonar.ingest import dedupe_key, job_id_for, save_job
from sonar.models import Application, Job
from sonar.settings import get_settings

from tests.factories import make_student


def job(url, title="Software Engineer Intern", company="Zeta Pvt Ltd", hidden=True, email="", hours_ago=1):
    return {
        "id": job_id_for(url), "post_url": url, "title": title, "company": company, "role_category": "software",
        "job_type": "internship", "level": "intern", "cities": ["Bengaluru"], "location": "Bengaluru",
        "raw_text": f"{title} at {company}", "summary": title, "direct_email": email,
        "apply_type": "email" if email else "dm", "apply_contact": email, "is_hidden": hidden,
        "posted_at": datetime.now(timezone.utc) - timedelta(hours=hours_ago),
    }


def jobs_count() -> int:
    with session_scope() as s:
        return s.scalar(select(func.count()).select_from(Job))


# ---------------------------------------------------------------- duplicates

def test_dedupe_key_ignores_suffixes_years_and_filler():
    assert dedupe_key("Zeta Pvt Ltd", "Software Engineer Intern (2026 batch)") == \
        dedupe_key("ZETA", "Hiring: Software Engineer Intern")
    assert dedupe_key("Zeta", "Software Engineer Intern") != dedupe_key("Zeta", "Data Analyst Intern")
    assert dedupe_key("", "Software Engineer Intern") == ""


def test_repost_by_another_person_is_saved_once_and_keeps_the_email():
    assert save_job(job("https://www.linkedin.com/posts/a-1"))
    assert not save_job(job("https://www.linkedin.com/posts/b-2", company="ZETA", email="hr@zeta.example"))
    assert jobs_count() == 1
    with session_scope() as s:
        only = s.scalars(select(Job)).one()
        assert only.direct_email == "hr@zeta.example" and only.apply_type == "email"


def test_same_title_more_than_48_hours_apart_is_a_new_opening():
    assert save_job(job("https://www.linkedin.com/posts/a-1", hours_ago=100))
    assert save_job(job("https://www.linkedin.com/posts/b-2", hours_ago=1))
    assert jobs_count() == 2


def test_board_listings_with_the_same_title_are_never_merged():
    # A company often posts one listing per city on its own board.
    assert save_job(job("https://boards.greenhouse.io/zeta/jobs/1", hidden=False))
    assert save_job(job("https://boards.greenhouse.io/zeta/jobs/2", hidden=False))
    # A LinkedIn post repeating that role is still a duplicate.
    assert not save_job(job("https://www.linkedin.com/posts/c-3"))
    assert jobs_count() == 2


# ---------------------------------------------------------------- rate limits

@pytest.fixture
def client():
    from sonar.web.app import create_app

    return TestClient(create_app())


def test_sign_in_is_rate_limited_per_address(client, monkeypatch):
    from sonar.web import ratelimit

    monkeypatch.setattr(ratelimit, "hit", _counting_hit(limit=3))
    for _ in range(3):
        assert client.get("/auth/google", follow_redirects=False).status_code == 303
    r = client.get("/auth/google", follow_redirects=False)
    assert r.status_code == 429 and "Too many sign-in attempts" in r.text and r.headers["Retry-After"]


def _counting_hit(limit):
    """The real counter with a small limit, so the test stays fast."""
    from sonar.web import ratelimit

    real = ratelimit.hit
    return lambda key, _limit, window: real(key, limit, window)


def test_rate_limit_windows_roll_over():
    from sonar.web.ratelimit import hit

    t0 = datetime(2026, 11, 18, 10, 0, 5, tzinfo=timezone.utc)
    assert hit("t:1.2.3.4", 2, 600, now=t0) == 0
    assert hit("t:1.2.3.4", 2, 600, now=t0) == 0
    assert hit("t:1.2.3.4", 2, 600, now=t0) > 0          # third in the same window
    assert hit("t:5.6.7.8", 2, 600, now=t0) == 0          # other addresses unaffected
    assert hit("t:1.2.3.4", 2, 600, now=t0 + timedelta(minutes=10)) == 0  # next window


# ---------------------------------------------------------------- admin

def login(client, email):
    r = client.post("/auth/dev", data={"email": email, "name": "Test", "role": "student", "next": "/app"},
                    follow_redirects=False)
    assert r.status_code == 303


def test_admin_page_is_hidden_from_everyone_else(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_emails", "founder@example.com")
    assert client.get("/admin", follow_redirects=False).status_code == 303   # not signed in: to /login
    login(client, "student@example.com")
    assert client.get("/admin").status_code == 404


def test_admin_page_shows_signups_failures_and_supply(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_emails", "Founder@Example.com")
    uid = make_student(email="riya@example.com", chat=None)
    save_job(job("https://www.linkedin.com/posts/a-1"))
    with session_scope() as s:
        s.add(Application(user_id=uid, job_id=job_id_for("https://www.linkedin.com/posts/a-1"), status="failed",
                          to_email="hr@zeta.example", error="Gmail token revoked"))
    login(client, "founder@example.com")
    r = client.get("/admin")
    assert r.status_code == 200
    for text in ["riya@example.com", "Gmail token revoked", "Job supply", "Low job supply today"]:
        assert text in r.text


# ---------------------------------------------------------------- SmartRecruiters

class FakeHTTP:
    def __init__(self, pages, details):
        self.pages, self.details, self.urls = pages, details, []

    def get(self, url, params=None):
        self.urls.append(url)
        if url.endswith("/postings"):
            data = self.pages[(params or {}).get("offset", 0) // 100]
        else:
            data = self.details[url.rsplit("/", 1)[1]]
        return _Resp(data)


class _Resp:
    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


def sr_post(id_, name, city="Bengaluru, KA, India", level="mid_senior_level"):
    return {"id": id_, "name": name, "company": {"name": "SWIGGY"}, "releasedDate": datetime.now(timezone.utc).isoformat(),
            "location": {"fullLocation": city}, "experienceLevel": {"id": level}}


def test_smartrecruiters_keeps_india_roles_marks_entry_and_skips_known():
    from sonar.sources.boards import smartrecruiters

    page1 = {"totalFound": 150, "limit": 100, "content": [
        sr_post("1", "Analyst - Finance"),                          # entry by title
        sr_post("2", "Platform Engineer", level="entry_level"),     # entry by SmartRecruiters level
        sr_post("3", "Senior Product Manager"),                      # kept, not entry
        sr_post("4", "Area Sales Manager"),                          # already on the board: no description call
        sr_post("5", "Store Lead", city="Dubai, UAE"),               # outside India
    ]}
    page2 = {"totalFound": 150, "limit": 100, "content": [sr_post("200", "Social Media Intern", city="Mumbai, MH, India")]}
    details = {i: {"postingUrl": f"https://jobs.smartrecruiters.com/SWIGGY/{i}",
                   "jobAd": {"sections": {"jobDescription": {"title": "About", "text": "<p>Work on things.</p>"}}}}
               for i in ("1", "2", "3", "200")}
    http = FakeHTTP([page1, page2], details)
    posts = smartrecruiters("Swiggy", http, known={"swiggy/4"})
    assert [p["title"] for p in posts] == ["Analyst - Finance", "Platform Engineer", "Senior Product Manager",
                                           "Social Media Intern"]
    assert [p["entry"] for p in posts] == [True, True, False, True]
    assert posts[0]["company"] == "Swiggy" and posts[0]["source"] == "smartrecruiters"
    assert posts[0]["post_url"] == "https://jobs.smartrecruiters.com/SWIGGY/1"
    assert "Work on things." in posts[0]["raw_text"]
    assert sum(1 for u in http.urls if not u.endswith("/postings")) == 4  # known and non-India roles skipped


def test_experienced_board_role_is_read_by_rules_without_ai(monkeypatch):
    from sonar import ai
    from sonar.ingest import build_job
    from sonar.sources.boards import _raw

    def boom(*a, **k):
        raise AssertionError("no AI call for an experienced board role")

    monkeypatch.setattr(ai, "extract_job", boom)
    raw = _raw("greenhouse", "Acme", "Senior Backend Engineer", "Pune, India", "https://boards.greenhouse.io/acme/jobs/9",
               "<p>You have 5+ years of experience with Go.</p>", "2026-11-16T10:00:00Z")
    job = build_job(raw, 2.0)
    assert job["level"] == "experienced" and job["min_years"] == 5 and job["cities"] == ["Pune"]


def test_boards_file_parses_every_kind():
    from sonar.sources.boards import BOARDS_FILE, load_boards

    boards = load_boards(BOARDS_FILE)
    kinds = {k for k, _ in boards}
    assert kinds == {"greenhouse", "lever", "ashby", "smartrecruiters"}
    assert len(boards) == len(set(boards)) >= 70
    assert all("#" not in name and " " not in name for _, name in boards)


# ---------------------------------------------------------------- Gemini busy

class Busy(Exception):
    code = 503


def test_writer_falls_back_to_fast_model_when_busy(monkeypatch):
    from types import SimpleNamespace

    from sonar import ai

    monkeypatch.setattr(get_settings(), "gemini_api_key", "test-key")
    monkeypatch.setattr(get_settings(), "ai_rpm", 0)
    models = []

    def generate(model, **kw):
        models.append(model)
        if model == get_settings().ai_model_writer:
            raise Busy()
        return SimpleNamespace(parsed=ai.Email(subject="s", body="Following up."))

    ai.set_client(SimpleNamespace(models=SimpleNamespace(generate_content=generate)))
    try:
        body = ai.write_followup({"name": "Riya Sharma"}, {"title": "Analyst", "company": "Zeta"}, "Hi", 1)
    finally:
        ai.set_client(None)
    assert body == "Following up."
    assert models == [get_settings().ai_model_writer, get_settings().ai_model_fast]
