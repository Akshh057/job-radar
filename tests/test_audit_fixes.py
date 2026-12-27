"""Regression tests for security, functional, performance, and UX fixes."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select

from sonar.db import session_scope
from sonar.models import Application, InterviewInvite, Job, Match, Profile, ReferralRequest, Referrer, User
from sonar.services import actions, gmail
from sonar.settings import get_settings
from tests.conftest import drain
from tests.factories import make_job, make_student
from tests.test_web import client, login, make_opening, make_pdf  # noqa: F401


def test_google_oauth_cannot_escalate_to_admin(client, monkeypatch):
    st = get_settings()
    monkeypatch.setattr(st, "google_client_id", "cid")
    monkeypatch.setattr(st, "google_client_secret", "csec")
    monkeypatch.setattr(gmail, "exchange_code", lambda code: {"access_token": "tok"})
    monkeypatch.setattr(gmail, "userinfo", lambda tok: {
        "sub": "sub-attacker", "email": "attacker@example.com", "name": "Attacker", "email_verified": True,
    })

    r = client.get("/auth/google?role=admin", follow_redirects=False)
    assert r.status_code == 303
    from urllib.parse import parse_qs, urlparse
    state = parse_qs(urlparse(r.headers["location"]).query)["state"][0]

    cb = client.get(f"/auth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert cb.status_code == 303
    with session_scope() as s:
        u = s.scalars(select(User).where(User.email == "attacker@example.com")).one()
        assert u.role == "student"
    assert client.get("/admin").status_code == 404


def test_student_hitting_company_portal_gets_friendly_html_403(client):
    login(client, "student@example.com", role="student")
    r = client.get("/company", headers={"Accept": "text/html"})
    assert r.status_code == 403
    assert "text/html" in r.headers["content-type"]
    assert "Company accounts only" in r.text and 'action="/logout"' in r.text


def test_jobs_pagination_preserves_filters(client):
    for i in range(35):
        make_job(url=f"https://linkedin.com/posts/p{i}", company=f"Company {i}", cities=["Bengaluru"], role_category="software", job_type="internship")
    r = client.get("/jobs?city=bengaluru&role=software&type=internship")
    assert r.status_code == 200
    assert "city=bengaluru" in r.text and "role=software" in r.text and "type=internship" in r.text
    assert "page=2" in r.text


def test_student_can_sign_out_from_settings(client):
    make_student(email="signout@example.com")
    login(client, "signout@example.com")
    page = client.get("/app/settings").text
    assert 'action="/logout"' in page and "Sign out" in page
    r = client.post("/logout", follow_redirects=False)
    assert r.status_code == 303
    assert client.get("/app", follow_redirects=False).status_code == 303


def test_bot_and_head_do_not_increment_job_views(client):
    jid = make_job()
    assert client.head(f"/jobs/{jid}").status_code == 200
    assert client.get(f"/jobs/{jid}", headers={"User-Agent": "GPTBot/1.0"}).status_code == 200
    with session_scope() as s:
        assert s.get(Job, jid).views_count == 0
    assert client.get(f"/jobs/{jid}", headers={"User-Agent": "Mozilla/5.0 Chrome/120.0"}).status_code == 200
    with session_scope() as s:
        assert s.get(Job, jid).views_count == 1


def test_manual_apply_sets_sent_at_without_consuming_gmail_daily_quota(client):
    uid = make_student(email="manual@example.com")
    jid = make_job(direct_email="", url="https://linkedin.com/posts/manual1")
    login(client, "manual@example.com")
    loc = client.post(f"/app/jobs/{jid}/apply", follow_redirects=False).headers["location"]
    app_id = int(loc.rsplit("/", 1)[1])
    client.post(f"/app/applications/{app_id}/status", data={"status": "sent", "back": loc})
    with session_scope() as s:
        app = s.get(Application, app_id)
        assert app.status == "sent" and app.sent_at is not None
        assert actions.sent_today(s, uid) == 0


def test_reapplying_failed_application_requeues_it_and_polls(client):
    uid = make_student(email="retry@example.com", gmail=True)
    jid = make_job(url="https://linkedin.com/posts/retry1")
    with session_scope() as s:
        app = Application(user_id=uid, job_id=jid, status="failed", to_email="hr@acme.in",
                          subject="Hi", body="Body", error="network blip")
        s.add(app)
        s.flush()
        app_id = app.id
    login(client, "retry@example.com")
    r = client.post(f"/app/jobs/{jid}/apply", data={"send": "true"}, follow_redirects=True)
    assert r.status_code == 200
    assert f'data-app-poll="/app/applications/{app_id}/status"' in r.text
    assert client.get(f"/app/applications/{app_id}/status").json() == {"status": "queued"}


def test_onboarding_allows_clearing_skills(client):
    login(client, "skills@example.com")
    pdf = make_pdf("Riya Rao. B.Tech CSE 2026. Built web apps in Python, React, and PostgreSQL for campus events.")
    client.post("/app/onboarding", files={"resume": ("cv.pdf", pdf, "application/pdf")},
                data={"skills": "python, sql"}, follow_redirects=False)
    client.post("/app/onboarding", data={"skills": ""}, follow_redirects=False)
    with session_scope() as s:
        p = s.scalars(select(Profile)).one()
        assert p.skills == []


def test_referral_message_is_editable_before_sending(client):
    uid = make_student(email="ref@example.com", gmail=True)
    jid = make_job(url="https://linkedin.com/posts/ref1", company="Acme")
    with session_scope() as s:
        ref = Referrer(company_key="acme", company="Acme", name="Dev", email="dev@acme.in",
                       post_url="https://linkedin.com/posts/ref-emp1")
        s.add(ref)
        s.flush()
        req = ReferralRequest(user_id=uid, job_id=jid, referrer_id=ref.id, status="draft",
                              subject="Old subject", message="Old body")
        s.add(req)
        s.flush()
        req_id = req.id
    login(client, "ref@example.com")
    page = client.get("/app/referrals").text
    assert 'name="subject"' in page and 'name="message"' in page
    client.post(f"/app/referrals/{req_id}/send", data={"subject": "Custom subject", "message": "Custom referral note"})
    with session_scope() as s:
        req = s.get(ReferralRequest, req_id)
        assert req.subject == "Custom subject" and req.message == "Custom referral note" and req.status == "approved"


def test_company_dashboard_shows_outcome_form_for_booked_invites(client):
    sid = make_student(email="cand@example.com")
    login(client, "hr@acme.example", role="company", name="Acme HR")
    client.post("/company/setup", data={"name": "Acme"})
    r = make_opening(client)
    oid = int(r.headers["location"].rsplit("/", 1)[1])
    client.post(f"/company/openings/{oid}/invite", data={"student_id": sid, "slots": ["2099-01-05T11:00"]})
    with session_scope() as s:
        inv = s.scalars(select(InterviewInvite)).one()
        inv.status = "booked"
        inv.booked_slot = datetime(2099, 1, 5, 5, 30, tzinfo=timezone.utc)
        inv_id = inv.id
    dash = client.get("/company").text
    assert f"/company/invites/{inv_id}/outcome" in dash
    assert "Record outcome" in dash


def test_matches_sort_and_email_only_filter(client):
    uid = make_student(email="sort@example.com")
    j_email = make_job(url="https://linkedin.com/posts/s1", title="Direct Email Role", direct_email="hr@acme.in")
    j_link = make_job(url="https://linkedin.com/posts/s2", title="External Link Role", direct_email="")
    with session_scope() as s:
        s.add_all([
            Match(user_id=uid, job_id=j_email, score=65, reasons=["data"], status="new"),
            Match(user_id=uid, job_id=j_link, score=92, reasons=["data"], status="new"),
        ])
    login(client, "sort@example.com")
    page = client.get("/app?email_only=true").text
    assert "Direct Email Role" in page and "External Link Role" not in page
    by_fit = client.get("/app?sort=fit").text
    assert by_fit.index("External Link Role") < by_fit.index("Direct Email Role")


def test_tailor_page_no_stale_claude_message(client):
    make_student(email="tailor@example.com")
    jid = make_job(url="https://linkedin.com/posts/t1")
    login(client, "tailor@example.com")
    page = client.get(f"/app/jobs/{jid}/tailor").text
    assert "API_KEY" not in page and "Claude" not in page
    assert "Try again" in page


def test_admin_shows_featured_submissions(client):
    client.post("/api/featured/submit", json={
        "company": "Stripe", "title": "Backend Engineer", "apply_url": "https://stripe.com/jobs/1",
        "contact_email": "hr@stripe.com", "description": "Build payment APIs.",
    })
    with session_scope() as s:
        s.add(User(email="founder@hiringsonar.com", name="Founder", role="admin"))
    login(client, "founder@hiringsonar.com", role="admin")
    page = client.get("/admin").text
    assert "Featured job submissions" in page and "Stripe" in page and "Backend Engineer" in page


def test_global_markets_and_pages(client):
    make_job(url="https://linkedin.com/posts/in1", title="India Role", market="india", cities=["Bengaluru"])
    make_job(url="https://linkedin.com/posts/us1", title="San Francisco Engineer", company="Baylabs", market="us", cities=["San Francisco"],
             location="San Francisco, CA", remote=False)
    make_job(url="https://linkedin.com/posts/eu1", title="London Product Designer", company="Thames", market="europe", cities=["London"],
             location="London, UK", remote=False)
    make_job(url="https://linkedin.com/posts/rem1", title="Worldwide Remote Backend", company="Farlab", market="global", cities=[],
             location="Remote", remote=True)

    home = client.get("/").text
    assert "India Role" in home and "San Francisco Engineer" in home and "London Product Designer" in home
    assert "San Francisco Engineer" in client.get("/us-jobs").text
    assert "India Role" not in client.get("/us-jobs").text
    assert "London Product Designer" in client.get("/europe-jobs").text
    assert "Worldwide Remote Backend" in client.get("/remote-jobs").text
    assert "London Product Designer" in client.get("/jobs?market=europe").text
    assert "San Francisco Engineer" not in client.get("/jobs?market=europe").text


def test_global_onboarding_and_matching(client):
    from sonar import matching

    make_job(url="https://linkedin.com/posts/us2", title="Backend Engineer NYC", market="us", cities=["New York"],
             role_category="software", job_type="full_time", level="experienced", location="New York, NY", remote=False)
    make_job(url="https://linkedin.com/posts/eu2", title="Backend Engineer Berlin", market="europe", cities=["Berlin"],
             role_category="software", job_type="full_time", level="experienced", location="Berlin, Germany", remote=False)
    make_job(url="https://linkedin.com/posts/in2", title="Backend Engineer Pune", market="india", cities=["Pune"],
             role_category="software", job_type="full_time", level="experienced", location="Pune, India", remote=False)

    login(client, "alex@example.com", name="Alex Chen")
    pdf = make_pdf("Alex Chen. Software Engineer with 3 years of experience in Python, Go, PostgreSQL and distributed systems.")
    r = client.post(
        "/app/onboarding",
        files={"resume": ("cv.pdf", pdf, "application/pdf")},
        data={"roles": ["software"], "markets": ["us", "europe"], "cities": ["New York", "Berlin"],
              "job_types": ["full_time"], "experience": "3", "skills": "python, go"},
        follow_redirects=False,
    )
    assert r.status_code == 303
    with session_scope() as s:
        p = s.scalars(select(Profile)).one()
        assert set(p.markets) == {"us", "europe"}
        assert set(p.cities) == {"New York", "Berlin"}
        nyc = s.scalar(select(Job).where(Job.title == "Backend Engineer NYC"))
        berlin = s.scalar(select(Job).where(Job.title == "Backend Engineer Berlin"))
        pune = s.scalar(select(Job).where(Job.title == "Backend Engineer Pune"))
        assert not matching.score(nyc, p).blocked
        assert not matching.score(berlin, p).blocked
        assert matching.score(pune, p).blocked == "outside your markets"


def test_global_board_ingestion_detects_us_europe_and_remote():
    from sonar.ingest import build_job
    from sonar.sources.boards import _raw, is_candidate

    assert is_candidate("Staff Engineer", "San Francisco, CA")
    assert is_candidate("Product Designer", "London, United Kingdom")
    assert is_candidate("ML Engineer", "Remote - Worldwide")
    assert not is_candidate("Store Lead", "Dubai, UAE")

    us_job = build_job(_raw("greenhouse", "Stripe", "Senior Backend Engineer", "San Francisco, CA",
                            "https://boards.greenhouse.io/stripe/jobs/999",
                            "<p>5+ years of Go experience.</p>", "2026-11-23T10:00:00Z"), 2.0)
    assert us_job["market"] == "us" and us_job["cities"] == ["San Francisco"]

    eu_job = build_job(_raw("ashby", "Linear", "Senior Product Engineer", "Berlin, Germany (remote)",
                            "https://jobs.ashbyhq.com/linear/999",
                            "<p>4+ years of TypeScript experience.</p>", "2026-11-23T10:00:00Z"), 2.0)
    assert eu_job["market"] == "europe" and eu_job["cities"] == ["Berlin"] and eu_job["remote"] is True


def test_csrf_blocks_cross_site_sec_fetch_site(client):
    r = client.post("/logout", headers={"Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403


def test_student_can_delete_single_application_and_cancels_queued_task(client):
    from sonar.models import Task
    from sonar.queue import enqueue

    uid = make_student(email="delapp@example.com")
    j1 = make_job(url="https://linkedin.com/posts/del1", title="Draft Role")
    j2 = make_job(url="https://linkedin.com/posts/del2", title="Queued Role")
    j3 = make_job(url="https://linkedin.com/posts/del3", title="Sending Role")
    with session_scope() as s:
        a1 = Application(user_id=uid, job_id=j1, status="draft", to_email="hr@acme.in", subject="Hi", body="Body")
        a2 = Application(user_id=uid, job_id=j2, status="queued", to_email="hr@acme.in", subject="Hi", body="Body")
        a3 = Application(user_id=uid, job_id=j3, status="sending", to_email="hr@acme.in", subject="Hi", body="Body")
        s.add_all([a1, a2, a3])
        s.flush()
        enqueue(s, "send_application", {"application_id": a2.id}, dedupe_key=f"send_app:{a2.id}")
        a1_id, a2_id, a3_id = a1.id, a2.id, a3.id

    # Another user cannot delete it
    login(client, "other@example.com")
    assert client.post(f"/app/applications/{a1_id}/delete", follow_redirects=False).status_code == 404

    login(client, "delapp@example.com")
    assert f"/app/applications/{a1_id}/delete" in client.get("/app/applications").text
    assert f"/app/applications/{a1_id}/delete" in client.get(f"/app/applications/{a1_id}").text

    # Delete draft
    r1 = client.post(f"/app/applications/{a1_id}/delete", follow_redirects=False)
    assert r1.status_code == 303
    # Delete queued (also cancels its queued task)
    r2 = client.post(f"/app/applications/{a2_id}/delete", follow_redirects=False)
    assert r2.status_code == 303
    # In-flight sending cannot be deleted
    r3 = client.post(f"/app/applications/{a3_id}/delete", follow_redirects=False)
    assert r3.status_code == 303

    with session_scope() as s:
        assert s.get(Application, a1_id) is None
        assert s.get(Application, a2_id) is None
        assert s.get(Application, a3_id) is not None
        assert s.scalars(select(Task).where(Task.dedupe_key == f"send_app:{a2_id}")).first() is None


def test_external_roles_show_apply_and_track_with_external_url(client):
    uid = make_student(email="ext@example.com")
    url = "https://boards.greenhouse.io/stripe/jobs/777"
    jid = make_job(url=url, title="Backend Engineer", direct_email="", apply_type="link", apply_contact=url,
                   is_hidden=False, source="greenhouse")  # a careers-page listing: its link is counted on the free plan
    go = f"{get_settings().base_url}/jobs/{jid}/go"
    with session_scope() as s:
        s.add(Match(user_id=uid, job_id=jid, score=80, reasons=["software"], status="new"))
    login(client, "ext@example.com")
    matches_html = client.get("/app").text
    assert "Apply &amp; track" in matches_html and f'data-open-apply="{go}"' in matches_html
    detail_html = client.get(f"/jobs/{jid}").text
    assert "Apply &amp; track" in detail_html and f'data-open-apply="{go}"' in detail_html


def test_referrer_harvests_from_existing_jobs_and_renders_sonar_and_outreach_kit(client, monkeypatch):
    from sonar.sources import scrape

    uid = make_student(email="sonarref@example.com", skills=["python", "sql"])
    # 1. Existing LinkedIn job post from an employee at Stripe offering referrals -> instant match!
    make_job(
        url="https://www.linkedin.com/posts/dev-stripe-activity-7500000000000000001-aa",
        company="Stripe",
        title="Backend Engineer",
        source="linkedin",
        poster_name="Aarav Sen",
        raw_text="My team at Stripe is hiring backend engineers. Happy to refer strong folks — DM me your resume!",
    )
    target = make_job(
        url="https://boards.greenhouse.io/stripe/jobs/9001",
        company="Stripe",
        title="Software Engineer",
        source="greenhouse",
        direct_email="",
    )
    login(client, "sonarref@example.com")
    r = client.post(f"/app/jobs/{target}/referral", follow_redirects=True)
    assert r.status_code == 200
    assert "Aarav Sen" in r.text and "Happy to refer" in r.text

    # 2. Company with no existing referrer -> shows Sonar Radar animation while searching,
    #    then shows the LinkedIn outreach kit when no public post is found.
    other_job = make_job(
        url="https://boards.greenhouse.io/figma/jobs/9002",
        company="Figma",
        title="Product Designer",
        source="greenhouse",
        direct_email="",
    )
    r2 = client.post(f"/app/jobs/{other_job}/referral", follow_redirects=True)
    assert "sonar-dial" in r2.text and "sonar-sweep" in r2.text and "data-sonar-steps" in r2.text

    monkeypatch.setattr(scrape, "referrer_posts", lambda company: [])
    drain()
    r3 = client.get("/app/referrals")
    assert "Find Figma employees on LinkedIn" in r3.text
    assert "linkedin.com/search/results/people/" in r3.text
    assert "Your LinkedIn message, ready to send" in r3.text


def test_referral_click_never_calls_ai_synchronously_on_false_positive_reference_word(client, monkeypatch):
    from sonar import ai

    make_student(email="fastref@example.com")
    jid = make_job(
        url="https://www.linkedin.com/posts/jiostar-activity-1",
        company="JioStar",
        title="SDE II",
        source="linkedin",
        raw_text="JioStar is hiring SDE II. Like this post and save it for future reference!",
    )
    called = []
    monkeypatch.setattr(ai, "check_referrer", lambda *a, **kw: called.append(a))
    login(client, "fastref@example.com")
    r = client.post(f"/app/jobs/{jid}/referral", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/app/referrals"
    assert called == []  # zero AI calls in the web POST!
    # Clicking Referral a second time while already searching also returns instantly with zero AI calls
    r2 = client.post(f"/app/jobs/{jid}/referral", follow_redirects=False)
    assert r2.status_code == 303 and called == []


def test_ai_web_timeout_fails_over_to_backup_model(monkeypatch):
    import time
    from pydantic import BaseModel
    from sonar import ai

    class Out(BaseModel):
        ok: bool

    monkeypatch.setattr(ai, "_chain", lambda writer: [("gemini", "slow"), ("groq", "fast")])
    monkeypatch.setattr(ai, "WEB_MODEL_TIMEOUT", 0.2)
    ai._resting.clear()

    def slow_gemini(*a, **kw):
        time.sleep(1.5)
        return Out(ok=False)

    monkeypatch.setattr(ai, "_gemini", slow_gemini)
    monkeypatch.setattr(ai, "_groq", lambda *a, **kw: Out(ok=True))

    with ai.time_limit(3.0):
        res = ai._parse(Out, "sys", "usr")
    assert res.ok is True
    assert "gemini:slow" in ai._resting


def test_auto_apply_does_not_queue_send_without_gmail():
    """Without Gmail nothing can go out, so no draft is written either (they used to pile up unseen)."""
    from sonar.queue import enqueue

    uid = make_student(email="nogmail@example.com", gmail=False, apply_mode="auto", auto_apply_min_score=0)
    jid = make_job(url="https://linkedin.com/posts/auto1", direct_email="hr@acme.in")
    with session_scope() as s:
        enqueue(s, "auto_apply", {"user_id": uid, "job_id": jid})
    drain()
    with session_scope() as s:
        assert not s.scalars(select(Application).where(Application.user_id == uid)).all()


def test_linkedin_og_author_parser_extracts_name_not_company():
    from scrapers.linkedin_scraper import _parse_og_author

    name, hl = _parse_og_author("Michelle Bu | Stripe | 499 likes · 6 comments | LinkedIn", "")
    assert name == "Michelle Bu" and hl == "Stripe"

    name2, hl2 = _parse_og_author(
        "#jiostar #hiring #sde2 | Preksha Parashar | 12 comments",
        "#jiostar #hiring #sde2 | Preksha Parashar | 12 comments",
    )
    assert name2 == "Preksha Parashar"

    name3, _ = _parse_og_author("Aarav Sen on LinkedIn: We're hiring at Razorpay", "")
    assert name3 == "Aarav Sen"


def test_save_job_passively_harvests_referrers():
    from sonar.ingest import job_id_for, save_job

    url = "https://www.linkedin.com/posts/ayush-paytm-activity-7500000000000000009-zz"
    saved = save_job({
        "id": job_id_for(url),
        "post_url": url,
        "title": "Backend Intern",
        "company": "Paytm",
        "source": "linkedin",
        "poster_name": "Ayush Upadhyay",
        "poster_title": "SDE at Paytm",
        "raw_text": "Paytm is hiring a Backend Intern, and I can refer you! Our Technology team at Paytm has an opening.",
        "summary": "Paytm Backend Intern",
    })
    assert saved is True
    with session_scope() as s:
        ref = s.scalars(select(Referrer).where(Referrer.company_key == "paytm")).first()
        assert ref is not None and ref.name == "Ayush Upadhyay"




