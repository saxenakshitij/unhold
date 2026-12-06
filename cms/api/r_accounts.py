from __future__ import annotations


from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.api import serializers as s
from cms.api.deps import actor, db, idempotency_key, run_operation
from cms.core.errors import NotFound
from cms.core.ids import new
from cms.models import AccountFormFactor, Authorisation, LimitHold
from cms.schemas import (AccountClose, AccountCreate, AccountStatusUpdate,
                         CardControlsUpdate, CardReplaceRequest, LimitAdjust,
                         UpiIssue, UpiStatus)
from cms.services.accounts import AccountService
from cms.services.blockcodes import BlockCodeService
from cms.services.cards import CardService
from cms.services.ledger import LedgerService
from cms.services.limits import LimitsService

router = APIRouter(tags=["Account Management", "Limit Management"])


@router.post("/accounts", status_code=201, summary="Open an account against a program")
def create_account(payload: AccountCreate, session: Session = Depends(db),
                   actor_name: str = Depends(actor),
                   key: str | None = Depends(idempotency_key)):
    def work(op):
        account = AccountService(session).create(
            customer_id=payload.customer_id, program_id=payload.program_id,
            allocated_limit_paise=payload.allocated_limit_paise,
            cash_limit_paise=payload.cash_limit_paise, bill_type=payload.bill_type)
        view = AccountService(session).view(account.account_id)
        return {"account": s.account(account), "limits": view["limits"]}

    return run_operation(session, operation_type="ACCOUNT_CREATE", key=key,
                         payload=payload.model_dump(mode="json"),
                         actor_name=actor_name, account_id=None, fn=work)


@router.get("/accounts/{account_id}", summary="Account detail")
def get_account(account_id: str, session: Session = Depends(db)):
    return s.account(AccountService(session).get(account_id))


@router.get("/accounts/{account_id}/view", summary="Account 360 with sub-ledgers")
def account_view(account_id: str, session: Session = Depends(db)):
    view = AccountService(session).view(account_id)
    return {
        "account": s.account(view["account"]),
        "program": s.program(view["program"]),
        "limits": view["limits"],
        "balance": view["balance"],
        "books": view["books"],
        "bills": [s.bill(b) for b in view["bills"]],
        "closure_blockers": view["closure_blockers"],
    }


@router.get("/accounts/{account_id}/transactions",
            summary="Unified posted transactions and active authorisation holds")
def list_transactions(account_id: str, limit: int = 100, session: Session = Depends(db)):
    AccountService(session).get(account_id)
    posted = [
        {**s.entry(e), "state": "POSTED"}
        for e in LedgerService(session).entries(account_id, customer_only=True, limit=limit)
    ]
    holds = [
        {**s.authorisation(a), "state": "AUTHORISED_HOLD"}
        for a in session.scalars(
            select(Authorisation).where(
                Authorisation.account_id == account_id,
                Authorisation.authorisation_status == "AUTHORISED")
            .order_by(Authorisation.authorised_at.desc()).limit(50))
    ]
    return {"account_id": account_id, "holds": holds, "posted": posted,
            "hold_count": len(holds), "posted_count": len(posted)}


@router.get("/accounts/{account_id}/simulation-timeline",
            summary="Account 360 daily entry accruals, EOD/SOD job statuses, and API/process log")
def account_simulation_timeline(account_id: str, session: Session = Depends(db)):
    from cms.models import (AccountActivityLog, BalanceSnapshot, DayRun,
                            FinancialCharge, FinancialChargeEntry, JobRun,
                            Simulation, SimulationAccount)

    AccountService(session).get(account_id)

    # 1. Simulation link (if account was simulated)
    sim_link = session.scalar(
        select(SimulationAccount)
        .where(SimulationAccount.account_id == account_id)
        .order_by(SimulationAccount.created_at.desc())
        .limit(1)
    )
    sim_obj = session.get(Simulation, sim_link.simulation_id) if sim_link else None
    sim_meta = (
        {
            "simulation_id": sim_obj.simulation_id,
            "simulation_name": sim_obj.simulation_name,
            "start_date": sim_obj.start_date.isoformat(),
            "current_date": sim_obj.current_date.isoformat(),
            "simulation_status": sim_obj.simulation_status,
        }
        if sim_obj
        else None
    )

    # 2. Daily financial charge accruals with per-entry due amount breakdown
    fc_rows = list(session.scalars(
        select(FinancialCharge)
        .where(FinancialCharge.account_id == account_id)
        .order_by(FinancialCharge.accrual_date.desc())
    ))
    fce_rows = list(session.scalars(
        select(FinancialChargeEntry)
        .where(FinancialChargeEntry.account_id == account_id)
        .order_by(FinancialChargeEntry.accrual_date.desc(),
                  FinancialChargeEntry.value_date.asc(),
                  FinancialChargeEntry.entry_id.asc())
    ))
    entries_by_fc: dict[str, list[dict]] = {}
    for fe in fce_rows:
        entries_by_fc.setdefault(fe.financial_charge_id, []).append({
            "entry_accrual_id": fe.entry_accrual_id,
            "entry_id": fe.entry_id,
            "transaction_number": fe.transaction_number,
            "accrual_date": fe.accrual_date.isoformat(),
            "ledger_code": fe.ledger_code,
            "narrative": fe.narrative,
            "merchant_name": fe.merchant_name,
            "value_date": fe.value_date.isoformat() if fe.value_date else None,
            "original_amount_paise": fe.original_amount_paise,
            "due_amount_paise": fe.due_amount_paise,
            "rate_bp": fe.rate_bp,
            "tier": fe.tier,
            "accrued_amount_paise": fe.accrued_amount_paise,
            "charge_state": fe.charge_state,
        })

    daily_accruals = []
    for fc in fc_rows:
        ent_list = entries_by_fc.get(fc.financial_charge_id, [])
        tier = ent_list[0]["tier"] if ent_list else None
        daily_accruals.append({
            "financial_charge_id": fc.financial_charge_id,
            "accrual_date": fc.accrual_date.isoformat(),
            "basis_paise": fc.basis_paise,
            "rate_bp": fc.rate_bp,
            "tier": tier,
            "amount_paise": fc.amount_paise,
            "charge_state": fc.charge_state,
            "liquidated_on": fc.liquidated_on.isoformat() if fc.liquidated_on else None,
            "voucher_id": fc.voucher_id,
            "fee_charge_id": fc.fee_charge_id,
            "entry_count": len(ent_list),
            "entries": ent_list,
        })

    # 3. Daily EOD/SOD batch processes for this account's simulation (or snapshot dates)
    if sim_obj:
        day_runs = list(session.scalars(
            select(DayRun)
            .where(DayRun.simulation_id == sim_obj.simulation_id)
            .order_by(DayRun.business_date.desc())
        ))
    else:
        snap_dates = list(session.scalars(
            select(BalanceSnapshot.business_date)
            .where(BalanceSnapshot.account_id == account_id)
        ))
        day_runs = (
            list(session.scalars(
                select(DayRun)
                .where(DayRun.simulation_id == "", DayRun.business_date.in_(snap_dates))
                .order_by(DayRun.business_date.desc())
            ))
            if snap_dates
            else []
        )

    day_run_ids = [d.day_run_id for d in day_runs]
    jobs_by_day: dict[str, list[JobRun]] = {}
    if day_run_ids:
        for jr in session.scalars(
            select(JobRun)
            .where(JobRun.day_run_id.in_(day_run_ids))
            .order_by(JobRun.job_phase.asc(), JobRun.sequence_no.asc())
        ):
            jobs_by_day.setdefault(jr.day_run_id, []).append(jr)

    daily_processes = []
    activity_items: list[dict] = []

    for d in day_runs:
        j_list = jobs_by_day.get(d.day_run_id, [])
        jobs_payload = []
        for j in j_list:
            jobs_payload.append({
                "job_run_id": j.job_run_id,
                "job_code": j.job_code,
                "job_phase": j.job_phase,
                "sequence_no": j.sequence_no,
                "job_run_status": j.job_run_status,
                "started_at": j.started_at.isoformat() if j.started_at else None,
                "finished_at": j.finished_at.isoformat() if j.finished_at else None,
                "result": j.result,
                "error": j.error,
            })
            ts = j.finished_at or j.started_at or j.created_at
            activity_items.append({
                "id": j.job_run_id,
                "simulation_date": d.business_date.isoformat(),
                "executed_at": ts.isoformat() if ts else None,
                "activity_kind": f"{j.job_phase}_JOB",
                "action_name": j.job_code,
                "status": j.job_run_status,
                "actor": d.triggered_by or "scheduler",
                "day_type": d.day_type,
                "details": j.result or ({"error": j.error} if j.error else {}),
            })
        daily_processes.append({
            "day_run_id": d.day_run_id,
            "business_date": d.business_date.isoformat(),
            "day_type": d.day_type,
            "day_run_status": d.day_run_status,
            "eod_started_at": d.eod_started_at.isoformat() if d.eod_started_at else None,
            "eod_completed_at": d.eod_completed_at.isoformat() if d.eod_completed_at else None,
            "sod_started_at": d.sod_started_at.isoformat() if d.sod_started_at else None,
            "sod_completed_at": d.sod_completed_at.isoformat() if d.sod_completed_at else None,
            "triggered_by": d.triggered_by,
            "jobs": jobs_payload,
        })

    # 4. API & process activity logs recorded for this account
    act_rows = list(session.scalars(
        select(AccountActivityLog)
        .where(AccountActivityLog.account_id == account_id)
        .order_by(AccountActivityLog.simulation_date.desc(),
                  AccountActivityLog.executed_at.desc())
    ))
    for a in act_rows:
        activity_items.append({
            "id": a.activity_id,
            "simulation_date": a.simulation_date.isoformat() if a.simulation_date else None,
            "executed_at": a.executed_at.isoformat() if a.executed_at else None,
            "activity_kind": a.activity_kind,
            "action_name": a.action_name,
            "status": a.status,
            "actor": a.actor,
            "day_type": None,
            "details": a.details or {},
        })

    # Sort combined activity timeline by (simulation_date desc, executed_at desc)
    activity_items.sort(
        key=lambda x: (x.get("simulation_date") or "", x.get("executed_at") or ""),
        reverse=True,
    )

    return {
        "account_id": account_id,
        "simulation": sim_meta,
        "summary": {
            "days_simulated": len(daily_processes),
            "accrual_days": len(daily_accruals),
            "entry_accrual_rows": len(fce_rows),
            "total_accrued_paise": sum(x["amount_paise"] for x in daily_accruals if x["charge_state"] == "ACCRUED"),
            "total_liquidated_paise": sum(x["amount_paise"] for x in daily_accruals if x["charge_state"] == "LIQUIDATED"),
            "total_waived_paise": sum(x["amount_paise"] for x in daily_accruals if x["charge_state"] == "WAIVED"),
            "activity_count": len(activity_items),
        },
        "daily_accruals": daily_accruals,
        "daily_processes": daily_processes,
        "activity_log": activity_items,
    }


# ---- limits ---------------------------------------------------------------
@router.get("/accounts/{account_id}/form-factors",
            summary="Cards and UPI handles on the account")
def form_factors(account_id: str, session: Session = Depends(db)):
    from cms.services.form_factors import FormFactorService

    return FormFactorService(session).snapshot(account_id)


@router.post("/accounts/{account_id}/upi-handles", status_code=201,
             summary="Issue a UPI handle")
def issue_upi(account_id: str, payload: UpiIssue, session: Session = Depends(db)):
    from cms.services.form_factors import FormFactorService

    handle = FormFactorService(session).issue_upi(
        account_id, vpa=payload.vpa, card_id=payload.card_id,
        device_ref=payload.device_ref)
    return {"upi_handle_id": handle.upi_handle_id, "vpa": handle.vpa,
            "status": handle.handle_status}


@router.patch("/upi-handles/{upi_handle_id}", summary="Block or remove a UPI handle")
def update_upi(upi_handle_id: str, payload: UpiStatus, session: Session = Depends(db)):
    from cms.services.form_factors import FormFactorService

    handle = FormFactorService(session).set_status(upi_handle_id, payload.status)
    return {"upi_handle_id": handle.upi_handle_id, "status": handle.handle_status}


@router.get("/accounts/{account_id}/channel-limits",
            summary="POS, contactless, online, UPI and ATM access and caps")
def channel_limits(account_id: str, session: Session = Depends(db)):
    from cms.services.channel_limits import ChannelLimitService

    return ChannelLimitService(session).snapshot(account_id)


@router.get("/accounts/{account_id}/limits", summary="Limit position with itemised holds")
def get_limits(account_id: str, session: Session = Depends(db)):
    row = LimitsService(session).get(account_id)
    active_holds = list(session.scalars(
        select(LimitHold).where(
            LimitHold.account_id == account_id,
            LimitHold.status == "ACTIVE").order_by(LimitHold.created_at.desc())))
    data = s.limits(row)
    data["holds"] = [
        {"hold_id": h.hold_id, "hold_kind": h.hold_kind, "bucket": h.bucket,
         "amount_paise": h.amount_paise, "status": h.status,
         "authorisation_id": h.authorisation_id,
         "expires_at": h.expires_at.isoformat() if h.expires_at else None}
        for h in active_holds
    ]
    return data


@router.post("/accounts/{account_id}/limits", summary="Adjust allocated limits")
def adjust_limits(account_id: str, payload: LimitAdjust, session: Session = Depends(db),
                  actor_name: str = Depends(actor),
                  key: str | None = Depends(idempotency_key)):
    def work(op):
        row = LimitsService(session).adjust(
            account_id, new_allocated=payload.new_allocated_limit_paise,
            new_cash=payload.new_cash_limit_paise, reason=payload.reason,
            actor=actor_name)
        return {"limits": s.limits(row)}

    return run_operation(session, operation_type="LIMIT_ADJUST", key=key,
                         payload={**payload.model_dump(mode="json"),
                                  "account_id": account_id},
                         actor_name=actor_name, account_id=account_id, fn=work)


# ---- closure --------------------------------------------------------------
@router.get("/accounts/{account_id}/closure-preconditions",
            summary="Server-evaluated closure blockers")
def closure_preconditions(account_id: str, session: Session = Depends(db)):
    blockers = AccountService(session).closure_blockers(account_id)
    return {"account_id": account_id, "can_close": not blockers, "blockers": blockers}


@router.post("/accounts/{account_id}/close", summary="Close an account")
def close_account(account_id: str, payload: AccountClose, session: Session = Depends(db),
                  actor_name: str = Depends(actor),
                  key: str | None = Depends(idempotency_key)):
    def work(op):
        account = AccountService(session).close(account_id, reason=payload.reason,
                                                actor=actor_name)
        return {"account": s.account(account)}

    return run_operation(session, operation_type="ACCOUNT_CLOSE", key=key,
                         payload={**payload.model_dump(mode="json"),
                                  "account_id": account_id},
                         actor_name=actor_name, account_id=account_id, fn=work)


@router.patch("/accounts/{account_id}/status", summary="Change account status")
def set_status(account_id: str, payload: AccountStatusUpdate,
               session: Session = Depends(db), actor_name: str = Depends(actor),
               key: str | None = Depends(idempotency_key)):
    def work(op):
        account = AccountService(session).set_status(
            account_id, status=payload.status, lifecycle=payload.lifecycle,
            reason=payload.reason)
        return s.account(account)

    return run_operation(session, operation_type="ACCOUNT_STATUS", key=key,
                         payload={**payload.model_dump(mode="json"),
                                  "account_id": account_id},
                         actor_name=actor_name, account_id=account_id, fn=work)


# ---- instruments ----------------------------------------------------------
@router.get("/accounts/{account_id}/form-factors")
def list_form_factors(account_id: str, session: Session = Depends(db)):
    rows = list(session.scalars(
        select(AccountFormFactor).where(AccountFormFactor.account_id == account_id)))
    return {"items": [{"form_factor_id": r.account_form_factor_id,
                       "type": r.account_form_factor_type,
                       "entity_id": r.account_form_factor_entity_id,
                       "status": r.status} for r in rows]}


@router.get("/accounts/{account_id}/cards")
def list_cards(account_id: str, session: Session = Depends(db)):
    cards = CardService(session).list_for_account(account_id)
    bc = BlockCodeService(session)
    return {
        "items": [
            {**s.card(c),
             "effective_block_codes": bc.effective(account_id, card_id=c.card_id)["applied"]}
            for c in cards
        ],
        "count": len(cards),
    }


@router.get("/cards/{card_id}", summary="Card detail with effective block codes")
def get_card(card_id: str, session: Session = Depends(db)):
    c = CardService(session).get(card_id)
    bc = BlockCodeService(session).effective(c.account_id, card_id=card_id)
    return {**s.card(c), "effective_block_codes": bc["applied"],
            "restricted_actions": bc["restricted_actions"]}


@router.post("/accounts/{account_id}/cards", status_code=201, summary="Issue a card")
def issue_card(account_id: str, category: str = "VIRTUAL", network: str = "VISA",
               session: Session = Depends(db), actor_name: str = Depends(actor),
               key: str | None = Depends(idempotency_key)):
    if category not in ("VIRTUAL", "PHYSICAL", "PHYSICAL_INSTANT",
                        "PHYSICAL_PERSONALISED", "ADD_ON_CARD"):
        raise NotFound("unsupported card category", code="BAD_CARD_CATEGORY")

    def work(op):
        card = CardService(session).issue(account_id, category=category, network=network)
        session.add(AccountFormFactor(account_form_factor_id=new("form_factor"),
                                      account_id=account_id,
                                      account_form_factor_type="CARD",
                                      account_form_factor_entity_id=card.card_id))
        session.flush()
        return s.card(card)

    return run_operation(session, operation_type="CARD_ISSUE", key=key,
                         payload={"account_id": account_id, "category": category,
                                  "network": network},
                         actor_name=actor_name, account_id=account_id, fn=work)


@router.post("/cards/{card_id}/activate", summary="Activate a card")
def activate_card(card_id: str, session: Session = Depends(db),
                  actor_name: str = Depends(actor),
                  key: str | None = Depends(idempotency_key)):
    c = CardService(session).get(card_id)

    def work(op):
        return s.card(CardService(session).activate(card_id))

    return run_operation(session, operation_type="CARD_ACTIVATE", key=key,
                         payload={"card_id": card_id},
                         actor_name=actor_name, account_id=c.account_id, fn=work)


@router.patch("/cards/{card_id}/controls", summary="Update card channel controls")
def update_card_controls(card_id: str, payload: CardControlsUpdate,
                         session: Session = Depends(db),
                         actor_name: str = Depends(actor),
                         key: str | None = Depends(idempotency_key)):
    c = CardService(session).get(card_id)

    def work(op):
        return s.card(CardService(session).update_controls(
            card_id, **payload.model_dump(exclude_none=True)))

    return run_operation(session, operation_type="CARD_CONTROLS", key=key,
                         payload={**payload.model_dump(mode="json"), "card_id": card_id},
                         actor_name=actor_name, account_id=c.account_id, fn=work)


@router.post("/cards/{card_id}/replace", status_code=201, summary="Replace a card")
def replace_card(card_id: str, payload: CardReplaceRequest,
                 session: Session = Depends(db), actor_name: str = Depends(actor),
                 key: str | None = Depends(idempotency_key)):
    c = CardService(session).get(card_id)

    def work(op):
        card = CardService(session).replace(
            card_id, reason=payload.reason, charge_fee=payload.charge_fee,
            operation_id=op.operation_id)
        return s.card(card)

    return run_operation(session, operation_type="CARD_REPLACE", key=key,
                         payload={**payload.model_dump(mode="json"), "card_id": card_id},
                         actor_name=actor_name, account_id=c.account_id, fn=work)
