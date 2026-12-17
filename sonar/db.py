from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from sonar.settings import get_settings


class Base(DeclarativeBase):
    pass


_engine = None
_SessionLocal: sessionmaker | None = None


def engine():
    global _engine, _SessionLocal
    if _engine is None:
        st = get_settings()
        connect_args: dict = {}
        opts: list[str] = []
        if st.db_statement_timeout_ms > 0:
            opts.append(f"-c statement_timeout={st.db_statement_timeout_ms}")
        if st.db_idle_in_tx_timeout_ms > 0:
            opts.append(f"-c idle_in_transaction_session_timeout={st.db_idle_in_tx_timeout_ms}")
        if opts and st.database_url.startswith("postgresql"):
            connect_args["options"] = " ".join(opts)
        _engine = create_engine(
            st.database_url,
            pool_size=st.db_pool_size,
            max_overflow=st.db_max_overflow,
            pool_timeout=st.db_pool_timeout,
            pool_recycle=st.db_pool_recycle,
            pool_pre_ping=True,
            connect_args=connect_args,
        )
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def reset_engine(url: str) -> None:
    """Point the app at another database (used by tests)."""
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = create_engine(url, pool_pre_ping=True)
    _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)


@contextmanager
def session_scope() -> Iterator[Session]:
    """One unit of work: commits on success, rolls back on any exception."""
    engine()
    assert _SessionLocal is not None
    s = _SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def get_db() -> Iterator[Session]:
    """FastAPI dependency."""
    with session_scope() as s:
        yield s
