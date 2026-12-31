"""X posts without the paid API: Google News finds them, X's public embed endpoint reads them."""

from datetime import datetime, timedelta, timezone

from scrapers import x_scraper
from sonar.sources import queries


def test_status_url_cleans_and_rejects_non_posts():
    assert x_scraper.status_url("https://x.com/Acme_Jobs/status/2129654341833273706/photo/1") == (
        "https://x.com/Acme_Jobs/status/2129654341833273706", "Acme_Jobs", "2129654341833273706")
    assert x_scraper.status_url("https://twitter.com/acme/status/2129654341833273706?s=20")[0] == \
        "https://x.com/acme/status/2129654341833273706"
    assert x_scraper.status_url("https://x.com/acme") is None
    assert x_scraper.status_url("https://x.com/acme/reposts") is None
    assert x_scraper.status_url("https://x.com/i/status/2129654341833273706") is None


def test_post_time_reads_the_id():
    # X says this post was created at 2026-12-06T19:08:56Z
    assert x_scraper.post_time("2129654341833273706").replace(microsecond=0) == \
        datetime(2026, 12, 6, 19, 8, 56, tzinfo=timezone.utc)


def test_text_expands_links_and_marks_cut_posts():
    data = {"text": "Hiring a writer. Apply https://t.co/abc https://t.co/pic",
            "entities": {"urls": [{"url": "https://t.co/abc", "expanded_url": "https://acme.in/jobs"}],
                         "media": [{"url": "https://t.co/pic"}]}}
    assert x_scraper._text(data) == "Hiring a writer. Apply https://acme.in/jobs"
    assert x_scraper._text({"text": "HIRING a long post", "note_tweet": {"id": "x"}}).endswith("…")
    assert x_scraper._text({"text": "Premiere Pro &amp; InShot"}) == "Premiere Pro & InShot"


def test_posts_for_places_we_dont_serve_are_dropped():
    assert x_scraper.out_of_market("Admin Officer ₦180k, Lagos-based. Send CV to hr@detico.ng")
    assert x_scraper.out_of_market("#Lokermalang Kolektibles is hiring! Send your CV")
    assert not x_scraper.out_of_market("IOCOD is hiring a Growth Marketing Intern at Govt. Cyberpark, Kozhikode")
    assert not x_scraper.out_of_market("Hiring a backend engineer, remote (India or Europe)")


def test_discover_keeps_fresh_unseen_posts(monkeypatch):
    now = datetime.now(timezone.utc)
    fresh_id = str(((int(now.timestamp() * 1000) - x_scraper.TWITTER_EPOCH_MS) << 22) + 1)
    old_id = "1666000000000000000"  # 2023
    links = {"g1": f"https://x.com/acme/status/{fresh_id}", "g2": f"https://x.com/old/status/{old_id}",
             "g3": "https://x.com/acme", "g4": f"https://x.com/seen/status/{fresh_id}9"}
    monkeypatch.setattr(x_scraper, "fetch_rss_feed_items",
                        lambda q, max_items: [{"rss_link": k} for k in links])
    monkeypatch.setattr(x_scraper, "decode_gnews", links.get)
    fetched = []

    def fake_fetch(tid, session=None):
        fetched.append(tid)
        return {"text": "We're hiring a backend intern in Pune. Send your CV to jobs@acme.in",
                "created_at": (now - timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
                "user": {"name": "Acme", "screen_name": "acme"}}

    monkeypatch.setattr(x_scraper, "fetch_post", fake_fetch)
    monkeypatch.setattr(x_scraper.time, "sleep", lambda s: None)
    posts = x_scraper.discover_x_posts(["q1", "q2"], is_job_seen_fn=lambda u: "/seen/" in u)
    assert fetched == [fresh_id]  # the old post and the seen one are never fetched; q2 repeats q1
    assert len(posts) == 1
    p = posts[0]
    assert p["source"] == "x" and p["post_url"] == f"https://x.com/acme/status/{fresh_id}"
    assert p["poster_name"] == "Acme" and "jobs@acme.in" in p["raw_text"]


def test_x_is_on_without_a_token(monkeypatch):
    from sonar import scheduler
    from sonar.settings import get_settings

    monkeypatch.setattr(get_settings(), "x_bearer_token", "")
    assert ("scrape_x", 6 * 3600, True) in scheduler.schedule()


def test_queries_are_short_enough_for_the_time_window():
    """Google News ignores when: once several quoted phrases are ORed: one phrase per query."""
    for q in queries.x_queries() + queries.email_queries("site:linkedin.com/posts", "1d"):
        assert "when:" in q
        assert q.count('" OR "') == 0 or q.count('"') <= 8, q
    assert all(q.startswith("site:x.com") for q in queries.x_queries())


def test_x_post_is_saved_without_the_ai(monkeypatch):
    """The AI is often out of free quota: an X post still becomes a job (read again later)."""
    from datetime import datetime, timezone

    from sonar import ai
    from sonar.ingest import build_job

    monkeypatch.setattr(ai, "extract_job", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("429")))
    job = build_job({
        "raw_text": "We're hiring a Backend Developer Intern (Python, Django) in Pune. "
                    "Freshers welcome. Send your CV to jobs@acmelabs.in",
        "post_url": "https://x.com/acmelabs/status/2129654341833273706", "poster_name": "Acme Labs",
        "poster_headline": "@acmelabs on X", "source": "x", "posted_at": datetime.now(timezone.utc),
    }, max_age_days=2)
    assert job is not None
    assert job["source"] == "x" and job["direct_email"] == "jobs@acmelabs.in"
