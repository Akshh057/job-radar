"""Three matching fixes (2026-12-18): worldwide remote stays worldwide, titles too senior for the
person are held back, and a match needs shared skills or work, not only remote + full time + level."""

from __future__ import annotations

from sonar import matching
from sonar.models import Job, Profile

GO_RESUME = {
    "source": "test", "tracks": ["backend"], "primary_track": "backend", "roles": ["software"],
    "work_themes": ["apis_backend"], "work_keywords": ["microservices", "payments"], "domains": ["fintech"],
    "core_skills": ["go", "postgresql", "kubernetes"], "secondary_skills": ["python"],
}


def _person(markets=("india", "global"), years=3):
    return Profile(roles=["software"], markets=list(markets), job_types=["full_time"], skills=["go"], remote_ok=True,
                   min_stipend=0, experience_years=years, resume_text="Backend engineer, 3 years of Go.",
                   career_profile=dict(GO_RESUME))


def _job(**kw):
    base = dict(title="Backend Engineer", role_category="software", job_type="full_time", level="experienced",
                remote=True, market="global", location="Remote", skills=["go", "postgresql"], cities=[],
                summary="Build payment APIs in Go.")
    return Job(**{**base, **kw})


# ---------------------------------------------------------------- 1. worldwide remote

def test_worldwide_remote_pick_does_not_bring_us_only_remote_roles():
    p = _person()
    assert not matching.score(_job(), p).blocked
    us_remote = _job(market="us", location="Remote - United States")
    assert matching.score(us_remote, p).blocked == "outside your markets"
    # The same role is fine for someone who picked the US.
    assert not matching.score(us_remote, _person(markets=("us",))).blocked


def test_worldwide_role_that_needs_us_citizenship_or_uk_residency_is_held_back():
    p = _person()
    citizen = _job(summary="Build payment APIs in Go. Must be a US citizen with an active security clearance.")
    assert matching.score(citizen, p).blocked == "only open to people in another country"
    uk = _job(summary="Go APIs. You must be based in the UK.")
    assert matching.score(uk, p).blocked == "only open to people in another country"
    assert not matching.score(citizen, _person(markets=("us", "global"))).blocked


# ---------------------------------------------------------------- 2. seniority in the title

def test_staff_principal_and_leadership_titles_need_the_years():
    three = _person(years=3)
    for title in ("Staff Backend Engineer", "Principal Engineer", "Director of Engineering", "Head of Platform"):
        assert matching.score(_job(title=title), three).blocked, title
    assert not matching.score(_job(title="Staff Backend Engineer"), _person(years=8)).blocked
    assert not matching.score(_job(title="Senior Backend Engineer"), three).blocked
    assert matching.score(_job(title="Senior Backend Engineer", level=""), _person(years=1)).blocked == "senior role"
    # Early-career / non-senior titles that happen to contain "fellow", "lead", or "staff" aren't blocked.
    assert not matching.score(_job(title="Software Engineering Fellow", level=""), _person(years=1)).blocked
    assert matching._too_senior("Lead Generation Specialist", 2) is None
    assert matching._too_senior("Staff Accountant", 2) is None
    assert matching._too_senior("Chief of Staff", 3) is None


# ---------------------------------------------------------------- 3. evidence

def test_a_job_that_lists_skills_needs_one_in_common():
    p = _person()
    real = matching.score(_job(), p)
    unrelated = matching.score(_job(title="Software Engineer", skills=["salesforce", "apex"],
                                    summary="Customise our CRM."), p)
    assert real.score >= matching.MATCH_THRESHOLD
    assert unrelated.blocked or unrelated.score < matching.MATCH_THRESHOLD


def test_a_bare_post_can_match_but_ranks_below_a_real_fit():
    p = _person()
    bare = _job(title="Software Engineer", skills=[], summary="We're hiring engineers, DM me.",
                work_profile={"tracks": ["backend"], "work_themes": [], "domains": [], "core_skills": []})
    fit = matching.score(bare, p)
    assert fit.score <= matching.SPARSE_POST_CAP
    assert fit.score < matching.score(_job(), p).score
