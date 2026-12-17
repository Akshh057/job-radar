"""Dec 2026 UI pass: date chips with counts, row facts, cleaner pay, closer 'similar' jobs, a short first setup."""
from datetime import datetime, timedelta, timezone

from sonar.jd import requirements
from sonar.web.deps import job_tags, pay_range
import pytest
from fastapi.testclient import TestClient

from tests.factories import make_job


@pytest.fixture
def client():
    from sonar.web.app import create_app

    return TestClient(create_app())


def _at(hours):
    return datetime.now(timezone.utc) - timedelta(hours=hours)


def test_job_list_has_date_chips_with_counts(client):
    make_job("https://www.linkedin.com/posts/a-1", posted_at=_at(2))
    make_job("https://www.linkedin.com/posts/a-2", posted_at=_at(24 * 3))
    make_job("https://www.linkedin.com/posts/a-3", posted_at=_at(24 * 20))
    html = client.get("/jobs").text
    assert 'aria-label="Date posted"' in html
    assert 'Last 30 days <span class="n">3</span>' in html
    assert 'Last 24 hours <span class="n">1</span>' in html
    assert 'Last 7 days <span class="n">2</span>' in html
    week = client.get("/jobs?posted=7d")
    assert week.status_code == 200 and "<h2>2 jobs</h2>" in week.text
    # A narrower date range is the same page cut down: not indexed, and the title has no count.
    assert 'name="robots" content="noindex' in week.text
    assert "<h2>3 jobs</h2>" in client.get("/jobs?posted=junk").text


def test_job_rows_show_short_facts():
    class J:
        job_type, remote, level, source, is_hidden = "internship", True, "fresher", "linkedin", True
    assert job_tags(J) == ["Internship", "Remote", "Fresher", "LinkedIn post"]

    class C:
        job_type, remote, level, source, is_hidden = "full_time", False, "", "greenhouse", False
    assert job_tags(C) == ["Full-time", "Career page"]


def test_same_pay_on_both_ends_reads_as_one_figure():
    assert pay_range("$4–$4") == "$4"
    assert pay_range("₹30,000 - ₹30,000") == "₹30,000"
    assert pay_range("$85k–$95k") == "$85k–$95k"


def test_title_crumbs_and_cut_off_copies_are_not_asks():
    text = ("Acme is hiring | Software Intern\nFull-Time | Internship\nEligible branches: Computer… | Riya ..\n"
            "Requirements:\n- Eligible branches: Computer Science and IT.\n- Strong grasp of data structures\n")
    assert requirements(text) == ["Eligible branches: Computer Science and IT.", "Strong grasp of data structures"]


def test_similar_jobs_prefer_the_same_country_and_level(client):
    me = make_job("https://www.linkedin.com/posts/me-1", role_category="software", market="india", level="intern",
                  job_type="internship", posted_at=_at(5))
    make_job("https://www.linkedin.com/posts/us-1", title="Staff Engineer", company="FarCo", role_category="software",
             market="us", level="", job_type="full_time", cities=["New York"], location="New York", posted_at=_at(1))
    make_job("https://www.linkedin.com/posts/in-1", title="SDE Intern", company="NearCo", role_category="software",
             market="india", level="intern", job_type="internship", posted_at=_at(9))
    html = client.get(f"/jobs/{me}").text
    similar = html[html.index("Similar, this fortnight"):]
    assert similar.index("SDE Intern") < similar.index("Staff Engineer")


def test_first_setup_puts_the_resume_first_and_folds_the_rest(client):
    r = client.post("/auth/dev", data={"email": "new@example.com", "name": "New", "role": "student", "next": "/app"},
                    follow_redirects=False)
    assert r.status_code == 303
    html = client.get("/app/profile").text
    assert 'class="pf-steps"' in html and 'class="pf-more"' in html
    assert html.index('id="resume"') < html.index('class="pf-more"') < html.index('id="about"')
    # Everything folded away is still in the form, so saving sends the same fields as before.
    for name in ('name="markets"', 'name="roles"', 'name="apply_mode"', 'name="experience"'):
        assert name in html
