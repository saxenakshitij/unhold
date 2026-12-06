"""Starting states for the query specialist's newer questions: reward points, a card hold, repayments."""
from __future__ import annotations

from agents.evals.setups.query import _spend


def _rewards(session, world) -> None:
    """Two settled purchases that earn points (Rs 5,000 and Rs 2,500) and 250 goodwill points."""
    from cms.services.authorisations import AuthorisationService, SettlementService
    from cms.services.rewards import RewardService

    for amount_paise, merchant in ((500_000, "Amazon"), (250_000, "Swiggy")):
        auth = AuthorisationService(session).authorise(
            account_id=world.account_id, amount_paise=amount_paise, channel="ECOM", merchant_name=merchant)
        SettlementService(session).settle(auth.authorisation_id)
    RewardService(session).adjust(world.account_id, points=250, reason="Goodwill points", actor="eval")
    session.flush()


def _pending_hold(session, world) -> None:
    """A Rs 3,500 card authorisation at a hotel that has not settled yet: a hold on the limit."""
    from cms.services.authorisations import AuthorisationService

    AuthorisationService(session).authorise(
        account_id=world.account_id, amount_paise=350_000, channel="POS", merchant_name="Eval Hotel")
    session.flush()


def _repayments(session, world) -> None:
    """Spend, then two repayments of Rs 1,000 and Rs 2,500."""
    from cms.services.billing import BillingService

    _spend(session, world)
    for amount_paise in (100_000, 250_000):
        BillingService(session).receive_repayment(world.account_id, amount_paise=amount_paise, channel="PG")
    session.flush()


def _cycle_ends_on_a_fixed_date(session, world) -> None:
    """The open billing cycle ends on 14 March 2050, so the next statement date does not change from day to day."""
    from datetime import date

    from sqlalchemy import select

    from cms.models import BillingCycle

    _spend(session, world)                       # the first posting opens the cycle
    cycle = session.scalar(select(BillingCycle).where(
        BillingCycle.account_id == world.account_id, BillingCycle.cycle_status == "OPEN"))
    cycle.period_end = date(2050, 3, 14)
    session.flush()


SETUPS = {"query_rewards": _rewards, "query_pending_hold": _pending_hold, "query_repayments": _repayments,
          "query_cycle_fixed": _cycle_ends_on_a_fixed_date}
