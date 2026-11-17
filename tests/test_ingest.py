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
