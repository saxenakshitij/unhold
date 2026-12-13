"""Add test customers for the outbound voice screens (Collections Voice and Offer Calls).

* Two overdue Sapphiro Credit Card customers, aged through the real end-of-day batch by the
  Book Simulator (bills fall due on the 25th, so days past due land on whole cycles, e.g. 42 and 72).
* Three healthy Sapphiro customers with pre-approved offers from the real offer engine.

Synthetic demo data only. Safe to rerun: customers whose mobile number already exists are skipped.
A fresh deployment does this at startup (cms.seed_voice_platform); this script is for an existing database.

    .venv/bin/python scripts/seed_voice_test_customers.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cms.core.db import session_scope  # noqa: E402
from cms.models import Program  # noqa: E402
from cms.seed_voice_platform import PROGRAM, report, seed_test_customers  # noqa: E402


def main() -> None:
    with session_scope() as s:
        if not s.get(Program, PROGRAM):
            sys.exit(f"{PROGRAM} is missing; seed the demo first (make seed)")
        made = seed_test_customers(s)
        print(f"overdue customers added: {made['overdue']} · customers with offers added: {made['with_offers']}")
        print("\n".join(report(s)))


if __name__ == "__main__":
    main()
