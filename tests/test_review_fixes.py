"""Fixes from the PR #1 review: load on the database, the page cache, and a few page bugs."""
import os
import time

from fastapi.testclient import TestClient

from sonar.db import session_scope
from sonar.jd import requirements
from sonar.models import Job
from tests.factories import make_job
from tests.test_web import client  # noqa: F401  (fixture)

_seq = iter(range(10**6))


def _job(**kw):
    base = dict(title="Backend Engineer", role_category="software", job_type="full_time", level="experienced",
                cities=["Bengaluru"], location="Bengaluru", market="india", direct_email="", company="Acme")
    base.update(kw)
    return make_job(url=f"https://example.com/r-{next(_seq)}", **base)


def test_landing_counts_are_built_once_then_rebuilt_in_the_background(monkeypatch):
    from sonar.web import routes_discover as d

    d.clear_cache()
    calls = []
    real = d._build
    monkeypatch.setattr(d, "_build", lambda s: calls.append(1) or real(s))
    with session_scope() as s:
        first = d.counts(s)
        assert d.counts(s) is first and len(calls) == 1  # kept, no new query
        d._CACHE["at"] = time.monotonic() - d.TTL - 1  # now stale
        assert d.counts(s) is first  # the old counts are served at once...
    for _ in range(50):  # ...while one background thread rebuilds them
        if not d._CACHE["busy"]:
            break
        time.sleep(0.05)
    assert len(calls) == 2 and d._CACHE["data"] is not first


def test_remote_pages_for_a_market_include_worldwide_remote_jobs(client):
    for _ in range(2):
        _job(remote=True, market="india", open_to=["in"])
    for _ in range(2):
        _job(remote=True, market="global", cities=[], location="Remote, worldwide", open_to=["*"])
    _job(remote=True, market="us", cities=[], location="Remote, US", open_to=["us"])
    r = client.get("/remote-jobs/software/india")
    assert '<span class="h1-count">4</span>' in r.text
    assert "there are 4 remote software jobs open to people in India" in r.text


def test_city_page_count_matches_its_link_count(client):
    for _ in range(3):
        _job()
    _job(cities=[], location="Near Bengaluru airport")  # only the free text says Bengaluru
    r = client.get("/jobs-in/bengaluru")
    assert '<span class="h1-count">3</span>' in r.text
    assert "/jobs-in/bengaluru" in client.get("/browse").text


def test_us_and_europe_hubs_are_landing_pages(client):
    for _ in range(3):
        _job(market="us", cities=["New York"], location="New York")
    r = client.get("/us-jobs")
    assert r.status_code == 200
    assert "there are 3 jobs in the US from the last 30 days" in r.text
    assert "posted today (" not in r.text
    site = client.get("/sitemap.xml").text
    assert site.count("/us-jobs</loc>") == 1 and site.count("/europe-jobs</loc>") == 1


def test_date_filter_drops_the_h1_count_and_is_kept_by_the_form(client):
    for _ in range(3):
        _job()
    r = client.get("/jobs-in/bengaluru?posted=24h")
    assert 'class="h1-count"' not in r.text
    assert '<option value="24h" selected>' in r.text
    tabs = client.get("/jobs?posted=7d").text
    assert '<option value="7d" selected>' in tabs and 'name="market"' in tabs


def test_job_page_counts_a_visit_and_shows_one_pay_figure(client):
    jid = _job(salary_range="$4–$4")
    person = {"user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0 Safari/537.36"}
    html = client.get(f"/jobs/{jid}", headers=person).text
    assert '<span class="is-pay">$4</span>' in html
    client.get(f"/jobs/{jid}", headers={"user-agent": "meta-externalagent/1.1"})
    with session_scope() as s:
        assert s.get(Job, jid).views_count == 1  # the crawler's visit isn't counted


def test_similar_jobs_fill_up_from_the_wider_role(client):
    me = _job(title="SDE Intern", level="intern")
    _job(title="Other Intern", level="intern")
    _job(title="India Senior", level="experienced")
    _job(title="US Senior", market="us", cities=["New York"], location="New York")
    html = client.get(f"/jobs/{me}").text
    similar = html[html.index("Similar, this fortnight"):]
    assert similar.index("Other Intern") < similar.index("India Senior") < similar.index("US Senior")


def test_one_stored_copy_per_job_page(monkeypatch, tmp_path):
    from sonar.web import pagecache
    from sonar.web.app import create_app

    monkeypatch.setenv("PAGE_CACHE", "1")
    monkeypatch.setattr(pagecache, "DIR", str(tmp_path))
    c = TestClient(create_app())
    jid = _job()
    bot = {"user-agent": "Mozilla/5.0 (compatible; meta-externalagent/1.1)"}
    assert c.get(f"/jobs/{jid}/some-slug", headers=bot).headers["x-page-cache"] == "miss"
    assert c.get(f"/jobs/{jid}/other-slug?posted=24h", headers=bot).headers["x-page-cache"] == "hit"
    assert c.get(f"/jobs/{jid}", headers=bot).headers["x-page-cache"] == "hit"
    assert len(os.listdir(tmp_path)) == 1


def test_page_cache_clean_up_keeps_the_newest(monkeypatch, tmp_path):
    from sonar.web import pagecache

    monkeypatch.setattr(pagecache, "DIR", str(tmp_path))
    monkeypatch.setattr(pagecache, "MAX_FILES", 3)
    now = time.time()
    for i in range(5):
        p = tmp_path / f"{i}.html.gz"
        p.write_bytes(b"x")
        os.utime(p, (now - i, now - i))
    old = tmp_path / "old.html.gz"
    old.write_bytes(b"x")
    os.utime(old, (now - pagecache.STALE - 10,) * 2)
    pagecache._clean()
    assert sorted(os.listdir(tmp_path)) == ["0.html.gz", "1.html.gz", "2.html.gz"]


def test_pipe_lists_that_are_real_asks_stay():
    text = "Requirements:\n- Skills: Python | FastAPI | PostgreSQL\n- Degree: B.Tech | B.E. | MCA\n"
    assert requirements(text) == ["Skills: Python | FastAPI | PostgreSQL", "Degree: B.Tech | B.E. | MCA"]


def test_failed_first_write_does_not_start_a_clean_up(monkeypatch, tmp_path):
    from sonar.web import pagecache
    from sonar.web.app import create_app

    monkeypatch.setenv("PAGE_CACHE", "1")
    monkeypatch.setattr(pagecache, "DIR", str(tmp_path))
    monkeypatch.setattr(pagecache, "_writes", 0)

    def fail(key, html):
        raise OSError("disk full")

    started = []
    monkeypatch.setattr(pagecache, "_write", fail)
    monkeypatch.setattr(pagecache, "_clean_later", lambda: started.append(1))
    r = TestClient(create_app()).get("/jobs")
    assert r.status_code == 200 and r.headers["x-page-cache"] == "miss" and not started


def test_page_cache_folder_comes_from_settings(monkeypatch):
    from sonar.settings import get_settings
    from sonar.web import pagecache

    monkeypatch.setenv("PAGE_CACHE_DIR", "/var/cache/hiringsonar-pages")
    get_settings.cache_clear()
    try:
        assert pagecache._default_dir() == "/var/cache/hiringsonar-pages"
    finally:
        get_settings.cache_clear()
