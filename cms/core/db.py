"""Database session management (SQLAlchemy 2.0)."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from cms.core.config import VAR_DIR, settings


class Base(DeclarativeBase):
    pass


def _normalize_database_url(url: str) -> str:
    """Normalize standard PostgreSQL URLs to SQLAlchemy's psycopg v3 driver."""
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def _make_engine(url: str):
    url = _normalize_database_url(url)
    kwargs: dict = {"future": True}
    if url.startswith("sqlite"):
        if ":memory:" not in url:
            VAR_DIR.mkdir(parents=True, exist_ok=True)
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 15}
    elif url.startswith("postgresql"):
        kwargs.update({
            "pool_pre_ping": True,
            "pool_recycle": 1800,
            "pool_size": 10,
            "max_overflow": 20,
        })
    engine = create_engine(url, **kwargs)

    if url.startswith("sqlite"):
        is_memory = ":memory:" in url

        @event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _):  # pragma: no cover - driver hook
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=5000")
            if not is_memory:
                cur.execute("PRAGMA journal_mode=WAL")
            cur.close()

    return engine


engine = _make_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False,
                            class_=Session)


def init_db(bind=None) -> None:
    from cms import models  # noqa: F401  (register mappers)

    target = bind or engine
    Base.metadata.create_all(target)
    url_str = str(target.url)
    if url_str.startswith("sqlite"):
        _ensure_sqlite_columns(target)
    elif url_str.startswith("postgresql"):
        _ensure_postgres_columns(target)
    _add_missing_model_columns(target)


def _column_default_sql(column, dialect_name: str) -> str | None:
    """A constant Python or server default as SQL, so existing rows get a usable
    value (``turn_count`` 0, not NULL). Callable defaults have no SQL form."""
    sd = column.server_default
    if sd is not None and isinstance(getattr(sd, "arg", None), str):
        return f"'{sd.arg}'"
    default = column.default
    if default is None or not getattr(default, "is_scalar", False):
        return None
    value = default.arg
    if isinstance(value, bool):
        return ("TRUE" if value else "FALSE") if dialect_name == "postgresql" else str(int(value))
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    return None


def _add_missing_model_columns(target) -> None:
    """Add every column a model declares that an existing table lacks.

    ``create_all`` only creates missing tables, and there are no migrations, so a
    database created before a model gained columns fails every query that selects
    them (Voice Sessions returned 500 on ``voice_session.state``). Columns are added
    nullable, with their constant default where there is one; adding a column never
    rewrites or locks rows for long on either SQLite or PostgreSQL.
    """
    from sqlalchemy import inspect

    dialect = target.dialect
    with target.begin() as conn:
        if dialect.name == "postgresql":
            conn.exec_driver_sql("SET LOCAL lock_timeout = '3s'")
        inspector = inspect(conn)
        existing_tables = set(inspector.get_table_names())
        for table in Base.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue
            have = {c["name"] for c in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in have:
                    continue
                ddl = f"{dialect.identifier_preparer.quote(column.name)} {column.type.compile(dialect=dialect)}"
                default = _column_default_sql(column, dialect.name)
                if default is not None:
                    ddl += f" DEFAULT {default}"
                conn.exec_driver_sql(f"ALTER TABLE {table.name} ADD COLUMN {ddl}")


def _ensure_postgres_columns(target) -> None:
    """Idempotently widen PostgreSQL columns ONLY if they are narrower than expected.

    Checking information_schema first avoids taking an AccessExclusiveLock via
    unnecessary ALTER TABLE statements during rolling Cloud Run deployments.
    """
    desired = (
        ("bill", "bill_status", 32),
        ("service_request", "resolution", 128),
    )
    with target.begin() as conn:
        conn.exec_driver_sql("SET LOCAL lock_timeout = '3s'")
        for table, col, min_len in desired:
            cur_len = conn.exec_driver_sql(
                "SELECT character_maximum_length FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = %s AND column_name = %s",
                (table, col),
            ).scalar()
            if cur_len is not None and int(cur_len) < min_len:
                conn.exec_driver_sql(
                    f"ALTER TABLE {table} ALTER COLUMN {col} TYPE VARCHAR({min_len})"
                )
        add_cols = (
            ("voice_agent", "kind", "VARCHAR(32) DEFAULT 'INBOUND'"),
            ("voice_agent", "direction", "VARCHAR(16) DEFAULT 'INBOUND'"),
        )
        for table, col, col_def in add_cols:
            has_col = conn.exec_driver_sql(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = %s AND column_name = %s",
                (table, col),
            ).scalar()
            if not has_col:
                conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}")


def _ensure_sqlite_columns(target) -> None:
    """Idempotently add newer nullable columns to existing SQLite tables."""
    migrations = {
        "customer": [
            ("customer_preferred_language", "VARCHAR(16)"),
        ],
        "voice_session": [
            ("language", "VARCHAR(16)"),
            ("overall_mood", "VARCHAR(24)"),
            ("agent_csat_score", "INTEGER"),
            ("agent_csat_rationale", "VARCHAR(400)"),
            ("human_eval_rating", "INTEGER"),
            ("human_eval_verdict", "VARCHAR(24)"),
            ("human_eval_notes", "VARCHAR(1000)"),
            ("human_evaluated_by", "VARCHAR(64)"),
            ("human_evaluated_at", "DATETIME"),
        ],
        "voice_agent": [
            ("kind", "VARCHAR(32) DEFAULT 'INBOUND'"),
            ("direction", "VARCHAR(16) DEFAULT 'INBOUND'"),
        ],
        "voice_action": [
            ("specialist_agent_code", "VARCHAR(48)"),
        ],
    }
    with target.begin() as conn:
        for table, cols in migrations.items():
            existing = {
                row[1]
                for row in conn.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
            }
            if not existing:
                continue
            for col_name, col_type in cols:
                if col_name not in existing:
                    conn.exec_driver_sql(
                        f"ALTER TABLE {table} ADD COLUMN {col_name} {col_type}"
                    )


def reset_db(bind=None) -> None:
    """Drop and recreate. Demo convenience only - FKs are suspended for the drop
    so table order cannot fail the reset."""
    from cms import models  # noqa: F401

    target = bind or engine
    is_sqlite = str(target.url).startswith("sqlite")
    with target.begin() as conn:
        if is_sqlite:
            conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        Base.metadata.drop_all(conn)
        Base.metadata.create_all(conn)
        if is_sqlite:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")


def get_session() -> Iterator[Session]:
    """FastAPI dependency."""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


@contextmanager
def session_scope() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
