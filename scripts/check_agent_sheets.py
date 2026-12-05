"""Check the inbound agent definition sheets against the request catalogue.

Usage:
    python3 scripts/check_agent_sheets.py          # sheets vs catalogue (stdlib only)
    .venv/bin/python scripts/check_agent_sheets.py --db   # also the live database

Fails (exit 1) when:
* a sheet's front matter is missing a required key or cannot be parsed;
* a catalogue code has no owning agent, or more than one;
* a sheet claims a code the catalogue does not have;
* the routing matrix in docs/agents/README.md disagrees with the sheets;
* with ``--db``: an ACTIVE agent version, the catalogue or a published tool contract
  disagrees with the sheets (needs the virtualenv, as it reads the database).

The sheet checks use the standard library only, so they run before the project's
virtualenv exists.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHEETS_DIR = ROOT / "docs" / "agents"
sys.path.insert(0, str(ROOT))

from cms.domain.catalogue import BY_CODE  # noqa: E402

from cms.domain.agent_sheets import (REQUIRED, load_sheet,  # noqa: E402
                                     sheet_paths)


def readme_matrix() -> dict[str, str]:
    """Code -> agent_id from the README routing matrix."""
    text = (SHEETS_DIR / "README.md").read_text(encoding="utf-8")
    section = text.split("## Routing matrix", 1)[1]
    rows: dict[str, str] = {}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 5 and cells[0] in BY_CODE:
            rows[cells[0]] = f"{cells[4]}_specialist"
    return rows


def main() -> int:
    errors: list[str] = []
    owners: dict[str, list[str]] = {}
    sheets = sheet_paths(SHEETS_DIR)

    for path in sheets:
        try:
            sheet = load_sheet(path)
        except ValueError as exc:
            errors.append(f"{path.name}: {exc}")
            continue
        if sheet.agent_id != path.stem:
            errors.append(f"{path.name}: agent_id {sheet.agent_id!r} does not match file name")
        for code in sheet.owns_codes:
            if code not in BY_CODE:
                errors.append(f"{path.name}: unknown catalogue code {code}")
            owners.setdefault(code, []).append(sheet.agent_id)

    for code in BY_CODE:
        found = owners.get(code, [])
        if not found:
            errors.append(f"{code}: no owning agent")
        elif len(found) > 1:
            errors.append(f"{code}: owned by several agents {found}")

    try:
        from agents.harness import locale
        from cms.domain import request_specs
    except ImportError:                     # plain python3 without pyyaml/jsonschema
        print("note: locale packs and request specs not checked (run with .venv/bin/python)")
    else:
        for loc, found in locale.all_problems().items():
            errors.extend(f"locale {loc}: {p}" for p in found)
        errors.extend(f"request spec: {p}" for p in request_specs.problems())
        pending = request_specs.coverage()
        if pending:
            print(f"note: {len(pending)} of {len(BY_CODE)} codes have no request spec yet")

    matrix = readme_matrix()
    for code in BY_CODE:
        if code not in matrix:
            errors.append(f"README routing matrix: {code} missing")
        elif owners.get(code) and matrix[code] not in owners[code]:
            errors.append(f"README routing matrix: {code} -> {matrix[code]}, "
                          f"but the sheets say {owners[code]}")

    if "--db" in sys.argv:
        from cms.core.db import session_scope
        from cms.services.agent_registry import drift_problems

        from cms.services.prompt_components import drift_vs_files

        with session_scope() as session:
            errors.extend(f"database: {p}" for p in drift_problems(session))
            # Warnings only: the database is authoritative after seeding.
            for warning in drift_vs_files(session):
                print(f"warning: prompt file drift: {warning}")

    if errors:
        print("Agent sheets check FAILED:")
        for err in errors:
            print(f"  - {err}")
        return 1
    print(f"OK: {len(sheets)} sheets, {len(BY_CODE)} catalogue codes, "
          "each owned by exactly one agent and matching the README.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
