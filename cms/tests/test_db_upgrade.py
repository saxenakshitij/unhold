"""Startup brings an older database up to the current models."""
from sqlalchemy import create_engine, inspect

from cms.core.db import Base, init_db


def test_startup_adds_columns_an_older_database_is_missing(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}", future=True)
    init_db(engine)
    with engine.begin() as conn:
        # As a database created before the voice harness columns existed.
        conn.exec_driver_sql("ALTER TABLE voice_session DROP COLUMN state")
        conn.exec_driver_sql("ALTER TABLE voice_session DROP COLUMN turn_count")
        conn.exec_driver_sql("ALTER TABLE voice_turn DROP COLUMN latency_ms")

    init_db(engine)

    insp = inspect(engine)
    for table in Base.metadata.sorted_tables:
        have = {c["name"] for c in insp.get_columns(table.name)}
        assert {c.name for c in table.columns} <= have, table.name
    with engine.connect() as conn:
        defaults = {row[1]: row[4] for row in conn.exec_driver_sql("PRAGMA table_info(voice_session)")}
    # Counters come back with their model default, so existing rows read 0, not NULL.
    assert defaults["turn_count"] == "0"
    assert defaults["state"] is None

    init_db(engine)  # idempotent: a second start changes nothing and does not fail
