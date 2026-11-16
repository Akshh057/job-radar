"""Postgres-backed task queue.

Why not Redis/Celery: one fewer service to run, and enqueueing happens in the same
transaction as the data change that caused it, so a task can never exist for a row
that was rolled back (or vice versa). `FOR UPDATE SKIP LOCKED` lets any number of
worker processes pull from the table without stepping on each other. If this ever
becomes the bottleneck, the enqueue/handler contract stays the same and only this
module changes.
"""

from __future__ import annotations

import logging
import os
import signal
import socket
import time
import traceback
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterable, Optional

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonar.db import session_scope
from sonar.models import Task

log = logging.getLogger("sonar.queue")

Handler = Callable[[dict], None]
_HANDLERS: dict[str, Handler] = {}

STALE_AFTER = timedelta(minutes=15)


class PermanentError(Exception):
    """Raise from a handler when retrying cannot help (bad input, revoked token)."""


def handler(kind: str):
    def deco(fn: Handler) -> Handler:
        _HANDLERS[kind] = fn
        return fn

    return deco


def enqueue(
    s: Session,
    kind: str,
    payload: Optional[dict] = None,
    *,
    run_at: Optional[datetime] = None,
    dedupe_key: Optional[str] = None,
    max_attempts: int = 5,
) -> None:
    """Add a task inside the caller's transaction. With a dedupe_key, a second
    enqueue while the first is still queued/running is silently dropped."""
    stmt = insert(Task).values(
        kind=kind,
        payload=payload or {},
        run_at=run_at or datetime.now(timezone.utc),
        dedupe_key=dedupe_key,
        max_attempts=max_attempts,
        status="queued",
        attempts=0,
    )
    if dedupe_key:
        stmt = stmt.on_conflict_do_nothing(
            index_elements=["dedupe_key"],
            index_where=text("status IN ('queued','running') AND dedupe_key IS NOT NULL"),
        )
    s.execute(stmt)


_CLAIM_SQL = text(
    """
    UPDATE tasks SET status = 'running', locked_at = now(), attempts = attempts + 1
    WHERE id = (
        SELECT id FROM tasks
        WHERE status = 'queued' AND run_at <= now()
          AND (CAST(:kinds AS text[]) IS NULL OR kind = ANY(CAST(:kinds AS text[])))
        ORDER BY run_at
        FOR UPDATE SKIP LOCKED
        LIMIT 1
    )
    RETURNING id, kind, payload, attempts, max_attempts
    """
)


def claim_one(kinds: Optional[list[str]] = None):
    with session_scope() as s:
        row = s.execute(_CLAIM_SQL, {"kinds": kinds}).first()
        return dict(row._mapping) if row else None


def _finish(task_id: int, ok: bool, attempts: int, max_attempts: int, err: str = "", permanent: bool = False):
    with session_scope() as s:
        if ok:
            s.execute(
                text("UPDATE tasks SET status='done', finished_at=now(), locked_at=NULL WHERE id=:id"),
                {"id": task_id},
            )
        elif permanent or attempts >= max_attempts:
            s.execute(
                text("UPDATE tasks SET status='dead', last_error=:e, finished_at=now(), locked_at=NULL WHERE id=:id"),
                {"id": task_id, "e": err[-4000:]},
            )
        else:
            backoff = min(30 * (2 ** (attempts - 1)), 3600)
            s.execute(
                text(
                    "UPDATE tasks SET status='queued', last_error=:e, locked_at=NULL, "
                    "run_at = now() + make_interval(secs => :b) WHERE id=:id"
                ),
                {"id": task_id, "e": err[-4000:], "b": backoff},
            )


def run_one(kinds: Optional[list[str]] = None) -> bool:
    """Claim and run a single task. Returns False when the queue was empty."""
    task = claim_one(kinds)
    if not task:
        return False
    fn = _HANDLERS.get(task["kind"])
    if fn is None:
        _finish(task["id"], False, task["attempts"], task["max_attempts"], f"no handler for {task['kind']}", permanent=True)
        return True
    started = time.monotonic()
    try:
        fn(task["payload"])
    except PermanentError as e:
        log.warning("task %s %s permanent failure: %s", task["id"], task["kind"], e)
        _finish(task["id"], False, task["attempts"], task["max_attempts"], str(e), permanent=True)
    except Exception:
        err = traceback.format_exc()
        log.error("task %s %s failed (attempt %s): %s", task["id"], task["kind"], task["attempts"], err.splitlines()[-1])
        _finish(task["id"], False, task["attempts"], task["max_attempts"], err)
    else:
        _finish(task["id"], True, task["attempts"], task["max_attempts"])
        log.info("task %s %s done in %.2fs", task["id"], task["kind"], time.monotonic() - started)
    return True


def requeue_stale() -> int:
    """Tasks whose worker died mid-run go back in the queue."""
    with session_scope() as s:
        res = s.execute(
            text(
                "UPDATE tasks SET status='queued', locked_at=NULL "
                "WHERE status='running' AND locked_at < now() - make_interval(secs => :secs)"
            ),
            {"secs": int(STALE_AFTER.total_seconds())},
        )
        return res.rowcount or 0


def work(kinds: Optional[Iterable[str]] = None, idle_sleep: float = 1.0, once: bool = False) -> None:
    """Worker loop. Run as many of these processes as the load needs."""
    import sonar.tasks  # noqa: F401  registers handlers

    kinds_list = list(kinds) if kinds else None
    stop = {"flag": False}

    def _stop(*_):
        stop["flag"] = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log.info("worker %s:%s started kinds=%s", socket.gethostname(), os.getpid(), kinds_list or "all")
    last_reap = 0.0
    while not stop["flag"]:
        if time.monotonic() - last_reap > 60:
            requeue_stale()
            last_reap = time.monotonic()
        did = run_one(kinds_list)
        if once and not did:
            return
        if not did:
            time.sleep(idle_sleep)
