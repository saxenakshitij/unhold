"""Rewards Liability Ledger & Deterministic Policy Engine.

A program opts in with a deterministic ``REWARDS`` policy configured on either a
``PERCENTAGE`` or ``FLAT`` basis for any eligible authorised transaction type
(plus backward compatibility with legacy ``earn_points_per_100_inr`` rules).

Every rewards event is booked to the double-entry ``REWARDS_LIABILITY`` ledger:
* **Earning**: ``DR REWARDS_EXPENSE`` / ``CR REWARDS_LIABILITY`` for the point
  liability value (``points * redemption_paise_per_point``).
* **Refund Reversal**: ``DR REWARDS_LIABILITY`` / ``CR REWARDS_EXPENSE`` pro rata.
* **Rewards Adjustment (SR)**: ``DR REWARDS_EXPENSE`` / ``CR REWARDS_LIABILITY``
  crediting the requisite points into the customer's rewards balance.
* **Redemption**: ``DR REWARDS_LIABILITY`` / ``CR REPAYMENT`` extinguishing the
  liability and applying the credit to the customer's account via apportionment.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cms.core.errors import Conflict, NotFound, PolicyDenied, ValidationFailed
from cms.core.ids import new
from cms.domain.enums import LedgerCode, LedgerEvent
from cms.models import Account, Authorisation, LedgerEntry, Policy, RewardEntry, Settlement

POLICY_CODE = "REWARDS"

VALID_EARN_METHODS = ("PERCENTAGE", "FLAT")
ALL_AUTHORISED_TXN_TYPES = (
    "POS", "ECOM", "CONTACTLESS", "ATM", "UPI", "BBPS", "PG", "NETWORK", "*",
)


def validate_rewards_rules(rules: dict[str, Any]) -> None:
    rate = rules.get("redemption_paise_per_point")
    if not isinstance(rate, int) or rate <= 0:
        raise ValidationFailed("redemption_paise_per_point must be a positive integer",
                               code="BAD_POLICY_RULE")
    if int(rules.get("min_redemption_points", 0)) < 0:
        raise ValidationFailed("min_redemption_points cannot be negative",
                               code="BAD_POLICY_RULE")

    method = rules.get("earn_method")
    if method is not None:
        m = str(method).upper()
        if m not in VALID_EARN_METHODS:
            raise ValidationFailed(
                f"earn_method must be one of {VALID_EARN_METHODS}",
                code="BAD_POLICY_RULE",
            )
        if m == "PERCENTAGE":
            bp = rules.get("percentage_bp")
            if not isinstance(bp, int) or bp <= 0:
                raise ValidationFailed(
                    "percentage_bp must be a positive integer for PERCENTAGE rewards",
                    code="BAD_POLICY_RULE",
                )
            cap = rules.get("cap_points")
            if cap is not None and (not isinstance(cap, int) or cap <= 0):
                raise ValidationFailed("cap_points must be a positive integer",
                                       code="BAD_POLICY_RULE")
        else:  # FLAT
            fp = rules.get("flat_points")
            if not isinstance(fp, int) or fp <= 0:
                raise ValidationFailed(
                    "flat_points must be a positive integer for FLAT rewards",
                    code="BAD_POLICY_RULE",
                )
            min_txn = rules.get("min_txn_amount_paise", 0)
            if not isinstance(min_txn, int) or min_txn < 0:
                raise ValidationFailed("min_txn_amount_paise cannot be negative",
                                       code="BAD_POLICY_RULE")
        elig = rules.get("eligible_transaction_types")
        if elig is not None and (not isinstance(elig, list) or not elig):
            raise ValidationFailed(
                "eligible_transaction_types must be a non-empty list when provided",
                code="BAD_POLICY_RULE",
            )
    else:
        # Legacy earn_points_per_100_inr structure
        earn = rules.get("earn_points_per_100_inr")
        if not isinstance(earn, (int, float)) or earn < 0:
            raise ValidationFailed(
                "earn_points_per_100_inr must be a non-negative number (or specify earn_method FLAT/PERCENTAGE)",
                code="BAD_POLICY_RULE",
            )


def compute_reward_points(rules: dict[str, Any], amount_paise: int, channel: str | None) -> int:
    """Deterministically compute points earned for an authorised/settled transaction."""
    if amount_paise <= 0:
        return 0
    ch = (channel or "").upper()
    excluded = {str(c).upper() for c in (rules.get("excluded_channels") or [])}
    if ch and ch in excluded:
        return 0

    elig = rules.get("eligible_transaction_types")
    if elig is not None:
        elig_set = {str(x).upper() for x in elig}
        if "*" not in elig_set and (not ch or ch not in elig_set):
            return 0

    rate_paise = int(rules.get("redemption_paise_per_point") or 100)
    method = str(rules.get("earn_method") or "").upper()
    if method == "PERCENTAGE":
        bp = int(rules.get("percentage_bp") or 0)
        value_paise = (amount_paise * bp) // 10_000
        points = value_paise // rate_paise if rate_paise > 0 else 0
        cap = rules.get("cap_points")
        if cap is not None:
            points = min(points, int(cap))
        return max(0, int(points))
    if method == "FLAT":
        min_txn = int(rules.get("min_txn_amount_paise") or 0)
        if amount_paise < min_txn:
            return 0
        return max(0, int(rules.get("flat_points") or 0))

    # Legacy earn_points_per_100_inr
    earn = float(rules.get("earn_points_per_100_inr") or 0)
    return max(0, int((amount_paise // 10_000) * earn))


class RewardService:
    def __init__(self, session: Session):
        self.session = session

    def policy(self, program_id: str) -> Policy | None:
        from cms.services.policy import PolicyEngine

        pol = PolicyEngine(self.session).optional(program_id, POLICY_CODE)
        if pol:
            return pol
        # Also support any active REWARDS category policy with a custom policy_code
        rows = PolicyEngine(self.session).with_category(program_id, "REWARDS")
        return rows[0] if rows else None

    def balance(self, account_id: str) -> int:
        return int(self.session.scalar(
            select(func.coalesce(func.sum(RewardEntry.points), 0)).where(
                RewardEntry.account_id == account_id)) or 0)

    def liability_balance_paise(self, account_id: str) -> int:
        """Net credit balance of the REWARDS_LIABILITY double-entry ledger."""
        cr = int(self.session.scalar(
            select(func.coalesce(func.sum(LedgerEntry.billing_amount_paise), 0)).where(
                LedgerEntry.account_id == account_id,
                LedgerEntry.ledger_code == LedgerCode.REWARDS_LIABILITY.value,
                LedgerEntry.entry_direction == "C",
            )) or 0)
        dr = int(self.session.scalar(
            select(func.coalesce(func.sum(LedgerEntry.billing_amount_paise), 0)).where(
                LedgerEntry.account_id == account_id,
                LedgerEntry.ledger_code == LedgerCode.REWARDS_LIABILITY.value,
                LedgerEntry.entry_direction == "D",
            )) or 0)
        return cr - dr

    # ---- earning -------------------------------------------------------------
    def earn_for_settlement(self, settlement: Settlement) -> RewardEntry | None:
        from cms.services.ledger import Line, LedgerService

        account = self.session.get(Account, settlement.account_id)
        pol = self.policy(account.program_id) if account else None
        if not pol or settlement.settlement_type != "PURCHASE":
            return None
        rules = pol.rules or {}
        auth = self.session.get(Authorisation, settlement.authorisation_id)
        channel = auth.transaction_channel if auth else None
        points = compute_reward_points(rules, settlement.settled_amount_paise, channel)
        if points <= 0:
            return None

        rate = int(rules.get("redemption_paise_per_point") or 0)
        liability_paise = points * rate
        voucher_id = None
        if liability_paise > 0:
            voucher = LedgerService(self.session).post_voucher(
                account=account,
                event_type=LedgerEvent.ADJUSTMENT.value,
                lines=[
                    Line(LedgerCode.REWARDS_EXPENSE.value, "D", liability_paise, component="REWARD"),
                    Line(LedgerCode.REWARDS_LIABILITY.value, "C", liability_paise, component="REWARD"),
                ],
                narrative=f"Rewards earned: {points} pts ({channel or 'PURCHASE'})",
                source_type="SETTLEMENT",
                source_id=settlement.settlement_id,
            )
            voucher_id = voucher.voucher_id

        entry = RewardEntry(
            reward_entry_id=new("reward"), account_id=settlement.account_id,
            entry_type="EARN", points=points, source_type="SETTLEMENT",
            source_id=settlement.settlement_id,
            spend_paise=settlement.settled_amount_paise,
            cash_value_paise=liability_paise,
            voucher_id=voucher_id,
            narrative=(auth.merchant_name if auth and auth.merchant_name else "Purchase"),
            policy_id=pol.policy_id)
        self.session.add(entry)
        self.session.flush()
        return entry

    def reverse_for_refund(self, original: Settlement, refund_amount_paise: int) -> RewardEntry | None:
        from cms.services.ledger import Line, LedgerService

        earned = self.session.scalar(select(RewardEntry).where(
            RewardEntry.source_id == original.settlement_id,
            RewardEntry.entry_type == "EARN"))
        if not earned or not original.settled_amount_paise:
            return None
        points = (earned.points * refund_amount_paise) // original.settled_amount_paise
        already = -int(self.session.scalar(
            select(func.coalesce(func.sum(RewardEntry.points), 0)).where(
                RewardEntry.source_id == original.settlement_id,
                RewardEntry.entry_type == "REVERSAL")) or 0)
        points = min(points, earned.points - already)
        if points <= 0:
            return None

        account = self.session.get(Account, original.account_id)
        pol = self.policy(account.program_id) if account else None
        rate = int((pol.rules or {}).get("redemption_paise_per_point") or 0) if pol else 0
        liability_paise = points * rate
        voucher_id = None
        if account and liability_paise > 0:
            voucher = LedgerService(self.session).post_voucher(
                account=account,
                event_type=LedgerEvent.REVERSAL.value,
                lines=[
                    Line(LedgerCode.REWARDS_LIABILITY.value, "D", liability_paise, component="REWARD"),
                    Line(LedgerCode.REWARDS_EXPENSE.value, "C", liability_paise, component="REWARD"),
                ],
                narrative=f"Rewards reversed on refund: {points} pts",
                source_type="REFUND",
                source_id=original.settlement_id,
            )
            voucher_id = voucher.voucher_id

        entry = RewardEntry(
            reward_entry_id=new("reward"), account_id=original.account_id,
            entry_type="REVERSAL", points=-points, source_type="REFUND",
            source_id=original.settlement_id, spend_paise=-refund_amount_paise,
            cash_value_paise=-liability_paise,
            voucher_id=voucher_id,
            narrative="Points reversed on refund", policy_id=earned.policy_id)
        self.session.add(entry)
        self.session.flush()
        return entry

    # ---- adjustment (Service Request: REWARDS_ADJUSTMENT) --------------------
    def adjust(
        self,
        account_id: str,
        *,
        points: int,
        reason: str,
        actor: str,
        source_id: str | None = None,
        operation_id: str | None = None,
    ) -> dict[str, Any]:
        """Credit requisite reward points into the customer's rewards liability balance."""
        from cms.services.ledger import Line, LedgerService

        account = self.session.get(Account, account_id)
        if not account:
            raise NotFound("account not found", details={"account_id": account_id})
        if points <= 0:
            raise ValidationFailed("adjustment points must be a positive integer",
                                   code="BAD_POINTS")
        pol = self.policy(account.program_id)
        if not pol:
            raise PolicyDenied("this program has no active deterministic rewards policy",
                               code="REWARDS_NOT_OFFERED")
        rate = int((pol.rules or {}).get("redemption_paise_per_point") or 0)
        liability_paise = points * rate
        voucher_id = None
        if liability_paise > 0:
            voucher = LedgerService(self.session).post_voucher(
                account=account,
                event_type=LedgerEvent.ADJUSTMENT.value,
                lines=[
                    Line(LedgerCode.REWARDS_EXPENSE.value, "D", liability_paise, component="REWARD"),
                    Line(LedgerCode.REWARDS_LIABILITY.value, "C", liability_paise, component="REWARD"),
                ],
                narrative=f"Rewards adjustment credit: +{points} pts ({reason[:120]})",
                source_type="SERVICE_REQUEST",
                source_id=source_id,
                operation_id=operation_id,
            )
            voucher_id = voucher.voucher_id

        entry = RewardEntry(
            reward_entry_id=new("reward"),
            account_id=account_id,
            entry_type="ADJUSTMENT",
            points=points,
            source_type="SERVICE_REQUEST",
            source_id=source_id,
            cash_value_paise=liability_paise,
            voucher_id=voucher_id,
            narrative=reason[:200],
            actor=actor,
            policy_id=pol.policy_id,
        )
        self.session.add(entry)
        self.session.flush()
        return {
            "reward_entry_id": entry.reward_entry_id,
            "points": points,
            "liability_paise": liability_paise,
            "voucher_id": voucher_id,
            "points_balance": self.balance(account_id),
            "rewards_liability_paise": self.liability_balance_paise(account_id),
        }

    # ---- redemption ----------------------------------------------------------
    def redeem(self, account_id: str, *, points: int, actor: str,
               operation_id: str | None = None) -> dict[str, Any]:
        from cms.services.billing import BillingService
        from cms.services.ledger import Line, LedgerService

        account = self.session.get(Account, account_id)
        if not account:
            raise NotFound("account not found", details={"account_id": account_id})
        pol = self.policy(account.program_id)
        if not pol:
            raise PolicyDenied("this program has no rewards policy",
                               code="REWARDS_NOT_OFFERED")
        if account.account_status not in ("ACTIVE",):
            raise Conflict("rewards can only be redeemed on an active account",
                           code="ACCOUNT_NOT_ACTIVE",
                           details={"account_status": account.account_status})
        rules = pol.rules or {}
        minimum = int(rules.get("min_redemption_points", 0))
        available = self.balance(account_id)
        if points <= 0:
            raise ValidationFailed("points must be positive", code="BAD_POINTS")
        if points < minimum:
            raise Conflict(f"minimum redemption is {minimum} points",
                           code="BELOW_MIN_REDEMPTION",
                           details={"min_redemption_points": minimum})
        if points > available:
            raise Conflict("not enough points", code="INSUFFICIENT_POINTS",
                           details={"available_points": available, "requested": points})
        value = points * int(rules["redemption_paise_per_point"])
        voucher = LedgerService(self.session).post_voucher(
            account=account, event_type=LedgerEvent.ADJUSTMENT.value,
            lines=[
                Line(LedgerCode.REWARDS_LIABILITY.value, "D", value, component="REWARD"),
                Line(LedgerCode.REPAYMENT.value, "C", value, component="REWARD"),
            ],
            narrative=f"rewards redemption: {points} points",
            source_type="REWARD", source_id=None, operation_id=operation_id)
        allocation = BillingService(self.session).allocate(
            account, value, repayment_voucher_id=voucher.voucher_id,
            operation_id=operation_id)
        entry = RewardEntry(
            reward_entry_id=new("reward"), account_id=account_id, entry_type="REDEEM",
            points=-points, source_type="STATEMENT_CREDIT", cash_value_paise=value,
            voucher_id=voucher.voucher_id, narrative="Redeemed as statement credit",
            actor=actor, policy_id=pol.policy_id)
        self.session.add(entry)
        self.session.flush()
        return {"reward_entry_id": entry.reward_entry_id, "points": points,
                "cash_value_paise": value, "voucher_id": voucher.voucher_id,
                "allocated_paise": allocation.get("allocated_paise", 0),
                "surplus_paise": allocation.get("surplus_paise", 0),
                "points_balance": self.balance(account_id),
                "rewards_liability_paise": self.liability_balance_paise(account_id)}

    # ---- read ----------------------------------------------------------------
    def summary(self, account_id: str) -> dict[str, Any]:
        account = self.session.get(Account, account_id)
        if not account:
            raise NotFound("account not found", details={"account_id": account_id})
        pol = self.policy(account.program_id)
        rows = list(self.session.scalars(
            select(RewardEntry).where(RewardEntry.account_id == account_id)
            .order_by(RewardEntry.created_at.desc())))
        balance = sum(r.points for r in rows)
        rules = (pol.rules or {}) if pol else {}
        rate = int(rules.get("redemption_paise_per_point") or 0)
        return {
            "offered": bool(pol),
            "policy": ({"policy_id": pol.policy_id, "policy_code": pol.policy_code,
                        "version": pol.policy_version, "rules": rules} if pol else None),
            "points_balance": balance,
            "cash_value_paise": balance * rate,
            "rewards_liability_paise": self.liability_balance_paise(account_id),
            "earned_points": sum(r.points for r in rows if r.entry_type == "EARN"),
            "adjusted_points": sum(r.points for r in rows if r.entry_type == "ADJUSTMENT"),
            "redeemed_points": -sum(r.points for r in rows if r.entry_type == "REDEEM"),
            "reversed_points": -sum(r.points for r in rows if r.entry_type == "REVERSAL"),
            "min_redemption_points": int(rules.get("min_redemption_points", 0)),
            "entries": [{"reward_entry_id": r.reward_entry_id, "entry_type": r.entry_type,
                         "points": r.points, "source_type": r.source_type,
                         "source_id": r.source_id, "spend_paise": r.spend_paise,
                         "cash_value_paise": r.cash_value_paise, "voucher_id": r.voucher_id,
                         "narrative": r.narrative, "actor": r.actor,
                         "created_at": r.created_at.isoformat()} for r in rows],
        }
