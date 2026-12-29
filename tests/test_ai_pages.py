"""What AI search crawlers meet: no links to missing pages, every open job in a sitemap, slow pages kept ready."""

import re
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from sonar.scam import scam_reasons
from sonar.web.app import create_app
from tests.factories import make_job


@pytest.fixture
def client():
    return TestClient(create_app())


def _ago(days):
    return datetime.now(timezone.utc) - timedelta(days=days)


def test_reports_link_only_to_cities_that_have_a_page(client):
    make_job(url="https://x.co/1", cities=["Pune", "India", "Tirunelveli"])
    make_job(url="https://x.co/2", cities=["Austin", "Berlin", "USA"], market="us")
    for base, good in (("/reports/fresher-hiring", "pune"), ("/reports/us-new-grad-hiring", "austin")):
        links = set(re.findall(rf'href="({base}/[^"]+)"', client.get(base).text))
        assert links == {f"{base}/{good}"}
        assert all(client.get(u).status_code == 200 for u in links)
    assert client.get("/reports/fresher-hiring/austin").status_code == 404


def test_company_page_opens_for_jobs_still_open_after_two_months(client):
    make_job(url="https://x.co/1", company="Acme", posted_at=_ago(75), open_until=datetime.now(timezone.utc) + timedelta(days=3))
    page = client.get("/hiring/acme")
    assert page.status_code == 200 and "last 90 days" in page.text
    make_job(url="https://x.co/2", company="Newco", posted_at=_ago(3))
    assert "last 30 days" in client.get("/hiring/newco").text


def test_every_open_job_is_in_a_job_sitemap(client):
    shown = {make_job(url=f"https://x.co/{i}", title=f"Data Analyst {i}") for i in range(20)}
    closed = make_job(url="https://x.co/closed", open_until=_ago(1))
    repeat = make_job(url="https://x.co/repeat", is_repeat=True)
    assert "/sitemap-jobs.xml" in client.get("/robots.txt").text
    parts = re.findall(r"<loc>[^<]*(/sitemap-jobs-.\.xml)</loc>", client.get("/sitemap-jobs.xml").text)
    assert len(parts) == 16
    found = re.findall(r"/jobs/(\w+)/", "".join(client.get(p).text for p in parts))
    assert sorted(found) == sorted(shown) and not {closed, repeat} & set(found)
    assert client.get("/sitemap-jobs-z.xml").status_code == 404 and client.get("/sitemap-jobs-10.xml").status_code == 404
    main = client.get("/sitemap.xml").text
    assert repeat not in main and closed not in main


def test_an_employers_own_page_may_say_crypto_or_warn_about_deposits():
    warning = "Fake recruiters ask for a refundable security deposit. We never do."
    assert scam_reasons(warning) and not scam_reasons(warning, career_page=True)
    assert scam_reasons("Join our crypto team") and not scam_reasons("Join our crypto team", career_page=True)
    assert scam_reasons("Earn ₹5000 per day from home", career_page=True)


def test_report_data_is_kept_between_visits(client):
    make_job(url="https://x.co/1")
    first = client.get("/reports/fresher-hiring.json").json()
    assert first["totals"]["liveListings"] == 1
    assert client.get("/reports/fresher-hiring.json").json() == first


def test_every_open_job_can_be_reached_from_any_other_by_links(client):
    ids = {make_job(url=f"https://x.co/{i}", title=f"Data Analyst {i}", company=f"Co {i}", posted_at=_ago(i / 2)) for i in range(40)}
    closed = make_job(url="https://x.co/closed", open_until=_ago(1))
    away = make_job(url="https://x.co/us", market="us", cities=["Austin"])
    todo, seen = [min(ids)], set()
    while todo:
        job = todo.pop()
        if job in seen:
            continue
        seen.add(job)
        page = client.get(f"/jobs/{job}").text
        foot = page[page.index('class="jd-next"'):page.index("</main>")]
        assert "More data &amp; analytics jobs in India" in foot
        links = re.findall(r'href="/jobs/(\w+)/', foot)
        assert job not in links and len(links) == len(set(links)) >= 2
        todo += links
    assert seen == ids and closed not in seen and away not in seen


def test_job_pages_lead_to_country_and_job_title_pages(client):
    from sonar.web import routes_discover

    for i in range(20):
        make_job(url=f"https://x.co/r{i}", title="Virtual Assistant", company=f"Co {i}", remote=True, open_to=["*"], market="global")
    office = make_job(url="https://x.co/o", title="Virtual Assistant", company="Desk", market="us", cities=["Austin"])
    routes_discover.clear_cache()
    page = client.get(f"/jobs/{office}").text
    links = re.findall(r'href="(/remote-jobs-in/[^"]+)"', page[:page.index("<footer")])
    assert len(links) == len(set(links)) >= 8 and any(u.endswith("/virtual-assistant") for u in links)
    assert all(client.get(u).status_code == 200 for u in links)


def test_open_jobs_are_announced_in_calls_of_ten_thousand_and_stop_when_refused(client, monkeypatch):
    from sonar.services import google_indexing as g

    for i in range(3):
        make_job(url=f"https://x.co/{i}")
    make_job(url="https://x.co/closed", open_until=_ago(1))
    calls = []
    monkeypatch.setattr(g, "indexnow_notify", lambda urls: calls.append(urls) or True)
    assert g.index_open_jobs(pause=0) == {"total": 3, "indexnow": 3} and len(calls) == 1
    assert g.index_open_jobs(since=datetime.now(timezone.utc) + timedelta(hours=1)) == {"total": 0, "indexnow": 0}
    monkeypatch.setattr(g, "indexnow_notify", lambda urls: False)
    assert g.index_open_jobs(pause=0) == {"total": 3, "indexnow": 0}


def test_country_pages_say_the_answer_on_the_page_and_in_its_data(client):
    import json

    for i in range(6):
        make_job(url=f"https://x.co/w{i}", title="Virtual Assistant", company="Wide Co", remote=True, open_to=["*"], market="global")
    for i in range(2):
        make_job(url=f"https://x.co/n{i}", title="Virtual Assistant", company="Lagos </script> Co", remote=True, open_to=["ng"], market="other")
    page = client.get("/remote-jobs-in/nigeria/virtual-assistant").text
    line = re.search(r'<p class="lh-lead">(.*?)</p>', page)[1]
    assert line.startswith("HiringSonar lists 8 open remote virtual assistant jobs for people in Nigeria as of ")
    assert "2 name Nigeria or its region, and 6 are open worldwide." in line and "Hiring now: Wide Co and Lagos" in line
    graph = {x["@type"]: x for x in json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', page, re.S)[1])["@graph"]}
    assert [x["name"] for x in graph["BreadcrumbList"]["itemListElement"]] == ["Jobs", "Remote jobs", "Nigeria", "Virtual assistant"]
    asked = [q["name"] for q in graph["FAQPage"]["mainEntity"]]
    assert "Can I apply to these jobs from Nigeria?" in asked and all(f"<h3>{q}</h3>" in page for q in asked)
    assert 'class="lh-lead"' not in client.get("/remote-jobs-in/nigeria/virtual-assistant?posted=24h").text
    assert client.get("/remote-jobs-in/kenya/translator").status_code == 200  # nothing open: no line, no questions, no error


def test_the_homepage_leads_to_every_country_page(client):
    from sonar.web import routes_discover

    for i in range(20):
        make_job(url=f"https://x.co/r{i}", title="Virtual Assistant", company=f"Co {i}", remote=True, open_to=["*"], market="global")
        make_job(url=f"https://x.co/i{i}", title="Backend Developer", company=f"In {i}", role_category="software")
    routes_discover.clear_cache()
    page = client.get("/").text
    links = set(re.findall(r'href="([^"]+)"', page[page.index('id="dir-title"'):page.index("<footer")]))
    assert {f"/remote-jobs-in/{p}" for p in routes_discover.eligibility.COUNTRIES} <= links
    assert {"/remote-jobs-in/worldwide", "/remote-jobs-in/nigeria/virtual-assistant", "/india-jobs/software", "/jobs-in/bengaluru"} <= links
    lists = client.get("/sitemap-lists.xml").text
    assert all(f"{u}</loc><lastmod>" in lists for u in ("/remote-jobs-in/nigeria", "/india-jobs/software"))
    assert client.get("/robots.txt").text.index("/sitemap-lists.xml") < client.get("/robots.txt").text.index("/sitemap.xml")
