"""Import evaluation runs made with ``run_evals.py --export-json`` into the configured database.

    .venv/bin/python scripts/import_evals.py run.json [more.json ...]

Several files (for example one per agent) become ONE run, the way the console's evaluation screen
imports a run it started itself. Prints the new run's id.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    from cms.core.db import init_db, session_scope
    from cms.services.eval_runs import import_payloads

    init_db()
    payloads = [json.loads(Path(p).read_text(encoding="utf-8")) for p in sys.argv[1:]]
    with session_scope() as session:
        print(import_payloads(session, payloads, triggered_by="scripts/import_evals"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
