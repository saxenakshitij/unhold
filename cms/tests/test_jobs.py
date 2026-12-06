"""End-of-day / start-of-day batch.

The schedule is asserted against the specification, then each job is exercised
through a real day run.
"""
from datetime import date, timedelta

import pytest

from cms.core.errors import Conflict
from cms.models import BalanceSnapshot, Bill, DayRun, FinancialCharge, LatePaymentCharge
from cms.services.authorisations import AuthorisationService, SettlementService
from cms.services.billing import BillingService
from cms.services.cycles import CycleService
from cms.services.daytypes import DayTypeService
from cms.services.fees import FeeService
from cms.services.jobs import JobService
from cms.services.ledger import LedgerService


def _settle(session, account_id, amount, merchant="Store"):
    auth = AuthorisationService(session).authorise(
        account_id=account_id, amount_paise=amount, merchant_name=merchant)
    return SettlementService(session).settle(auth.authorisation_id)


def test_schedule_matches_the_specification(session):
    service = JobService(session)

    def codes(day_type):
        return [(j["sequence_no"], j["job_code"], j["phase"])
                for j in service.schedule(day_type)]

    assert codes("NORMAL") == [
        (1, "EOD_SNAPSHOT_BALANCES", "EOD"),
        (2, "FINANCIAL_CHARGE_ACCRUAL", "EOD"),
        (3, "DPD_COUNTER_UPDATE", "SOD"),
        (4, "DPD_BUCKET_BALANCE_UPDATE", "SOD"),
        (5, "SURPLUS_REFUND_SCAN", "SOD"),
    ]
    assert codes("BILLING_CYCLE_END") == [
        (1, "EOD_SNAPSHOT_BALANCES", "EOD"),
        (2, "FINANCIAL_CHARGE_ACCRUAL", "EOD"),
        (3, "FINANCIAL_CHARGE_LIQUIDATION", "EOD"),
        (4, "BILL_GENERATION", "EOD"),
        (5, "DPD_COUNTER_UPDATE", "SOD"),
        (6, "DPD_BUCKET_BALANCE_UPDATE", "SOD"),
        (7, "SURPLUS_REFUND_SCAN", "SOD"),
    ]
    assert codes("PAYMENT_DUE_DATE") == [
        (1, "EOD_SNAPSHOT_BALANCES", "EOD"),
        (2, "FINANCIAL_CHARGE_ACCRUAL", "EOD"),
        (3, "DPD_COUNTER_UPDATE", "SOD"),
        (4, "DPD_BUCKET_BALANCE_UPDATE", "SOD"),
        (5, "LATE_PAYMENT_CHARGE_ACCRUAL", "SOD"),
        (6, "SURPLUS_REFUND_SCAN", "SOD"),
    ]
    assert codes("REAL_DUE_DATE") == [
        (1, "EOD_SNAPSHOT_BALANCES", "EOD"),
        (2, "FINANCIAL_CHARGE_ACCRUAL", "EOD"),
        (3, "DPD_COUNTER_UPDATE", "SOD"),
        (4, "DPD_BUCKET_BALANCE_UPDATE", "SOD"),
        (5, "LATE_PAYMENT_CHARGE_LIQUIDATION", "SOD"),
        (6, "SURPLUS_REFUND_SCAN", "SOD"),
    ]


def test_eod_runs_only_end_of_day_jobs_in_sequence(account, session):
    day = date(2026, 3, 10)
    run = JobService(session).run_eod(day, day_type="NORMAL")

    assert run.day_run_status == "EOD_COMPLETED"
    runs = JobService(session).runs(run.day_run_id)
    assert [r.job_code for r in runs] == ["EOD_SNAPSHOT_BALANCES",
                                          "FINANCIAL_CHARGE_ACCRUAL"]
    assert all(r.job_phase == "EOD" for r in runs)
    assert all(r.job_run_status == "COMPLETED" for r in runs)


def test_sod_is_refused_until_eod_completes(account, session):
    day = date(2026, 3, 11)
    service = JobService(session)

    with pytest.raises(Conflict) as exc:
        service.run_sod(day)
    assert exc.value.code == "EOD_NOT_RUN"

    # an end-of-day run that has not executed still blocks start of day
    session.add(DayRun(day_run_id="day_pending", business_date=day,
                       day_type="NORMAL", day_run_status="EOD_PENDING"))
    session.flush()
    with pytest.raises(Conflict) as exc:
        service.run_sod(day)
    assert exc.value.code == "SOD_BEFORE_EOD"


def test_sod_runs_against_the_next_day(account, session):
    day = date(2026, 3, 12)
    service = JobService(session)
    service.run_eod(day, day_type="NORMAL")
    run = service.run_sod(day)

    assert run.day_run_status == "COMPLETED"
    runs = JobService(session).runs(run.day_run_id)
    sod = [r for r in runs if r.job_phase == "SOD"]
    assert [r.job_code for r in sod] == ["DPD_COUNTER_UPDATE",
                                         "DPD_BUCKET_BALANCE_UPDATE",
                                         "SURPLUS_REFUND_SCAN"]
    assert sod[0].result["as_of"] == (day + timedelta(days=1)).isoformat()


def test_eod_cannot_run_twice(account, session):
    day = date(2026, 3, 13)
    service = JobService(session)
    service.run_eod(day, day_type="NORMAL")
    with pytest.raises(Conflict) as exc:
        service.run_eod(day, day_type="NORMAL")
    assert exc.value.code == "EOD_ALREADY_COMPLETE"


def test_snapshot_freezes_balances(account, session):
    acc = account["account"].account_id
    _settle(session, acc, 500_000)
    day = date(2026, 3, 14)
    JobService(session).run_eod(day, day_type="NORMAL")

    snapshot = session.query(BalanceSnapshot).filter_by(
        account_id=acc, business_date=day).one()
    assert snapshot.total_outstanding_paise == 500_000
    assert snapshot.billed_outstanding_paise == 0
    assert "PRINCIPAL" in (snapshot.books or {})


def test_finance_charge_is_waived_while_no_bill_is_overdue(account, session):
    """Interest accrues daily but is only charged once a bill is left unpaid past
    its real due date; in the first cycle there is no such bill, so it is waived."""
    acc = account["account"].account_id
    _settle(session, acc, 1_000_000)
    service = JobService(session)

    day = date(2026, 3, 15)
    service.run_eod(day, day_type="NORMAL")
    accrual = session.query(FinancialCharge).filter_by(
        account_id=acc, accrual_date=day).one()
    assert accrual.charge_state == "ACCRUED"
    assert accrual.basis_paise == 1_000_000
    assert accrual.amount_paise == 1_000_000 * 3600 // (10_000 * 365)

    cycle = CycleService(session).current(account["account"])
    run = service.run_eod(cycle.period_end, day_type="BILLING_CYCLE_END")
    assert run.day_run_status == "EOD_COMPLETED"

    session.refresh(accrual)
    assert accrual.charge_state == "WAIVED"
    assert accrual.voucher_id is None
    books = {b["ledger_code"]: b for b in LedgerService(session).books(acc)}
    assert books.get("CHARGE", {}).get("credit_total_paise", 0) == 0


def test_finance_charge_liquidates_once_a_bill_is_unpaid_past_due(account, session):
    acc = account["account"].account_id
    _settle(session, acc, 1_000_000)
    service = JobService(session)
    first = CycleService(session).current(account["account"])
    service.run_eod(first.period_end, day_type="BILLING_CYCLE_END")
    bill = session.query(Bill).filter_by(account_id=acc).one()
    assert bill.amount_paid_paise == 0

    # Accrue in the next cycle, after the unpaid bill's real due date.
    nxt = CycleService(session).current(account["account"], on=first.period_end + timedelta(days=1))
    day = nxt.period_end - timedelta(days=1)
    assert day > bill.payment_due_date + timedelta(days=3)
    service.run_eod(day, day_type="NORMAL")
    accrual = session.query(FinancialCharge).filter_by(account_id=acc, accrual_date=day).one()
    assert accrual.charge_state == "ACCRUED" and accrual.amount_paise > 0

    run = service.run_eod(nxt.period_end, day_type="BILLING_CYCLE_END")
    assert run.day_run_status == "EOD_COMPLETED"
    session.refresh(accrual)
    assert accrual.charge_state == "LIQUIDATED"
    assert accrual.voucher_id
    books = {b["ledger_code"]: b for b in LedgerService(session).books(acc)}
    assert books["CHARGE"]["credit_total_paise"] >= accrual.amount_paise
    assert books["GST_CGST"]["credit_total_paise"] > 0


def test_billing_cycle_end_generates_the_statement(account, session):
    acc = account["account"].account_id
    _settle(session, acc, 750_000)
    service = JobService(session)
    cycle = CycleService(session).current(account["account"])

    run = service.run_eod(cycle.period_end, day_type="BILLING_CYCLE_END")
    assert run.day_run_status == "EOD_COMPLETED"

    bill = session.query(Bill).filter_by(account_id=acc).one()
    assert bill.statement_date == cycle.period_end
    assert bill.purchases_paise == 750_000
    # the day's finance charge is liquidated before the statement is generated
    assert bill.total_amount_due_paise >= 750_000


def test_late_payment_charge_accrues_then_liquidates(account, session, cycle_date):
    acc = account["account"].account_id
    _settle(session, acc, 500_000)
    statement_date = cycle_date(60)
    bill = BillingService(session).run_statement(acc, as_of=statement_date)
    due = bill.payment_due_date
    service = JobService(session)

    # the payment due date run accrues the charge the next morning
    resolved, _ = DayTypeService(session).resolve(due)
    assert resolved == "PAYMENT_DUE_DATE"
    run = service.run_day(due)
    assert run.day_run_status == "COMPLETED"

    accrued = session.query(LatePaymentCharge).filter_by(bill_id=bill.bill_id).all()
    assert len(accrued) == 1
    assert accrued[0].charge_state == "ACCRUED"
    assert accrued[0].amount_paise == 10_000  # first slab for this outstanding

    # the real due date run liquidates it into the ledger
    real_due = due + timedelta(days=3)
    resolved, _ = DayTypeService(session).resolve(real_due)
    assert resolved == "REAL_DUE_DATE"
    service.run_day(real_due)

    session.refresh(accrued[0])
    assert accrued[0].charge_state == "LIQUIDATED"
    assert accrued[0].voucher_id
    fees = FeeService(session).list(acc)
    assert any(f.fee_type == "LATE_PAYMENT_CHARGE" for f in fees)


def test_day_type_resolution(account, session):
    service = DayTypeService(session)
    cycle = CycleService(session).current(account["account"])

    resolved, evidence = service.resolve(cycle.period_end)
    assert resolved == "BILLING_CYCLE_END"
    assert evidence["cycle_end_count"] >= 1

    resolved, _ = service.resolve(cycle.period_end + timedelta(days=1))
    assert resolved == "NORMAL"


def test_a_failed_job_stops_the_run(account, session, monkeypatch):
    service = JobService(session)

    def boom(as_of):
        raise RuntimeError("accrual exploded")

    monkeypatch.setattr(service, "_accrue_finance_charge", boom)
    run = service.run_eod(date(2026, 3, 16), day_type="NORMAL")

    assert run.day_run_status == "FAILED"
    runs = JobService(session).runs(run.day_run_id)
    assert runs[0].job_run_status == "COMPLETED"
    assert runs[1].job_run_status == "FAILED"
    assert "accrual exploded" in runs[1].error
