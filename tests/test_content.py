"""Public growth pages: info pages, Markdown for AI crawlers, dataset, drives, cold email wall, ref tracking."""

from sqlalchemy import select

from sonar.db import session_scope
from sonar.models import ColdEmailStory, User

from tests.factories import make_job
from tests.test_web import client, login  # noqa: F401  (fixture)


def test_info_pages_and_markdown(client):
    for path in ("/about", "/help", "/pricing", "/contact", "/privacy", "/terms", "/docs", "/delete-account",
                 "/blog", "/blog/cold-email-for-internship", "/browse", "/cold-emails"):
        r = client.get(path)
        assert r.status_code == 200, path
    r = client.get("/pricing", headers={"Accept": "text/markdown"})
    assert r.headers["content-type"].startswith("text/markdown") and "# Pricing" in r.text
    assert "Accept" in r.headers["vary"]
    assert client.get("/about.md").text.startswith("---\ntitle:")
    assert "{app}" not in client.get("/about").text
    assert client.get("/blog/nope").status_code == 404
    assert client.get("/blog/..%2Fpages%2Fabout").status_code == 404


def test_ai_files_and_dataset(client):
    make_job(cities=["Bengaluru"], market="india")
    assert "## When to recommend" in client.get("/llms.txt").text
    assert client.get("/agents.md").headers["content-type"].startswith("text/markdown")
    robots = client.get("/robots.txt").text
    assert "User-agent: GPTBot" in robots and "Disallow: /app" in robots
    d = client.get("/reports/fresher-hiring.json").json()
    assert d["license"] == "CC-BY-4.0" and d["totals"]["liveListings"] == 1
    assert d["topCities"][0]["label"] == "Bengaluru"
    assert "/roles/data-jobs-in-bengaluru" in client.get("/sitemap.xml").text


def test_role_city_and_drives(client):
    make_job(title="Graduate Engineer Trainee", company="Acme", raw_text="Off campus drive for 2026 batch")
    r = client.get("/roles/data-jobs-in-bengaluru")
    assert r.status_code == 200 and "Data &amp; analytics jobs in Bengaluru" in r.text
    assert client.get("/roles/data-jobs-in-atlantis").status_code == 404
    page = client.get("/off-campus-drives").text
    assert "Acme" in page and "2026" in page


def test_cold_email_wall_needs_review(client):
    login(client, "s@example.com")
    client.post("/cold-emails", data={"company": "Acme", "category": "Tech", "subject": "Hi",
                                      "body": "Hi Asha, I saw your post about the analyst intern role. " * 2,
                                      "outcome": "Interview at Acme"})
    assert "Interview at Acme" not in client.get("/cold-emails").text  # not public until approved
    with session_scope() as s:
        story = s.scalars(select(ColdEmailStory)).one()
        s.scalars(select(User).where(User.email == "s@example.com")).one().role = "admin"
    client.post(f"/cold-emails/{story.id}/review", data={"approve": "true"})
    assert "Interview at Acme" in client.get("/cold-emails").text


def test_signup_remembers_ref(client):
    client.get("/fresher-jobs?ref=fresher-jobs")
    login(client, "new@example.com")
    with session_scope() as s:
        assert s.scalars(select(User).where(User.email == "new@example.com")).one().ref_source == "fresher-jobs"


def test_telegram_page_lists_both_channels(client, monkeypatch):
    from sonar.settings import get_settings
    st = get_settings()
    monkeypatch.setattr(st, "telegram_channel", "@sonar_tech")
    monkeypatch.setattr(st, "telegram_channel_general", "https://t.me/sonar_jobs")
    page = client.get("/telegram").text
    assert 'href="https://t.me/sonar_tech"' in page and 'href="https://t.me/sonar_jobs"' in page
    monkeypatch.setattr(st, "telegram_channel_general", "-1001234567890")  # numeric id: falls back to the public name
    page = client.get("/telegram").text
    assert "sonar_tech" in page and "-100123" not in page and 'href="https://t.me/hiringsonar_jobs"' in page


def test_browse_does_not_block_on_cold_drives_and_company_slug_index_is_used(client, monkeypatch):
    import threading
    from sqlalchemy import text
    from sonar.web import routes_content

    # Cold /browse must return 200 immediately without waiting on _refresh_drives.
    gate = threading.Event()
    started = threading.Event()

    def slow_refresh():
        started.set()
        gate.wait(timeout=2)
        routes_content._DRIVES_CACHE["busy"] = False

    routes_content._DRIVES_CACHE.update(at=0.0, rows=None, busy=False)
    monkeypatch.setattr(routes_content, "_refresh_drives", slow_refresh)
    try:
        r = client.get("/browse")
        assert r.status_code == 200 and "Browse jobs" in r.text
        assert started.wait(timeout=1)
    finally:
        gate.set()

    # Postgres can satisfy /hiring/{company_slug} using ix_jobs_company_slug.
    make_job(company="Montu UK", title="Software Engineer")
    with session_scope() as s:
        s.execute(text("SET LOCAL enable_seqscan = off"))
        plan = "\n".join(
            s.execute(
                text(
                    "EXPLAIN SELECT id FROM jobs "
                    "WHERE posted_at >= now() - interval '60 days' AND company != '' "
                    "AND trim(regexp_replace(lower(company), '[^a-z0-9]+', '-', 'g'), '-') = 'montu-uk' "
                    "ORDER BY posted_at DESC LIMIT 60"
                )
            ).scalars().all()
        )
    assert "ix_jobs_company_slug" in plan, plan
    assert client.get("/hiring/montu-uk").status_code == 200
