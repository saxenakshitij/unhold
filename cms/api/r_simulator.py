from __future__ import annotations


from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from cms.api.deps import actor, db, idempotency_key, run_operation
from cms.schemas import (SimulationAccountAdd, SimulationAdvance,
                         SimulationCreate, SimulationLoan,
                         SimulationTransaction)
from cms.services.sim_workflows import (
    list_seeded_workflows,
    run_all_seeded_workflows,
    run_seeded_workflow,
)
from cms.services.simulator import SimulatorService

router = APIRouter(prefix="/simulations", tags=["Simulator"])


class WorkflowRunRequest(BaseModel):
    workflow_code: str = Field(default="ALL", max_length=64)
    clean_first: bool = Field(default=False)


@router.get("/workflows", summary="List all seeded Simulator workflows")
def get_seeded_workflows():
    items = list_seeded_workflows()
    return {"items": items, "count": len(items)}


@router.post("/workflows/run", status_code=201,
             summary="Run one or all seeded Simulator workflows (optionally cleaning transactional data first)")
def execute_seeded_workflows(
    payload: WorkflowRunRequest,
    session: Session = Depends(db),
    actor_name: str = Depends(actor),
):
    code = (payload.workflow_code or "ALL").strip().upper()
    if code == "ALL":
        return run_all_seeded_workflows(
            session, clean_first=bool(payload.clean_first), actor=actor_name
        )
    if payload.clean_first:
        from cms.services.sim_workflows import clean_transactional_data

        clean_transactional_data(session)
    res = run_seeded_workflow(session, code, actor=actor_name)
    return {"workflows_run": 1, "results": [res]}


@router.post("", status_code=201, summary="Create a simulation")
def create_simulation(payload: SimulationCreate, session: Session = Depends(db),
                      actor_name: str = Depends(actor)):
    simulation = SimulatorService(session).create(
        client_id=payload.client_id, name=payload.simulation_name,
        start_date=payload.start_date, created_by=actor_name)
    return {"simulation_id": simulation.simulation_id,
            "simulation_name": simulation.simulation_name,
            "start_date": simulation.start_date.isoformat(),
            "current_date": simulation.current_date.isoformat()}


@router.get("/{simulation_id}", summary="Simulation state")
def get_simulation(simulation_id: str, session: Session = Depends(db)):
    return SimulatorService(session).state(simulation_id)


@router.post("/{simulation_id}/accounts", status_code=201,
             summary="Create an account in the simulation")
def add_account(simulation_id: str, payload: SimulationAccountAdd,
                session: Session = Depends(db), actor_name: str = Depends(actor),
                key: str | None = Depends(idempotency_key)):
    def work(op):
        cash_limit = (payload.cash_limit_paise if payload.cash_limit_paise is not None
                      else min(2_000_000, payload.allocated_limit_paise))
        account = SimulatorService(session).add_account(
            simulation_id, program_id=payload.program_id,
            customer_name=payload.customer_name,
            mobile=payload.mobile,
            allocated_limit_paise=payload.allocated_limit_paise,
            cash_limit_paise=cash_limit, dob=payload.dob)
        return {"account_id": account.account_id, "program_id": account.program_id}

    return run_operation(session, operation_type="SIM_ADD_ACCOUNT", key=key,
                         payload={**payload.model_dump(mode="json"),
                                  "simulation_id": simulation_id},
                         actor_name=actor_name, account_id=None, fn=work)


@router.post("/{simulation_id}/transactions", status_code=201,
             summary="Create a transaction")
def create_transaction(simulation_id: str, payload: SimulationTransaction,
                       session: Session = Depends(db), actor_name: str = Depends(actor),
                       key: str | None = Depends(idempotency_key)):
    def work(op):
        return SimulatorService(session).transact(
            simulation_id, account_id=payload.account_id,
            amount_paise=payload.amount_paise, merchant=payload.merchant,
            channel=payload.channel)

    return run_operation(session, operation_type="SIM_TRANSACTION", key=key,
                         payload={**payload.model_dump(mode="json"),
                                  "simulation_id": simulation_id},
                         actor_name=actor_name, account_id=payload.account_id, fn=work)


@router.post("/{simulation_id}/loans", status_code=201, summary="Create a loan")
def create_loan(simulation_id: str, payload: SimulationLoan,
                session: Session = Depends(db), actor_name: str = Depends(actor),
                key: str | None = Depends(idempotency_key)):
    def work(op):
        return SimulatorService(session).create_loan(
            simulation_id, account_id=payload.account_id, entry_id=payload.entry_id,
            tenure_months=payload.tenure_months)

    return run_operation(session, operation_type="SIM_LOAN", key=key,
                         payload={**payload.model_dump(mode="json"),
                                  "simulation_id": simulation_id},
                         actor_name=actor_name, account_id=payload.account_id, fn=work)


@router.post("/{simulation_id}/advance", status_code=201,
             summary="Advance time by running end of day and start of day")
def advance(simulation_id: str, payload: SimulationAdvance,
            session: Session = Depends(db), actor_name: str = Depends(actor),
            key: str | None = Depends(idempotency_key)):
    def work(op):
        return SimulatorService(session).advance(simulation_id, days=payload.days)

    return run_operation(session, operation_type="SIM_ADVANCE", key=key,
                         payload={**payload.model_dump(mode="json"),
                                  "simulation_id": simulation_id},
                         actor_name=actor_name, account_id=None, fn=work)
