"""Bring an existing demo database up to date for the voice platforms, non-destructively.

* creates any missing tables (collections voice, offer voice);
* adds missing columns to existing tables (SQLite ALTER TABLE ADD COLUMN);
* adds new RBAC modules to stored roles from their presets.

Never drops or rewrites data. Safe to run repeatedly.

    .venv/bin/python scripts/migrate_voice_platform.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import inspect, select, text  # noqa: E402

import cms.models  # noqa: E402,F401  (registers every table)
from cms.core.db import Base, engine, session_scope  # noqa: E402

NEW_MODULES = {"cv-studio", "cv-campaigns", "cv-footprint", "cv-sessions",
               "of-studio", "of-campaigns", "of-footprint", "of-sessions"}


def main() -> None:
    insp = inspect(engine)
    before = set(insp.get_table_names())
    Base.metadata.create_all(engine)
    created = sorted(set(inspect(engine).get_table_names()) - before)
    print("tables created:", created or "none")

    added = []
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name in created:
                continue
            have = {c["name"] for c in inspect(conn).get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                ddl = col.type.compile(dialect=engine.dialect)
                default = col.default.arg if col.default is not None and not callable(col.default.arg) else None
                clause = f" DEFAULT {default!r}" if isinstance(default, (int, str)) else ""
                if isinstance(default, str):
                    clause = f" DEFAULT '{default}'"
                conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN "{col.name}" {ddl}{clause}'))
                added.append(f"{table.name}.{col.name}")
    print("columns added:", added or "none")

    from cms.models import AccessRole
    from cms.services.rbac import DEFAULT_ROLES

    presets = {code: perms for code, _, _, perms in DEFAULT_ROLES}
    with session_scope() as s:
        for r in s.scalars(select(AccessRole)):
            p = dict(r.permissions or {})
            src = presets.get(r.role_code) or {}
            missing = [m for m in (set(src) | NEW_MODULES) if m not in p]
            for m in missing:
                p[m] = src.get(m) or {"enabled": False, "features": {}}
            if missing:
                r.permissions = p
                print("role", r.role_code, "gained", sorted(missing))


if __name__ == "__main__":
    main()
