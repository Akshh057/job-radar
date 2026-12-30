"""Landing pages that answer one exact question, and the links that let crawlers reach them."""

from tests.factories import make_job
from tests.test_web import client  # noqa: F401  (fixture)

from sonar.web.routes_public import month_year


_seq = iter(range(10**6))


def _jobs(n, **kw):
    """n jobs; the first is at Zeta, the rest at the given company (default Acme)."""
    base = dict(title="Backend Engineer", role_category="software", job_type="full_time", level="experienced",
                cities=["Bengaluru"], location="Bengaluru", market="india", direct_email="")
    base.update(kw)
    company = base.pop("company", "Acme")
    for i in range(n):
        make_job(url=f"https://example.com/job-{next(_seq)}", company=company if i else "Zeta", **base)


def test_city_role_page_answers_with_a_count_and_the_month(client):
    _jobs(4)
    r = client.get("/jobs-in/bengaluru/software")
    assert r.status_code == 200
    assert f"<title>4 Software jobs in Bengaluru ({month_year()})" in r.text
    assert '<span class="h1-count">4</span> Software jobs in Bengaluru' in r.text
    assert "HiringSonar lists 4 open software jobs in Bengaluru as of " in r.text
    assert "Hiring now: Acme and Zeta." in r.text
    assert 'name="robots"' not in r.text
    assert '/jobs-in/bengaluru/software">' in r.text  # canonical


def test_thin_pages_load_but_are_not_indexed_or_linked(client):
    _jobs(1, cities=["Pune"], location="Pune", role_category="data")
    r = client.get("/jobs-in/pune/data")
    assert r.status_code == 200 and '<meta name="robots" content="noindex,follow">' in r.text
    assert "/jobs-in/pune/data" not in client.get("/browse").text
    assert "/jobs-in/pune/data" not in client.get("/sitemap.xml").text


def test_jobs_page_links_to_landing_pages(client):
    _jobs(3)
    r = client.get("/jobs?market=india")
    assert 'href="/india-jobs/software"' in r.text and 'href="/jobs-in/bengaluru"' in r.text


def test_remote_pages_by_where_people_can_apply_from(client):
    _jobs(3, remote=True, market="india", cities=[], location="Remote", open_to=["in"])
    _jobs(3, remote=True, market="us", cities=[], location="Remote", company="Initech", open_to=["us"])
    r = client.get("/remote-jobs/software/india")
    assert r.status_code == 200
    assert "Remote software jobs open to people in India" in r.text
    assert "HiringSonar lists 3 remote software jobs open to people in India" in r.text
    assert "HiringSonar lists 6 open remote software jobs as of" in client.get("/remote-jobs/software").text
    # Sibling pages link each other.
    assert 'href="/remote-jobs/software/us"' in r.text


def test_country_pages_and_hub_and_sitemap(client):
    _jobs(3)
    _jobs(3, market="us", cities=["New York"], location="New York", company="Initech")
    assert client.get("/india-jobs").status_code == 200
    assert "Software jobs in the US" in client.get("/us-jobs/software").text
    hub = client.get("/browse").text
    for path in ("/india-jobs", "/india-jobs/software", "/us-jobs/software", "/jobs-in/bengaluru",
                 "/jobs-in/new-york/software"):
        assert f'href="{path}"' in hub, path
    sitemap = client.get("/sitemap.xml").text
    assert "/india-jobs/software</loc>" in sitemap and "/jobs-in/new-york/software</loc>" in sitemap


def test_unknown_roles_cities_and_markets_are_404(client):
    for path in ("/india-jobs/astronaut", "/jobs-in/atlantis", "/jobs-in/bengaluru/astronaut",
                 "/remote-jobs/software/mars", "/remote-jobs/other"):
        assert client.get(path).status_code == 404, path


def test_job_page_links_to_its_landing_pages(client):
    _jobs(3)
    jid = make_job(url="https://example.com/one-more", title="Backend Engineer", company="Acme",
                   role_category="software", market="india", cities=["Bengaluru"], location="Bengaluru")
    r = client.get(f"/jobs/{jid}")
    assert 'href="/jobs-in/bengaluru/software"' in r.text and 'href="/india-jobs/software"' in r.text


def test_job_meta_description_never_cuts_a_word(client):
    jid = make_job(url="https://example.com/long", summary="word " * 60)
    r = client.get(f"/jobs/{jid}")
    import re

    desc = re.search(r'<meta name="description" content="([^"]*)"', r.text).group(1)
    assert len(desc) <= 156 and desc.endswith("word…")
