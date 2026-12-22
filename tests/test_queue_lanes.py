"""New posts become jobs while a long scrape is still running, and a long scrape isn't started twice."""

from sqlalchemy import text

from sonar import queue
from sonar.db import session_scope


def _running(kind, minutes):
    with session_scope() as s:
        queue.enqueue(s, kind, {}, dedupe_key=kind)
        s.execute(text("UPDATE tasks SET status='running', locked_at = now() - make_interval(mins => :m) WHERE kind=:k"),
                  {"m": minutes, "k": kind})


def _status(kind):
    with session_scope() as s:
        return s.scalar(text("SELECT status FROM tasks WHERE kind=:k"), {"k": kind})


def test_a_long_scrape_is_not_called_dead():
    _running("scrape_linkedin", 25)
    _running("ingest_post", 25)
    queue.requeue_stale()
    assert _status("scrape_linkedin") == "running"
    assert _status("ingest_post") == "queued"


def test_a_scrape_that_really_died_goes_back():
    _running("scrape_linkedin", 90)
    queue.requeue_stale()
    assert _status("scrape_linkedin") == "queued"


def test_ingest_has_its_own_lane():
    assert "ingest_post" in queue.INGEST_KINDS and not set(queue.INGEST_KINDS) & set(queue.SCRAPE_KINDS)
    with session_scope() as s:
        queue.enqueue(s, "scrape_linkedin", {})
        queue.enqueue(s, "ingest_post", {"post_url": "x"})
    assert queue.claim_one(queue.INGEST_KINDS)["kind"] == "ingest_post"


def test_pings_never_hold_up_a_scrape():
    with session_scope() as s:
        queue.enqueue(s, "index_job", {"job_id": "x"})
        queue.enqueue(s, "scrape_linkedin", {})
    assert queue.claim_one(queue.SCRAPE_KINDS)["kind"] == "scrape_linkedin"
    assert queue.claim_one(queue.PING_KINDS)["kind"] == "index_job"
