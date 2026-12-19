"""Hacker News "Who is hiring" comments get saved again, and Bluesky hiring posts come in."""

import json
import time
from datetime import datetime, timedelta, timezone

import httpx

from sonar.ingest import _build_job
from sonar.services import contact
from sonar.settings import get_settings
from sonar.sources import bluesky


def _hn_comment(cid=46000001, text=None):
    return {"id": cid, "by": "jdoe", "time": int(time.time()) - 86400 * 10, "type": "comment",
            "text": text or ("Acme Robotics | Senior Backend Engineer | Remote (US) | $150k-$180k<p>"
                             "We build warehouse robots. Python, Go, Postgres. Email jobs@acmerobotics.com")}


def _hn_raw(c):
    from scrapers.hn_scraper import parse_hn_comment

    p = parse_hn_comment(c)
    return {"raw_text": p["raw_text"], "post_url": p["post_url"], "poster_name": p["poster_name"],
            "poster_headline": p["poster_title"], "poster_url": p["poster_url"], "source": "hn",
            "posted_at": p["posted_at"], "parsed": p}


def test_hn_who_is_hiring_comment_is_saved_as_a_job():
    job = _build_job(_hn_raw(_hn_comment()), 2.0)
    assert job is not None, "the 'we're hiring' keyword filter must not drop HN thread comments"
    assert job["source"] == "hn" and job["is_hidden"] and job["direct_email"] == "jobs@acmerobotics.com"
    assert "Backend Engineer" in job["title"]


def test_hn_reads_every_new_comment_not_just_the_first_80(monkeypatch):
    from scrapers import hn_scraper
    from sonar.sources import scrape

    kids = list(range(47000000, 47000250))
    monkeypatch.setattr(hn_scraper, "get_latest_who_is_hiring_thread", lambda: {"kids": kids})
    monkeypatch.setattr(hn_scraper, "fetch_single_comment", lambda cid: _hn_comment(cid))
    monkeypatch.setattr(scrape, "job_exists", lambda url: url.endswith("=47000000"))
    posts = scrape.hn_posts()
    assert len(posts) == 249 and all(p["source"] == "hn" for p in posts)


# ---------------------------------------------------------------- Bluesky

def _post(rkey="3kabc", text="We're hiring a backend engineer! Remote. Apply: acme.co/jo...", reply=False):
    record = {"text": text, "createdAt": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()}
    link = "acme.co/jo..."
    if link in text:
        start = len(text.encode()[:text.encode().index(link.encode())])
        record["facets"] = [{"index": {"byteStart": start, "byteEnd": start + len(link.encode())},
                             "features": [{"$type": "app.bsky.richtext.facet#link", "uri": "https://acme.co/jobs/42"}]}]
    if reply:
        record["reply"] = {"root": {}, "parent": {}}
    return {"uri": f"at://did:plc:abc/app.bsky.feed.post/{rkey}", "indexedAt": record["createdAt"],
            "author": {"handle": "maya.acme.co", "displayName": "Maya Chen"}, "record": record}


def test_bluesky_post_becomes_a_raw_post():
    raw = bluesky.to_raw(_post())
    assert raw["post_url"] == "https://bsky.app/profile/maya.acme.co/post/3kabc"
    assert raw["source"] == "bluesky" and raw["poster_name"] == "Maya Chen"
    assert "https://acme.co/jobs/42" in raw["raw_text"]  # the shortened link is put back in full
    assert bluesky.to_raw(_post(reply=True)) is None


def test_bluesky_is_off_without_an_app_password(monkeypatch):
    get_settings.cache_clear()
    calls = []
    monkeypatch.setattr(bluesky.httpx, "Client", lambda *a, **k: calls.append(1))
    assert bluesky.bluesky_posts() == [] and calls == []


def test_bluesky_signs_in_once_and_searches(monkeypatch):
    monkeypatch.setenv("BSKY_HANDLE", "hiringsonar.bsky.social")
    monkeypatch.setenv("BSKY_APP_PASSWORD", "abcd-efgh-ijkl-mnop")
    get_settings.cache_clear()
    bluesky._session.clear()
    seen = {"login": 0, "search": []}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("createSession"):
            seen["login"] += 1
            assert json.loads(req.content)["identifier"] == "hiringsonar.bsky.social"
            return httpx.Response(200, json={"accessJwt": "jwt1", "refreshJwt": "r1"})
        assert req.headers["Authorization"] == "Bearer jwt1"
        seen["search"].append(dict(req.url.params))
        return httpx.Response(200, json={"posts": [_post("3k1"), _post("3k2"), _post("3k3", reply=True)]})

    real = httpx.Client
    monkeypatch.setattr(bluesky.httpx, "Client", lambda *a, **k: real(transport=httpx.MockTransport(handler)))
    try:
        posts = bluesky.bluesky_posts()
        assert seen["login"] == 1 and len(seen["search"]) == len(bluesky.QUERIES)
        assert seen["search"][0]["sort"] == "latest" and seen["search"][0]["lang"] == "en"
        assert sorted(p["post_url"].rsplit("/", 1)[-1] for p in posts) == ["3k1", "3k2"]  # deduped, no replies
        bluesky.bluesky_posts()
        assert seen["login"] == 1  # the session is reused
    finally:
        get_settings.cache_clear()
        bluesky._session.clear()


def test_bluesky_post_is_a_hidden_job_behind_the_paywall():
    raw = bluesky.to_raw(_post(text="We're hiring a Backend Engineer at Acme, remote US. Email maya@acme.co"))
    raw["posted_at"] = raw["posted_at"].isoformat()
    job = _build_job(raw, 2.0)
    assert job is not None and job["source"] == "bluesky" and job["is_hidden"]

    class J:  # what the page sees for a signed-out visitor
        pass

    j = J()
    j.__dict__.update(job)
    assert contact.view(j, None).direct_email == "" and contact.view(j, None).poster_name == ""


def test_bluesky_rate_limit_stops_remaining_queries(monkeypatch):
    monkeypatch.setenv("BSKY_HANDLE", "hiringsonar.bsky.social")
    monkeypatch.setenv("BSKY_APP_PASSWORD", "abcd-efgh-ijkl-mnop")
    get_settings.cache_clear()
    bluesky._session.clear()
    searches = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("createSession"):
            return httpx.Response(200, json={"accessJwt": "jwt1", "refreshJwt": "r1"})
        searches.append(req.url.params["q"])
        return httpx.Response(429, text="rate limited")

    real = httpx.Client
    monkeypatch.setattr(bluesky.httpx, "Client", lambda *a, **k: real(transport=httpx.MockTransport(handler)))
    try:
        assert bluesky.bluesky_posts() == []
        assert len(searches) == 1  # stopped after the first 429 instead of firing all queries
    finally:
        get_settings.cache_clear()
        bluesky._session.clear()


def test_contact_redact_hides_dotted_bluesky_handles_and_bsky_links():
    out = contact.redact("DM @maya.bsky.social or check bsky.app/profile/maya.acme.co for details.")
    assert "maya.bsky.social" not in out and "bsky.app" not in out
    assert contact.HANDLE_HIDDEN in out and contact.LINK_HIDDEN in out


# ---------------------------------------------------------------- joke posts and the country of unplaced posts

def test_joke_and_parody_posts_are_skipped():
    starfleet = _post(text="Starfleet is hiring a Junior Interaction Prototyper for Starfleet Medical at "
                           "Tranquility Base. Apply now!")
    assert bluesky.to_raw(starfleet) is None
    parody = _post(text="We're hiring a backend engineer, remote.")
    parody["author"]["description"] = "Parody account. Not affiliated with anyone."
    assert bluesky.to_raw(parody) is None
    labelled = _post(text="We're hiring a backend engineer, remote.")
    labelled["author"]["labels"] = [{"val": "satire"}]
    assert bluesky.to_raw(labelled) is None
    # A job-feed bot reposting real openings stays.
    feed = _post(text="ClickHouse is hiring a Solutions Architect. Remote, US.")
    feed["author"]["description"] = "Bot posting remote tech jobs every hour."
    assert bluesky.to_raw(feed) is not None


def test_bluesky_and_hn_posts_without_a_place_are_not_india():
    from sonar.ingest import _unplaced_market

    assert _unplaced_market("bluesky", "We're hiring a designer. Apply by email.", False, "india") == "other"
    assert _unplaced_market("bluesky", "We're hiring, fully remote, anywhere.", True, "india") == "global"
    assert _unplaced_market("bluesky", "Hiring in Austin, TX for our platform team.", False, "india") == "us"
    assert _unplaced_market("hn", "Engineer, Bengaluru office.", False, "india") == "india"
    assert _unplaced_market("bluesky", "Join us in Berlin.", False, "india") == "europe"
    # LinkedIn and X keep their old default.
    assert _unplaced_market("linkedin", "We're hiring a designer.", False, "india") == "india"


def test_unplaced_bluesky_job_gets_the_right_market():
    raw = bluesky.to_raw(_post(text="We're hiring a Backend Engineer at Acme. Email maya@acme.co"))
    raw["posted_at"] = raw["posted_at"].isoformat()
    job = _build_job(raw, 2.0)
    assert job is not None and job["market"] != "india"
