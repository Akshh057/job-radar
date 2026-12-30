"""Pages for one exact job title in one city or country, and the line on every list that says how many."""

import json
import os
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from sonar import eligibility
from sonar.db import session_scope
from sonar.services import warm
from sonar.settings import get_settings
from sonar.web import routes_discover

from tests.factories import make_job


@pytest.fixture
def client():
    from sonar.web.app import create_app

    return TestClient(create_app())


def _jobs(n, title="Data Analyst", start=0, **kw):
    kw = {"market": "india", "cities": ["Bengaluru"], "location": "Bengaluru", "role_category": "data", "company": "Acme", "is_hidden": False,
          "source": "greenhouse", **kw}
    return [make_job(url=f"https://x.example/{title}-{kw['market']}-{start + i}", title=title, **kw) for i in range(n)]


def test_city_page_holds_only_that_title(client):
    _jobs(10)
    _jobs(4, title="Data Engineer")
    r = client.get("/jobs-in/bengaluru/data-analyst")
    assert r.status_code == 200 and '<span class="h1-count">10</span> Data analyst jobs in Bengaluru' in r.text
    assert "HiringSonar lists 10 open data analyst jobs in Bengaluru as of" in r.text and 'name="robots"' not in r.text
    assert "How many data analyst jobs are open in Bengaluru?" in r.text
    r = client.get("/india-jobs/data-analyst")
    assert '<span class="h1-count">10</span> Data analyst jobs in India' in r.text


def test_too_few_jobs_is_not_indexed_or_linked(client):
    _jobs(9)
    r = client.get("/jobs-in/bengaluru/data-analyst")
    assert r.status_code == 200 and 'content="noindex,follow"' in r.text
    assert "/jobs-in/bengaluru/data-analyst" not in client.get("/sitemap-lists.xml").text


def test_reached_from_the_pages_crawlers_read(client):
    ids = _jobs(10)
    for path in ("/", "/browse", "/jobs-in/bengaluru", "/india-jobs", "/india-jobs/data", f"/jobs/{ids[0]}", "/sitemap-lists.xml"):
        assert "/india-jobs/data-analyst" in (t := client.get(path).text) or "/jobs-in/bengaluru/data-analyst" in t, path


def test_other_names_lead_to_the_page(client):
    for path, to in {"/india-jobs/software-engineer": "/india-jobs/software-developer", "/jobs-in/london/recruiter": "/jobs-in/london/hr",
                     "/jobs-in/pune/internship": "/internships/pune", "/jobs-in/pune/entry-level": "/fresher-jobs/pune",
                     "/us-jobs/entry-level": "/new-grad-jobs", "/remote-jobs-in/india/software-engineer": "/remote-jobs-in/india/software-developer"}.items():
        r = client.get(path, follow_redirects=False)
        assert r.status_code == 301 and r.headers["location"] == to, path
        assert client.get(to).status_code == 200, to
    assert client.get("/india-jobs/astronaut").status_code == 404
    assert all(v in eligibility.TITLES and k not in eligibility.TITLES for k, v in eligibility.ALIASES.items())


def test_counts_match_the_pages(client):
    _jobs(12, title="Python Developer", role_category="software")
    _jobs(11, title="Python Developer", role_category="software", market="us", cities=["New York"], location="New York")
    with session_scope() as s:
        c = routes_discover.counts(s)
    for path in ("/india-jobs/python-developer", "/jobs-in/bengaluru/python-developer", "/us-jobs/python-developer", "/jobs-in/new-york/python-developer"):
        assert f'<span class="h1-count">{c[path]}</span>' in client.get(path).text, path


def test_words_people_type(client):
    _jobs(6, remote=True, open_to=["in", "ng"], cities=[], location="Remote")
    assert "Remote and work from home data analyst jobs open to people in India" in client.get("/remote-jobs-in/india/data-analyst").text
    assert "Online and remote data analyst jobs open to people in Nigeria" in client.get("/remote-jobs-in/nigeria/data-analyst").text


def test_lists_say_how_many(client):
    _jobs(3, title="Data Intern", job_type="internship", level="intern", cities=["Pune"], location="Pune")
    assert "HiringSonar lists 3 open internships in Pune as of" in client.get("/internships/pune").text


def test_worker_keeps_title_counts_between_runs(tmp_path, monkeypatch):
    path = str(tmp_path / "counts.json")
    monkeypatch.setattr(get_settings(), "landing_counts_file", path)
    _jobs(10)
    routes_discover.write_counts()
    assert json.load(open(path))["/jobs-in/bengaluru/data-analyst"] == 10
    _jobs(2, start=50)
    routes_discover.write_counts()  # the slow half isn't repeated yet; the page itself always counts live
    assert json.load(open(path))["/jobs-in/bengaluru/data-analyst"] == 10
    old = time.time() - 4 * 3600
    os.utime(path + ".titles", (old, old))
    routes_discover.write_counts()
    assert json.load(open(path))["/jobs-in/bengaluru/data-analyst"] == 12


def test_warmer_waits_for_a_restarting_site(monkeypatch):
    seen, waits = [], []
    answers = iter([httpx.ConnectError("down"), 503, 200])

    def answer(req):
        seen.append(req.url.path)
        a = next(answers, 200)
        if isinstance(a, Exception):
            raise a
        return httpx.Response(a)

    real = httpx.Client
    monkeypatch.setattr(warm.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(answer), **kw))
    monkeypatch.setattr(warm.time, "sleep", waits.append)
    monkeypatch.setattr(warm, "hubs", lambda: ["/", "/jobs"])
    monkeypatch.setattr(warm, "paths", lambda: [])
    assert warm.run("http://x") == 2 and seen == ["/", "/", "/", "/jobs"]
