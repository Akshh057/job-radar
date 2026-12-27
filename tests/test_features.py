"""Plans, Apply for me, scam check, interview feedback, saved jobs, account deletion."""

from datetime import datetime, timezone

from sqlalchemy import func, select

from sonar.channels import bot
from sonar.channels.base import Inbound
from sonar.db import session_scope
from sonar.ingest import build_job
from sonar.models import Application, InterviewInvite, Profile, SavedJob, Task, User
from sonar.scam import scam_reasons
from sonar.services import actions, gmail, plans
from sonar.settings import get_settings

from tests.conftest import drain
from tests.factories import make_job, make_student
from tests.test_web import client, login, make_opening  # noqa: F401  (fixture)


def test_apply_for_me_sends_without_a_draft_step(sent_telegram, monkeypatch):
    make_student(gmail=True)
    job_id = make_job()
    sends = []
    monkeypatch.setattr(gmail, "send", lambda s, *a, **k: sends.append(a) or gmail.Sent("m1", "t1"))
    bot.handle(Inbound("telegram", "1001", data=f"af:{job_id}"))
    drain()
    assert len(sends) == 1
    with session_scope() as s:
        assert s.scalars(select(Application)).one().status == "sent"


def test_free_allowance_then_trial_lifts_it(sent_telegram, monkeypatch):
    monkeypatch.setattr(get_settings(), "trial_days", 1)
    monkeypatch.setattr(get_settings(), "free_applies_per_day", 0)
    uid = make_student(gmail=True)
    job_id = make_job()
    monkeypatch.setattr(gmail, "send", lambda *a, **k: gmail.Sent("m1", "t1"))
    with session_scope() as s:
        actions.apply_now(s, uid, job_id, approved=True)
    drain()
    with session_scope() as s:
        assert s.scalars(select(Application)).one().status == "queued"  # deferred to tomorrow
    offer = [m for m in sent_telegram if "free applications" in m["text"]]
    assert offer and offer[0]["buttons"][0]["data"] == "tr:"

    bot.handle(Inbound("telegram", "1001", data="tr:"))
    drain()
    assert "unlimited applications are on" in sent_telegram[-1]["text"]
    with session_scope() as s:
        u = s.get(User, uid)
        assert plans.effective_plan(u) == "trial" and plans.daily_limit(u) == get_settings().max_auto_applies_per_day
        assert "already used" in plans.start_trial(u) or "already on unlimited" in plans.start_trial(u)


def test_scam_posts_are_dropped(monkeypatch):
    monkeypatch.setattr("extractor.is_post_fresh", lambda *a, **k: True)
    assert scam_reasons("We're hiring interns! Registration fee Rs 499, refundable deposit.")
    assert scam_reasons("Work from home and earn ₹5000 per day, daily payout")
    assert scam_reasons("Hiring at TCS", company="TCS", apply_email="tcs.hr.jobs@gmail.com")
    assert not scam_reasons("We're hiring a Product Analyst Intern in Bengaluru. Mail hr@startup.in")
    assert not scam_reasons("Hiring", company="Tiny Startup", apply_email="founder@gmail.com")
    raw = {"raw_text": "We are hiring data entry operators! Joining fee 999. Earn 3000 per day. #hiring",
           "post_url": "https://www.linkedin.com/posts/x-activity-7390000000000000001-ab", "source": "linkedin"}
    assert build_job(raw, 2.0) is None


def test_not_selected_student_gets_the_reason(client, sent_telegram):
    sid = make_student(email="riya@example.com")
    login(client, "hr@zepto.example", role="company", name="Zepto HR")
    client.post("/company/setup", data={"name": "Zepto"})
    r = make_opening(client)
    oid = int(r.headers["location"].rsplit("/", 1)[1])
    client.post(f"/company/openings/{oid}/invite", data={"student_id": sid, "slots": ["2099-01-05T11:00"]})
    with session_scope() as s:
        inv = s.scalars(select(InterviewInvite)).one()
        inv.status = "booked"
        inv.booked_slot = datetime(2099, 1, 5, 5, 30, tzinfo=timezone.utc)
        inv_id = inv.id
    # Too short a reason is refused: the point is useful feedback.
    client.post(f"/company/invites/{inv_id}/outcome", data={"outcome": "not_selected", "feedback": "no"})
    with session_scope() as s:
        assert s.get(InterviewInvite, inv_id).outcome == ""
    reason = "We picked someone who had run a growth experiment end to end."
    client.post(f"/company/invites/{inv_id}/outcome", data={"outcome": "not_selected", "feedback": reason})
    drain()
    assert reason in sent_telegram[-1]["text"]


def test_save_and_delete_account(client, tmp_path):
    login(client, "del@example.com")
    with session_scope() as s:
        u = s.scalars(select(User).where(User.email == "del@example.com")).one()
        resume = tmp_path / "r.pdf"
        resume.write_bytes(b"%PDF")
        s.add(Profile(user_id=u.id, roles=[], cities=[], job_types=[], skills=[], resume_text="x",
                      resume_path=str(resume)))
        uid = u.id
    job_id = make_job()
    client.post(f"/app/jobs/{job_id}/save", data={"back": "/app?show=saved"})
    assert "Product Analyst Intern" in client.get("/app?show=saved").text
    client.post("/app/settings/delete", data={"confirm": "nope"})
    with session_scope() as s:
        assert s.get(User, uid)
    client.post("/app/settings/delete", data={"confirm": "delete"})
    with session_scope() as s:
        assert s.get(User, uid) is None
        assert s.scalar(select(func.count()).select_from(SavedJob)) == 0
    assert not resume.exists()


def test_rate_limiter_blocks_past_rpm(monkeypatch):
    from sonar import ai

    clock = [0.0]
    slept = []
    monkeypatch.setattr(ai.time, "monotonic", lambda: clock[0])

    def fake_sleep(sec):
        slept.append(sec)
        clock[0] += sec

    monkeypatch.setattr(ai.time, "sleep", fake_sleep)
    lim = ai._RateLimiter()
    for _ in range(3):
        lim.wait(3)
    assert not slept
    lim.wait(3)
    assert slept and round(sum(slept)) == 60


def test_listed_board_job_never_uses_description_email(monkeypatch):
    from sonar.sources.boards import _raw, is_candidate, is_entry

    assert is_candidate("Software Engineer Intern", "Bengaluru, India")
    assert is_candidate("Senior Software Engineer", "Bengaluru")  # every level is kept now
    assert is_candidate("Software Engineer Intern", "San Francisco, CA")  # US, UK/Europe & Remote are kept now
    assert not is_candidate("Software Engineer Intern", "Dubai, UAE")
    assert is_entry("Software Engineer Intern") and not is_entry("Senior Software Engineer")
    raw = _raw("greenhouse", "Acme Job Board", "Data Analyst Intern", "Bengaluru, India",
               "https://boards.greenhouse.io/acme/jobs/1",
               "<p>Need accommodations? Email accommodations@acme.com</p>", "2026-11-16T10:00:00Z")
    job = build_job(raw, 2.0)
    assert job["company"] == "Acme" and job["direct_email"] == "" and job["apply_type"] == "link"
    assert job["is_hidden"] is False and job["cities"] == ["Bengaluru"] and job["job_type"] == "internship"
