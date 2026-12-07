"""Public Telegram channel: posts fresh jobs once, hidden ones first, with tagged links."""
from datetime import datetime, timedelta, timezone

from sonar.channels import broadcast
from sonar.db import session_scope
from sonar.models import Job
from sonar.settings import get_settings

from tests.factories import make_job


def test_posts_fresh_jobs_once(monkeypatch):
    monkeypatch.setenv("TELEGRAM_CHANNEL", "@hs_test")
    get_settings.cache_clear()
    sent = []
    monkeypatch.setattr(broadcast.telegram, "send", lambda chat, text, links=None, buttons=None: sent.append((chat, text, links)) or "1")
    hidden = make_job(url="https://www.linkedin.com/posts/a-1", is_hidden=True)
    make_job(url="https://boards.greenhouse.io/x/1", is_hidden=False, title="Data Analyst")
    make_job(url="https://www.linkedin.com/posts/old-1", posted_at=datetime.now(timezone.utc) - timedelta(hours=5))
    with session_scope() as s:
        assert broadcast.post_fresh_jobs(s) == 2
    assert sent[0][0] == "@hs_test" and hidden in sent[0][2][0]["url"] and "utm_source=telegram" in sent[0][2][0]["url"]
    with session_scope() as s:
        assert broadcast.post_fresh_jobs(s) == 0
        assert s.get(Job, hidden).posted_to_channel
    get_settings.cache_clear()


def test_off_without_channel(monkeypatch):
    monkeypatch.delenv("TELEGRAM_CHANNEL", raising=False)
    get_settings.cache_clear()
    make_job()
    with session_scope() as s:
        assert broadcast.post_fresh_jobs(s) == 0
