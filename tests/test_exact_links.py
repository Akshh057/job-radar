"""Pages ChatGPT's crawler reads most (jobs, companies, drives) lead to the pages for one exact title in one place."""

import re

import pytest
from fastapi.testclient import TestClient

from sonar.db import session_scope
from sonar.web import routes_discover
from tests.factories import make_job


@pytest.fixture
def client():
    from sonar.web.app import create_app

    return TestClient(create_app())


@pytest.fixture
def pages(monkeypatch):
    c = {f"/{p}": 40 for p in (
        "jobs-in/pune/data-analyst", "jobs-in/pune/java-developer", "jobs-in/bengaluru/data-analyst", "jobs-in/london/nurse",
        "india-jobs/data-analyst", "us-jobs/nurse", "remote-jobs-in/kenya/data-analyst", "remote-jobs-in/nigeria/customer-support",
        "remote-jobs-in/kenya", "jobs-in/pune", "remote-jobs-in/worldwide/data-analyst")} | {"/jobs-in/pune/nurse": 2}
    monkeypatch.setattr(routes_discover, "counts", lambda s: c)
    return c


def test_links_are_exact_pages_with_enough_jobs_and_fit_the_page_first(pages):
    with session_scope() as s:
        got = routes_discover.exact(s, titles=["Senior Data Analyst"], home="india", seed="x", n=8)["links"]
        hrefs = [x["href"] for x in got]
        assert len(set(hrefs)) == len(hrefs) == 8
        assert "data-analyst" in hrefs[0] and "/jobs-in/pune/nurse" not in hrefs and "/remote-jobs-in/kenya" not in hrefs
        assert {x["label"] for x in got} >= {"Data analyst jobs in Pune"} or "/jobs-in/pune/data-analyst" not in hrefs
        assert routes_discover.exact(s, seed="x", n=50, skip=["/us-jobs/nurse"])["links"][0]["count"] == 40


def test_every_exact_page_is_reached_as_the_seed_moves(pages):
    with session_scope() as s:
        seen = {x["href"] for i in range(60) for x in routes_discover.exact(s, seed=f"co{i}", n=4)["links"]}
    assert len(seen) == 8


def test_job_company_and_drives_pages_show_them(client, pages):
    job = make_job(url="https://boards.greenhouse.io/zed/jobs/9", title="Data Analyst", company="Zed", role_category="data", location="Pune, India")
    for path in (f"/jobs/{job}", "/hiring/zed", "/off-campus-drives", "/internships/pune", "/fresher-jobs"):
        html = client.get(path).text
        assert "Jobs by title and place" in html, path
        assert re.search(r'href="/(jobs-in/\w+|india-jobs|us-jobs)/(data-analyst|java-developer|nurse)"', html), path
