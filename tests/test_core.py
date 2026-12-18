from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from sonar import matching
from sonar.channels import bot
from sonar.channels.base import Inbound
from sonar.db import session_scope
from sonar.ingest import save_job
from sonar.models import ChannelLink, Application, Job, Match, OutboxMessage, Task, User
from sonar.queue import enqueue, handler, run_one
from sonar.services import actions, gmail

from tests.conftest import drain
from tests.factories import make_job, make_student


# ---------------------------------------------------------------- queue

def test_dedupe_key_blocks_duplicate_while_active():
    with session_scope() as s:
        enqueue(s, "noop", {}, dedupe_key="k")
        enqueue(s, "noop", {}, dedupe_key="k")
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(Task)) == 1


def test_failed_task_retries_then_dies():
    calls = []

    @handler("boom")
    def _boom(payload):
        calls.append(1)
        raise RuntimeError("nope")

    with session_scope() as s:
        enqueue(s, "boom", {}, max_attempts=2)
    drain()
    with session_scope() as s:
        t = s.scalars(select(Task)).one()
        assert t.status == "dead" and t.attempts == 2 and "nope" in t.last_error
    assert len(calls) == 2


# ---------------------------------------------------------------- matching

def test_score_explains_and_blocks():
    from sonar.models import Profile

    p = Profile(roles=["data"], cities=["Bengaluru"], job_types=["internship"], skills=["sql"], remote_ok=True, min_stipend=0,
                experience_years=0)
    good = Job(role_category="data", cities=["Bengaluru"], job_type="internship", level="intern", skills=["sql"], remote=False)
    fit = matching.score(good, p)
    assert fit.score >= 80 and "Bengaluru" in fit.reasons
    senior = Job(role_category="data", cities=["Bengaluru"], job_type="internship", level="experienced", skills=[], remote=False)
    assert matching.score(senior, p).blocked
    elsewhere = Job(role_category="data", cities=["Chennai"], job_type="internship", level="intern", skills=[], remote=False)
    assert matching.score(elsewhere, p).blocked == "not in your cities"


def test_score_follows_the_persons_experience():
    from sonar.models import Profile

    def job(**kw):
        base = dict(role_category="software", cities=["Pune"], job_type="full_time", level="", skills=[], remote=False)
        return Job(**{**base, **kw})

    fresher = Profile(roles=["software"], cities=["Pune"], job_types=["full_time"], skills=[], remote_ok=False,
                      min_stipend=0, experience_years=0)
    senior = Profile(roles=["software"], cities=["Pune"], job_types=["full_time"], skills=[], remote_ok=False,
                     min_stipend=0, experience_years=6)
    # A five-year role: not for a fresher, a fit for six years of work.
    five = job(level="experienced", min_years=5)
    assert matching.score(five, fresher).blocked == "needs 5+ years"
    fit = matching.score(five, senior)
    assert not fit.blocked and "fits your 6+ years" in fit.reasons
    # A fresher role is held back from someone with six years, and shown to a fresher.
    entry = job(level="fresher")
    assert matching.score(entry, senior).blocked == "entry-level role"
    assert "open to freshers" in matching.score(entry, fresher).reasons
    # One year short is still worth a try.
    assert not matching.score(job(min_years=7), senior).blocked
    assert matching.score(job(min_years=8), senior).blocked


def test_new_job_matches_student_and_sends_one_alert(sent_telegram):
    uid = make_student()
    make_student(email="b@x.com", chat="1002", roles=["design"], skills=["figma"])
    with session_scope() as s:  # Pro gets alerts the minute a job is found (free waits for the digest)
        s.get(User, uid).plan, s.get(User, uid).plan_until = "unlimited", datetime.now(timezone.utc) + timedelta(days=30)
    with session_scope() as s:
        job = s.get(Job, make_job())
        payload = {c.name: getattr(job, c.name) for c in Job.__table__.columns if c.name != "search"}
        s.delete(job)
    save_job(payload)
    drain()
    with session_scope() as s:
        matches = s.scalars(select(Match)).all()
        assert [m.user_id for m in matches] == [uid]
        assert matches[0].status == "notified"
    assert len(sent_telegram) == 1
    msg = sent_telegram[0]
    assert "Swiggy is hiring: Product Analyst Intern" in msg["text"]
    assert [b["label"] for b in msg["buttons"]] == ["Apply for me", "Apply with me", "Get a referral", "Skip"]


# ---------------------------------------------------------------- chat + apply

def test_unknown_chat_gets_signup_link(sent_telegram):
    bot.handle(Inbound("telegram", "999", "Aarav", text="hi"))
    drain()
    assert "sign in with Google" in sent_telegram[0]["text"]
    assert "/start?t=" in sent_telegram[0]["links"][0]["url"]


def test_apply_button_drafts_then_sends_once(sent_telegram, monkeypatch):
    uid = make_student(gmail=True)
    with session_scope() as s:  # Pro sees the poster's email on post-only jobs
        s.get(User, uid).plan, s.get(User, uid).plan_until = "unlimited", datetime.now(timezone.utc) + timedelta(days=30)
    job_id = make_job()
    sends = []
    monkeypatch.setattr(gmail, "send", lambda s, *a, **k: sends.append(a) or gmail.Sent("m1", "t1"))

    bot.handle(Inbound("telegram", "1001", data=f"a:{job_id}"))
    drain()
    draft_msg = sent_telegram[-1]
    assert "hr@swiggy.in" in draft_msg["text"]
    with session_scope() as s:
        app = s.scalars(select(Application)).one()
        assert app.status == "draft"

    # Double tap on "Send it": still exactly one email.
    bot.handle(Inbound("telegram", "1001", data=f"sa:{app.id}"))
    bot.handle(Inbound("telegram", "1001", data=f"sa:{app.id}"))
    drain()
    assert len(sends) == 1
    with session_scope() as s:
        app = s.get(Application, app.id)
        assert app.status == "sent" and app.gmail_thread_id == "t1" and app.next_followup_at
    assert any("Applied to Product Analyst Intern" in m["text"] for m in sent_telegram)


def test_send_without_gmail_asks_to_connect(sent_telegram):
    uid = make_student(gmail=False)
    job_id = make_job()
    with session_scope() as s:
        app, _ = actions.apply_now(s, uid, job_id, approved=True)
    drain()
    with session_scope() as s:
        assert s.scalars(select(Application)).one().status == "draft"
    assert any("Connect your Gmail" in m["text"] for m in sent_telegram)


def test_interrupted_send_is_not_retried(sent_telegram, monkeypatch):
    uid = make_student(gmail=True)
    job_id = make_job()
    with session_scope() as s:
        app = actions.prepare_application(s, uid, job_id)
        app.status = "sending"  # worker died after marking, before recording the result
        app_id = app.id
    monkeypatch.setattr(gmail, "send", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not send")))
    actions.send_application(app_id)
    with session_scope() as s:
        assert s.get(Application, app_id).status == "failed"


def test_daily_cap_defers_to_tomorrow(sent_telegram, monkeypatch):
    from sonar.settings import get_settings

    monkeypatch.setattr(get_settings(), "max_auto_applies_per_day", 0)
    uid = make_student(gmail=True)
    job_id = make_job()
    with session_scope() as s:
        actions.apply_now(s, uid, job_id, approved=True)
    run_one()
    with session_scope() as s:
        assert s.scalars(select(Application)).one().status == "queued"
        later = s.scalars(select(Task).where(Task.dedupe_key.like("send_app_later:%"))).one()
        assert later.run_at > datetime.now(timezone.utc)


def test_outbox_key_prevents_duplicate_messages(sent_telegram):
    uid = make_student()
    with session_scope() as s:
        from sonar.services.outbox import notify

        notify(s, uid, "same-key", "hello")
        notify(s, uid, "same-key", "hello")
    drain()
    assert len(sent_telegram) == 1


def test_interview_invite_and_booking(sent_telegram):
    from sonar.models import Company, Opening

    uid = make_student()
    with session_scope() as s:
        c = Company(owner_user_id=uid, name="Zepto")
        s.add(c)
        s.flush()
        o = Opening(company_id=c.id, title="Growth Associate", role_category="growth")
        s.add(o)
        s.flush()
        slots = [datetime(2026, 11, 20, 11, 0, tzinfo=timezone.utc), datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)]
        inv = actions.invite(s, o, uid, slots)
        inv_id = inv.id
    drain()
    assert "Zepto picked you" in sent_telegram[0]["text"]
    assert sent_telegram[0]["buttons"][1]["data"] == f"b:{inv_id}:1"
    bot.handle(Inbound("telegram", "1001", data=f"b:{inv_id}:1"))
    drain()
    assert "Booked: Growth Associate at Zepto" in sent_telegram[-1]["text"]
    bot.handle(Inbound("telegram", "1001", data=f"b:{inv_id}:0"))
    drain()
    assert "already booked" in sent_telegram[-1]["text"]


def test_telegram_connect_code_round_trip():
    code = bot.connect_code(42)
    assert len(code) <= 64 and set(code) <= set("0123456789abcdef-")
    assert bot.read_connect_code(code) == 42
    assert bot.read_connect_code(code[:-1] + ("0" if code[-1] != "0" else "1")) is None


# ---------------------------------------------------------------- follow-ups (gmail.send only)

def test_gmail_asks_for_send_scope_only():
    assert gmail.GMAIL_SCOPES == ["https://www.googleapis.com/auth/gmail.send"]
    raw = gmail.build_mime("riya@example.com", "hr@x.in", "Hi", "Body", message_id="<abc@example.com>")
    assert b"Message-ID: <abc@example.com>" in raw


def _sent_app(monkeypatch, sends):
    uid = make_student(gmail=True)
    job_id = make_job()
    monkeypatch.setattr(gmail, "send", lambda s, *a, **k: sends.append((a, k)) or gmail.Sent("m1", "t1", "<first@example.com>"))
    with session_scope() as s:
        app, _ = actions.apply_now(s, uid, job_id, approved=True)
        app_id = app.id
    drain()
    with session_scope() as s:
        app = s.get(Application, app_id)
        assert app.rfc_message_id == "<first@example.com>"
        app.next_followup_at = datetime.now(timezone.utc)  # five days have passed
    return uid, app_id


def test_followup_waits_for_a_tap_then_threads(sent_telegram, monkeypatch):
    sends = []
    uid, app_id = _sent_app(monkeypatch, sends)

    # The scan only asks; nothing is sent, and asking twice doesn't repeat the message.
    assert actions.process_followups() == 1
    assert actions.process_followups() == 0
    drain()
    assert len(sends) == 1
    ask = [m for m in sent_telegram if "No reply from Swiggy" in m["text"]]
    assert len(ask) == 1 and [b["label"] for b in ask[0]["buttons"]] == ["Send follow-up", "They replied"]

    bot.handle(Inbound("telegram", "1001", data=f"fu:{app_id}"))
    bot.handle(Inbound("telegram", "1001", data=f"fu:{app_id}"))  # double tap
    drain()
    assert len(sends) == 2
    args, kw = sends[1]
    assert args[2].startswith("Re: ") and kw["thread_id"] == "t1" and kw["in_reply_to"] == "<first@example.com>"
    with session_scope() as s:
        app = s.get(Application, app_id)
        assert app.followups_sent == 1 and app.next_followup_at and app.followup_asked_at is None


def test_they_replied_stops_followups(sent_telegram, monkeypatch):
    sends = []
    uid, app_id = _sent_app(monkeypatch, sends)
    actions.process_followups()
    bot.handle(Inbound("telegram", "1001", data=f"rp:{app_id}"))
    bot.handle(Inbound("telegram", "1001", data=f"fu:{app_id}"))
    drain()
    assert len(sends) == 1
    with session_scope() as s:
        app = s.get(Application, app_id)
        assert app.status == "replied" and app.next_followup_at is None


def test_no_third_followup(sent_telegram, monkeypatch):
    sends = []
    uid, app_id = _sent_app(monkeypatch, sends)
    with session_scope() as s:
        s.get(Application, app_id).followups_sent = 2
    assert actions.process_followups() == 0
    with session_scope() as s:
        assert actions.request_followup(s, app_id, uid) == "No follow-up is due for that one yet."


# ---------------------------------------------------------------- referrers

_CURATOR = """Looking for jobs in Strategy and Operations? Google is hiring.
6. AMER Deal Structuring Manager - Rubrik https://lnkd.in/x
Remember it's a mix of online applications, cold emailing, obtaining referrals.
Please note I am spotlighting these opportunities and am not the recruiter or hiring manager. I cannot refer as well."""


def _post(text, name="Anant Agarwal", url="https://www.linkedin.com/posts/a-1"):
    return {"raw_text": text, "poster_name": name, "poster_headline": "", "poster_url": "", "post_url": url}


def test_referrer_must_work_there_and_offer():
    assert actions.referrer_check("Rubrik", _post(_CURATOR)) is None
    assert actions.referrer_check("Rubrik", _post("Rubrik is hiring interns! Looking for a referral, can anyone refer me?")) is None
    assert actions.referrer_check("Rubrik", _post("Great talk by the Rubrik CEO. Happy to refer friends to my gym.")) is None
    ok = actions.referrer_check("Rubrik", _post(
        "My team at Rubrik is hiring SDE interns in Bengaluru. Happy to refer, DM me your resume. #hiring"))
    assert ok and "Happy to refer" in ok["evidence"]


def test_referrer_search_skips_curators(sent_telegram, monkeypatch):
    from sonar.models import Referrer, ReferralRequest
    from sonar.sources import scrape

    uid = make_student()
    job_id = make_job(company="Rubrik", title="Software role")
    monkeypatch.setattr(scrape, "referrer_posts", lambda company: [_post(_CURATOR)])
    with session_scope() as s:
        actions.request_referral(s, uid, job_id)
    drain()
    with session_scope() as s:
        assert s.scalar(select(func.count()).select_from(Referrer)) == 0
        assert s.scalar(select(func.count()).select_from(ReferralRequest)) == 0
    assert any("couldn't find anyone at Rubrik" in m["text"] for m in sent_telegram)


def test_linkedin_ask_does_not_claim_an_attachment(sent_telegram, monkeypatch):
    from sonar.models import ReferralRequest
    from sonar.sources import scrape

    uid = make_student()
    job_id = make_job(company="Rubrik", title="Software role")
    monkeypatch.setattr(scrape, "referrer_posts", lambda company: [_post(
        "I work at Rubrik and my team is hiring. Happy to refer good folks.", name="Meera Rao")])
    with session_scope() as s:
        actions.request_referral(s, uid, job_id)
    drain()
    with session_scope() as s:
        req = s.scalars(select(ReferralRequest)).one()
        assert req.status == "manual" and "attached" not in req.message and "resume" in req.message


def test_generic_titles_are_cleaned():
    from sonar.ingest import clean_title

    assert clean_title("Hiring Alert!", "Rubrik", "software") == "Software role"
    assert clean_title("HIRING: THERMAX LIMITED", "Thermax Limited", "") == "Open role"
    assert clean_title("Hiring for Data Analyst", "Zeta", "data") == "Data Analyst"
    assert clean_title("Hiring Manager Associate", "Zeta", "") == "Hiring Manager Associate"


# ---------------------------------------------------------------- experience

def test_experienced_person_never_sees_entry_roles():
    uid = make_student(experience_years=4, job_types=["full_time"])
    make_job(url="https://www.linkedin.com/posts/a-intern", title="SDE Intern", level="intern", job_type="full_time")
    make_job(url="https://www.linkedin.com/posts/a-fresh", title="Software Engineer", level="fresher", job_type="full_time")
    make_job(url="https://www.linkedin.com/posts/a-gr", title="Graduate Engineer Trainee", level="", job_type="full_time")
    keep = make_job(url="https://www.linkedin.com/posts/a-exp", title="Backend Engineer", level="experienced",
                    job_type="full_time", min_years=3)
    with session_scope() as s:
        matching.match_user(s, uid)
        assert [m.job_id for m in s.scalars(select(Match).where(Match.user_id == uid))] == [keep]


def test_setting_years_removes_old_entry_matches():
    from sonar.models import Profile

    uid = make_student(job_types=["full_time"])  # years unknown
    intern = make_job(url="https://www.linkedin.com/posts/b-intern", title="SDE Intern", level="intern", job_type="full_time")
    with session_scope() as s:
        matching.match_user(s, uid)
        assert s.scalars(select(Match).where(Match.job_id == intern)).first()
        s.get(Profile, uid).experience_years = 4
        matching.match_user(s, uid)
        assert not s.scalars(select(Match).where(Match.job_id == intern)).first()


def test_years_read_from_resume_without_ai():
    from sonar.resumes import estimate_years

    assert estimate_years("Backend engineer, 4+ years of experience with Go") == 4
    assert estimate_years("Zepto - SDE   Jan 2022 - Present\nAcme - Intern  Jan 2021 - Jun 2021") >= 4
    assert estimate_years("B.Com student at Gargi College, 2023 - 2026") is None


def test_years_filled_when_ai_is_down(monkeypatch):
    from sonar import ai
    from sonar.models import Profile

    uid = make_student(resume_text="Software engineer. 4+ years of experience building Go services at Angel One.")
    monkeypatch.setattr(ai, "parse_resume", lambda text: (_ for _ in ()).throw(RuntimeError("no AI model available")))
    with session_scope() as s:
        enqueue(s, "parse_resume", {"user_id": uid})
    import sonar.tasks  # noqa: F401
    run_one()
    with session_scope() as s:
        assert s.get(Profile, uid).experience_years == 4


# ---------------------------------------------------------------- kinds of work

def test_fullstack_dev_never_gets_qa_sap_hardware_or_manager_roles():
    uid = make_student(experience_years=4, job_types=["full_time"], roles=["software"],
                       resume_text="Full-stack engineer, 4 years. React, Next.js, Node, Golang backend, Postgres. "
                                   "Built LLM features and web products end to end.")
    keep = make_job(url="https://www.linkedin.com/posts/k-1", title="Senior Full Stack Developer", level="experienced",
                    job_type="full_time", role_category="software")
    for i, t in enumerate(["QA Engineer II", "Senior Odoo Developer", "SAP S/4 HANA ABAP Developer",
                           "Specialist Hardware Engineer", "Embedded SW engineer - EPT2", "Engineering Manager",
                           "Technical Support Engineer 2", "IN_RBIC_PLC & Industry automation engineer"]):
        make_job(url=f"https://www.linkedin.com/posts/x-{i}", title=t, level="experienced", job_type="full_time",
                 role_category="software")
    with session_scope() as s:
        matching.match_user(s, uid)
        assert [m.job_id for m in s.scalars(select(Match).where(Match.user_id == uid))] == [keep]


def test_picked_kinds_and_hidden_words_win():
    from sonar.models import Profile

    uid = make_student(experience_years=3, job_types=["full_time"], roles=["software"],
                       resume_text="Full-stack engineer. React and Node.")
    qa = make_job(url="https://www.linkedin.com/posts/q-1", title="Senior Automation QA Engineer", level="experienced",
                  job_type="full_time", role_category="software")
    php = make_job(url="https://www.linkedin.com/posts/q-2", title="PHP Full Stack Developer", level="experienced",
                   job_type="full_time", role_category="software")
    with session_scope() as s:
        p = s.get(Profile, uid)
        p.tracks, p.hidden_words = ["web", "qa"], ["php"]
        matching.match_user(s, uid)
        ids = {m.job_id for m in s.scalars(select(Match).where(Match.user_id == uid))}
        assert qa in ids and php not in ids


def test_skills_list_mentions_dont_make_a_qa_engineer():
    from sonar.tracks import infer_tracks

    resume = ("Akshat. Full-stack engineer.\nSkills: React, Svelte, Go, Postgres, Jest testing, Playwright testing, "
              "code quality, Android basics, AWS.\nAngel One: built web app, React, Node backend, API, LLM features, AI.")
    kinds = infer_tracks(resume, "Full-stack engineer with 4+ years building web products. Ships LLM features.")
    assert "fullstack" in kinds and "ai" in kinds and "qa" not in kinds and "mobile" not in kinds


def test_frontend_engineer_with_node_in_skills_never_gets_nodejs_backend_jobs():
    from sonar import career

    fe_resume = (
        "Rohan Verma — Senior Frontend Engineer\n"
        "Experience\n"
        "Senior Frontend Engineer at Razorpay (2023 - Present)\n"
        "- Built React and TypeScript merchant dashboard and payment checkout UI.\n"
        "- Led the design system component library and improved Core Web Vitals (LCP) by 38%.\n"
        "- Collaborated with backend team and integrated with REST APIs.\n"
        "Frontend Developer at Paytm (2021 - 2023)\n"
        "- Developed responsive SPA views in React, Redux, and Next.js for consumer payments.\n"
        "Skills\n"
        "React, TypeScript, JavaScript, Next.js, CSS, Redux, Node.js, MongoDB, Docker, Jest\n"
    )
    cp = career.analyze_resume(fe_resume)
    assert cp["primary_track"] == "frontend"
    assert cp["tracks"] == ["frontend"]
    assert "fintech" in cp["domains"]
    assert "ui_components" in cp["work_themes"]
    assert "web_performance" in cp["work_themes"]
    assert "react" in cp["core_skills"] and "typescript" in cp["core_skills"]
    # Node.js appeared only in Skills, so it must be secondary — NOT core!
    assert "node.js" not in cp["core_skills"] and "node.js" in cp["secondary_skills"]

    uid = make_student(
        experience_years=4, job_types=["full_time"], roles=["software"],
        skills=["react", "typescript", "node.js", "mongodb"],
        resume_text=fe_resume,
    )
    node_title = make_job(
        url="https://www.linkedin.com/posts/fe-node-1",
        title="Senior Node.js Developer",
        company="HealthCorp",
        role_category="software", job_type="full_time", level="experienced", min_years=3,
        skills=["node.js", "mongodb", "express"],
        summary="Build REST APIs, backend microservices, and worker queues using Node.js and MongoDB.",
    )
    generic_be = make_job(
        url="https://www.linkedin.com/posts/fe-node-2",
        title="Software Engineer",
        company="HealthCorp",
        role_category="software", job_type="full_time", level="experienced", min_years=3,
        skills=["node.js", "postgresql", "redis"],
        summary="Own backend microservices, distributed queues in Kafka, and PostgreSQL schema design in Node.js.",
    )
    fe_fintech = make_job(
        url="https://www.linkedin.com/posts/fe-good-1",
        title="Senior Frontend Engineer",
        company="Groww",
        role_category="software", job_type="full_time", level="experienced", min_years=3,
        skills=["react", "typescript"],
        summary="Own React and TypeScript trading UI, design system components, and Core Web Vitals in fintech.",
    )
    fe_different_stack = make_job(
        url="https://www.linkedin.com/posts/fe-good-2",
        title="Frontend Engineer",
        company="LearnCo",
        role_category="software", job_type="full_time", level="experienced", min_years=3,
        skills=["vue", "css"],
        summary="Build responsive UI components, design system, and frontend architecture for our edtech platform.",
    )
    with session_scope() as s:
        matching.match_user(s, uid)
        rows = {m.job_id: m for m in s.scalars(select(Match).where(Match.user_id == uid))}
        # Both Node.js backend roles are rejected despite 'node.js' being in skills!
        assert node_title not in rows
        assert generic_be not in rows
        # Both frontend roles match — fintech + matching stack + matching work ranks highest!
        assert fe_fintech in rows and fe_different_stack in rows
        assert rows[fe_fintech].score > rows[fe_different_stack].score
        assert any("frontend" in r for r in rows[fe_fintech].reasons)
        assert any("fintech" in r for r in rows[fe_fintech].reasons)
        assert any("similar work" in r for r in rows[fe_fintech].reasons)


def test_backend_engineer_with_react_in_skills_never_gets_frontend_jobs():
    be_resume = (
        "Priya Nair — Backend Engineer\n"
        "Experience\n"
        "Backend Engineer at PhonePe (2022 - Present)\n"
        "- Architected high-throughput payment settlement microservices in Go and PostgreSQL.\n"
        "- Built event-driven Kafka worker queues and Redis caching layer handling 10M daily transactions.\n"
        "Skills\n"
        "Go, PostgreSQL, Redis, Kafka, Microservices, React, HTML, CSS\n"
    )
    uid = make_student(
        experience_years=4, job_types=["full_time"], roles=["software"],
        skills=["go", "postgresql", "react"],
        resume_text=be_resume,
    )
    fe_job = make_job(
        url="https://www.linkedin.com/posts/be-fe-1",
        title="Senior React Frontend Engineer",
        role_category="software", job_type="full_time", level="experienced", min_years=3,
        skills=["react", "typescript", "css"],
        summary="Build responsive React UI components and design systems.",
    )
    be_fintech = make_job(
        url="https://www.linkedin.com/posts/be-good-1",
        title="Backend Engineer",
        company="Razorpay",
        role_category="software", job_type="full_time", level="experienced", min_years=3,
        skills=["go", "postgresql", "kafka"],
        summary="Build distributed payment microservices, Kafka pipelines, and PostgreSQL storage for fintech.",
    )
    with session_scope() as s:
        matching.match_user(s, uid)
        ids = {m.job_id for m in s.scalars(select(Match).where(Match.user_id == uid))}
        assert fe_job not in ids
        assert be_fintech in ids


def test_resume_overrides_self_claimed_role_and_keyword_only_matches():
    # Candidate's resume is purely digital marketing — even if they ticked 'software' and typed 'node.js',
    # a software backend job must not match on a single keyword alone.
    mkt_resume = (
        "Ananya Gupta — Performance Marketing Manager\n"
        "Experience\n"
        "Digital Marketing Manager at Nykaa (2022 - Present)\n"
        "- Managed Google Ads and Meta Ads paid acquisition campaigns across e-commerce categories.\n"
        "- Led SEO, conversion rate optimization, and lifecycle email marketing.\n"
        "Skills\n"
        "Google Ads, Meta Ads, SEO, Google Analytics, Node.js\n"
    )
    uid = make_student(
        experience_years=3, job_types=["full_time"],
        roles=["software", "marketing"],
        skills=["node.js", "google ads", "seo"],
        resume_text=mkt_resume,
    )
    swe_job = make_job(
        url="https://www.linkedin.com/posts/mkt-swe-1",
        title="Software Engineer",
        company="InfraCo",
        role_category="software", job_type="full_time", level="experienced", min_years=2,
        skills=["node.js", "kubernetes", "grpc"],
        summary="Build distributed microservices and Kubernetes cloud infrastructure in Node.js.",
    )
    mkt_job = make_job(
        url="https://www.linkedin.com/posts/mkt-good-1",
        title="Performance Marketing Manager",
        company="Meesho",
        role_category="marketing", job_type="full_time", level="experienced", min_years=2,
        skills=["google ads", "seo"],
        summary="Own paid acquisition, SEO, and conversion rate optimization for our e-commerce marketplace.",
    )
    with session_scope() as s:
        matching.match_user(s, uid)
        rows = {m.job_id: m for m in s.scalars(select(Match).where(Match.user_id == uid))}
        assert swe_job not in rows
        assert mkt_job in rows
        assert rows[mkt_job].score >= 80
        assert any("e-commerce" in r for r in rows[mkt_job].reasons)


def test_merge_ai_resume_preserves_holistic_fields():
    from sonar import ai, career

    resume = (
        "Dev Patel — Frontend Engineer\n"
        "Experience\n"
        "Frontend Engineer at Zerodha (2022 - Present): Built React/TypeScript trading charts and design system.\n"
        "Skills: React, TypeScript, Node.js, Python\n"
    )
    ai_prof = ai.ResumeProfile(
        name="Dev Patel",
        years_experience=3,
        skills=["react", "typescript", "node.js", "python"],
        core_skills=["react", "typescript"],
        secondary_skills=["node.js", "python"],
        suggested_roles=["software"],
        primary_track="frontend",
        tracks=["frontend"],
        domains=["fintech"],
        work_themes=["ui_components", "interactive_viz"],
        summary="Frontend engineer with 3 years in fintech building React trading UIs.",
    )
    merged = career.merge_ai_resume(resume, ai_prof)
    assert merged["source"] == "ai"
    assert merged["primary_track"] == "frontend"
    assert merged["tracks"] == ["frontend"]
    assert "fintech" in merged["domains"]
    assert "ui_components" in merged["work_themes"] and "interactive_viz" in merged["work_themes"]
    assert merged["core_skills"] == ["react", "typescript"]
    assert "node.js" in merged["secondary_skills"] and "node.js" not in merged["core_skills"]


def test_fullstack_dev_never_gets_vb6_data_engineer_lead_ds_or_foreign_remote():
    """Regression test for real bad matches: a 3-year React/TypeScript/Node full-stack dev
    must NOT match VB6/.NET Costa Rica remote, Hadoop/PySpark Data Engineer, Lead Data Scientist,
    or Canada Policy Analyst — while matching real React/TypeScript/Node full-stack roles."""
    resume = (
        "Akshat Singh — Founding Full-Stack Engineer (3 years)\n"
        "Experience\n"
        "SDE-2 Full-Stack Engineer at PrepAngel (2024 - Present)\n"
        "- Built AI-first edtech web app in React, Next.js, TypeScript, SvelteKit and Node.js.\n"
        "- Built REST APIs with Express, MongoDB and PostgreSQL.\n"
        "Skills: React, Next.js, TypeScript, SvelteKit, Vue, Node.js, Express, MongoDB, PostgreSQL\n"
    )
    uid = make_student(
        email="fsdev@example.com",
        experience_years=3,
        roles=["software"],
        tracks=[],
        markets=["india"],
        cities=["Bengaluru"],
        job_types=["full_time"],
        remote_ok=True,
        skills=["react", "next", "vue", "svelte", "javascript"],
        resume_text=resume,
    )
    bad_vb6 = make_job(
        url="https://himalayas.app/jobs/vb6-costa-rica",
        title="[8BP] Engineering Software Developer (VB6 / .NET)",
        company="Software Mind",
        role_category="software", job_type="full_time", level="experienced", min_years=2,
        market="global", location="Costa Rica (Remote)", cities=[], remote=True,
        skills=["c#", ".net", "sql server", "azure"],
        summary="Join our IT applications team working with VB6, C#, .NET, SQL Server and Azure.",
        raw_text="Engineering Software Developer (VB6 / .NET). Costa Rica (Remote). C#, SQL Server, Azure.",
    )
    bad_vb6_india = make_job(
        url="https://linkedin.com/posts/vb6-india",
        title="Software Developer (VB6 / .NET / C#)",
        company="LegacyCorp",
        role_category="software", job_type="full_time", level="experienced", min_years=2,
        market="india", location="Bengaluru", cities=["Bengaluru"], remote=False,
        skills=["c#", ".net", "sql server"],
        summary="Maintain VB6 and .NET enterprise apps with C# and SQL Server.",
        raw_text="Hiring Software Developer (VB6 / .NET / C#) in Bengaluru.",
    )
    bad_de = make_job(
        url="https://linkedin.com/posts/direct-hire-de",
        title="Data Engineer",
        company="Direct Hire",
        role_category="data", job_type="full_time", level="experienced", min_years=2,
        market="india", location="Bengaluru", cities=["Bengaluru"], remote=False,
        skills=["pyspark", "hadoop", "apache spark", "python"],
        summary="Hiring Hadoop Spark PySpark Python Data Engineer in Bengaluru.",
        raw_text="#dataengineer #pyspark #hadoop #apachespark WE ARE HIRING HADOOP SPARK PYTHON DEVELOPER",
    )
    bad_ds = make_job(
        url="https://linkedin.com/posts/lead-ds-genai",
        title="Leaddatascientist Generativeai",
        company="Sam H. Baboli, PhD",
        role_category="software", job_type="full_time", level="experienced", min_years=3,
        market="global", location="Remote (Worldwide)", cities=[], remote=True,
        skills=["python", "statistical modelling", "mlops", "llmops", "llm"],
        summary="Lead Data Scientist building MLOps and statistical modelling pipelines.",
        raw_text="#leaddatascientist #generativeai #mlops Lead Data Scientist Python MLOps",
    )
    bad_policy = make_job(
        url="https://himalayas.app/jobs/nunavut-policy",
        title="Senior Policy Analyst",
        company="Government of Nunavut",
        role_category="data", job_type="full_time", level="experienced", min_years=2,
        market="global", location="Canada (Remote)", cities=[], remote=True,
        skills=["policy-analyst", "housing-analyst"],
        summary="Senior Policy Analyst for housing policy in Nunavut, Canada.",
        raw_text="Government of Nunavut Senior Policy Analyst Canada Remote",
    )
    good_fs = make_job(
        url="https://linkedin.com/posts/good-fullstack-blr",
        title="Full-Stack Engineer (React / Node.js / TypeScript)",
        company="BuildFast AI",
        role_category="software", job_type="full_time", level="experienced", min_years=2,
        market="india", location="Bengaluru", cities=["Bengaluru"], remote=True,
        skills=["react", "typescript", "node.js", "next.js", "postgresql"],
        summary="Build AI-powered web product features end-to-end in React, Next.js, TypeScript and Node.js.",
        raw_text="Hiring Full-Stack Engineer in Bengaluru. Stack: React, TypeScript, Next.js, Node.js, PostgreSQL.",
    )
    with session_scope() as s:
        matching.match_user(s, uid)
        rows = {m.job_id: m for m in s.scalars(select(Match).where(Match.user_id == uid))}
        assert bad_vb6 not in rows
        assert bad_vb6_india not in rows
        assert bad_de not in rows
        assert bad_ds not in rows
        assert bad_policy not in rows
        assert good_fs in rows and rows[good_fs].score >= 70


def test_rematch_does_not_count_or_auto_apply_existing_matches(monkeypatch):
    from sonar.models import Profile

    uid = make_student(experience_years=0, apply_mode="auto", auto_apply_min_score=0)
    job_id = make_job(direct_email="hr@swiggy.in")
    with session_scope() as s:
        assert matching.match_user(s, uid) == 1
        s.scalars(select(Match).where(Match.user_id == uid)).one().status = "skipped"
    with session_scope() as s:
        s.execute(Task.__table__.delete())
        assert matching.match_user(s, uid) == 0
        assert not s.scalars(select(Task).where(Task.kind == "auto_apply")).all()


def test_user_lane_skips_background_work():
    from sonar.queue import BACKGROUND_KINDS, claim_one, requeue_stale

    with session_scope() as s:
        enqueue(s, "scrape_linkedin", {})
        enqueue(s, "send_application", {"application_id": 1})
    assert claim_one(None, BACKGROUND_KINDS)["kind"] == "send_application"
    assert claim_one(BACKGROUND_KINDS)["kind"] == "scrape_linkedin"
    assert requeue_stale(all_running=True) == 2


def _start_path(sent):
    url = sent[-1]["links"][0]["url"]
    return url[url.index("/start?"):]


def test_setup_link_connects_chat_and_says_hello(sent_telegram):
    from tests.test_web import login
    from sonar.web.app import create_app
    from fastapi.testclient import TestClient

    # Signed out: tap Set up, sign in, the chat says hello and points at the last step.
    bot.handle(Inbound("telegram", "999", "Aarav", text="hi"))
    drain()
    c = TestClient(create_app())
    assert c.get(_start_path(sent_telegram), follow_redirects=False).headers["location"].startswith("/login")
    login(c, "new@x.com")
    drain()
    assert "upload your resume" in sent_telegram[-1]["text"]

    # Already signed in on this browser: the chat links right away, no login round trip.
    bot.handle(Inbound("telegram", "888", "Diya", text="hi"))
    drain()
    c2 = TestClient(create_app())
    login(c2, "other@x.com")
    r = c2.get(_start_path(sent_telegram), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] in ("/app", "/app/onboarding")
    drain()
    assert sent_telegram[-1]["text"].startswith("Connected.")
    with session_scope() as s:
        assert s.scalars(select(ChannelLink).where(ChannelLink.external_id == "888")).one().user_id
