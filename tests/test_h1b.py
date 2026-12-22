"""H-1B approvals per company, from USCIS records: right company or nothing, and a page people can use."""

import pytest
from fastapi.testclient import TestClient

from sonar import h1b, matching, quality
from sonar.db import session_scope
from sonar.models import Job, Profile
from sonar.web.app import app
from tests.factories import make_job


def test_totals_match_the_uscis_page():
    _, names = h1b._records()
    assert [names[n].approved for n in ("AMAZON COM SERVICES LLC", "GOOGLE LLC", "NVIDIA CORPORATION")] == [12010, 6163, 2436]


def test_new_hires_are_told_apart_from_renewals():
    google = h1b.record("Google")
    assert (google.new, google.transfer, google.renewal, google.denied) == (2201, 1217, 2275, 85)
    assert google.hired == 3418 and google.hired + google.renewal <= google.approved
    assert h1b.record("Sierra") is None


@pytest.mark.parametrize("company,count", [("Stripe", 340), ("OpenAI", 424), ("NVIDIA", 2436), ("Spotify", 92), ("Gusto,", 68), ("Walmart", 2392)])
def test_companies_match_their_legal_name(company, count):
    assert h1b.approved(company) == count


@pytest.mark.parametrize("company", ["Sierra", "Prolific", "Columbus", "Lemonade", "Motive", "GitLab", "", "Clera"])
def test_an_uncertain_company_shows_nothing(company):
    assert h1b.approved(company) == 0


def test_every_hand_written_name_is_in_the_file():
    _, names = h1b._records()
    assert not [n for v in h1b._LEGAL_NAMES.values() for n in v if n not in names]


def _job(n, company, text="", market="us"):
    return make_job(url=f"https://boards.example/h{n}", title="Backend Engineer", company=company, source="greenhouse", is_hidden=False,
                    market=market, role_category="software", job_type="full_time", level="", location="New York", cities=["New York"],
                    raw_text=text, summary="", direct_email="")


def test_sponsor_page_lists_h1b_companies_but_not_jobs_that_refuse():
    _job(1, "Stripe")
    _job(2, "Databricks", "We do not sponsor visas for this role.")
    _job(3, "Tinyco", "We sponsor visas.")
    _job(4, "Silentco")
    with session_scope() as s:
        quality.backfill(s)
    page = TestClient(app).get("/visa-sponsorship-jobs").text
    feed = page[page.index('class="feed"'):page.index("</ul>", page.index('class="feed"'))]
    assert "Stripe" in feed and "340 H-1B in 2026" in feed and "Tinyco" in feed
    assert "Databricks" not in feed and "Silentco" not in feed


def test_job_page_says_what_is_known_and_no_more():
    a, b = _job(1, "Stripe"), _job(2, "Databricks", "We do not sponsor visas for this role.")
    with session_scope() as s:
        quality.backfill(s)
    c = TestClient(app)
    page = c.get(f"/jobs/{a}").text
    assert "This posting doesn't mention visa sponsorship." in page and "340 H-1B petitions approved in fiscal 2026" in page
    assert "This posting says no visa sponsorship." in c.get(f"/jobs/{b}").text


def test_someone_who_needs_a_visa_gets_sponsors_first():
    a = _job(1, "Stripe")
    with session_scope() as s:
        quality.backfill(s)
        p = Profile(user_id=0, roles=["software"], markets=["us"], skills=["python"], cities=[], job_types=["full_time"],
                    remote_ok=True, tracks=[], hidden_words=[], min_stipend=0, needs_visa=True, job_field="", resume_text="")
        job = s.get(Job, a)
        x = matching.score(job, p)
        job.h1b = 0
        y = matching.score(job, p)
        assert x.score > y.score and "340 H-1B approvals in 2026" in x.reasons
