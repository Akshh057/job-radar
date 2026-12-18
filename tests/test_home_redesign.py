"""The homepage shows hidden jobs, greets real people by name, and only shows numbers that are real."""

from __future__ import annotations

import pytest

from sonar.web import routes_public
from tests.factories import make_job
from tests.test_web import client  # noqa: F401


@pytest.fixture(autouse=True)
def _fresh_stats():
    routes_public._STATS_CACHE.update(at=0.0, data=None)
    yield
    routes_public._STATS_CACHE.update(at=0.0, data=None)


def test_home_leads_with_hidden_jobs_not_board_jobs(client):
    make_job(url="https://linkedin.com/posts/h1", title="Founding Frontend Engineer", company="Ferngrove",
             poster_name="Priya Raman", raw_text="We are hiring our first frontend engineer. Email me your resume.")
    make_job(url="https://himalayas.app/jobs/b1", title="Board Only Analyst", company="Spiralyze",
             source="himalayas", is_hidden=False, poster_name="Spiralyze")

    home = client.get("/").text
    assert "Founding Frontend Engineer" in home
    assert "Board Only Analyst" not in home
    assert "Hi Priya," in home


def test_greeting_never_uses_a_company_name(client):
    make_job(url="https://linkedin.com/posts/c1", title="Data Analyst", company="Spiralyze", poster_name="Spiralyze",
             raw_text="Spiralyze is hiring a data analyst.")
    make_job(url="https://linkedin.com/posts/c2", title="QA Engineer", company="Pinecrest", poster_name="",
             raw_text="Pinecrest is hiring a QA engineer.")

    home = client.get("/").text
    assert "Hi Spiralyze" not in home and "Hey Spiralyze" not in home
    assert "Hi there," in home


def test_numbers_stay_hidden_until_they_are_real(client):
    make_job(url="https://linkedin.com/posts/n1", title="Backend Engineer", company="Kestrel")
    home = client.get("/").text
    assert "hidden jobs found this week" not in home

    for i in range(120):
        make_job(url=f"https://linkedin.com/posts/n-{i}", title=f"Role {i}", company=f"Co {i % 40}")
    routes_public._STATS_CACHE.update(at=0.0, data=None)
    home = client.get("/").text
    assert "hidden jobs found this week" in home
    assert "companies hiring through posts this week" in home
    # nobody has signed up or applied in this test, so those numbers must not appear
    assert "job seekers using" not in home
    assert "applications sent from" not in home


def test_every_section_is_visible_without_script(client):
    make_job(url="https://linkedin.com/posts/v1", title="SDE 2", company="Northwind", poster_name="Meera Kapoor")
    home = client.get("/").text
    assert ' rv"' not in home and ' rv ' not in home and 'class="rv' not in home
