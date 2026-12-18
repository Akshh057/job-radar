from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from sonar.db import session_scope
from sonar.models import Application, ChannelLink, InterviewInvite, Profile, User
from sonar.settings import get_settings

from tests.conftest import drain
from tests.factories import make_job, make_student


def make_pdf(text: str) -> bytes:
    """Smallest valid one-page PDF with extractable text."""
    content = f"BT /F1 11 Tf 40 760 Td ({text}) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = b"%PDF-1.4\n"
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{off:010d} 00000 n \n".encode() for off in offsets)
    out += f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return out


@pytest.fixture
def client():
    from sonar.web.app import create_app

    return TestClient(create_app())


def make_opening(client, title="Growth Associate", assessment=False):
    """Brief -> AI profile (template without a key) -> confirm with known fields."""
    r = client.post("/company/openings/new", data={"brief": f"{title} intern in Bengaluru who knows SQL",
                                                   "assessment": "true" if assessment else ""},
                    follow_redirects=False)
    oid = int(r.headers["location"].split("/")[3])
    data = {"title": title, "role_category": "data", "job_type": "internship", "cities": ["Bengaluru"],
            "skills": "sql", "must_haves": "SQL\nClear writing",
            "questions": "Tell us about a project.\nWhy this role?",
            "rubric": "Evidence: concrete examples\nCommunication: clear answers",
            "task_title": "Mini analysis", "task_prompt": "Write three SQL queries.", "task_look_for": "Correct joins",
            "assessment": "true" if assessment else "", "pass_score": "60"}
    return client.post(f"/company/openings/{oid}/profile", data=data, follow_redirects=False)


def login(client, email, role="student", name="Test User"):
    r = client.post("/auth/dev", data={"email": email, "name": name, "role": role, "next": "/app"}, follow_redirects=False)
    assert r.status_code == 303


def test_public_pages_render(client):
    jid = make_job()
    for path in ["/", "/jobs", "/jobs?city=bengaluru&type=internship", "/internships/bengaluru", "/fresher-jobs",
                 "/hidden-jobs", "/off-campus-drives", "/remote-internships", "/tools/stipend-calculator",
                 "/reports/fresher-hiring", "/for-companies", "/browse", "/login", "/board", "/robots.txt", "/healthz"]:
        r = client.get(path)
        assert r.status_code == 200, path
    page = client.get(f"/jobs/{jid}/product-analyst-intern-swiggy")
    assert page.status_code == 200
    ld = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', page.text, re.S).group(1))
    assert ld["@type"] == "JobPosting" and ld["employmentType"] == "INTERN"
    assert f"/jobs/{jid}/" in client.get("/sitemap.xml").text
    assert client.get("/internships/atlantis").status_code == 404


def test_signed_in_users_skip_the_landing_page(client):
    login(client, "student@example.com")
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/app"
    client.post("/logout")
    company = TestClient(client.app)
    login(company, "hr@example.com", role="company")
    r = company.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/company"


def test_public_pages_are_kept_for_signed_out_visitors(monkeypatch, tmp_path):
    from sonar.web import pagecache
    from sonar.web.app import create_app

    monkeypatch.setenv("PAGE_CACHE", "1")
    monkeypatch.setattr(pagecache, "DIR", str(tmp_path))
    c = TestClient(create_app())
    make_job()
    first = c.get("/fresher-jobs/bengaluru")
    assert first.status_code == 200 and first.headers["x-page-cache"] == "miss"
    again = c.get("/fresher-jobs/bengaluru")
    assert again.headers["x-page-cache"] == "hit" and again.text == first.text
    # Past FRESH the old copy is still served at once while a new one is built in the background.
    monkeypatch.setattr(pagecache, "FRESH", 0)
    old = c.get("/fresher-jobs/bengaluru")
    assert old.headers["x-page-cache"] == "stale" and old.text == first.text
    monkeypatch.setattr(pagecache, "FRESH", 300)
    assert c.get("/fresher-jobs/bengaluru?ref=reddit").headers["x-page-cache"] == "hit"
    # Filters are separate pages; searches and unknown cities are never kept.
    assert c.get("/fresher-jobs/bengaluru?page=2").headers["x-page-cache"] == "miss"
    assert "x-page-cache" not in c.get("/fresher-jobs/bengaluru?q=analyst").headers
    assert "x-page-cache" not in c.get("/internships/atlantis").headers
    # Signed-in visitors always get their own page.
    login(c, "student@example.com")
    assert "x-page-cache" not in c.get("/fresher-jobs/bengaluru").headers


def test_db_pool_defaults_fit_small_postgres():
    from sonar.settings import Settings

    st = Settings(_env_file=None)
    assert st.db_pool_size + st.db_max_overflow <= 10
    assert st.db_pool_timeout > 0 and st.db_pool_recycle > 0
    assert st.db_statement_timeout_ms == 0 and st.db_idle_in_tx_timeout_ms == 0
    assert st.api_limit_concurrency >= 20


def test_job_detail_pages_are_cached_by_job_id_and_drop_on_invalidation(monkeypatch, tmp_path):
    from sonar.web import pagecache
    from sonar.web.app import create_app

    monkeypatch.setenv("PAGE_CACHE", "1")
    monkeypatch.setattr(pagecache, "DIR", str(tmp_path))
    pagecache.clear()
    c = TestClient(create_app())
    jid = make_job(title="Backend Engineer", company="Acme")
    bot = {"user-agent": "Mozilla/5.0 (compatible; OAI-SearchBot/1.0; +https://openai.com/searchbot)"}

    first = c.get(f"/jobs/{jid}/backend-engineer-acme", headers=bot)
    assert first.status_code == 200 and first.headers["x-page-cache"] == "miss"
    assert f'/jobs/{jid}/backend-engineer-acme' in first.text

    # Canonical key shares cache across bare id, any slug, and utm_* / ref query params.
    for url in (
        f"/jobs/{jid}",
        f"/jobs/{jid}/different-slug",
        f"/jobs/{jid}/backend-engineer-acme?utm_source=chatgpt.com&utm_medium=referral",
    ):
        r = c.get(url, headers=bot)
        assert r.status_code == 200 and r.headers["x-page-cache"] == "hit", url
        assert r.text == first.text

    # Missing jobs stay 404 and are never cached.
    miss404 = c.get("/jobs/deadbeef12345678/nope", headers=bot)
    assert miss404.status_code == 404 and "x-page-cache" not in miss404.headers

    # Dropping a job key (e.g. on boost) forces a fresh render.
    pagecache.drop(f"/jobs/{jid}")
    after_drop = c.get(f"/jobs/{jid}/backend-engineer-acme", headers=bot)
    assert after_drop.status_code == 200 and after_drop.headers["x-page-cache"] == "miss"

    # Past JOB_FRESH, job pages rebuild synchronously without triggering background refresh.
    called = []
    monkeypatch.setattr(pagecache, "_refresh_later", lambda *a, **kw: called.append(a))
    monkeypatch.setattr(pagecache, "JOB_FRESH", 0)
    rebuilt = c.get(f"/jobs/{jid}/backend-engineer-acme", headers=bot)
    assert rebuilt.status_code == 200 and rebuilt.headers["x-page-cache"] == "miss"
    assert not called

    # Signed-in users bypass job cache even with a bot UA.
    monkeypatch.setattr(pagecache, "JOB_FRESH", 1800)
    login(c, "student@example.com")
    assert "x-page-cache" not in c.get(f"/jobs/{jid}/backend-engineer-acme", headers=bot).headers


def test_pagecache_prunes_oldest_files_above_max_files(monkeypatch, tmp_path):
    import os
    from sonar.web import pagecache

    monkeypatch.setattr(pagecache, "DIR", str(tmp_path))
    monkeypatch.setattr(pagecache, "MAX_FILES", 10)
    now = 1_700_000_000.0
    monkeypatch.setattr(pagecache.time, "time", lambda: now)
    for i in range(15):
        p = tmp_path / f"p{i:02d}.html.gz"
        p.write_bytes(b"x")
        os.utime(p, (now - (15 - i), now - (15 - i)))
    pagecache._clean()
    remaining = sorted(p.name for p in tmp_path.iterdir())
    assert len(remaining) == 10
    assert remaining[0] == "p05.html.gz" and remaining[-1] == "p14.html.gz"


def test_pagecache_bounds_background_refreshes(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from sonar.web import pagecache

    pagecache.clear()
    active = 0
    peak = 0

    class FakeClient:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1

    monkeypatch.setattr(pagecache.httpx, "AsyncClient", FakeClient)
    monkeypatch.setattr(pagecache, "MAX_CONCURRENT_REFRESHES", 2)
    monkeypatch.setattr(pagecache, "MAX_PENDING_REFRESHES", 5)

    async def run_burst():
        req = SimpleNamespace(scope={"server": ("127.0.0.1", 8000)}, headers={})
        for i in range(10):
            pagecache._refresh_later(req, f"/hiring/co-{i}")
        assert len(pagecache._refreshing) == 5
        await asyncio.gather(*list(pagecache._tasks))

    asyncio.run(run_burst())
    assert peak <= 2
    assert not pagecache._refreshing


def test_crawlers_are_blocked_on_auth_login_and_boost_but_allowed_on_public_pages(client):
    make_job()
    bot_headers = {"User-Agent": "Mozilla/5.0 (compatible; meta-webindexer/1.1 (+https://developers.facebook.com/docs/sharing/webmasters/crawler))"}
    for path in ("/auth/google?next=/jobs/abc", "/login?next=/jobs/abc", "/boost/abc123", "/app", "/admin"):
        r = client.get(path, headers=bot_headers, follow_redirects=False)
        assert r.status_code == 403, path
        assert "noindex" in r.headers.get("x-robots-tag", "")
    # Public pages & robots.txt remain accessible to crawlers.
    assert client.get("/robots.txt", headers=bot_headers).status_code == 200
    assert "User-agent: meta-webindexer" in client.get("/robots.txt").text
    assert client.get("/jobs", headers=bot_headers).status_code == 200
    # Real browsers still work on /login.
    browser = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/145.0.0.0 Safari/537.36"}
    assert client.get("/login", headers=browser).status_code == 200


def test_clean_loc_and_concise_reasons_deduplicate_match_pills():
    from types import SimpleNamespace
    from sonar.web.deps import clean_loc, concise_reasons

    assert clean_loc("Bengaluru, , India") == "Bengaluru, India"
    assert clean_loc(" , , ", remote=True) == "Remote"
    job = SimpleNamespace(location="Bengaluru, , India", job_type="full_time", cities=["Bengaluru"])
    reasons = [
        "software background",
        "similar work: end-to-end product engineering",
        "Bengaluru",
        "full time",
        "fits your 3+ years",
        "extra tag that should be capped",
    ]
    out = concise_reasons(reasons, job, limit=3)
    assert out == ["software background", "end-to-end product engineering", "fits your 3+ years"]


def test_job_detail_renders_compact_grid_and_prominent_apply_cta(client):
    jid = make_job(title="Senior AI Agent & Full-Stack Engineer", company="Brexy.ai", location="Remote, , India")
    r = client.get(f"/jobs/{jid}")
    assert r.status_code == 200
    assert 'class="job-page"' in r.text
    assert 'class="wrap jd-grid"' in r.text
    assert "btn-apply-hero" in r.text
    assert "Remote, India" in r.text
    assert "Remote, , India" not in r.text


def test_static_files_are_cacheable(client):
    css = client.get("/static/site.css?v=14")
    assert css.status_code == 200 and "immutable" in css.headers["cache-control"]
    icon = client.get("/static/icons/favicon-32.png")
    assert icon.headers["cache-control"] == "public, max-age=86400"


def test_ld_json_cannot_break_out_of_script(client):
    jid = make_job(summary="evil </script><script>alert(1)</script>")
    page = client.get(f"/jobs/{jid}")
    block = re.search(r'<script type="application/ld\+json">(.*?)</script>', page.text, re.S).group(1)
    assert "<script>alert" not in block


def test_v1_api_shape(client):
    make_job()
    data = client.get("/api/jobs?market=india").json()
    assert data["count"] == 1
    job = data["jobs"][0]
    for k in ("id", "title", "company", "tags", "posted_at", "cold_dm_pitch", "poster_type", "source"):
        assert k in job
    assert client.get("/api/stats").json()["total_jobs"] == 1
    assert client.post("/api/alerts/subscribe", json={"email": "a@b.co"}).status_code == 201


def test_student_onboarding_upload_and_matching(client):
    make_job()
    login(client, "aarav@example.com", name="Aarav Mehta")
    assert client.get("/app", follow_redirects=False).headers["location"] == "/app/profile"
    pdf = make_pdf("Aarav Mehta. BBA, Christ University 2026. Skills: SQL, Excel, Python. Built a sales dashboard in Power BI.")
    r = client.post("/app/onboarding", files={"resume": ("cv.pdf", pdf, "application/pdf")},
                    data={"roles": ["data"], "cities": ["Bengaluru"], "job_types": ["internship"],
                          "remote_ok": "true", "min_stipend": "0", "skills": "sql, excel", "apply_mode": "ask"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/app"
    drain()
    page = client.get("/app")
    assert "Product Analyst Intern" in page.text and "Apply for me" in page.text
    with session_scope() as s:
        p = s.scalars(select(Profile)).one()
        assert "Christ University" in p.resume_text and p.resume_path == f"db:{p.user_id}"
        from sonar import resumes
        assert resumes.read(s, p.resume_path).startswith(b"%PDF")


def test_profile_form_indian_stipend_and_skill_choices(client):
    make_job()
    login(client, "meera@example.com")
    pdf = make_pdf("Meera Iyer. B.Tech, NIT Trichy 2026. Skills: Python, SQL. Built a churn model in pandas.")
    client.post("/app/onboarding", files={"resume": ("cv.pdf", pdf, "application/pdf")},
                data={"min_stipend": "1,00,000", "skills": "python, figma"}, follow_redirects=False)
    with session_scope() as s:
        p = s.scalars(select(Profile)).one()
        assert p.min_stipend == 100000 and p.skills == ["python", "figma"]
    page = client.get("/app/onboarding").text
    assert 'value="1,00,000"' in page and "data-skills=" in page and "power bi" in page


def test_indian_digit_grouping():
    from sonar.fmt import indian_digits
    assert [indian_digits(n) for n in (999, 15000, 100000, 12345678)] == ["999", "15,000", "1,00,000", "1,23,45,678"]


def test_rejects_non_pdf(client):
    login(client, "x@example.com")
    r = client.post("/app/onboarding", files={"resume": ("cv.pdf", b"hello", "application/pdf")}, data={})
    assert "Upload a PDF" in r.text


def test_web_apply_creates_draft_and_edit(client):
    uid = make_student(email="riya@example.com")
    with session_scope() as s:  # Pro sees the poster's address on post-only jobs
        u = s.get(User, uid)
        u.plan, u.plan_until = "unlimited", datetime.now(timezone.utc) + timedelta(days=30)
    jid = make_job()
    login(client, "riya@example.com")
    r = client.post(f"/app/jobs/{jid}/apply", follow_redirects=False)
    app_url = r.headers["location"]
    page = client.get(app_url)
    assert "hr@swiggy.in" in page.text and "connect Gmail" in page.text and "Open in Gmail" in page.text
    with session_scope() as s:
        app_id = s.scalars(select(Application)).one().id
    client.post(f"/app/applications/{app_id}/edit", data={"subject": "Hi", "body": "Edited body", "action": "save"})
    with session_scope() as s:
        assert s.get(Application, app_id).body == "Edited body"


def test_cannot_touch_someone_elses_application(client):
    a = make_student(email="a@example.com", chat="1")
    make_student(email="b@example.com", chat="2")
    jid = make_job()
    with session_scope() as s:
        from sonar.services.actions import prepare_application

        app_id = prepare_application(s, a, jid).id
    login(client, "b@example.com")
    assert client.get(f"/app/applications/{app_id}").status_code == 404
    client.post(f"/app/applications/{app_id}/edit", data={"subject": "x", "body": "hacked"})
    with session_scope() as s:
        assert s.get(Application, app_id).body != "hacked"


def test_cross_site_post_blocked(client):
    login(client, "z@example.com")
    r = client.post("/app/settings/pause", data={"paused": "true"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_company_invites_student_who_books_from_chat(client, sent_telegram):
    sid = make_student(email="riya@example.com", resume_summary="Commerce student who built dashboards.")
    login(client, "hr@zepto.example", role="company", name="Zepto HR")
    assert client.get("/company", follow_redirects=False).headers["location"] == "/company/setup"
    client.post("/company/setup", data={"name": "Zepto"})
    r = make_opening(client)
    opening_url = r.headers["location"]
    page = client.get(opening_url)
    assert "Riya" in page.text and "riya@example.com" not in page.text  # privacy before booking
    oid = int(opening_url.rsplit("/", 1)[1])
    client.post(f"/company/openings/{oid}/invite", data={"student_id": sid, "slots": ["2099-01-05T11:00", "2099-01-05T16:00"]})
    drain()
    assert "Zepto picked you" in sent_telegram[-1]["text"]
    with session_scope() as s:
        inv = s.scalars(select(InterviewInvite)).one()
    assert client.get(f"/company/invites/{inv.id}/resume").status_code == 404  # not booked yet

    # Student books by tapping the second slot in Telegram.
    r = client.post("/webhooks/telegram", json={"update_id": 1, "callback_query": {
        "id": "cb1", "from": {"id": 1001, "first_name": "Riya"}, "data": f"b:{inv.id}:1",
        "message": {"chat": {"id": 1001}}}})
    assert r.status_code == 200
    drain()
    assert "Booked: Growth Associate at Zepto" in sent_telegram[-1]["text"]
    assert "riya@example.com" in client.get("/company").text  # unlocked after booking


def test_students_cannot_use_company_portal(client):
    login(client, "s@example.com")
    assert client.get("/company").status_code == 403


def test_chat_signup_link_connects_account(client, sent_telegram):
    client.post("/webhooks/telegram", json={"update_id": 2, "message": {
        "chat": {"id": 555}, "from": {"id": 555, "first_name": "Ananya"}, "text": "hi"}})
    drain()
    url = sent_telegram[-1]["links"][0]["url"]
    path = url.split("localhost:8000", 1)[1]
    assert client.get(path, follow_redirects=False).status_code == 303
    login(client, "ananya@example.com")
    with session_scope() as s:
        link = s.scalars(select(ChannelLink).where(ChannelLink.external_id == "555")).one()
        user = s.scalars(select(User).where(User.email == "ananya@example.com")).one()
        assert link.user_id == user.id


def test_whatsapp_verify_and_signature(client, monkeypatch):
    st = get_settings()
    monkeypatch.setattr(st, "whatsapp_verify_token", "vt")
    monkeypatch.setattr(st, "whatsapp_app_secret", "shh")
    r = client.get("/webhooks/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "vt", "hub.challenge": "42"})
    assert r.text == "42"
    assert client.get("/webhooks/whatsapp", params={"hub.mode": "subscribe", "hub.verify_token": "no"}).status_code == 403
    body = json.dumps({"entry": [{"changes": [{"value": {"contacts": [{"wa_id": "919999", "profile": {"name": "Dev"}}],
                                                          "messages": [{"from": "919999", "type": "text", "text": {"body": "hi"}}]}}]}]}).encode()
    assert client.post("/webhooks/whatsapp", content=body, headers={"X-Hub-Signature-256": "sha256=bad"}).status_code == 403
    sig = "sha256=" + hmac.new(b"shh", body, hashlib.sha256).hexdigest()
    assert client.post("/webhooks/whatsapp", content=body, headers={"X-Hub-Signature-256": sig}).status_code == 200
    with session_scope() as s:
        assert s.scalars(select(ChannelLink).where(ChannelLink.channel == "whatsapp")).one().external_id == "919999"


def test_telegram_webhook_secret(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "telegram_webhook_secret", "s3")
    assert client.post("/webhooks/telegram", json={}).status_code == 403
    assert client.post("/webhooks/telegram", json={}, headers={"X-Telegram-Bot-Api-Secret-Token": "s3"}).status_code == 200


def _onboard(client, email, **data):
    login(client, email)
    pdf = make_pdf("Kabir Rao. B.Com, St. Xavier's Mumbai 2026. Skills: Excel, SQL. Ran the college finance club.")
    form = {"roles": ["data"], "cities": ["Bengaluru"], "job_types": ["internship"], "skills": "sql", **data}
    return client.post("/app/onboarding", files={"resume": ("cv.pdf", pdf, "application/pdf")}, data=form,
                       follow_redirects=False)


def test_new_profile_sees_jobs_from_past_weeks_right_away(client):
    from datetime import datetime, timedelta, timezone
    make_job(url="https://www.linkedin.com/posts/old-1", posted_at=datetime.now(timezone.utc) - timedelta(days=10))
    _onboard(client, "kabir@example.com")  # no drain(): the matches must be there before any worker runs
    page = client.get("/app").text
    assert "Product Analyst Intern" in page and "No exact matches" not in page


def test_empty_matches_explain_filters_and_show_close_posts(client):
    make_job(url="https://www.linkedin.com/posts/pay-1", stipend_min=20000, stipend_max=20000)
    make_job(url="https://www.linkedin.com/posts/city-1", cities=["Pune"], location="Pune")
    make_job(url="https://www.linkedin.com/posts/near-1", title="Ops Intern", role_category="other",
             skills=["canva"], cities=[], location="")
    make_job(url="https://www.linkedin.com/posts/sales-1", title="Sales Intern", role_category="sales",
             skills=[], cities=[], location="")
    _onboard(client, "tara@example.com", min_stipend="1,00,000")
    page = client.get("/app").text
    assert "No exact matches yet" in page
    assert "under your ₹1,00,000 minimum" in page and "cities you didn" in page
    assert "Close to your profile" in page and "Ops Intern" in page
    assert "Sales Intern" not in page and "other roles than data" in page


def test_short_match_list_still_explains(client):
    make_job()
    make_job(url="https://www.linkedin.com/posts/city-2", cities=["Pune"], location="Pune")
    _onboard(client, "isha@example.com")
    page = client.get("/app").text
    assert "Product Analyst Intern" in page and "Only 1 exact match so far" in page


def test_apply_for_me_without_gmail_keeps_a_draft(client):
    make_student(email="riya@example.com")
    jid = make_job()
    login(client, "riya@example.com")
    r = client.post(f"/app/jobs/{jid}/apply", data={"send": "true"}, follow_redirects=True)
    assert "Connect Gmail and we" in r.text and "Draft" in r.text
    with session_scope() as s:
        assert s.scalars(select(Application)).one().status == "draft"  # never queued without Gmail


def test_site_application_marked_applied_from_its_page(client):
    make_student(email="riya@example.com")
    jid = make_job(direct_email="")
    login(client, "riya@example.com")
    url = client.post(f"/app/jobs/{jid}/apply", follow_redirects=False).headers["location"]
    page = client.get(url).text
    assert "To apply" in page and "applied</button>" in page, page[page.find('<main'):][:1500]
    app_id = int(url.rsplit("/", 1)[1])
    r = client.post(f"/app/applications/{app_id}/status", data={"status": "sent", "back": url}, follow_redirects=True)
    assert "Marked as applied" in r.text and "You applied on their site" in r.text
    # The tracker menu starts on the real state, never on "Applied" for a job you haven't applied to.
    other = make_job("https://www.linkedin.com/posts/acme-activity-2", direct_email="", title="Data Analyst")
    client.post(f"/app/jobs/{other}/apply")
    tracker = client.get("/app/applications").text
    assert '<option value="manual" selected>To apply</option>' in tracker


def test_referral_search_shows_on_the_web(client):
    make_student(email="riya@example.com", chat="")
    jid = make_job()
    login(client, "riya@example.com")
    r = client.post(f"/app/jobs/{jid}/referral", follow_redirects=True)
    assert r.status_code == 200 and "Searching" in r.text and "updates by itself" in r.text
    assert r.text.count("Looking for people at") == 1  # the card only, no duplicate banner
    assert client.get("/app/referrals/searching").json() == {"searching": 1}


def test_skip_and_move_back(client):
    make_student(email="riya@example.com")
    jid = make_job()
    login(client, "riya@example.com")
    client.get("/app")
    r = client.post(f"/app/jobs/{jid}/skip", data={"back": "/app?show=open"}, follow_redirects=True)
    assert "under Skipped" in r.text
    assert "Move back to matches" in client.get("/app?show=skipped").text
    r = client.post(f"/app/jobs/{jid}/unskip", follow_redirects=True)
    assert "back in your matches" in r.text


def test_experience_pick_is_saved(client):
    login(client, "dev@example.com")
    pdf = make_pdf("Dev Rao. Senior backend engineer, 7 years at Flipkart and Razorpay. Go, Kafka, Postgres.")
    client.post("/app/onboarding", files={"resume": ("cv.pdf", pdf, "application/pdf")},
                data={"experience": "6", "job_types": ["full_time"]}, follow_redirects=False)
    with session_scope() as s:
        assert s.scalars(select(Profile)).one().experience_years == 6
    assert 'name="experience" value="6" checked' in client.get("/app/onboarding").text


def test_missing_page_is_a_real_page_and_head_works(client):
    r = client.get("/no-such-page", headers={"accept": "text/html"})
    assert r.status_code == 404 and "Page not found" in r.text and "Browse jobs" in r.text
    assert client.get("/api/nope").json() == {"detail": "Not Found"}
    h = client.head("/jobs")
    assert h.status_code == 200 and h.content == b""


def test_offline_cache_lists_the_files_pages_load(client):
    import re

    page = client.get("/jobs").text
    sw = client.get("/sw.js").text
    for asset in re.findall(r'/static/(site(?:-c)?\.(?:css|js)\?v=\d+)', page):
        assert asset in sw, f"sw.js still caches an old {asset.split('?')[0]}"


def test_job_pages_are_kept_for_crawlers_only(monkeypatch, tmp_path):
    from sonar.web import pagecache
    from sonar.web.app import create_app

    monkeypatch.setenv("PAGE_CACHE", "1")
    monkeypatch.setattr(pagecache, "DIR", str(tmp_path))
    c = TestClient(create_app())
    jid = make_job()
    bot = {"user-agent": "Mozilla/5.0 (compatible; OAI-SearchBot/1.0; +https://openai.com/searchbot)"}
    assert c.get(f"/jobs/{jid}", headers=bot).headers["x-page-cache"] == "miss"
    assert c.get(f"/jobs/{jid}", headers=bot).headers["x-page-cache"] == "hit"
    # People always get the live page, so their visit is counted.
    person = {"user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0 Safari/537.36"}
    r = c.get(f"/jobs/{jid}", headers=person)
    assert r.status_code == 200 and "x-page-cache" not in r.headers
    from sonar.models import Job
    with session_scope() as s:
        assert s.get(Job, jid).views_count == 1
