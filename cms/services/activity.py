"""Account-level activity & process execution log helper.

Captures every API call and simulated process executed against an account along
with its simulated business date (`clock.today()`) and wall-clock timestamp.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.core import clock
from cms.core.ids import new
from cms.models import AccountActivityLog, SimulationAccount


def log_account_activity(
    session: Session,
    *,
    account_id: str | None,
    action_name: str,
    activity_kind: str = "PROCESS",
    status: str = "COMPLETED",
    actor: str | None = None,
    simulation_id: str | None = None,
    simulation_date: date | None = None,
    details: dict[str, Any] | None = None,
) -> AccountActivityLog | None:
    if not account_id:
        return None
    sim_id = simulation_id
    if sim_id is None:
        sim_id = session.scalar(
            select(SimulationAccount.simulation_id)
            .where(SimulationAccount.account_id == account_id)
            .limit(1)
        )
    row = AccountActivityLog(
        activity_id=new("activity"),
        account_id=account_id,
        simulation_id=sim_id,
        simulation_date=simulation_date or clock.today(),
        activity_kind=activity_kind,
        action_name=action_name,
        status=status,
        actor=actor,
        details=details or {},
        executed_at=datetime.now(timezone.utc),
    )
    session.add(row)
    return row
