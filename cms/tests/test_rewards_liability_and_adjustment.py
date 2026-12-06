"""Tests for Rewards as a double-entry Liability Ledger (REWARDS_LIABILITY / REWARDS_EXPENSE),
deterministic PERCENTAGE & FLAT rewards policy setup per authorised transaction type,
and the REWARDS_ADJUSTMENT service request."""
from __future__ import annotations

from datetime import date

from sqlalchemy import func, select

from cms.models import LedgerEntry, Policy, User
from cms.services.authorisations import AuthorisationService, SettlementService
from cms.services.rewards import RewardService
from cms.services.service_requests import ServiceRequestService


def _activate_rewards_policy(session, program_id: str, rules: dict) -> Policy:
    # Deactivate existing REWARDS policy so the new deterministic version is active
    for old in session.scalars(
        select(Policy).where(Policy.program_id == program_id, Policy.policy_category == "REWARDS")
    ):
        old.policy_status = "SUPERSEDED"
    pol = Policy(
        policy_id=f"pol_rew_{program_id[-6:]}_{len(str(rules))}",
        program_id=program_id,
        policy_category="REWARDS",
        policy_code="REWARDS",
        policy_name="Deterministic Rewards Liability Policy",
        policy_version=99,
        policy_status="ACTIVE",
        effective_from=date(2024, 1, 1),
        rules=rules,
    )
    session.add(pol)
    session.flush()
    return pol


def _assert_double_entry_balanced(session):
    dr = int(session.scalar(
        select(func.coalesce(func.sum(LedgerEntry.billing_amount_paise), 0))
        .where(LedgerEntry.entry_direction == "D")
    ) or 0)
    cr = int(session.scalar(
        select(func.coalesce(func.sum(LedgerEntry.billing_amount_paise), 0))
        .where(LedgerEntry.entry_direction == "C")
    ) or 0)
    assert dr == cr and dr > 0


def test_deterministic_percentage_rewards_liability_and_refund_reversal(session, account):
    acc = account["account"]
    # 2% rewards value (200 bp) on POS & ECOM authorised transactions; 1 pt = 25 paise
    _activate_rewards_policy(session, acc.program_id, {
        "earn_method": "PERCENTAGE",
        "percentage_bp": 200,
        "eligible_transaction_types": ["POS", "ECOM"],
        "redemption_paise_per_point": 25,
        "min_redemption_points": 100,
    })

    # 1. Eligible POS transaction: Rs 10,000 (1,000,000 paise) -> 2% = 20,000 paise = 800 pts
    auth_pos = AuthorisationService(session).authorise(
        account_id=acc.account_id, amount_paise=1_000_000, channel="POS", merchant_name="Apple BKC"
    )
    stl_pos = SettlementService(session).settle(auth_pos.authorisation_id, settled_amount_paise=1_000_000)

    rs = RewardService(session)
    assert rs.balance(acc.account_id) == 800
    assert rs.liability_balance_paise(acc.account_id) == 20_000

    # 2. Ineligible ATM transaction -> 0 points earned
    auth_atm = AuthorisationService(session).authorise(
        account_id=acc.account_id, amount_paise=200_000, channel="ATM", merchant_name="HDFC ATM"
    )
    SettlementService(session).settle(auth_atm.authorisation_id, settled_amount_paise=200_000)
    assert rs.balance(acc.account_id) == 800
    assert rs.liability_balance_paise(acc.account_id) == 20_000

    # 3. 50% refund reverses 400 points and debits REWARDS_LIABILITY by 10,000 paise
    SettlementService(session).refund(stl_pos.settlement_id, amount_paise=500_000, reason="Partial refund")
    assert rs.balance(acc.account_id) == 400
    assert rs.liability_balance_paise(acc.account_id) == 10_000

    # 4. Redemption of 200 points debits REWARDS_LIABILITY by 5,000 paise & credits REPAYMENT
    out = rs.redeem(acc.account_id, points=200, actor="customer")
    assert out["points_balance"] == 200
    assert out["rewards_liability_paise"] == 5_000
    assert rs.liability_balance_paise(acc.account_id) == 5_000
    _assert_double_entry_balanced(session)


def test_deterministic_flat_rewards_policy_and_rewards_adjustment_sr(session, account):
    acc = account["account"]
    # Flat 150 points per eligible CONTACTLESS/ECOM transaction >= Rs 500; 1 pt = 50 paise
    _activate_rewards_policy(session, acc.program_id, {
        "earn_method": "FLAT",
        "flat_points": 150,
        "min_txn_amount_paise": 50_000,
        "eligible_transaction_types": ["CONTACTLESS", "ECOM"],
        "redemption_paise_per_point": 50,
        "min_redemption_points": 100,
    })

    # Below min_txn_amount_paise (Rs 200) -> 0 points
    a_small = AuthorisationService(session).authorise(
        account_id=acc.account_id, amount_paise=20_000, channel="ECOM", merchant_name="Swiggy"
    )
    SettlementService(session).settle(a_small.authorisation_id, settled_amount_paise=20_000)
    rs = RewardService(session)
    assert rs.balance(acc.account_id) == 0

    # Eligible ECOM spend (Rs 1,500) -> flat 150 points = 7,500 paise liability
    a_big = AuthorisationService(session).authorise(
        account_id=acc.account_id, amount_paise=150_000, channel="ECOM", merchant_name="Amazon"
    )
    SettlementService(session).settle(a_big.authorisation_id, settled_amount_paise=150_000)
    assert rs.balance(acc.account_id) == 150
    assert rs.liability_balance_paise(acc.account_id) == 7_500

    # Service Request: REWARDS_ADJUSTMENT (NSTP) crediting 250 goodwill points on approval
    srs = ServiceRequestService(session)
    sr = srs.create(
        account_id=acc.account_id,
        catalogue_code="REWARDS_ADJUSTMENT",
        parameters={"points": 250, "reason": "Missing milestone campaign points"},
        actor="agent.one",
    )
    assert sr.service_request_status == "PENDING_APPROVAL"
    assert rs.balance(acc.account_id) == 150  # Not credited until approved

    ops_user = session.scalar(select(User).where(User.user_code == "ops.one"))
    resolved = srs.resolve(
        sr.service_request_id,
        resolution="APPROVED",
        reason="Campaign eligibility verified",
        actor_user_id=ops_user.user_id,
    )
    assert resolved.service_request_status == "RESOLVED"
    assert resolved.response_payload["executed"] == "REWARDS_ADJUSTMENT"
    assert resolved.response_payload["points"] == 250
    assert resolved.response_payload["points_balance"] == 400
    assert resolved.response_payload["rewards_liability_paise"] == 20_000  # 400 * 50 paise

    summary = rs.summary(acc.account_id)
    assert summary["points_balance"] == 400
    assert summary["adjusted_points"] == 250
    assert summary["rewards_liability_paise"] == 20_000
    _assert_double_entry_balanced(session)
