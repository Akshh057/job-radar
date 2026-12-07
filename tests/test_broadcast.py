"""Public Telegram channels: tech and general, each job once per channel, only jobs India can take."""
from datetime import datetime, timedelta, timezone

import pytest

from sonar.channels import broadcast
from sonar.db import session_scope
from sonar.models import Job
from sonar.settings import get_settings

from tests.factories import make_job


def test_posts_fresh_jobs_once(monkeypatch):
    monkeypatch.setenv("TELEGRAM_CHANNEL", "@hs_test")
    get_settings.cache_clear()
    sent = []
    monkeypatch.setattr(broadcast.telegram, "send", lambda chat, text, links=None, buttons=None, html=False: sent.append((chat, text, links)) or "1")
    hidden = make_job(url="https://www.linkedin.com/posts/a-1", is_hidden=True)
    make_job(url="https://boards.greenhouse.io/x/1", is_hidden=False, title="Data Analyst")
    make_job(url="https://www.linkedin.com/posts/old-1", posted_at=datetime.now(timezone.utc) - timedelta(hours=5))
    with session_scope() as s:
        assert broadcast.post_fresh_jobs(s) == 2
    assert sent[0][0] == "@hs_test" and hidden in sent[0][2][0]["url"] and "utm_source=telegram" in sent[0][2][0]["url"]
    with session_scope() as s:
        assert broadcast.post_fresh_jobs(s) == 0
        assert s.get(Job, hidden).posted_to_channel
    get_settings.cache_clear()


def test_off_without_channel(monkeypatch):
    monkeypatch.delenv("TELEGRAM_CHANNEL", raising=False)
    get_settings.cache_clear()
    make_job()
    with session_scope() as s:
        assert broadcast.post_fresh_jobs(s) == 0


def test_message_is_formatted_and_clean():
    from sonar.models import Job as J
    j = J(id="x", title="IN_RBIN_Senior Manager_Operations <and> more", company="Bosch Group", location="bangalore, , India",
          remote=False, cities=["Bengaluru"], role_category="operations", level="fresher", is_hidden=True,
          posted_at=datetime.now(timezone.utc) - timedelta(minutes=14))
    m = broadcast.message(j)
    assert m.startswith("🔥 <b>Senior Manager Operations &lt;and&gt; more</b>")
    assert "📍 bangalore, India" in m and "⏱ Posted 14 min ago" in m and "🕵️" in m
    assert "#OperationsJobs #BengaluruJobs #Freshers" in m and "🎓 Freshers can apply" in m


def _job(**kw):
    from types import SimpleNamespace
    base = dict(location="", title="Backend Engineer", raw_text="", summary="", market="global", remote=True)
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.mark.parametrize("kw", [
    dict(location="Bengaluru", market="india", remote=False),
    dict(location="Remote - India"),
    dict(location="Remote (India)"),
    dict(location="Pune, Maharashtra (Hybrid)", market="global", remote=False),
    dict(location="Remote", raw_text="This role is open to candidates in India and Sri Lanka."),
    dict(location="APAC (Remote)"),
    dict(location="Remote - Asia"),
    dict(location="Asia Only (Remote)"),
    dict(location="Remote", raw_text="Location: Remote, worldwide"),
    dict(location="Worldwide"),
    dict(location="Anywhere (Remote)"),
    dict(location="Remote", raw_text="We hire from anywhere in the world. Async-first."),
    dict(location="Remote - US or India"),
])
def test_reachable_from_india(kw):
    assert broadcast.reachable_from_india(_job(**kw)), kw


@pytest.mark.parametrize("kw", [
    dict(location="Remote - US only"),
    dict(location="Remote (UK)"),
    dict(location="Remote", title="Strategic Account Executive (UKI)"),
    dict(location="Remote", title="Presales System Engineer, Territory - PACA (Remote: Marseille or Aix-based)"),
    dict(location="Remote - EMEA"),
    dict(location="LATAM (Remote)"),
    dict(location="Canada (Remote)"),
    dict(location="Remote", raw_text="You must be based in Germany to apply."),
    dict(location="Remote", raw_text="Candidates must be authorized to work in the United States."),
    dict(location="Remote", raw_text="This is a US-only remote role."),
    dict(location="Malaysia, Philippines, Singapore (Remote)", title="Sales Director, SE Asia"),
    dict(location="London", market="europe", remote=False),
    dict(location="Remote"),  # nothing says who can apply: not posted
    dict(location="Remote", raw_text="We serve the largest enterprises worldwide."),  # a company blurb, not a hiring rule
])
def test_not_reachable_from_india(kw):
    assert not broadcast.reachable_from_india(_job(**kw)), kw


def test_experience_line():
    from sonar.models import Job as J
    assert broadcast.experience(J(level="experienced", min_years=2)) == "2+ years"
    assert broadcast.experience(J(level="fresher", min_years=None)) == "Freshers"
    assert broadcast.experience(J(level="", min_years=0)) == "Freshers"
    assert broadcast.experience(J(level="intern", job_type="internship")) == "Internship"
    assert broadcast.experience(J(level="experienced", min_years=None)) == "Experienced"
    assert broadcast.experience(J(level="", min_years=None)) == ""


@pytest.mark.parametrize("text, want", [
    ("Eligibility: B.Tech/BE in CS or IT, or MCA. 2025 batch.", "B.Tech/B.E., MCA"),
    ("Qualification: BTech, M.Tech (any branch)", "B.Tech/B.E., M.Tech/M.E."),
    ("BCA / B.Sc (Computer Science) freshers welcome", "BCA, B.Sc"),
    ("B.Com or BBA graduates with Tally", "B.Com, BBA"),
    ("MBA from a top institute, PGDM also fine", "MBA/PGDM"),
    ("Any graduate can apply. Good English needed.", "Any graduate"),
    ("Bachelor's degree in Computer Science or a related field", "Bachelor's in CS/IT"),
    ("WE WILL BE HIRING 20 PEOPLE. YOU WILL BE TRAINED.", ""),
    ("Great culture, free lunch.", ""),
    ("Engage with employees (BCA, M&SS, T&T) to build a positive work environment.", ""),
    ("Qualification:\nBCA / MCA with good Java skills", "MCA, BCA"),
])
def test_degree_line(text, want):
    from sonar.models import Job as J
    assert broadcast.degree(J(raw_text=text)) == want


def test_message_shows_experience_and_degree():
    from sonar.models import Job as J
    j = J(id="y", title="Backend Developer", company="Acme", location="Pune", remote=False, cities=["Pune"],
          role_category="software", level="experienced", min_years=3, is_hidden=False,
          raw_text="Need B.Tech/BE with 3+ years in Java.", posted_at=datetime.now(timezone.utc))
    m = broadcast.message(j)
    assert "💼 Experience: 3+ years" in m and "📜 Degree: B.Tech/B.E." in m


def test_two_channels_by_field_and_location(monkeypatch):
    monkeypatch.setenv("TELEGRAM_CHANNEL", "@hs_tech")
    monkeypatch.setenv("TELEGRAM_CHANNEL_GENERAL", "@hs_jobs")
    get_settings.cache_clear()
    sent = []
    monkeypatch.setattr(broadcast.telegram, "send", lambda chat, text, links=None, buttons=None, html=False: sent.append((chat, text)) or "1")
    tech = make_job(url="https://www.linkedin.com/posts/t-1", title="Backend Developer", role_category="software")
    sales = make_job(url="https://www.linkedin.com/posts/s-1", title="Inside Sales Executive", role_category="sales")
    make_job(url="https://www.linkedin.com/posts/us-1", title="Senior Backend Engineer", location="Remote - US only",
             cities=[], market="us", remote=True)
    make_job(url="https://www.linkedin.com/posts/uk-1", title="Strategic Account Executive (UKI)", location="Remote",
             cities=[], market="global", remote=True, role_category="sales")
    with session_scope() as s:
        assert broadcast.post_fresh_jobs(s) == 2
    assert [c for c, _ in sent] == ["@hs_tech", "@hs_jobs"]
    assert "Backend Developer" in sent[0][1] and "Inside Sales Executive" in sent[1][1]
    with session_scope() as s:
        assert s.get(Job, tech).posted_channels == ["tech"] and s.get(Job, sales).posted_channels == ["general"]
        assert broadcast.post_fresh_jobs(s) == 0  # each job once per channel
        assert broadcast.channel_for(s.get(Job, tech)) == "@hs_tech"
        assert broadcast.channel_for(s.get(Job, sales)) == "@hs_jobs"
    get_settings.cache_clear()


def test_tag_and_salary_agree_with_the_post():
    from sonar.models import Job as J
    j = J(id="z", title="Senior Manager Operations", company="Bosch", location="Nashik, India", remote=False,
          cities=[], role_category="software", level="experienced", min_years=6, is_hidden=False, raw_text="",
          salary_range="Take-Home Salary: ₹20,000 (After Deductions) plus overtime and travel allowance",
          posted_at=datetime.now(timezone.utc))
    m = broadcast.message(j)
    assert "#SoftwareJobs" not in m
    assert "💰 Take-Home Salary: ₹20,000 (After Deductions) plus overtime…" in m
