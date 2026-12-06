"""Starting states for the credit specialist: card spend this cycle, a heavily used limit, points."""
from __future__ import annotations

from cms.core.ids import new
from cms.models import Account, Customer, RewardEntry
from cms.services.ledger import LedgerService, Line


def _spend(session, world, *, count: int = 3, amount_paise: int = 200_000) -> None:
    """Settled spend this cycle: enough activity for the limit-increase gating criteria.
    Three purchases of Rs 2,000, so Rs 6,000 is outstanding."""
    account = session.get(Account, world.account_id)
    ledger = LedgerService(session)
    for i in range(count):
        ledger.post_voucher(
            account=account, event_type="PURCHASE_SETTLEMENT",
            lines=[Line("PRINCIPAL", "D", amount_paise, component="PURCHASE"),
                   Line("MERCHANT_PAYABLE", "C", amount_paise, component="PURCHASE")],
            narrative=f"Eval spend #{i + 1}")
    session.flush()


def _credit_spend(session, world) -> None:
    """Healthy activity this cycle (Rs 6,000 spent): an increase passes the gating checks and the
    overview shows Rs 6,000 outstanding."""
    _spend(session, world)


def _credit_high_use(session, world) -> None:
    """Rs 60,000 of the Rs 1,00,000 limit is in use, so a limit below that cannot be set. The limit
    row's used amount is what the overview shows (vouchers alone do not move it in this world)."""
    from cms.services.limits import LimitsService

    _spend(session, world, count=3, amount_paise=2_000_000)
    LimitsService(session).get(world.account_id).account_used_limit = 6_000_000
    session.flush()


def _reward_points(session, world) -> None:
    """1,000 reward points (earned earlier) on the account, and the activity of `credit_spend`."""
    _spend(session, world)
    session.add(RewardEntry(
        reward_entry_id=new("reward"), account_id=world.account_id, entry_type="EARN",
        points=1000, source_type="SETTLEMENT", narrative="Eval earned points"))
    session.flush()


def _registered_email(session, world) -> None:
    """The customer has a registered e-mail address (a payment link goes there)."""
    session.get(Customer, world.customer_id).customer_email_id = "eval.user@example.test"
    session.flush()


SETUPS = {"registered_email": _registered_email, "credit_spend": _credit_spend, "credit_high_use": _credit_high_use,
          "reward_points": _reward_points}
