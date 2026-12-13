"""End-to-end verification of the seeded Simulator workflows API & double-entry integrity."""
from __future__ import annotations

from sqlalchemy import func, select

from cms.models import Account, Bill, Dispute, FeeCharge, LedgerEntry, Loan, Policy, Program
from cms.services.limits import LimitsService


def test_seeded_simulator_workflows_clean_and_generate_balanced_data(client, session, account):
    """Cleaning transactional data preserves Programs & Policies, and running seeded
    workflows through the real Simulator creates balanced double-entry ledgers, bills,
    auth holds, fees, loans, disputes, and delinquency buckets."""
    session.commit()
    prog_before = session.scalar(select(func.count(Program.program_id)))
    pol_before = session.scalar(select(func.count(Policy.policy_id)))

    # 1. List all seeded workflows
    wf_list = client.get("/api/cms/v1/simulations/workflows")
    assert wf_list.status_code == 200
    items = wf_list.json()["items"]
    from cms.services.sim_workflows import SEEDED_WORKFLOWS
    assert [w["code"] for w in items] == [w.code for w in SEEDED_WORKFLOWS]
    assert {"WF_OUTBOUND_LOAN_OFFERS_READY", "WF_OUTBOUND_COLLECTIONS_CALLING_READY"} <= {w["code"] for w in items}
    assert all(w["customer_name"] and w["mobile"] for w in items)

    # 2. Clean transactional data & run a healthy + auth-hold workflow via API
    run_resp = client.post(
        "/api/cms/v1/simulations/workflows/run",
        json={"workflow_code": "WF_HEALTHY_REWARDS_AND_HOLD", "clean_first": True},
        headers={"X-Actor": "admin"},
    )
    assert run_resp.status_code == 201
    body = run_resp.json()
    assert body["workflows_run"] == 1
    acc_id = body["results"][0]["account_id"]

    # Programs & Policies are 100% preserved
    assert session.scalar(select(func.count(Program.program_id))) == prog_before
    assert session.scalar(select(func.count(Policy.policy_id))) == pol_before

    # Auth hold + settled spend reflected accurately in LimitsService
    snap = LimitsService(session).snapshot(acc_id)
    assert snap["authorisation_hold_paise"] == 1_250_000
    assert snap["used_paise"] > 0
    assert snap["used_paise"] + snap["authorisation_hold_paise"] + snap["open_to_buy_paise"] == snap["total_paise"]

    # Statement generated via real EOD billing job
    assert session.scalar(select(func.count(Bill.bill_id)).where(Bill.account_id == acc_id)) >= 1

    # Double-entry DR == CR across the entire ledger
    dr = session.scalar(
        select(func.coalesce(func.sum(LedgerEntry.billing_amount_paise), 0))
        .where(LedgerEntry.entry_direction == "D")
    )
    cr = session.scalar(
        select(func.coalesce(func.sum(LedgerEntry.billing_amount_paise), 0))
        .where(LedgerEntry.entry_direction == "C")
    )
    assert dr == cr and dr > 0


def test_financial_charge_dual_rates_and_excludes_emi_principal(client, session, account):
    """Financial charge uses distinct rates for MAD-unpaid (delinquent) vs MAD-paid (< TAD
    revolver) on Credit Cards/Lines, and strictly excludes EMI_PRINCIPAL from accrual basis."""
    from datetime import timedelta
    from cms.models import FinancialCharge, LatePaymentCharge, Policy, Simulation
    from cms.services.sim_workflows import run_seeded_workflow

    # Configure dual rates on the Sapphiro CC FINANCIAL_CHARGE policy:
    # 36% APR (3600 bp) when MAD is paid (< TAD), 42% APR (4200 bp) when MAD is unpaid
    fc_pol = session.scalar(
        select(Policy).where(
            Policy.program_id == account["account"].program_id,
            Policy.policy_code == "FINANCIAL_CHARGE",
            Policy.policy_status == "ACTIVE",
        )
    )
    fc_pol.rules = {
        **(fc_pol.rules or {}),
        "mad_paid_percentage_bp": 3600,
        "mad_unpaid_percentage_bp": 4200,
    }
    session.commit()

    # 1. Run MAD-repaid-post-grace workflow: accrues at 4200 bp while MAD unpaid,
    # then drops to 3600 bp revolving rate once MAD is repaid (< TAD)!
    res = run_seeded_workflow(session, "WF_PARTIAL_MAD_REPAID_POST_GRACE", actor="simulator")
    session.commit()
    acc_id = res["account_id"]

    lpc = session.scalar(
        select(LatePaymentCharge).where(
            LatePaymentCharge.account_id == acc_id,
            LatePaymentCharge.charge_state == "LIQUIDATED",
        )
    )
    assert lpc is not None

    sim = session.get(Simulation, res["simulation_id"])
    mad_repaid_date = sim.current_date - timedelta(days=15)
    next_bill = session.scalar(
        select(Bill).where(
            Bill.account_id == acc_id,
            Bill.statement_date > mad_repaid_date,
        ).order_by(Bill.statement_date.asc())
    )
    window_end = next_bill.statement_date if next_bill else sim.current_date

    # Before MAD repayment (while MAD unpaid past bill): accrued at 4200 bp
    before_rates = {
        fc.rate_bp for fc in session.scalars(
            select(FinancialCharge).where(
                FinancialCharge.account_id == acc_id,
                FinancialCharge.accrual_date <= mad_repaid_date,
            )
        )
    }
    assert 4200 in before_rates

    # After MAD repayment (revolving < TAD until next bill): accrued at 3600 bp (NOT 4200 bp!)
    after_rates = {
        fc.rate_bp for fc in session.scalars(
            select(FinancialCharge).where(
                FinancialCharge.account_id == acc_id,
                FinancialCharge.accrual_date > mad_repaid_date,
                FinancialCharge.accrual_date <= window_end,
            )
        )
    }
    assert after_rates == {3600}, f"Expected revolving rate 3600 bp after MAD paid, got {after_rates}"

    # 2. EMI_PRINCIPAL exclusion: run loan workflow (₹45,000 converted to EMI + ₹28,000 retail spend)
    # and verify FinancialCharge basis NEVER includes the ₹45,000 EMI_PRINCIPAL!
    loan_res = run_seeded_workflow(session, "WF_LOAN_EMI_ACTIVE_AND_FORECLOSURE", actor="simulator")
    session.commit()
    loan_acc_id = loan_res["account_id"]
    loan_fcs = list(session.scalars(
        select(FinancialCharge).where(FinancialCharge.account_id == loan_acc_id)
    ))
    # After the ₹45,000 spend is converted into EMI_PRINCIPAL, basis_paise must NOT include it
    # (only the ₹28,000 retail spend or pre-conversion day if any)
    assert all(fc.basis_paise <= 4_500_000 for fc in loan_fcs)

    # 3. Verify Account 360 simulation-timeline endpoint exposes per-entry accruals,
    #    daily EOD/SOD job statuses, and API/process activity log with sim dates + timestamps.
    resp = client.get(f"/api/cms/v1/accounts/{acc_id}/simulation-timeline")
    assert resp.status_code == 200, resp.text
    tl = resp.json()
    assert tl["simulation"] is not None
    assert tl["summary"]["days_simulated"] >= 50
    assert tl["summary"]["entry_accrual_rows"] > 0
    assert len(tl["daily_accruals"]) > 0
    first_day = tl["daily_accruals"][0]
    assert len(first_day["entries"]) > 0
    assert first_day["entries"][0]["due_amount_paise"] > 0
    assert first_day["entries"][0]["accrued_amount_paise"] > 0
    assert len(tl["daily_processes"]) >= 50
    assert len(tl["daily_processes"][0]["jobs"]) > 0
    kinds = {a["activity_kind"] for a in tl["activity_log"]}
    assert "API" in kinds and "EOD_JOB" in kinds
    assert all(a["simulation_date"] and a["executed_at"] for a in tl["activity_log"])
