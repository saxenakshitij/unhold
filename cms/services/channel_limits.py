"""Channel limits: POS, contactless, online, UPI and ATM.

Each channel is either open or switched off, and can be capped per transaction and
per day. Card-level switches already exist on the card; these are the account-level
controls that sit above them.

Changes never write directly. A toggle or a limit change is raised as a service
request (`CHANNEL_LIMIT_TOGGLE` / `CHANNEL_LIMIT_SET`, both NSTP) and only lands on
the account when the request is approved, so every change carries a maker and a
checker.
"""
from __future__ import annotations


from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.core import clock
from cms.core.errors import Conflict, NotFound
from cms.core.ids import new
from cms.models import Account, ChannelLimit

CHANNELS = ("POS", "CONTACTLESS", "ONLINE", "UPI", "ATM")

#: The authorisation channel to the channel-limit bucket.
CHANNEL_OF = {"POS": "POS", "CONTACTLESS": "CONTACTLESS", "ECOM": "ONLINE",
              "ONLINE": "ONLINE", "UPI": "UPI", "ATM": "ATM"}

#: Sensible starting caps, in paise, until an operator changes them.
DEFAULTS = {
    "POS": (5_000_000, 20_000_000),          # 50,000 per transaction, 2,00,000 a day
    "CONTACTLESS": (500_000, 500_000),       # 5,000 tap-and-go
    "ONLINE": (20_000_000, 50_000_000),      # 2,00,000 per transaction, 5,00,000 a day
    "UPI": (100_000, 100_000),               # 1,000 (UPI small-value)
    "ATM": (5_000_000, 10_000_000),          # 50,000 per withdrawal, 1,00,000 a day
}


class ChannelLimitService:
    def __init__(self, session: Session):
        self.session = session

    # -- setup -------------------------------------------------------------
    def ensure_defaults(self, account_id: str) -> list[ChannelLimit]:
        rows = {row.channel: row for row in self.list(account_id)}
        created = []
        for channel in CHANNELS:
            if channel in rows:
                continue
            per_txn, daily = DEFAULTS[channel]
            row = ChannelLimit(channel_limit_id=new("channel_limit"),
                               account_id=account_id, channel=channel,
                               is_enabled=True, per_transaction_paise=per_txn,
                               daily_paise=daily, daily_used_paise=0,
                               usage_date=clock.today())
            self.session.add(row)
            created.append(row)
        self.session.flush()
        return created

    def list(self, account_id: str) -> list[ChannelLimit]:
        rows = list(self.session.scalars(
            select(ChannelLimit).where(ChannelLimit.account_id == account_id)))
        order = {channel: index for index, channel in enumerate(CHANNELS)}
        return sorted(rows, key=lambda r: order.get(r.channel, 99))

    def get(self, account_id: str, channel: str) -> ChannelLimit:
        row = self.session.scalar(
            select(ChannelLimit).where(ChannelLimit.account_id == account_id,
                                       ChannelLimit.channel == channel))
        if not row:
            raise NotFound("channel limit not configured",
                           details={"account_id": account_id, "channel": channel})
        return row

    def snapshot(self, account_id: str) -> dict:
        rows = self.list(account_id)
        if not rows:
            if not self.session.get(Account, account_id):
                raise NotFound("account not found", details={"account_id": account_id})
            rows = self.ensure_defaults(account_id)
        return {"account_id": account_id, "items": [
            {"channel": r.channel, "enabled": r.is_enabled,
             "per_transaction_paise": r.per_transaction_paise,
             "daily_paise": r.daily_paise,
             "daily_used_paise": r.daily_used_paise,
             "daily_available_paise": max(0, r.daily_paise - r.daily_used_paise),
             "usage_date": r.usage_date.isoformat() if r.usage_date else None}
            for r in rows]}

    # -- enforcement -------------------------------------------------------
    def check(self, account_id: str, channel: str, amount_paise: int) -> None:
        """Refuse a transaction the channel does not permit."""
        bucket = CHANNEL_OF.get(channel)
        if not bucket:
            return
        row = self.session.scalar(
            select(ChannelLimit).where(ChannelLimit.account_id == account_id,
                                       ChannelLimit.channel == bucket))
        if not row:
            return  # not configured: the card and overall limits still apply

        if not row.is_enabled:
            raise Conflict(f"{bucket} is switched off for this account",
                           code="CHANNEL_DISABLED",
                           details={"channel": bucket})

        if row.usage_date != clock.today():
            row.usage_date = clock.today()
            row.daily_used_paise = 0

        if row.per_transaction_paise and amount_paise > row.per_transaction_paise:
            raise Conflict(f"{bucket} per-transaction limit exceeded",
                           code="CHANNEL_LIMIT_EXCEEDED",
                           details={"channel": bucket,
                                    "limit_paise": row.per_transaction_paise,
                                    "requested_paise": amount_paise})
        if row.daily_paise and row.daily_used_paise + amount_paise > row.daily_paise:
            raise Conflict(f"{bucket} daily limit exceeded",
                           code="CHANNEL_DAILY_LIMIT_EXCEEDED",
                           details={"channel": bucket, "limit_paise": row.daily_paise,
                                    "used_paise": row.daily_used_paise,
                                    "requested_paise": amount_paise})

    def release_usage(self, account_id: str, channel: str,
                      amount_paise: int) -> None:
        """Give the daily allowance back (reversal or expiry)."""
        bucket = CHANNEL_OF.get(channel)
        if not bucket:
            return
        row = self.session.scalar(
            select(ChannelLimit).where(ChannelLimit.account_id == account_id,
                                       ChannelLimit.channel == bucket))
        if not row:
            return
        if row.usage_date != clock.today():
            row.usage_date = clock.today()
            row.daily_used_paise = 0
            return
        row.daily_used_paise = max(0, row.daily_used_paise - amount_paise)

    def record_usage(self, account_id: str, channel: str, amount_paise: int) -> None:
        bucket = CHANNEL_OF.get(channel)
        if not bucket:
            return
        row = self.session.scalar(
            select(ChannelLimit).where(ChannelLimit.account_id == account_id,
                                       ChannelLimit.channel == bucket))
        if not row:
            return
        if row.usage_date != clock.today():
            row.usage_date = clock.today()
            row.daily_used_paise = 0
        row.daily_used_paise += amount_paise

    # -- changes -----------------------------------------------------------
    def validate_change(self, account_id: str, channel: str, *,
                        per_transaction_paise: int | None = None,
                        daily_paise: int | None = None) -> ChannelLimit:
        """The checks ``apply`` makes, without changing anything, so a request that could
        never be applied is refused when it is raised, not when a team approves it."""
        if channel not in CHANNELS:
            raise Conflict("unknown channel", code="UNKNOWN_CHANNEL",
                           details={"channel": channel, "supported": list(CHANNELS)})
        self.ensure_defaults(account_id)
        row = self.get(account_id, channel)
        for value in (per_transaction_paise, daily_paise):
            if value is not None and int(value) < 0:
                raise Conflict("limit cannot be negative", code="INVALID_AMOUNT")
        per = row.per_transaction_paise if per_transaction_paise is None else int(per_transaction_paise)
        day = row.daily_paise if daily_paise is None else int(daily_paise)
        if per and day and per > day:
            raise Conflict("per-transaction limit cannot exceed the daily limit",
                           code="CHANNEL_LIMIT_ORDERING",
                           details={"per_transaction_paise": per, "daily_paise": day})
        return row

    def apply(self, account_id: str, channel: str, *, enabled: bool | None = None,
              per_transaction_paise: int | None = None,
              daily_paise: int | None = None) -> ChannelLimit:
        row = self.validate_change(account_id, channel, per_transaction_paise=per_transaction_paise,
                                   daily_paise=daily_paise)
        if enabled is not None:
            row.is_enabled = enabled
        if per_transaction_paise is not None:
            row.per_transaction_paise = per_transaction_paise
        if daily_paise is not None:
            row.daily_paise = daily_paise
        self.session.flush()
        return row

    def apply_from_request(self, request) -> ChannelLimit | None:
        """Apply an approved channel request to the account."""
        if request.catalogue_code not in ("CHANNEL_LIMIT_SET", "CHANNEL_LIMIT_TOGGLE",
                                          "CHANNEL_LIMIT_UPDATE"):
            return None
        params = request.parameters or {}
        return self.apply(
            request.account_id, str(params.get("channel")),
            enabled=params.get("enabled"),
            per_transaction_paise=params.get("per_transaction_paise"),
            daily_paise=params.get("daily_paise"))
