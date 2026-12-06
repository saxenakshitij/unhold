"""Authorisation and settlement.

They are two events with two lifetimes:

* **Authorisation** asks "may this spend happen?". It checks the account, the
  instrument, the block-code matrix and available credit, then places a hold. It
  writes no ledger entry, because no money has moved and nothing is owed yet.
* **Settlement** is the bank being told the spend happened. Only here does the
  principal debit enter the principal sub-ledger and the common ledger.

Keeping them apart is what stops the classic bug where an authorised-but-never-
settled transaction inflates outstanding balance and the customer is billed for
something that was only ever a hold.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cms.core import clock
from cms.core.errors import Conflict, IllegalState, NotFound
from cms.core.ids import new
from cms.domain.chart import LedgerCode
from cms.domain.enums import AuthorisationStatus, LedgerEvent
from cms.models import Account, Authorisation, Card, LimitHold, Settlement
from cms.services.blockcodes import BlockCodeService
from cms.services.events import EventService
from cms.services.ledger import LedgerService, Line
from cms.services.limits import LimitsService

AUTH_TTL_MINUTES = 30


class AuthorisationService:
    def __init__(self, session: Session):
        self.session = session
        self.limits = LimitsService(session)
        self.ledger = LedgerService(session)
        self.block_codes = BlockCodeService(session)

    def get(self, authorisation_id: str) -> Authorisation:
        auth = self.session.get(Authorisation, authorisation_id)
        if not auth:
            raise NotFound("authorisation not found",
                           details={"authorisation_id": authorisation_id})
        return auth

    def authorise(self, *, account_id: str, amount_paise: int,
                  channel: str = "ECOM", card_id: str | None = None,
                  merchant_name: str | None = None, mcc: str | None = None,
                  external_ref: str | None = None,
                  operation_id: str | None = None) -> Authorisation:
        account = self.session.get(Account, account_id)
        if not account:
            raise NotFound("account not found", details={"account_id": account_id})
        if account.account_status != "ACTIVE" or account.account_lifecycle in ("CLOSED", "WRITE_OFF"):
            raise Conflict("account is not active",
                           code="ACCOUNT_NOT_ACTIVE",
                           details={"account_status": account.account_status,
                                    "account_lifecycle": account.account_lifecycle})
        if amount_paise <= 0:
            raise Conflict("authorisation amount must be positive",
                           code="INVALID_AMOUNT")

        if card_id:
            card = self.session.get(Card, card_id)
            if not card or card.account_id != account_id:
                raise NotFound("card not found on this account",
                               details={"card_id": card_id})
            if card.card_status in ("PERM_BLOCKED", "TEMP_BLOCKED", "CRM_TEMP_BLOCKED",
                                    "EXPIRED", "LOST", "STOLEN"):
                raise Conflict("card cannot be used",
                               code="CARD_NOT_USABLE",
                               details={"card_status": card.card_status})
            if card.card_expiry_date and card.card_expiry_date < clock.today():
                raise Conflict("card has expired", code="CARD_EXPIRED",
                               details={"card_expiry_date": card.card_expiry_date.isoformat()})
            channel_flag = {"ECOM": card.domestic_ecom, "POS": card.domestic_pos,
                            "ATM": card.domestic_atm,
                            "CONTACTLESS": card.domestic_contactless}.get(channel)
            if channel_flag is False:
                raise Conflict(f"channel {channel} is disabled on this card",
                               code="CARD_CHANNEL_DISABLED",
                               details={"card_id": card_id, "channel": channel})

        self._check_permission(account_id, channel, card_id=card_id)
        from cms.services.channel_limits import ChannelLimitService

        ChannelLimitService(self.session).check(account_id, channel, amount_paise)

        auth = Authorisation(
            authorisation_id=new("authorisation"), account_id=account_id,
            card_id=card_id, program_id=account.program_id,
            authorisation_amount_paise=amount_paise,
            transaction_currency=account.currency,
            billing_currency=account.currency,
            billing_amount_paise=amount_paise,
            due_amount_paise=0,
            authorisation_status=AuthorisationStatus.AUTHORISED.value,
            transaction_channel=channel, merchant_name=merchant_name,
            merchant_category_code=mcc, external_ref=external_ref,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=AUTH_TTL_MINUTES),
            response_code="00")
        self.session.add(auth)
        self.session.flush()
        ChannelLimitService(self.session).record_usage(account_id, channel,
                                                       amount_paise)

        hold = self.limits.authorise(
            account_id, amount_paise, authorisation_id=auth.authorisation_id,
            bucket=("CASH" if channel == "ATM" else "OVERALL"),
            ttl_minutes=AUTH_TTL_MINUTES)
        auth.hold_id = hold.hold_id
        self.session.flush()
        from cms.services.outreach import OutreachService

        OutreachService(self.session).screen_safely(auth)
        return auth

    def _check_permission(self, account_id: str, channel: str, *,
                          card_id: str | None = None) -> None:
        action_map = {"ECOM": "AUTH_ECOM", "POS": "AUTH_POS",
                      "ATM": "AUTH_CASH_WITHDRAWAL",
                      "CONTACTLESS": "AUTH_CONTACTLESS",
                      "UPI": "AUTH_UPI",
                      "BANK_TRANSFER": "AUTH_BANK_TRANSFER"}
        action = action_map.get(channel, "AUTH_ECOM")
        check = self.block_codes.check_action(account_id, action, card_id=card_id)
        if not check["allowed"]:
            raise Conflict("blocked by " + str(check.get("denied_by")),
                           code="AUTHORISATION_BLOCKED",
                           details=check)

    def expire_stale(self, now: datetime | None = None) -> int:
        now = now or datetime.now(timezone.utc)
        stale = list(self.session.scalars(
            select(Authorisation).where(
                Authorisation.authorisation_status == "AUTHORISED",
                Authorisation.expires_at < now)))
        from cms.services.channel_limits import ChannelLimitService

        for auth in stale:
            auth.authorisation_status = AuthorisationStatus.EXPIRED.value
            if auth.hold_id:
                self.limits.release(auth.hold_id, status="EXPIRED")
                ChannelLimitService(self.session).release_usage(
                    auth.account_id, auth.transaction_channel,
                    auth.authorisation_amount_paise)
        self.session.flush()
        return len(stale)


class SettlementService:
    def __init__(self, session: Session):
        self.session = session
        self.ledger = LedgerService(session)
        self.limits = LimitsService(session)

    def get(self, settlement_id: str) -> Settlement:
        settlement = self.session.get(Settlement, settlement_id)
        if not settlement:
            raise NotFound("settlement not found",
                           details={"settlement_id": settlement_id})
        return settlement

    def settle(self, authorisation_id: str, *, settled_amount_paise: int | None = None,
               batch_ref: str | None = None,
               operation_id: str | None = None) -> Settlement:
        auth = self.session.get(Authorisation, authorisation_id)
        if not auth:
            raise NotFound("authorisation not found",
                           details={"authorisation_id": authorisation_id})
        if auth.authorisation_status == AuthorisationStatus.SETTLED.value:
            raise Conflict("authorisation already settled",
                           code="ALREADY_SETTLED")
        if auth.authorisation_status != AuthorisationStatus.AUTHORISED.value:
            raise IllegalState("only an authorised transaction can be settled",
                               details={"authorisation_status": auth.authorisation_status})
        if auth.expires_at and auth.expires_at < datetime.now(timezone.utc):
            auth.authorisation_status = AuthorisationStatus.EXPIRED.value
            if auth.hold_id:
                self.limits.release(auth.hold_id, status="EXPIRED")
            raise IllegalState("authorisation has expired", code="AUTHORISATION_EXPIRED")

        amount = (settled_amount_paise if settled_amount_paise is not None
                  else auth.authorisation_amount_paise)
        if amount <= 0:
            raise Conflict("settlement amount must be positive", code="INVALID_AMOUNT")

        account = self.session.get(Account, auth.account_id)
        bucket = "CASH" if auth.transaction_channel == "ATM" else "OVERALL"
        settlement = Settlement(
            settlement_id=new("settlement"), authorisation_id=auth.authorisation_id,
            account_id=auth.account_id, program_id=auth.program_id,
            settled_amount_paise=amount, settlement_type="PURCHASE",
            transaction_currency=account.currency,
            billing_currency=account.currency,
            billing_amount_paise=amount, due_amount_paise=amount,
            settlement_status="POSTED",
            batch_ref=batch_ref,
            variance_paise=amount - auth.authorisation_amount_paise)
        self.session.add(settlement)

        for entry in self.ledger.entries_of(settlement.voucher_id):
            entry.merchant_name = auth.merchant_name

        if auth.hold_id:
            hold = self.session.get(LimitHold, auth.hold_id)
            held = hold.amount_paise if hold else amount
            # settlement moves the amount from the hold into used
            self.limits.settle_hold(auth.hold_id)
            variance = amount - held
            if variance > 0:
                self.limits.consume(auth.account_id, variance, bucket=bucket,
                                    allow_overlimit=True)
            elif variance < 0:
                self.limits.release_used(auth.account_id, -variance, bucket=bucket)
        else:
            self.limits.consume(auth.account_id, amount, bucket=bucket,
                                allow_overlimit=True)

        # A cash advance is principal too, but it sits in its own receivable so it
        # can carry a different rate, limit and repayment priority.
        receivable = (LedgerCode.CASH_PRINCIPAL.value if auth.transaction_channel == "ATM"
                      else LedgerCode.PRINCIPAL.value)
        voucher = self.ledger.post_voucher(
            account=account, event_type=LedgerEvent.PURCHASE_SETTLEMENT.value,
            lines=[
                Line(receivable, "D", amount, component="PURCHASE"),
                Line(LedgerCode.MERCHANT_PAYABLE.value, "C", amount,
                     component="PURCHASE"),
            ],
            narrative=auth.merchant_name or f"settlement of {auth.authorisation_id}",
            source_type="SETTLEMENT", source_id=settlement.settlement_id,
            operation_id=operation_id)

        settlement.voucher_id = voucher.voucher_id
        auth.authorisation_status = AuthorisationStatus.SETTLED.value
        EventService(self.session).emit(
            "settlement.posted",
            dedupe_key=f"settlement.posted:{settlement.settlement_id}",
            account_id=auth.account_id,
            payload={"settlement_id": settlement.settlement_id,
                     "authorisation_id": auth.authorisation_id,
                     "amount_paise": amount, "voucher_id": voucher.voucher_id,
                     "channel": auth.transaction_channel})
        self.session.flush()
        from cms.services.rewards import RewardService
        RewardService(self.session).earn_for_settlement(settlement)
        return settlement

    def refund(self, settlement_id: str, *, amount_paise: int | None = None,
               reason: str, operation_id: str | None = None) -> dict:
        """Refund a settled transaction.

        The refund is itself a settlement row - same table, opposite direction -
        referencing the original. It posts back to principal, and if the customer
        had already paid, the resulting credit balance is swept into SURPLUS.
        """
        original = self.get(settlement_id)
        if original.settlement_type != "PURCHASE":
            raise Conflict("only a purchase settlement can be refunded",
                           code="NOT_REFUNDABLE")
        if original.settlement_status == "REVERSED":
            raise Conflict("settlement has been reversed", code="ALREADY_REVERSED")

        refunded = self.session.scalar(
            select(func.coalesce(func.sum(Settlement.settled_amount_paise), 0)).where(
                Settlement.refund_of_settlement_id == settlement_id,
                Settlement.settlement_status == "POSTED")) or 0
        remaining = original.settled_amount_paise - int(refunded)
        amount = amount_paise if amount_paise is not None else remaining
        if amount <= 0 or amount > remaining:
            raise Conflict("refund amount must be positive and within the original",
                           code="INVALID_REFUND_AMOUNT",
                           details={"remaining_paise": remaining,
                                    "requested_paise": amount})

        account = self.session.get(Account, original.account_id)
        refund = Settlement(
            settlement_id=new("settlement"),
            authorisation_id=original.authorisation_id,
            account_id=original.account_id, program_id=original.program_id,
            settled_amount_paise=amount, settlement_type="REFUND",
            transaction_currency=original.transaction_currency,
            billing_currency=original.billing_currency,
            billing_amount_paise=amount, due_amount_paise=-amount,
            refund_of_settlement_id=settlement_id,
            settlement_status="POSTED", batch_ref=None, variance_paise=0)
        self.session.add(refund)

        orig_auth = self.session.get(Authorisation, original.authorisation_id)
        is_cash = bool(orig_auth and orig_auth.transaction_channel == "ATM")
        receivable = (LedgerCode.CASH_PRINCIPAL.value if is_cash
                      else LedgerCode.PRINCIPAL.value)
        bucket = "CASH" if is_cash else "OVERALL"

        voucher = self.ledger.post_voucher(
            account=account, event_type=LedgerEvent.SETTLEMENT_REFUND.value,
            lines=[
                Line(receivable, "C", amount, component="PURCHASE"),
                Line(LedgerCode.MERCHANT_PAYABLE.value, "D", amount,
                     component="PURCHASE"),
            ],
            narrative=f"refund of settlement {settlement_id}: {reason}",
            source_type="SETTLEMENT", source_id=refund.settlement_id,
            operation_id=operation_id)
        refund.voucher_id = voucher.voucher_id

        self.limits.release_used(original.account_id, amount, bucket=bucket)
        from cms.services.rewards import RewardService
        RewardService(self.session).reverse_for_refund(original, amount)
        surplus = self.ledger.move_excess_to_surplus(
            account=account, reason=f"refund of {settlement_id}",
            operation_id=operation_id)
        self.session.flush()
        return {"refund": refund, "voucher_id": voucher.voucher_id,
                "surplus_paise": surplus}

    def reverse(self, settlement_id: str, *, reason: str,
                operation_id: str | None = None) -> dict:
        settlement = self.get(settlement_id)
        if settlement.settlement_status == "REVERSED":
            raise Conflict("settlement already reversed", code="ALREADY_REVERSED")
        if settlement.settlement_type != "PURCHASE":
            raise Conflict("only purchase settlements can be reversed",
                           code="NOT_REVERSIBLE")
        has_refunds = self.session.scalar(
            select(func.count(Settlement.settlement_id)).where(
                Settlement.refund_of_settlement_id == settlement_id,
                Settlement.settlement_status == "POSTED")) or 0
        if has_refunds:
            raise Conflict("cannot reverse a settlement that has posted refunds",
                           code="HAS_POSTED_REFUNDS")
        orig_auth = self.session.get(Authorisation, settlement.authorisation_id)
        bucket = ("CASH" if orig_auth and orig_auth.transaction_channel == "ATM"
                  else "OVERALL")
        voucher = self.ledger.reverse_voucher(settlement.voucher_id, reason=reason,
                                              operation_id=operation_id)
        settlement.settlement_status = "REVERSED"
        self.limits.release_used(settlement.account_id,
                                 settlement.settled_amount_paise, bucket=bucket)
        account = self.session.get(Account, settlement.account_id)
        self.ledger.move_excess_to_surplus(
            account=account, reason=f"reversal of {settlement_id}",
            operation_id=operation_id)
        self.session.flush()
        return {"settlement_id": settlement_id, "status": "REVERSED",
                "reversal_voucher_id": voucher.voucher_id}
