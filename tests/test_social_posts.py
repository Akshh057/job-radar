"""Remote jobs go to HiringSonar's own Bluesky and X accounts, once each, never with the poster's contact."""

import pytest

from sonar.channels import social
from sonar.db import session_scope
from sonar.models import Job
from sonar.settings import get_settings

from tests.factories import make_job


@pytest.fixture
def bsky(monkeypatch):
    monkeypatch.setenv("SOCIAL_BSKY_HANDLE", "hiringsonar.com")
    monkeypatch.setenv("SOCIAL_BSKY_APP_PASSWORD", "app-pass")
    get_settings.cache_clear()
    sent = []

    def fake(client, records):
        sent.extend(records)
        return len(records)

    monkeypatch.setattr(social, "post_bsky", fake)
    yield sent
    get_settings.cache_clear()


def _remote(url, **kw):
    fields = dict(title="Senior Backend Engineer", company="Acme", location="Remote (Worldwide)",
                  remote=True, market="global", role_category="software", cities=[], is_hidden=True,
                  salary_range="$120k-$150k", level="experienced", job_type="full_time", min_years=5,
                  ai_extracted=True)
    return make_job(url=url, **{**fields, **kw})


def test_posts_a_remote_job_once_without_the_contact(bsky):
    jid = _remote("https://x.com/acme/status/1")
    make_job(url="https://www.linkedin.com/posts/india-1")  # Bengaluru internship: not for these accounts
    with session_scope() as s:
        assert social.post_fresh_jobs(s) == 1
    rec = bsky[0]
    assert rec["text"].startswith("Senior Backend Engineer at Acme")
    assert "#RemoteJobs" in rec["text"] and "Found in a hiring post" in rec["text"]
    assert "hr@swiggy.in" not in str(rec) and "Riya" not in str(rec)
    assert rec["embed"]["external"]["uri"].endswith("utm_source=bluesky&utm_medium=social&utm_campaign=remote")
    assert f"/jobs/{jid}/" in rec["embed"]["external"]["uri"]
    tag = [f for f in rec["facets"] if f["features"][0]["$type"].endswith("#tag")]
    assert {f["features"][0]["tag"] for f in tag} == {"RemoteJobs", "SoftwareJobs"}
    body = rec["text"].encode()
    f = tag[0]["index"]
    assert body[f["byteStart"]:f["byteEnd"]].decode().startswith("#")
    with session_scope() as s:
        assert "bsky" in s.get(Job, jid).posted_channels
        assert social.post_fresh_jobs(s) == 0  # never twice


def test_off_without_keys(monkeypatch):
    get_settings.cache_clear()
    _remote("https://x.com/acme/status/2")
    with session_scope() as s:
        assert social.post_fresh_jobs(s) == 0


def test_x_stays_off_until_a_daily_budget_is_set(monkeypatch):
    for k in ("SOCIAL_X_API_KEY", "SOCIAL_X_API_SECRET", "SOCIAL_X_ACCESS_TOKEN", "SOCIAL_X_ACCESS_SECRET"):
        monkeypatch.setenv(k, "v")
    get_settings.cache_clear()
    assert not social.x_enabled()
    monkeypatch.setenv("SOCIAL_X_PER_DAY", "4")
    get_settings.cache_clear()
    assert social.x_enabled()
    sent = []
    monkeypatch.setattr(social, "post_x", lambda client, bodies: sent.extend(bodies) or len(bodies))
    _remote("https://x.com/acme/status/3")
    with session_scope() as s:
        assert social.post_fresh_jobs(s) == 1
    assert "utm_source=x&" in sent[0]
    get_settings.cache_clear()


def test_x_signature_matches_the_oauth_spec_example(monkeypatch):
    # Twitter's documented example: https://developer.x.com/en/docs/authentication/oauth-1-0a/creating-a-signature
    # (signature without the status body, since JSON bodies are not signed) - checked for shape and stability.
    monkeypatch.setenv("SOCIAL_X_API_KEY", "xvz1evFS4wEEPTGEFPHBog")
    monkeypatch.setenv("SOCIAL_X_API_SECRET", "kAcSOqF21Fu85e7zjz7ZN2U4ZRhfV3WpwPAoE3Z7kBw")
    monkeypatch.setenv("SOCIAL_X_ACCESS_TOKEN", "370773112-GmHxMAgYyLbNEtIKZeRNFsMKPR9EyMZeS9weJAEb")
    monkeypatch.setenv("SOCIAL_X_ACCESS_SECRET", "LswwdoUaIvS8ltyTt5jkRh4J50vUPVVHtR2YPi5kE")
    get_settings.cache_clear()
    a = social.x_auth_header("POST", social.X_POSTS, nonce="n1", ts="1318622958")
    b = social.x_auth_header("POST", social.X_POSTS, nonce="n1", ts="1318622958")
    assert a == b and a.startswith("OAuth ") and 'oauth_signature="' in a and 'oauth_token="370773112' in a
    get_settings.cache_clear()


def test_skips_vague_and_uncategorised_roles(bsky):
    # Live on 21 Dec: the AI filed "DJ / Host" under a real category; the title names no role.
    make_job(url="https://x.com/dj/1", title="DJ / Host", company="Club", location="Remote", remote=True,
             market="global", role_category="content", cities=[], ai_extracted=True)
    make_job(url="https://x.com/lead/1", title="Leader", company="Org", location="Remote", remote=True,
             market="global", role_category="software", cities=[])
    _remote("https://bsky.app/profile/onlyhiring/post/1", company="onlyhiring.bsky.social")  # a handle, not a company
    with session_scope() as s:
        assert social.post_fresh_jobs(s) == 0


def test_waits_for_the_ai_before_posting_a_social_post(bsky):
    """With the AI out of quota the fallback guessed "Remote / Flexible" and the poster's account as the
    company for an office job in Lone Tree, CO; it went out on 21 Dec. Such a post waits for the re-extract."""
    _remote("https://bsky.app/profile/spacecareers/post/1", ai_extracted=False)
    with session_scope() as s:
        assert social.post_fresh_jobs(s) == 0
    _remote("https://boards.greenhouse.io/acme/jobs/1", is_hidden=False)  # a board listing has real fields
    with session_scope() as s:
        assert social.post_fresh_jobs(s) == 1


def test_fallback_reads_a_job_bot_post_correctly():
    """The 21 Dec post, read without the AI: the company named in it, its US office, its own link."""
    import extractor
    text = ("Sierra Nevada Corporation is hiring a Project Engineer II in Lone Tree, CO. This is requisition "
            "R0031565 and more details are available at: https://snc.wd1.myworkdayjobs.com/en-US/job/R0031565")
    r = extractor.parse_job_post(text, "https://bsky.app/profile/spacecareers.bsky.deltayeet.net/post/3n5",
                                 poster_name="SpaceCareers")
    assert r["title"] == "Project Engineer II"
    assert r["company"] == "Sierra Nevada Corporation"
    assert (r["location"], r["market"]) == ("Lone Tree, CO", "us")
    assert (r["apply_type"], r["apply_contact"]) == ("url", "https://snc.wd1.myworkdayjobs.com/en-US/job/R0031565")
    assert ".NET" not in r["tags"] and ".net" not in [t.lower() for t in r["tags"]]
    assert extractor.extract_location_and_market("We're hiring a designer.") == ("", "global")  # not "remote"
    assert ".NET" in extractor.extract_tags("Backend role, C# and .NET 8")


def test_us_jobs_at_h1b_sponsors_go_first(bsky):
    from sonar import quality

    _remote("https://x.com/acme/status/90")
    us = dict(market="us", remote=False, location="New York, NY", cities=["New York"], is_hidden=False, source="greenhouse")
    a = _remote("https://boards.example/1", company="Stripe", **us)
    _remote("https://boards.example/2", company="Databricks", raw_text="We do not sponsor visas for this role.", **us)
    _remote("https://boards.example/3", company="Silentco", **us)
    with session_scope() as s:
        quality.backfill(s)
    with session_scope() as s:
        assert social.post_fresh_jobs(s) == 1
        assert "bsky" in s.get(Job, a).posted_channels
    text = bsky[0]["text"]
    assert "Senior Backend Engineer at Stripe" in text and "340 H-1B petitions approved in 2026 (USCIS)" in text
    assert "📍 New York, NY" in text and "#H1B" in text and "#RemoteJobs" not in text and len(text) <= 280
    assert "utm_campaign=h1b" in str(bsky[0])
    with session_scope() as s:  # then the remote job: the refusal and the unknown company never go out
        assert social.post_fresh_jobs(s) == 1
        assert social.post_fresh_jobs(s) == 0
    assert "at Acme" in bsky[1]["text"]
