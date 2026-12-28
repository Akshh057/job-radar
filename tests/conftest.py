import os

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://localhost/hiringsonar_test")
# Tests never call real Google APIs, even when a developer's .env holds real keys.
os.environ["GEMINI_API_KEY"] = ""
os.environ["GROQ_API_KEY"] = ""
os.environ["GOOGLE_CLIENT_ID"] = ""
os.environ["GOOGLE_CLIENT_SECRET"] = ""
os.environ["TELEGRAM_BOT_TOKEN"] = "test"
os.environ["TRIAL_DAYS"] = "0"  # as live; a developer's .env may differ
os.environ["UPLOAD_DIR"] = "/tmp/hiringsonar-test-uploads"

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from sonar import db
from sonar.settings import get_settings

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="session", autouse=True)
def _schema():
    get_settings.cache_clear()
    url = get_settings().database_url
    eng = create_engine(url)
    with eng.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    eng.dispose()
    cfg = Config(os.path.join(ROOT, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(ROOT, "migrations"))
    cfg.attributes["database_url"] = url
    command.upgrade(cfg, "head")
    db.reset_engine(url)
    yield


@pytest.fixture(autouse=True)
def _clean():
    from sonar.web.routes_content import _DATA, _DRIVES_CACHE
    from sonar.web.routes_public import clear_try_cache

    _DRIVES_CACHE.update(at=0.0, rows=None, busy=False)  # page cache must not carry jobs between tests
    _DATA.clear()
    from sonar.web import routes_discover

    routes_discover.clear_cache()
    from sonar.web import routes_sponsors

    routes_sponsors.clear_cache()
    clear_try_cache()
    yield
    with db.session_scope() as s:
        tables = s.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename <> 'alembic_version'"
        )).scalars().all()
        s.execute(text("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE"))


@pytest.fixture(autouse=True)
def _no_telegram_network(monkeypatch):
    """Tests never reach api.telegram.org: a call that isn't faked fails the same way as no network."""
    import httpx

    from sonar.channels import telegram

    def blocked(method, payload):
        raise httpx.ConnectError(f"network disabled in tests (telegram {method})")

    monkeypatch.setattr(telegram, "_api", blocked)


@pytest.fixture
def sent_telegram(monkeypatch):
    """Capture Telegram sends instead of calling the API."""
    from sonar.channels import telegram

    sent = []

    def fake_send(chat_id, text, buttons=None, links=None):
        sent.append({"to": chat_id, "text": text, "buttons": buttons or [], "links": links or []})
        return str(len(sent))

    monkeypatch.setattr(telegram, "send", fake_send)
    return sent


def drain(max_tasks: int = 200) -> int:
    """Run queued tasks until the queue is empty (ignores run_at delays)."""
    import sonar.tasks  # noqa: F401
    from sonar.queue import run_one

    n = 0
    while n < max_tasks:
        with db.session_scope() as s:
            s.execute(text("UPDATE tasks SET run_at = now() WHERE status = 'queued'"))
        if not run_one():
            break
        n += 1
    return n
