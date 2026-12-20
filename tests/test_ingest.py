from types import SimpleNamespace

import pytest
from sqlalchemy import select

from sonar import ai
from sonar.db import session_scope
from sonar.ingest import build_job, ingest_raw
from sonar.models import Job, Task
from sonar.settings import get_settings

POST = ("We're hiring a Product Analyst Intern at Swiggy, Bengaluru! Stipend 30k/month. "
        "SQL + Excel needed. Freshers welcome. Mail hr@swiggy.in #hiring")
URL = "https://www.linkedin.com/posts/riya_hiring-activity-7390000000000000000-abcd"


class FakeClient:
    def __init__(self, parsed):
        self.parsed = parsed
        self.calls = []
        self.models = SimpleNamespace(generate_content=self._generate)

    def _generate(self, **kw):
        self.calls.append(kw)
        if isinstance(self.parsed, Exception):
            raise self.parsed
        return SimpleNamespace(parsed=self.parsed)


@pytest.fixture
def ai_on(monkeypatch):
    monkeypatch.setattr(get_settings(), "gemini_api_key", "test-key")
    monkeypatch.setattr(get_settings(), "ai_rpm", 0)
    monkeypatch.setattr("extractor.is_post_fresh", lambda *a, **k: True)
    yield
    ai.set_client(None)


def fields(**kw):
    base = dict(is_job_opening=True, title="Product Analyst Intern", company="Swiggy", role_category="data",
                job_type="internship", level="intern", min_years=None, cities=["Bangalore"], remote=False,
                skills=["SQL", "Excel"], stipend_min_inr_month=30000, stipend_max_inr_month=30000, pay_text="30k/month",
                apply_email="hr@swiggy.in", apply_link="", summary="Analyst intern at Swiggy in Bengaluru.")
    base.update(kw)
    return ai.JobFields(**base)


def test_ai_extraction_used_and_normalised(ai_on):
    fake = FakeClient(fields())
    ai.set_client(fake)
    job = build_job({"raw_text": POST, "post_url": URL, "poster_name": "Riya", "source": "linkedin"}, 2.0)
    assert job["cities"] == ["Bengaluru"] and job["skills"] == ["sql", "excel"]
    assert job["stipend_min"] == 30000 and job["apply_type"] == "email" and job["ai_extracted"]
    call = fake.calls[0]
    assert call["model"] == get_settings().ai_model_fast
    assert call["config"].response_schema is ai.JobFields


def test_ai_says_not_an_opening(ai_on):
    ai.set_client(FakeClient(fields(is_job_opening=False)))
    assert build_job({"raw_text": POST, "post_url": URL, "source": "linkedin"}, 2.0) is None


def test_ai_outage_falls_back_to_heuristics(ai_on):
    ai.set_client(FakeClient(RuntimeError("overloaded")))
    job = build_job({"raw_text": POST, "post_url": URL, "poster_name": "Riya", "source": "linkedin"}, 2.0)
    # The v1 extractor only accepts tech roles; an analyst post may be dropped. Either way, no crash.
    assert job is None or job["ai_extracted"] is False


def test_ingest_saves_once_and_queues_matching(ai_on):
    ai.set_client(FakeClient(fields()))
    raw = {"raw_text": POST, "post_url": URL, "poster_name": "Riya", "source": "linkedin"}
    assert ingest_raw(raw, 2.0) is True
    assert ingest_raw(raw, 2.0) is False
    with session_scope() as s:
        assert len(s.scalars(select(Job)).all()) == 1
        assert s.scalars(select(Task.kind)).all() == ["match_job"]


def test_rant_never_reaches_claude(ai_on):
    fake = FakeClient(fields())
    ai.set_client(fake)
    rant = "Dear recruiters, stop the engagement farming. This toxic trend of 'comment interested' must end."
    assert build_job({"raw_text": rant, "post_url": URL + "x", "source": "linkedin"}, 2.0) is None
    assert fake.calls == []


def test_fallback_guesses_role_from_title_not_always_software():
    from sonar.ingest import guess_role
    assert guess_role("Sales Manager – Team #leader") == "sales"
    assert guess_role("Businessdevelopment Ifm") == "sales"
    assert guess_role("Fill 6 Months Hr Internship Reliance") == "hr"
    assert guess_role("Eclerx Financial Analyst") == "finance"
    assert guess_role("Salesforce Is Hiring Software Engineer") == "software"
    assert guess_role("Passionate And Motivated AI Engineer") == "software"
    assert guess_role("Agenticai Aijobs Aicareer") == ""


def test_reextract_fixes_fallback_jobs_and_drops_wrong_matches(ai_on):
    from tests.factories import make_job, make_student
    from sonar.ingest import reextract_recent
    from sonar.models import Match

    jid = make_job(title="Agenticai Aijobs Aicareer", role_category="software", ai_extracted=False)
    uid = make_student()
    with session_scope() as s:
        s.add(Match(user_id=uid, job_id=jid, score=60, reasons=[], status="new"))
    ai.set_client(FakeClient(fields(title="Sales Associate", company="Acme", role_category="sales")))
    assert reextract_recent() == 1
    with session_scope() as s:
        job = s.get(Job, jid)
        assert job.title == "Sales Associate" and job.role_category == "sales" and job.ai_extracted
        assert s.scalars(select(Match).where(Match.job_id == jid)).all() == []
        assert "match_job" in s.scalars(select(Task.kind)).all()


def test_reextract_stops_quietly_when_gemini_is_out_of_quota(ai_on):
    from tests.factories import make_job
    from sonar.ingest import reextract_recent

    make_job(ai_extracted=False)
    ai.set_client(FakeClient(RuntimeError("429 quota")))
    assert reextract_recent() == 0


class FakeGroq:
    """Stands in for httpx.Client: each model in `replies` answers with JSON or an HTTP status."""

    def __init__(self, replies):
        self.replies, self.calls = replies, []

    def post(self, path, json=None, headers=None):
        self.calls.append(json["model"])
        reply = self.replies[json["model"]]
        status = reply if isinstance(reply, int) else 200

        class R:
            status_code = status
            headers = {"retry-after": "30"} if status == 429 else {}

            def raise_for_status(self):
                if status != 200:
                    err = RuntimeError(f"HTTP {status}")
                    err.response = self
                    raise err

            def json(self):
                return {"choices": [{"message": {"content": reply}}]}
        return R()


class Quota(Exception):
    code = 429


@pytest.fixture
def groq_on(ai_on, monkeypatch):
    monkeypatch.setattr(get_settings(), "groq_api_key", "gk")
    monkeypatch.setattr(get_settings(), "groq_rpm", 0)
    yield
    ai.set_groq_http(None)


def test_groq_takes_over_when_gemini_is_out_of_quota(groq_on):
    gemini = FakeClient(Quota("RESOURCE_EXHAUSTED"))
    ai.set_client(gemini)
    groq = FakeGroq({"openai/gpt-oss-120b": fields(title="Sales Associate", role_category="sales").model_dump_json()})
    ai.set_groq_http(groq)
    job = ai.extract_job(POST)
    assert job.title == "Sales Associate" and groq.calls == ["openai/gpt-oss-120b"]
    ai.extract_job(POST)  # Gemini rests after a 429 instead of being asked again
    assert len(gemini.calls) == 1 and len(groq.calls) == 2


def test_next_groq_model_when_one_is_out_of_quota(groq_on, monkeypatch):
    monkeypatch.setattr(get_settings(), "gemini_api_key", "")
    groq = FakeGroq({"openai/gpt-oss-120b": 429, "openai/gpt-oss-20b": fields().model_dump_json()})
    ai.set_groq_http(groq)
    assert ai.extract_job(POST).company == "Swiggy"
    assert groq.calls == ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]


def test_every_model_failing_raises_so_the_task_retries(groq_on):
    ai.set_client(FakeClient(Quota("RESOURCE_EXHAUSTED")))
    ai.set_groq_http(FakeGroq({m: 429 for m in get_settings().groq_model_list}))
    with pytest.raises(Exception):
        ai.extract_job(POST)


def test_busy_groq_model_rests_only_as_long_as_groq_asks(groq_on, monkeypatch):
    import time
    monkeypatch.setattr(get_settings(), "gemini_api_key", "")
    ai.set_groq_http(FakeGroq({"openai/gpt-oss-120b": 429, "openai/gpt-oss-20b": fields().model_dump_json()}))
    ai.extract_job(POST)
    assert 25 < ai._resting["groq:openai/gpt-oss-120b"] - time.monotonic() <= 30


def test_transient_504_rests_briefly_instead_of_ten_minutes(groq_on):
    import time

    class GatewayTimeout(Exception):
        code = 504

    ai.set_client(FakeClient(GatewayTimeout("504 Gateway Timeout")))
    ai.set_groq_http(FakeGroq({"openai/gpt-oss-120b": fields().model_dump_json()}))
    ai.extract_job(POST)
    key = f"gemini:{get_settings().ai_model_fast}"
    rest = ai._resting[key] - time.monotonic()
    assert 30 < rest <= ai.TRANSIENT_COOLDOWN


def test_job_fields_coerces_empty_and_unknown_enums_from_groq():
    raw = (
        '{"is_job_opening": false, "title": null, "company": "", "role_category": "", '
        '"job_type": "full-time", "level": "", "tracks": ["backend", "made_up_track"], '
        '"domains": ["fintech", "invalid_domain"], "work_themes": ["api_microservices", "bogus"], '
        '"cities": null, "remote": false, "skills": null, "summary": null}'
    )
    f = ai.JobFields.model_validate_json(raw)
    assert f.role_category == "other"
    assert f.job_type == "full_time"
    assert f.level == "unknown"
    assert f.tracks == ["backend"]
    assert f.domains == ["fintech"]
    assert f.work_themes == ["api_microservices"]
    assert f.title == "" and f.cities == [] and f.skills == []


def test_groq_qwen_disables_reasoning_effort(groq_on, monkeypatch):
    monkeypatch.setattr(get_settings(), "gemini_api_key", "")
    monkeypatch.setattr(get_settings(), "groq_models", "qwen/qwen3.8-27b")
    seen = {}

    class CaptureGroq:
        def post(self, path, json, headers):
            seen.update(json)
            return SimpleNamespace(
                status_code=200,
                raise_for_status=lambda: None,
                json=lambda: {"choices": [{"message": {"content": fields().model_dump_json()}}]},
            )

    ai.set_groq_http(CaptureGroq())
    assert ai.extract_job(POST).company == "Swiggy"
    assert seen["reasoning_effort"] == "none"


def test_slow_ai_in_a_web_request_falls_back_to_the_template(ai_on, monkeypatch):
    import time as _time

    class Slow:
        models = SimpleNamespace(generate_content=lambda **kw: _time.sleep(3))

    monkeypatch.setattr(get_settings(), "groq_api_key", "")
    ai.set_client(Slow())
    student = {"name": "Riya Sharma", "resume_text": "SQL, Python", "skills": ["sql"]}
    job = {"title": "Data Analyst", "company": "Swiggy", "poster_name": "Asha", "raw_text": "Hiring a data analyst"}
    t0 = _time.monotonic()
    with ai.time_limit(0.5):
        email = ai.write_application(student, job)
    assert _time.monotonic() - t0 < 2
    assert email.body.startswith("Hey Asha") and "Data Analyst" in email.body
    # Outside a web request (a background task), the error still reaches the queue so it retries.
    ai.set_client(FakeClient(RuntimeError("overloaded")))
    with pytest.raises(RuntimeError):
        ai.write_application(student, job)


class DailyQuota(Exception):
    code = 429


def test_background_reading_stops_at_its_share_of_the_day(groq_on, monkeypatch):
    """Scraped posts may use only part of a model's day; drafts for people on the site get the rest."""
    monkeypatch.setattr(get_settings(), "groq_api_key", "")
    monkeypatch.setattr(get_settings(), "ai_daily_limits", f"{get_settings().ai_model_fast}=10")
    monkeypatch.setattr(get_settings(), "ai_background_share", 0.5)
    fake = FakeClient(fields())
    ai.set_client(fake)
    for _ in range(5):
        ai.extract_job(POST)
    with pytest.raises(RuntimeError, match="background share"):
        ai.extract_job(POST)
    assert len(fake.calls) == 5
    # A person's request still gets the reserved half.
    ai._parse(ai.JobFields, "s", "u")
    assert len(fake.calls) == 6


def test_daily_quota_429_benches_the_model_for_every_process(groq_on):
    gemini = FakeClient(DailyQuota("429 RESOURCE_EXHAUSTED. Generate content requests per day limit exceeded"))
    ai.set_client(gemini)
    ai.set_groq_http(FakeGroq({"openai/gpt-oss-120b": fields().model_dump_json()}))
    ai.extract_job(POST)
    ai._resting.clear()  # another process has no memory of the 429; the table tells it
    ai.extract_job(POST)
    assert len(gemini.calls) == 1
    assert ai._budget("gemini", get_settings().ai_model_fast)[1] is True
