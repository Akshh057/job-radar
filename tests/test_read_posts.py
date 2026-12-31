"""Social posts are found once, read once, several to an AI call, LinkedIn's first."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from sonar import ai, ingest, tasks
from sonar.db import session_scope
from sonar.models import Job, SeenPost, Task

NOW = datetime.now(timezone.utc)
WARDEN = "WE ARE HIRING! Agaram Foundation is looking for a Female Hostel Warden in Chennai. Any degree. Send your resume."


def _post(n, text=WARDEN, source="linkedin", **kw):
    return {"post_url": f"https://www.linkedin.com/posts/p{n}" if source == "linkedin" else f"https://bsky.app/profile/a/post/{n}",
            "raw_text": f"{text} Ref {n}", "poster_name": "Priya", "poster_headline": "HR", "poster_url": "", "source": source, "posted_at": NOW, **kw}


@pytest.fixture
def reader(monkeypatch):
    """The AI: reads whatever `answer` makes of each post; keeps the batches it was given."""
    from sonar.settings import get_settings

    monkeypatch.setattr(type(get_settings()), "ai_enabled", property(lambda self: True))
    state = {"batches": [], "answer": lambda i, p: ai.JobFields(is_job_opening=True, title=f"Hostel Warden {p['post_url'][-1]}",
                                                                company=f"Agaram {p['post_url'][-1]}", cities=["Chennai"])}

    def extract(posts):
        state["batches"].append([p["post_url"] for p in posts])
        out = {i: state["answer"](i, p) for i, p in enumerate(posts)}
        return {i: f for i, f in out.items() if f is not None}

    monkeypatch.setattr(ai, "extract_jobs", extract)
    return state


def _jobs():
    with session_scope() as s:
        return s.scalars(select(Job.title).order_by(Job.title)).all()


def test_five_posts_in_one_call_and_linkedin_before_bluesky(reader):
    for n in range(3):
        assert ingest.park(_post(n, source="bluesky"))
    for n in range(3, 7):
        assert ingest.park(_post(n))
    assert ingest.read_waiting() == 7
    first, second = reader["batches"]
    assert len(first) == 5 and sum("linkedin" in u for u in first) == 4 and len(second) == 2
    assert ingest.read_waiting() == 0 and len(reader["batches"]) == 2


def test_a_post_that_is_no_job_is_never_fetched_or_read_again(reader):
    reader["answer"] = lambda i, p: ai.JobFields(is_job_opening=False)
    ingest.park(_post(1))
    ingest.read_waiting()
    assert _jobs() == [] and ingest.post_seen(_post(1)["post_url"])
    assert not ingest.park(_post(1))
    tasks._fan_out([_post(1), _post(2)], "linkedin")
    with session_scope() as s:
        assert [t.payload["post_url"][-1] for t in s.scalars(select(Task).where(Task.kind == "ingest_post"))] == ["2"]


def test_when_the_ai_has_no_reads_left_posts_wait_instead_of_being_lost(reader):
    real = reader["answer"]

    def out(i, p):
        raise RuntimeError("daily background share used")

    reader["answer"] = out
    ingest.park(_post(1))
    ingest.park(_post(2, text="Acme is hiring a Backend Engineer in Pune. Send your resume to hr@acme.com."))
    ingest.read_waiting()
    assert len(_jobs()) == 1  # the rules know engineers, not wardens
    reader["answer"] = real
    assert ingest.read_waiting() == 1
    assert any("Warden" in t for t in _jobs())


def test_words_the_old_filter_missed_are_read_and_other_talk_is_not():
    assert ingest.park(_post(1, text="Looking to hire AI-native growth interns for Pocket FM Europe."))
    assert ingest.park(_post(2, text="We have urgent opening for Technical Sales in Noida. Salary 30k to 40k."))
    assert not ingest.park(_post(3, text="Pleased to be a co-author on this paper about CTE prevention."))
    assert ingest.post_seen(_post(3)["post_url"])


def test_a_post_the_model_skips_is_asked_again_then_dropped(reader):
    reader["answer"] = lambda i, p: None
    ingest.park(_post(1))
    for _ in range(4):
        ingest.read_waiting()
    assert len(reader["batches"]) == 3
    with session_scope() as s:
        assert not s.scalar(select(SeenPost.waiting))


def test_old_posts_stop_waiting(reader):
    ingest.park(_post(1))
    with session_scope() as s:
        s.scalar(select(SeenPost)).seen_at = NOW - timedelta(days=4)
    assert ingest.read_waiting() == 0 and reader["batches"] == []


def test_a_batch_answer_goes_to_the_right_post(monkeypatch):
    def parse(schema, system, user, **kw):
        assert "=== POST 2 ===" in user
        return schema.model_validate({"jobs": [{"post": 2, "is_job_opening": True, "title": "Second"}, {"post": 1, "is_job_opening": False},
                                               {"post": 9, "is_job_opening": True}]})

    monkeypatch.setattr(ai, "_parse", parse)
    got = ai.extract_jobs([_post(1), _post(2)])
    assert set(got) == {0, 1} and got[1].title == "Second" and not got[0].is_job_opening


def test_abroad_searches_run_once_an_hour(monkeypatch):
    from sonar.sources import scrape

    monkeypatch.setattr(scrape, "_abroad_at", float("-inf"))
    first, second = scrape._linkedin_round(), scrape._linkedin_round()
    assert len(first) > len(second) > 20 and second == first[:len(second)]


def test_decoded_links_survive_a_restart(monkeypatch, tmp_path):
    from scrapers import linkedin_scraper as ls

    asked = []
    monkeypatch.setattr(ls, "_DECODED_FILE", str(tmp_path / "g.tsv"))
    monkeypatch.setattr(ls.googlenewsdecoder, "gnewsdecoder", lambda u: asked.append(u) or {"success": True, "decoded_url": "https://x/" + u})
    for _ in range(2):  # the second round starts with an empty memory
        monkeypatch.setattr(ls, "_DECODED", {})
        monkeypatch.setattr(ls, "_decoded_read", False)
        assert ls.decode_gnews("a") == "https://x/a"
    assert asked == ["a"]
