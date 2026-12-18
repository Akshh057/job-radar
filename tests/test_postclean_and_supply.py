"""Cleaner company, title and country on hiring posts, and the stall alert."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from sonar import postclean
from sonar.db import session_scope
from sonar.models import ChannelLink, Job, OutboxMessage, Task, User
from sonar.services import supply_watch
from sonar.settings import get_settings

from tests.factories import make_job, make_student


def test_hashtag_titles_become_real_titles():
    cases = {
        "Wearehiring Sunfiretechnologies Devops": "DevOps",
        "Internshipopportunities Salesintern": "Sales Intern",
        "Urgenthiring Dotnetdeveloper Csharp": ".NET Developer C#",
        "Socanalyst Freshershiring": "SOC Analyst",
        "Internship Businessdevelopmentintern": "Business Development Intern",
        "Product Analyst Intern": "Product Analyst Intern",
        "Senior Software Engineer": "Senior Software Engineer",
    }
    for raw, want in cases.items():
        assert postclean.unglue_title(raw)[0] == want, raw
    # Hashtags that name only a company or a place leave no title.
    assert postclean.unglue_title("Alghurair Alghurairinfrastructure Facilitiessolutions")[0] == ""


def test_company_is_never_the_posters_own_name():
    assert postclean.tidy_company("FLUTTER DEVELOPER\nAppZime Technologies") == "AppZime Technologies"
    assert postclean.tidy_company("Cars24 \n\nCars24") == "Cars24"
    assert postclean.tidy_company("Islamabad\n\nO3 Interfaces") == "O3 Interfaces"
    pick = postclean.pick_company
    assert pick("Nisha Shendge", "Nisha Shendge", "Talent Partner at Sunfire Technologies | HR", "", "individual") \
        == "Sunfire Technologies"
    assert pick("", "Gayatri G.", "Recruiter", "jobs@frimontech.com", "individual") == "Frimontech"
    assert pick("", "Gayatri G.", "Recruiter", "gayatri@gmail.com", "individual") == ""
    assert pick("Brickwise", "Brickwise", "", "", "company") == "Brickwise"  # a company page posting
    assert pick("Swiggy", "Kabir Mehta", "", "", "individual") == "Swiggy"


def test_country_comes_from_the_post_when_the_city_is_unknown():
    rm = postclean.refine_market
    assert rm("global", "Dehradun", False, "Office assistant") == "india"
    assert rm("global", "Bhuj", False, "Designer at our plant") == "india"
    assert rm("global", "Lahore", False, "QA executive") == "other"
    assert rm("india", "", False, "Wedding planner at the convention centre in Sabah, Malaysia") == "other"
    assert rm("global", "", False, "Salary 6 LPA, call +91 98765 43210") == "india"
    assert rm("global", "Remote", True, "Work from anywhere") == "global"
    assert rm("us", "Austin, TX", False, "Lahore office too") == "us"


def _admin(email="founder@example.com", chat="9001"):
    uid = make_student(email=email, chat=chat)
    return uid


def _hidden(created_at, source="linkedin", n=1):
    for i in range(n):
        jid = make_job(url=f"https://www.linkedin.com/posts/x-activity-{source}-{created_at.timestamp()}-{i}",
                       source=source)
        with session_scope() as s:
            s.get(Job, jid).created_at = created_at


def test_stall_alert_goes_to_admins_once_per_stall(monkeypatch):
    monkeypatch.setenv("ADMIN_EMAILS", "founder@example.com")
    get_settings.cache_clear()
    try:
        _admin()
        now = datetime.now(timezone.utc)
        _hidden(now - timedelta(hours=5))             # LinkedIn quiet for 5 hours: alert
        _hidden(now - timedelta(hours=5), source="x")  # X gets 8 hours: no alert yet
        with session_scope() as s:
            s.add(Task(kind="scrape_linkedin", payload={}, status="dead",
                       last_error="Traceback...\nHTTPError: 429 Too Many Requests"))
        with session_scope() as s:
            assert supply_watch.check(s, now) == 1
        with session_scope() as s:
            assert supply_watch.check(s, now + timedelta(minutes=30)) == 1  # same stall: queued once
            msgs = s.scalars(select(OutboxMessage)).all()
            assert len(msgs) == 1
            text = msgs[0].payload["text"]
            assert "no new LinkedIn hiring posts for 5 hours" in text and "429 Too Many Requests" in text

        # Posts flow again: no alert.
        _hidden(now - timedelta(minutes=10))
        with session_scope() as s:
            assert supply_watch.stalled_sources(s, now) == []
    finally:
        get_settings.cache_clear()


def test_no_alert_without_admins_or_when_turned_off(monkeypatch):
    now = datetime.now(timezone.utc)
    _hidden(now - timedelta(hours=9))
    with session_scope() as s:
        assert supply_watch.check(s, now) == 0  # no ADMIN_EMAILS
    monkeypatch.setenv("STALL_ALERT_HOURS", "0")
    get_settings.cache_clear()
    try:
        with session_scope() as s:
            assert supply_watch.stalled_sources(s, now) == []
    finally:
        get_settings.cache_clear()
