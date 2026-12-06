"""Service requests, requests and complaints.

Everything a customer asks for is registered from the catalogue, which supplies the
workflow type (STP / NSTP / CONDITIONAL), the owning team and the SLA. Work is
assigned to a team: any member can approve or reject it, and membership is checked
on the action rather than trusted from the caller.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from cms.core.errors import Conflict, IllegalState, NotFound, PolicyDenied
from cms.core.ids import new
from cms.domain import catalogue
from cms.models import Account, ServiceRequest, ServiceRequestNote
from cms.services.teams import TeamService

RESOLUTIONS = ("APPROVED", "REJECTED", "ANSWERED", "RESOLVED", "WITHDRAWN")


def _truthy(value) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "enable", "enabled")
    return bool(value)


def next_variant(path: list[dict], current: str | None, requested: str | None) -> dict:
    """The variant a card moves to: the requested one if it is above the current
    variant on the path, otherwise the next one up."""
    codes = [str(v.get("variant")).upper() for v in path]
    cur = codes.index(str(current or "").upper()) if str(current or "").upper() in codes else -1
    if requested:
        req = str(requested).upper()
        if req not in codes:
            raise Conflict("unknown card variant", code="UNKNOWN_VARIANT",
                           details={"requested": req, "path": codes})
        if codes.index(req) <= cur:
            raise Conflict("a card can only move up the upgrade path",
                           code="NOT_AN_UPGRADE",
                           details={"current": current, "requested": req})
        return path[codes.index(req)]
    if cur + 1 >= len(path):
        raise Conflict("the card is already on the top variant", code="TOP_VARIANT",
                       details={"current": current})
    return path[cur + 1]


class ServiceRequestService:
    def __init__(self, session: Session):
        self.session = session
        self.teams = TeamService(session)

    def catalogue(self) -> list[dict]:
        return [{"code": e.code, "name": e.name, "category": e.category,
                 "workflow_type": e.workflow, "team_code": e.team,
                 "sla_hours": e.sla_hours, "required_parameters": list(e.params),
                 "description": e.description}
                for e in catalogue.ENTRIES]

    def validate(self, account_id: str, catalogue_code: str,
                 parameters: dict | None) -> dict:
        """The request's own checks (a card to block, a bill to re-send, a scope to switch)
        without creating anything. Returns the normalised parameters; raises what ``create``
        would raise."""
        entry = catalogue.BY_CODE.get(catalogue_code)
        account = self.session.get(Account, account_id)
        if not entry or not account:
            raise NotFound("unknown catalogue entry or account",
                           details={"catalogue_code": catalogue_code, "account_id": account_id})
        params = dict(parameters or {})
        self._validate_create(account, entry.code, params, strict=True)
        return params

    def create(self, *, account_id: str | None, catalogue_code: str,
               actor: str = "crm.agent", subject: str | None = None,
               description: str | None = None, priority: str = "NORMAL",
               parameters: dict | None = None, channel: str = "CRM",
               override_workflow: str | None = None,
               override_team_code: str | None = None) -> ServiceRequest:
        entry = catalogue.BY_CODE.get(catalogue_code)
        if not entry:
            raise NotFound("unknown catalogue entry",
                           details={"catalogue_code": catalogue_code})

        account = self.session.get(Account, account_id) if account_id else None
        if account_id and not account:
            raise NotFound("account not found", details={"account_id": account_id})
        customer_id = account.customer_id if account else None
        if not customer_id:
            raise Conflict("a service request needs a customer",
                           code="CUSTOMER_REQUIRED")

        client_id = account.client_id if account else None
        if account:
            override_workflow, override_team_code = self._enforce_policy(
                account, entry.code, parameters or {}, override_workflow, override_team_code)
        effective_team_code = override_team_code or entry.team
        effective_workflow = (override_workflow or entry.workflow).upper()
        team = (self.teams.team_by_code(client_id, effective_team_code) if client_id else None)
        now = datetime.now(timezone.utc)
        params = dict(parameters or {})
        if account:
            self._validate_create(account, entry.code, params)
        status = "PENDING_APPROVAL" if effective_workflow == "NSTP" else "OPEN"

        request = ServiceRequest(
            service_request_id=new("service_request"), account_id=account_id,
            customer_id=customer_id, service_request_category=entry.category,
            service_request_type=entry.code, catalogue_code=entry.code,
            workflow_type=effective_workflow, assigned_team_id=team.team_id if team else None,
            subject=subject or entry.name, description=description,
            service_request_status=status, priority=priority, channel=channel,
            created_by=actor, parameters=params,
            sla_due_at=now + timedelta(hours=entry.sla_hours))
        self.session.add(request)
        self.session.add(ServiceRequestNote(
            note_id=new("service_request"), service_request_id=request.service_request_id,
            note=f"Registered from {entry.code} ({effective_workflow}) for team "
                 f"{effective_team_code}", author=actor))
        self.session.flush()

        # STP requests are actioned immediately and never logged for approval.
        if effective_workflow == "STP" and account_id:
            exec_payload = self._execute_action(request, actor, description or entry.name)
            if exec_payload:
                request.service_request_status = "RESOLVED"
                request.resolution = "EXECUTED"
                request.resolution_reason = f"STP actioned automatically: {entry.name}"
                request.resolved_by = actor
                request.resolved_at = now
                request.response_payload = exec_payload
                self.session.add(ServiceRequestNote(
                    note_id=new("service_request"),
                    service_request_id=request.service_request_id,
                    note=f"STP executed: {exec_payload}", author=actor))
                self.session.flush()
        return request

    def _enforce_policy(self, account, code, params, workflow, team):
        """Loan requests follow the program's permissible policy on every channel."""
        from cms.services.sr_policy import POLICY_REQUIRED_CODES, require_permitted
        if code not in POLICY_REQUIRED_CODES:
            return workflow, team
        amount = params.get("amount_paise") or params.get("principal_paise")
        ev = require_permitted(self.session, account.account_id, code,
                               int(amount) if amount else None)
        return ev["workflow_type"], ev["approval_team"]

    def _upgrade_card(self, request: ServiceRequest, params: dict, reason: str) -> dict:
        from cms.models import Card
        from cms.services.cards import CardService
        from cms.services.sr_policy import upgrade_path

        account = self.session.get(Account, request.account_id)
        path = upgrade_path(self.session, account.program_id)
        card = self.session.get(Card, params.get("card_id") or "")
        if not card or card.account_id != account.account_id:
            raise NotFound("card not found on this account",
                           details={"card_id": params.get("card_id")})
        target = next_variant(path, card.card_variant, params.get("target_variant"))
        cards = CardService(self.session)
        new_card = cards.issue(account.account_id, category=card.card_category,
                               network=card.card_network,
                               customer_name=card.card_customer_name)
        for field in ("domestic_atm", "domestic_pos", "domestic_ecom", "domestic_contactless",
                      "international_atm", "international_pos", "international_ecom",
                      "international_contactless", "upi_enabled"):
            setattr(new_card, field, getattr(card, field))
        new_card.card_variant = target["variant"]
        new_card.replaced_card_id = card.card_id
        new_card.replacement_reason = f"Upgrade {card.card_variant} -> {target['variant']}"
        old_variant = card.card_variant
        card.card_status = "REPLACED"
        card.replacement_reason = f"Upgraded to {target['variant']}: {reason}"[:120]
        self.session.flush()
        return {"executed": "CARD_UPGRADE", "from_variant": old_variant,
                "to_variant": target["variant"], "variant_name": target.get("name"),
                "annual_fee_paise": target.get("annual_fee_paise"),
                "old_card_last_four": card.card_last_four_digits,
                "new_card_id": new_card.card_id,
                "new_card_last_four": new_card.card_last_four_digits}

    #: Card codes that act on one card, and the states a card cannot be acted on in.
    _CARD_CODES = ("CARD_BLOCK", "CARD_UNBLOCK", "TEMP_CARD_BLOCK_UNBLOCK",
                   "PERM_CARD_BLOCK_UNBLOCK", "CARD_REPLACEMENT", "CARD_ACTIVATION",
                   "CARD_PIN_RESET")
    _BLOCKED = ("TEMP_BLOCKED", "CRM_TEMP_BLOCKED", "PERM_BLOCKED")
    _DEAD = ("REPLACED", "CLOSED", "EXPIRED")

    def _validate_card_request(self, account: Account, code: str, params: dict,
                               strict: bool = False) -> None:
        """What would fail when a card request runs, found when it is raised: the card is
        on this account, in a state the action makes sense in, and (for an unblock) there is
        a block to lift. Channel and usage requests get the same early look.

        ``strict`` is the voice path's check (``validate``): the API route keeps accepting the
        looser shapes it always has, but an agent must not put a request to a caller that
        would fail when it runs. Only the card to block is required on both paths."""
        from cms.models import Card
        from cms.services.blockcodes import BlockCodeService

        if not strict and code != "CARD_BLOCK":
            return
        if code in ("CHANNEL_LIMIT_SET", "CHANNEL_LIMIT_UPDATE", "CHANNEL_LIMIT_TOGGLE"):
            from cms.services.channel_limits import ChannelLimitService

            if code == "CHANNEL_LIMIT_TOGGLE" and (params.get("controls")
                                                   or params.get("channel_limits")):
                return              # the card-controls / per-channel-caps form, checked elsewhere
            channel = str(params.get("channel") or "").upper()
            params["channel"] = channel
            per, day = params.get("per_transaction_paise"), params.get("daily_paise")
            if code == "CHANNEL_LIMIT_SET" and per is None and day is None:
                raise Conflict("give a per-transaction or a daily limit",
                               code="CHANNEL_LIMIT_REQUIRED")
            if code == "CHANNEL_LIMIT_TOGGLE" and "enabled" not in params:
                raise Conflict("say whether the channel is switched on or off",
                               code="ENABLED_REQUIRED")
            if code == "CHANNEL_LIMIT_UPDATE" and ("enabled" not in params or per is None or day is None):
                # one request carries the access switch and both caps (docs/03: switching a
                # channel on without its limits, or leaving a stale cap behind, is the failure
                # this request exists to prevent)
                raise Conflict("a channel update gives on or off and both limits",
                               code="CHANNEL_UPDATE_INCOMPLETE")
            if "enabled" in params:
                params["enabled"] = _truthy(params["enabled"])
            ChannelLimitService(self.session).validate_change(
                account.account_id, channel, per_transaction_paise=per, daily_paise=day)
            return
        if code == "UPI_HANDLE_TOGGLE":
            if "enabled" not in params:
                raise Conflict("say whether UPI is switched on or off", code="ENABLED_REQUIRED")
            params["enabled"] = _truthy(params["enabled"])
            return
        if code == "DOMESTIC_INTL_USAGE" and params.get("card_id"):
            card = self.session.get(Card, params["card_id"])
            if not card or card.account_id != account.account_id:
                raise NotFound("card not found on account", details={"card_id": params["card_id"]})
            if card.card_status in ("PERM_BLOCKED", "REPLACED", "CLOSED", "EXPIRED"):
                raise Conflict("the card cannot be changed in its state", code="CARD_NOT_USABLE",
                               details={"card_status": card.card_status})
            return
        if code not in self._CARD_CODES:
            return

        if not params.get("card_id"):
            raise Conflict("select a card", code="CARD_REQUIRED")
        card = self.session.get(Card, params["card_id"])
        if not card or card.account_id != account.account_id:
            raise NotFound("card not found on account", details={"card_id": params["card_id"]})
        status = card.card_status
        details = {"card_status": status}
        action = str(params.get("action") or "BLOCK").upper()
        if code in ("TEMP_CARD_BLOCK_UNBLOCK", "PERM_CARD_BLOCK_UNBLOCK"):
            if action not in ("BLOCK", "UNBLOCK"):
                raise Conflict("action must be BLOCK or UNBLOCK", code="BAD_CARD_ACTION",
                               details={"action": params.get("action")})
            params["action"] = action

        def lifting() -> None:
            if status == "PERM_BLOCKED":
                raise Conflict("a permanently blocked card cannot be unblocked",
                               code="PERM_BLOCK_IRREVERSIBLE", details=details)
            active = [a for a in BlockCodeService(self.session).active_codes(account.account_id)
                      if a.card_id == card.card_id]
            if not active:
                raise Conflict("this card has no block to lift", code="NO_ACTIVE_CARD_BLOCK",
                               details=details)

        if status in self._DEAD and code != "CARD_REPLACEMENT":
            raise Conflict("the card cannot be changed in its state", code="CARD_NOT_USABLE",
                           details=details)
        if code == "CARD_BLOCK" or (code == "TEMP_CARD_BLOCK_UNBLOCK" and action == "BLOCK"):
            if status in self._BLOCKED:
                raise Conflict("the card is already blocked", code="CARD_ALREADY_BLOCKED",
                               details=details)
        elif code == "PERM_CARD_BLOCK_UNBLOCK":
            if action == "UNBLOCK":
                raise Conflict("permanently blocked cards cannot be unblocked",
                               code="PERM_BLOCK_IRREVERSIBLE", details=details)
            if status == "PERM_BLOCKED":
                raise Conflict("the card is already blocked", code="CARD_ALREADY_BLOCKED",
                               details=details)
        elif code == "CARD_UNBLOCK" or (code == "TEMP_CARD_BLOCK_UNBLOCK" and action == "UNBLOCK"):
            lifting()
        elif code == "CARD_REPLACEMENT":
            if status == "REPLACED":
                raise Conflict("the card has already been replaced", code="CARD_NOT_USABLE",
                               details=details)
        elif code == "CARD_ACTIVATION":
            if status == "ACTIVATED":
                raise Conflict("the card is already active", code="CARD_ALREADY_ACTIVE",
                               details=details)
            if status in self._BLOCKED:
                raise Conflict("a blocked card cannot be activated; lift the block first",
                               code="CARD_NOT_USABLE", details=details)
        elif code == "CARD_PIN_RESET":
            if status in ("PERM_BLOCKED",):
                raise Conflict("a PIN cannot be set on a closed or replaced card",
                               code="CARD_NOT_USABLE", details=details)

    def _validate_create(self, account: Account, code: str, params: dict,
                         strict: bool = False) -> None:
        from cms.models import (AccountLimits, Authorisation, Card, FeeCharge,
                                LedgerEntry, Settlement)

        params.pop("otp_code", None)  # never persisted
        if code in ("EMAIL_ADDRESS_CHANGE", "CONTACT_UPDATE") and params.get("email"):
            from cms.services.otp import OtpService, normalise_email

            params["email"] = normalise_email(params["email"])
            otp = OtpService(self.session)
            if strict:
                # a dry run (voice pre-flight, read-back, validate): the code must be good
                # but stays unspent; only the request that is really created uses it up
                otp.check_email_change(
                    account.account_id, params.get("otp_challenge_id"), params["email"])
            else:
                otp.consume_email_change(
                    account.account_id, params.get("otp_challenge_id"), params["email"])
            params["email_verified_by"] = "OTP"
        if code == "DOMESTIC_INTL_USAGE":
            scope = str(params.get("scope") or "").upper()
            if scope not in ("DOMESTIC", "INTERNATIONAL"):
                raise Conflict("scope must be DOMESTIC or INTERNATIONAL",
                               code="BAD_USAGE_SCOPE", details={"scope": params.get("scope")})
            params["scope"] = scope
            params["enabled"] = _truthy(params.get("enabled", True))
        if code == "CARD_UPGRADE":
            from cms.services.sr_policy import upgrade_path

            path = upgrade_path(self.session, account.program_id)
            if not path:
                raise Conflict("this program has no card upgrade path",
                               code="NO_UPGRADE_PATH")
            card = (self.session.get(Card, params["card_id"]) if params.get("card_id") else
                    self.session.scalar(select(Card).where(
                        Card.account_id == account.account_id,
                        Card.card_status.in_(("ACTIVATED", "ISSUED", "TEMP_BLOCKED")))
                        .order_by(Card.created_at.desc()).limit(1)))
            if not card or card.account_id != account.account_id:
                raise NotFound("no active card to upgrade on this account")
            target = next_variant(path, card.card_variant, params.get("target_variant"))
            params["card_id"] = card.card_id
            params["from_variant"] = card.card_variant
            params["target_variant"] = target["variant"]

        if code == "FEE_WAIVER" and params.get("fee_charge_id"):
            fee = self.session.get(FeeCharge, params["fee_charge_id"])
            if not fee or fee.account_id != account.account_id:
                raise NotFound("fee charge not found",
                               details={"fee_charge_id": params["fee_charge_id"]})
            already_waived = int(fee.waived_amount_paise or 0)
            open_reqs = list(self.session.scalars(
                select(ServiceRequest).where(
                    ServiceRequest.account_id == account.account_id,
                    ServiceRequest.service_request_type == "FEE_WAIVER",
                    ServiceRequest.service_request_status.in_(
                        ["OPEN", "PENDING_APPROVAL", "IN_PROGRESS", "PENDING_CUSTOMER"]))))
            pending_waived = 0
            for r in open_reqs:
                rp = r.parameters or {}
                if rp.get("fee_charge_id") == fee.fee_charge_id:
                    pending_waived += int(rp.get("amount_paise") or rp.get("requested_paise") or fee.fee_amount_paise)
            if already_waived + pending_waived >= fee.fee_amount_paise:
                raise Conflict(
                    "waiver requests already equal or exceed the fee amount",
                    code="WAIVER_ALREADY_EXHAUSTED",
                    details={"fee_amount_paise": fee.fee_amount_paise,
                             "already_waived_paise": already_waived,
                             "pending_waived_paise": pending_waived})
            requested = params.get("amount_paise")
            if requested is not None:
                requested = int(requested)
                if requested < 100:
                    raise Conflict("waiver amount must be at least INR 1",
                                   code="INVALID_WAIVER_AMOUNT")
                if already_waived + pending_waived + requested > fee.fee_amount_paise:
                    raise Conflict(
                        "cumulative waiver amount exceeds the fee or charge amount",
                        code="WAIVER_AMOUNT_EXCEEDED",
                        details={"fee_amount_paise": fee.fee_amount_paise,
                                 "already_waived_paise": already_waived,
                                 "pending_waived_paise": pending_waived,
                                 "remaining_paise": max(0, fee.fee_amount_paise - already_waived - pending_waived)})

        if code in ("INTEREST_WAIVER", "EMI_INTEREST_WAIVER") and params.get("entry_id"):
            entry = self.session.get(LedgerEntry, params["entry_id"])
            if not entry or entry.account_id != account.account_id:
                raise NotFound("interest entry not found", details={"entry_id": params["entry_id"]})
            open_reqs = list(self.session.scalars(
                select(ServiceRequest).where(
                    ServiceRequest.account_id == account.account_id,
                    ServiceRequest.service_request_type.in_(["INTEREST_WAIVER", "EMI_INTEREST_WAIVER"]),
                    ServiceRequest.service_request_status.in_(
                        ["OPEN", "PENDING_APPROVAL", "IN_PROGRESS", "PENDING_CUSTOMER"]))))
            pending_waived = sum(
                int((r.parameters or {}).get("amount_paise") or entry.transaction_amount_paise)
                for r in open_reqs if (r.parameters or {}).get("entry_id") == entry.entry_id
            )
            if pending_waived >= entry.transaction_amount_paise:
                raise Conflict("waiver requests already equal or exceed the EMI interest amount",
                               code="WAIVER_ALREADY_EXHAUSTED")
            requested = params.get("amount_paise")
            if requested is not None:
                requested = int(requested)
                if requested < 100:
                    raise Conflict("waiver amount must be at least INR 1",
                                   code="INVALID_WAIVER_AMOUNT")
                if pending_waived + requested > entry.transaction_amount_paise:
                    raise Conflict("cumulative waiver amount exceeds the EMI interest amount",
                                   code="WAIVER_AMOUNT_EXCEEDED")

        if code == "CHARGEBACK":
            entry_id = params.get("entry_id")
            auth_id = params.get("authorisation_id")
            if not entry_id and not auth_id:
                raise Conflict(
                    "chargeback can only be raised against an authorised debit transaction",
                    code="CHARGEBACK_REQUIRES_AUTHORISED_DEBIT")
            max_amount = None
            if entry_id:
                entry = self.session.get(LedgerEntry, entry_id)
                if (not entry or entry.account_id != account.account_id
                        or entry.entry_direction != "D"
                        or entry.ledger_code not in ("PRINCIPAL", "CASH_PRINCIPAL")):
                    raise Conflict(
                        "chargeback must reference an authorised debit transaction on this account",
                        code="CHARGEBACK_REQUIRES_AUTHORISED_DEBIT")
                # Ensure this debit originated from an authorised settlement/authorisation
                stl = self.session.scalar(
                    select(Settlement).where(Settlement.voucher_id == entry.voucher_id))
                if not stl or not stl.authorisation_id:
                    raise Conflict(
                        "chargeback can only be raised against an authorised debit transaction",
                        code="CHARGEBACK_REQUIRES_AUTHORISED_DEBIT")
                max_amount = entry.transaction_amount_paise
            elif auth_id:
                auth = self.session.get(Authorisation, auth_id)
                if not auth or auth.account_id != account.account_id:
                    raise Conflict(
                        "chargeback must reference a valid authorisation on this account",
                        code="CHARGEBACK_REQUIRES_AUTHORISED_DEBIT")
                max_amount = auth.authorisation_amount_paise
            amt = params.get("amount_paise")
            if amt is not None and max_amount is not None and int(amt) > max_amount:
                raise Conflict("chargeback amount cannot exceed the authorised debit amount",
                               code="CHARGEBACK_AMOUNT_EXCEEDED")

        if code == "ADDON_CARD":
            if not (params.get("holder_name") and params.get("relationship")):
                raise Conflict(
                    "add-on card must be issued to a relative with holder_name and relationship",
                    code="ADDON_REQUIRES_RELATIVE")

        self._validate_card_request(account, code, params, strict)

        if code == "CHANNEL_LIMIT_TOGGLE" and params.get("channel_limits"):
            lim = self.session.scalar(
                select(AccountLimits).where(AccountLimits.account_id == account.account_id))
            total_cap = lim.account_allocated_limit if lim else 0
            for ch, val in (params.get("channel_limits") or {}).items():
                if val is not None and int(val) > total_cap:
                    raise Conflict(
                        f"channel limit for {ch} cannot exceed total credit limit",
                        code="CHANNEL_LIMIT_EXCEEDS_TOTAL_LIMIT",
                        details={"channel": ch, "requested_paise": int(val),
                                 "total_limit_paise": total_cap})

        if code == "SURPLUS_WITHDRAWAL":
            from cms.models import BeneficiaryBankAccount, Customer
            from cms.services.ledger import LedgerService

            available = LedgerService(self.session).surplus(account.account_id)
            if available <= 0:
                raise Conflict("no surplus balance available for withdrawal",
                               code="NO_SURPLUS_AVAILABLE")
            ben_id = params.get("beneficiary_id")
            if not ben_id:
                raise Conflict("select or register a beneficiary bank account",
                               code="BENEFICIARY_REQUIRED")
            ben = self.session.get(BeneficiaryBankAccount, ben_id)
            cust = self.session.get(Customer, account.customer_id)
            if not ben or not cust or ben.relationship_id != cust.relationship_id:
                raise NotFound("beneficiary bank account not found for this customer",
                               details={"beneficiary_id": ben_id})
            amt = params.get("amount_paise")
            if amt is None:
                params["amount_paise"] = available
            else:
                amt = int(amt)
                if amt <= 0 or amt > available:
                    raise Conflict("withdrawal amount exceeds available surplus balance",
                                   code="SURPLUS_EXCEEDED",
                                   details={"surplus_paise": available,
                                            "requested_paise": amt})

        if code == "BILLING_CYCLE_CHANGE":
            raw_day = params.get("preferred_cycle_day")
            if raw_day is None:
                raise Conflict("preferred_cycle_day (1-28) is required",
                               code="CYCLE_DAY_REQUIRED")
            day = int(raw_day)
            if day < 1 or day > 28:
                raise Conflict("preferred_cycle_day must be between 1 and 28",
                               code="INVALID_CYCLE_DAY",
                               details={"preferred_cycle_day": day})

    def assign(self, request_id: str, *, team_id: str, actor: str
              ) -> ServiceRequest:
        request = self.get(request_id)
        if not self.session.get(__import__("cms.models", fromlist=["Team"]).Team,
                                team_id):
            raise NotFound("team not found", details={"team_id": team_id})
        request.assigned_team_id = team_id
        self.session.add(ServiceRequestNote(
            note_id=new("service_request"), service_request_id=request_id,
            note=f"Assigned to team {team_id}", author=actor))
        self.session.flush()
        return request

    def resolve(self, request_id: str, *, resolution: str, actor_user_id: str,
                reason: str | None = None) -> ServiceRequest:
        request = self.get(request_id)
        if request.service_request_status in ("RESOLVED", "REJECTED", "CANCELLED"):
            raise IllegalState("request is already closed",
                               details={"status": request.service_request_status})
        if resolution not in ("APPROVED", "REJECTED"):
            raise Conflict("resolution must be APPROVED or REJECTED",
                           code="BAD_RESOLUTION")
        if not self.teams.can_act(actor_user_id, request.assigned_team_id):
            raise PolicyDenied(
                "only a member of the assigned team can act on this request",
                code="NOT_IN_TEAM",
                details={"assigned_team_id": request.assigned_team_id,
                         "actor_user_id": actor_user_id})
        if not reason:
            raise Conflict("a resolution reason is required",
                           code="RESOLUTION_REQUIRED")
        # Maker-checker separation: the creator of an NSTP request cannot approve it.
        from cms.models import User
        actor_user = self.session.get(User, actor_user_id)
        actor_identities = {actor_user_id}
        if actor_user:
            actor_identities.add(actor_user.user_code)
        if (resolution == "APPROVED" and request.workflow_type == "NSTP"
                and request.created_by in actor_identities):
            raise PolicyDenied(
                "maker-checker violation: request creator cannot approve their own request",
                code="MAKER_CHECKER_VIOLATION",
                details={"created_by": request.created_by,
                         "actor_user_id": actor_user_id})

        exec_payload = None
        if resolution == "APPROVED" and request.account_id and request.parameters:
            exec_payload = self._execute_action(request, actor_user_id, reason)

        request.resolution = resolution
        request.service_request_status = ("RESOLVED" if resolution == "APPROVED"
                                          else "REJECTED")
        if resolution == "APPROVED":
            from cms.services.channel_limits import ChannelLimitService

            ChannelLimitService(self.session).apply_from_request(request)
        request.resolved_by = actor_user_id
        request.resolved_at = datetime.now(timezone.utc)
        request.resolution_reason = reason
        if exec_payload:
            request.response_payload = exec_payload
        self.session.add(ServiceRequestNote(
            note_id=new("service_request"), service_request_id=request_id,
            note=f"{resolution}: {reason}", author=actor_user_id))
        if request.workflow_type == "NSTP" and request.service_request_status in ("RESOLVED", "REJECTED"):
            followup = maybe_queue_nstp_followup_campaign(self.session, request)
            if followup:
                payload = dict(request.response_payload or {})
                payload["followup_campaign_task_id"] = followup.task_id
                payload["followup_campaign_type"] = followup.campaign_type
                request.response_payload = payload
        self.session.flush()
        return request

    def _resolve_card_id(self, account_id: str | None, raw_card_id: str | None) -> str:
        """Resolve a canonical `card_...` ID from a canonical ID, last-4 digits
        (e.g. '5461' or 'XXXX 5461'), or fall back to the account's primary active card."""
        from cms.models import Card

        raw = str(raw_card_id or "").strip()
        if raw:
            direct = self.session.get(Card, raw)
            if direct and (not account_id or direct.account_id == account_id):
                return direct.card_id
        if account_id:
            cards = list(self.session.scalars(
                select(Card).where(Card.account_id == account_id)
                .order_by(Card.created_at.desc())
            ))
            digits = "".join(ch for ch in raw if ch.isdigit())
            last4 = digits[-4:] if len(digits) >= 4 else ""
            if last4:
                # Prefer non-closed / non-perm-blocked match first
                for c in cards:
                    if c.card_last_four_digits == last4 and c.card_status not in ("PERM_BLOCKED", "CLOSED", "REPLACED"):
                        return c.card_id
                for c in cards:
                    if c.card_last_four_digits == last4:
                        return c.card_id
            # Fallback to primary active card on the account
            for c in cards:
                if c.card_status in ("ACTIVATED", "TEMP_BLOCKED", "ISSUED"):
                    return c.card_id
            if cards:
                return cards[0].card_id
        raise NotFound("card not found", details={"card_id": raw_card_id, "account_id": account_id})

    def _execute_action(self, request: ServiceRequest, actor_user_id: str,
                        reason: str) -> dict | None:
        """Execute the underlying CMS mutation for STP or approved NSTP requests."""
        params = request.parameters or {}
        code = request.catalogue_code or request.service_request_type
        if code == "FEE_WAIVER" and params.get("fee_charge_id"):
            from cms.services.waivers import WaiverService
            w = WaiverService(self.session).waive_fee(
                params["fee_charge_id"],
                amount_paise=params.get("amount_paise"),
                reason=reason, approved_by=actor_user_id,
                approval_ref=request.service_request_id)
            return {"executed": "FEE_WAIVER", "waiver_id": w.waiver_id,
                    "voucher_id": w.voucher_id}
        if code in ("INTEREST_WAIVER", "EMI_INTEREST_WAIVER") and params.get("entry_id"):
            from cms.services.waivers import WaiverService
            w = WaiverService(self.session).waive_emi_interest(
                params["entry_id"],
                amount_paise=params.get("amount_paise"),
                reason=reason, approved_by=actor_user_id,
                approval_ref=request.service_request_id)
            return {"executed": "INTEREST_WAIVER", "waiver_id": w.waiver_id,
                    "voucher_id": w.voucher_id}
        if code == "LIMIT_INCREASE" and (
            params.get("new_allocated_limit_paise") or params.get("requested_limit_paise")
        ):
            from cms.services.limits import LimitsService
            new_lim = int(params.get("new_allocated_limit_paise") or params["requested_limit_paise"])
            row = LimitsService(self.session).adjust(
                request.account_id, new_allocated=new_lim,
                reason=reason, actor=actor_user_id)
            return {"executed": "LIMIT_INCREASE",
                    "new_allocated_limit_paise": row.account_allocated_limit}
        if code == "ACCOUNT_CLOSURE":
            from cms.services.accounts import AccountService
            acc = AccountService(self.session).close(
                request.account_id, reason=reason, actor=actor_user_id)
            return {"executed": "ACCOUNT_CLOSURE", "account_status": acc.account_status}
        if code == "CARD_REPLACEMENT":
            from cms.services.cards import CardService
            resolved_card_id = self._resolve_card_id(request.account_id, params.get("card_id"))
            card = CardService(self.session).replace(
                resolved_card_id, reason=reason or params.get("reason") or "Card replacement approved",
                charge_fee=bool(params.get("charge_fee", False)))
            return {"executed": "CARD_REPLACEMENT", "replaced_card_id": resolved_card_id,
                    "new_card_id": card.card_id, "last_four": card.card_last_four_digits}
        if code == "CARD_BLOCK":
            from cms.services.blockcodes import BlockCodeService
            resolved_card_id = self._resolve_card_id(request.account_id, params.get("card_id"))
            mode = str(params.get("mode") or "TEMPORARY").upper()
            alias = {"PERMANENT": "CARD_PERMANENT_BLOCK",
                     "FRAUD": "CARD_FRAUD_BLOCK"}.get(mode, "CARD_TEMP_BLOCK")
            applied = BlockCodeService(self.session).apply(
                account_id=request.account_id, alias=alias,
                reason=params.get("reason") or reason or "Card block requested",
                actor=actor_user_id, card_id=resolved_card_id,
                event="CRM_STP", allow_permanent=(mode in ("PERMANENT", "FRAUD")))
            return {"executed": "CARD_BLOCK", "mode": mode, "alias": alias,
                    "applied_block_code_id": applied.applied_block_code_id,
                    "card_id": resolved_card_id}
        if code in ("SUPPLEMENTARY_CARD", "ADDON_CARD"):
            from cms.models import Customer
            from cms.services.cards import CardService
            category = "SUPPLEMENTARY" if code == "SUPPLEMENTARY_CARD" else "ADD_ON"
            if code == "SUPPLEMENTARY_CARD":
                cust = self.session.get(Customer, request.customer_id)
                holder = cust.customer_full_name if cust else None
            else:
                holder = params.get("holder_name") or None
            card = CardService(self.session).issue(
                request.account_id,
                category=category,
                network=params.get("network") or "VISA",
                customer_name=holder)
            return {"executed": code, "new_card_id": card.card_id,
                    "category": card.card_category,
                    "holder_name": card.card_customer_name,
                    "last_four": card.card_last_four_digits}
        if (code == "CHANNEL_LIMIT_TOGGLE" and params.get("channel") and "enabled" in params
                and not (params.get("controls") or params.get("channel_limits"))):
            # a switch on or off is immediate (product decision PD-05): apply it now
            from cms.services.channel_limits import ChannelLimitService
            row = ChannelLimitService(self.session).apply_from_request(request)
            return {"executed": "CHANNEL_LIMIT_TOGGLE", "channel": str(params["channel"]),
                    "enabled": bool(row.is_enabled)}
        if code == "CHANNEL_LIMIT_TOGGLE" and (params.get("controls") or params.get("channel_limits")):
            from cms.services.cards import CardService
            from cms.services.channel_limits import ChannelLimitService
            updated_card = None
            if params.get("card_id") and params.get("controls"):
                updated_card = CardService(self.session).update_controls(
                    params["card_id"], **params["controls"])
            updated_limits = {}
            if params.get("channel_limits"):
                cls = ChannelLimitService(self.session)
                cls.ensure_defaults(request.account_id)
                for ch, max_paise in (params.get("channel_limits") or {}).items():
                    if max_paise is None:
                        continue
                    row = cls.get(request.account_id, ch)
                    row.per_transaction_paise = int(max_paise)
                    row.daily_paise = int(max_paise)
                    updated_limits[ch] = int(max_paise)
                self.session.flush()
            return {"executed": "CHANNEL_LIMIT_TOGGLE",
                    "card_id": updated_card.card_id if updated_card else None,
                    "channel_limits": updated_limits}
        if code == "CHARGEBACK" and params.get("amount_paise"):
            from cms.services.disputes import DisputeService
            d = DisputeService(self.session).open(
                request.account_id,
                amount_paise=int(params["amount_paise"]),
                entry_id=params.get("entry_id") or None,
                reason=reason)
            return {"executed": "CHARGEBACK", "dispute_id": d.dispute_id,
                    "stage": d.stage}
        if code == "SURPLUS_WITHDRAWAL":
            from cms.models import BeneficiaryBankAccount
            from cms.services.ledger import LedgerService

            account = self.session.get(Account, request.account_id)
            ledger = LedgerService(self.session)
            available = ledger.surplus(account.account_id)
            payout_paise = min(int(params.get("amount_paise") or available), available)
            ben = self.session.get(BeneficiaryBankAccount, params.get("beneficiary_id"))
            dest = (f"{ben.bank_name} ({ben.account_number_masked}, IFSC {ben.ifsc_code})"
                    if ben else "registered bank account")
            voucher = ledger.payout_surplus(
                account=account, amount_paise=payout_paise,
                reason=f"Surplus withdrawal to {dest}: {reason}")
            return {
                "executed": "SURPLUS_WITHDRAWAL",
                "voucher_id": voucher.voucher_id,
                "amount_paise": payout_paise,
                "beneficiary_id": ben.beneficiary_id if ben else None,
                "bank_name": ben.bank_name if ben else None,
                "account_masked": ben.account_number_masked if ben else None,
                "ifsc_code": ben.ifsc_code if ben else None,
                "remaining_surplus_paise": ledger.surplus(account.account_id),
            }
        if code == "ONE_TIME_SETTLEMENT":
            from datetime import date as _date
            from cms.services.delinquency import DelinquencyService
            from cms.services.ledger import LedgerService

            total_os = LedgerService(self.session).balance(request.account_id).total_outstanding_paise
            settlement_amt = params.get("settlement_amount_paise")
            if settlement_amt is None and params.get("waiver_amount_paise") is not None:
                settlement_amt = max(100, total_os - int(params["waiver_amount_paise"]))
            settlement_amt = int(settlement_amt or max(100, total_os))
            due_str = params.get("payment_due_date")
            due_dt = (_date.fromisoformat(due_str) if due_str
                      else _date.today() + timedelta(days=15))
            case = DelinquencyService(self.session).create_ots_case(
                request.account_id,
                agreed_settlement_paise=settlement_amt,
                payment_due_date=due_dt,
                approval_ref=request.service_request_id,
                actor=actor_user_id,
                reason=reason)
            return {
                "executed": "ONE_TIME_SETTLEMENT",
                "ots_case_id": case.ots_case_id,
                "agreed_settlement_paise": case.agreed_settlement_paise,
                "waived_amount_paise": case.waived_amount_paise,
                "payment_due_date": case.payment_due_date.isoformat(),
                "status": case.status,
            }
        if code == "CARD_UNBLOCK" and params.get("card_id"):
            from cms.services.blockcodes import BlockCodeService

            bc = BlockCodeService(self.session)
            active = [a for a in bc.active_codes(request.account_id)
                      if a.card_id == params["card_id"]]
            if not active:
                raise Conflict("no active block code found on this card",
                               code="NO_ACTIVE_CARD_BLOCK")
            removed = []
            for a in active:
                bc.remove(a.applied_block_code_id, reason=reason, actor=actor_user_id)
                removed.append(a.applied_block_code_id)
            return {"executed": "CARD_UNBLOCK", "card_id": params["card_id"],
                    "removed_block_code_ids": removed}
        if code == "LIMIT_DECREASE" and (
            params.get("requested_limit_paise") or params.get("new_allocated_limit_paise")
        ):
            from cms.services.limits import LimitsService

            lim_svc = LimitsService(self.session)
            snap = lim_svc.snapshot(request.account_id)
            new_lim = int(params.get("requested_limit_paise") or params["new_allocated_limit_paise"])
            if new_lim >= snap["total_paise"]:
                raise Conflict("requested limit must be lower than current allocated limit",
                               code="INVALID_LIMIT_DECREASE")
            row = lim_svc.adjust(request.account_id, new_allocated=new_lim,
                                 reason=reason, actor=actor_user_id)
            return {"executed": "LIMIT_DECREASE",
                    "previous_limit_paise": snap["total_paise"],
                    "new_allocated_limit_paise": row.account_allocated_limit}
        if code == "CASH_LIMIT_ADJUSTMENT" and params.get("requested_cash_limit_paise") is not None:
            from cms.services.limits import LimitsService

            new_cash = int(params["requested_cash_limit_paise"])
            row = LimitsService(self.session).adjust(
                request.account_id, new_cash=new_cash,
                reason=reason, actor=actor_user_id)
            return {"executed": "CASH_LIMIT_ADJUSTMENT",
                    "new_cash_limit_paise": row.account_allocated_cash_limit}
        if code == "CARD_ACTIVATION" and params.get("card_id"):
            from cms.services.cards import CardService

            card = CardService(self.session).activate(params["card_id"])
            return {"executed": "CARD_ACTIVATION", "card_id": card.card_id,
                    "card_status": card.card_status}
        if code == "ACCOUNT_TEMP_BLOCK":
            from cms.services.blockcodes import BlockCodeService

            applied = BlockCodeService(self.session).apply(
                account_id=request.account_id, alias="ACCOUNT_TEMP_BLOCK",
                reason=params.get("reason") or reason or "Customer-requested account freeze",
                actor=actor_user_id, event="CRM_STP")
            return {"executed": "ACCOUNT_TEMP_BLOCK",
                    "applied_block_code_id": applied.applied_block_code_id}
        if code == "ACCOUNT_UNBLOCK":
            from cms.models import BlockCode
            from cms.services.blockcodes import BlockCodeService

            bc = BlockCodeService(self.session)
            active = bc.active_codes(request.account_id)
            removed = []
            for a in active:
                defn = self.session.get(BlockCode, a.block_code_id)
                if defn and defn.block_code_alias_name == "ACCOUNT_TEMP_BLOCK":
                    bc.remove(a.applied_block_code_id, reason=reason, actor=actor_user_id)
                    removed.append(a.applied_block_code_id)
            if not removed:
                raise Conflict("no active temporary account block to remove",
                               code="NO_TEMP_ACCOUNT_BLOCK")
            return {"executed": "ACCOUNT_UNBLOCK", "removed_block_code_ids": removed}
        if code == "ADDRESS_CHANGE" and params.get("line1"):
            from cms.models import CustomerAddress

            addr_type = str(params.get("address_type") or "CORRESPONDENCE").upper()
            existing = self.session.scalar(
                select(CustomerAddress).where(
                    CustomerAddress.customer_id == request.customer_id,
                    CustomerAddress.customer_address_type == addr_type))
            if existing:
                existing.customer_address_line1 = params["line1"]
                existing.customer_address_line2 = params.get("line2")
                existing.customer_address_city = params.get("city", existing.customer_address_city)
                existing.customer_address_state = params.get("state", existing.customer_address_state)
                existing.customer_address_pincode = params.get("pincode", existing.customer_address_pincode)
                addr = existing
            else:
                addr = CustomerAddress(
                    customer_address_id=new("address"),
                    customer_id=request.customer_id,
                    customer_address_type=addr_type,
                    customer_address_line1=params["line1"],
                    customer_address_line2=params.get("line2"),
                    customer_address_city=params.get("city") or "",
                    customer_address_state=params.get("state") or "",
                    customer_address_pincode=params.get("pincode") or "",
                )
                self.session.add(addr)
            self.session.flush()
            return {"executed": "ADDRESS_CHANGE",
                    "customer_address_id": addr.customer_address_id,
                    "address_type": addr_type}
        if code == "CONTACT_UPDATE" and (params.get("mobile") or params.get("email")):
            from cms.models import Customer, CustomerRelationship

            cust = self.session.get(Customer, request.customer_id)
            if not cust:
                raise NotFound("customer not found")
            if params.get("mobile"):
                cust.customer_mobile_number = str(params["mobile"])
            if params.get("email"):
                cust.customer_email_id = str(params["email"])
            rel = self.session.get(CustomerRelationship, cust.relationship_id)
            if rel:
                if params.get("mobile"):
                    rel.primary_mobile = str(params["mobile"])
                if params.get("email"):
                    rel.email = str(params["email"])
            self.session.flush()
            return {"executed": "CONTACT_UPDATE",
                    "mobile": cust.customer_mobile_number,
                    "email": cust.customer_email_id}
        if code == "CARD_PIN_RESET" and params.get("card_id"):
            from cms.models import Card, Customer

            card = self.session.get(Card, params["card_id"])
            if not card or card.account_id != request.account_id:
                raise NotFound("card not found on this account",
                               details={"card_id": params["card_id"]})
            if card.card_status in ("PERM_BLOCKED", "REPLACED", "CLOSED"):
                raise Conflict("a PIN cannot be set on a closed or replaced card",
                               code="CARD_NOT_USABLE",
                               details={"card_status": card.card_status})
            cust = self.session.get(Customer, request.customer_id)
            mobile = (cust.customer_mobile_number if cust else "") or ""
            return {"executed": "CARD_PIN_RESET", "card_id": card.card_id,
                    "last_four": card.card_last_four_digits,
                    "link_sent_to": ("•" * max(0, len(mobile) - 4)) + mobile[-4:],
                    "link_valid_minutes": 15}
        if code == "REWARDS_REDEMPTION" and params.get("points"):
            from cms.services.rewards import RewardService

            out = RewardService(self.session).redeem(
                request.account_id, points=int(params["points"]), actor=actor_user_id)
            return {"executed": "REWARDS_REDEMPTION", **out}
        if code == "REWARDS_ADJUSTMENT" and params.get("points"):
            from cms.services.rewards import RewardService

            out = RewardService(self.session).adjust(
                request.account_id,
                points=int(params["points"]),
                reason=reason or str(params.get("reason") or "Rewards adjustment"),
                actor=actor_user_id,
                source_id=request.service_request_id,
            )
            return {"executed": "REWARDS_ADJUSTMENT", **out}
        if code == "DUPLICATE_STATEMENT" and params.get("bill_id"):
            from cms.services.billing import BillingService
            from cms.services.communications import CommunicationService

            bill = BillingService(self.session).get(params["bill_id"])
            if bill.account_id != request.account_id:
                raise NotFound("bill not found on this account")
            comm = CommunicationService(self.session).email_statement(
                bill, trigger="DUPLICATE", actor=actor_user_id)
            return {"executed": "DUPLICATE_STATEMENT",
                    "communication_id": comm.communication_id,
                    "delivery_status": comm.delivery_status,
                    "emailed_to": comm.recipient,
                    "bill_id": bill.bill_id,
                    "bill_number": bill.bill_number,
                    "statement_date": bill.statement_date.isoformat(),
                    "total_amount_due_paise": bill.total_amount_due_paise,
                    "statement_pdf_url": f"/api/cms/v1/bills/{bill.bill_id}/statement.pdf"}
        if code == "UPI_HANDLE_TOGGLE" and "enabled" in params:
            from cms.models import Card, UpiHandle

            enabled = bool(params["enabled"])
            cards = list(self.session.scalars(
                select(Card).where(Card.account_id == request.account_id)))
            for c in cards:
                c.upi_enabled = enabled
            handles = list(self.session.scalars(
                select(UpiHandle).where(UpiHandle.account_id == request.account_id)))
            for h in handles:
                h.handle_status = "ACTIVE" if enabled else "SUSPENDED"
            self.session.flush()
            return {"executed": "UPI_HANDLE_TOGGLE", "enabled": enabled,
                    "updated_handles": [h.vpa for h in handles]}
        if code == "CARD_UPGRADE":
            return self._upgrade_card(request, params, reason)
        if code == "DOMESTIC_INTL_USAGE" and params.get("scope"):
            from cms.models import Card

            scope = str(params["scope"]).upper()
            enabled = _truthy(params.get("enabled", True))
            prefix = "domestic" if scope == "DOMESTIC" else "international"
            stmt = select(Card).where(Card.account_id == request.account_id,
                                      Card.card_status.notin_(
                                          ("PERM_BLOCKED", "REPLACED", "CLOSED", "EXPIRED")))
            if params.get("card_id"):
                stmt = stmt.where(Card.card_id == params["card_id"])
            cards = list(self.session.scalars(stmt))
            if not cards:
                raise NotFound("no usable card on this account",
                               details={"card_id": params.get("card_id")})
            for card in cards:
                for ch in ("atm", "pos", "ecom", "contactless"):
                    setattr(card, f"{prefix}_{ch}", enabled)
            self.session.flush()
            return {"executed": "DOMESTIC_INTL_USAGE", "scope": scope, "enabled": enabled,
                    "cards": [c.card_last_four_digits for c in cards],
                    "channels": ["ATM", "POS", "ONLINE", "CONTACTLESS"]}
        if code == "STATEMENT_RETRIGGER":
            from cms.models import Bill
            from cms.services.communications import CommunicationService

            if params.get("bill_id"):
                bill = self.session.get(Bill, params["bill_id"])
            else:
                bill = self.session.scalar(
                    select(Bill).where(Bill.account_id == request.account_id)
                    .order_by(Bill.statement_date.desc()).limit(1))
            if not bill or bill.account_id != request.account_id:
                raise NotFound("no statement found on this account",
                               details={"bill_id": params.get("bill_id")})
            comm = CommunicationService(self.session).email_statement(
                bill, trigger="RETRIGGER", actor=actor_user_id)
            return {"executed": "STATEMENT_RETRIGGER",
                    "communication_id": comm.communication_id,
                    "bill_id": bill.bill_id,
                    "statement_date": bill.statement_date.isoformat(),
                    "emailed_to": comm.recipient,
                    "delivery_status": comm.delivery_status}
        if code == "NOC_CLOSURE_CERTIFICATE":
            from cms.services.ledger import LedgerService

            account = self.session.get(Account, request.account_id)
            outstanding = LedgerService(self.session).balance(request.account_id).total_outstanding_paise
            if account.account_status not in ("USER_CLOSED", "USER_PRE_CLOSED", "DORMANT_CLOSED"):
                raise Conflict("NOC can only be issued after the account is closed",
                               code="ACCOUNT_NOT_CLOSED",
                               details={"account_status": account.account_status})
            if outstanding > 0:
                raise Conflict("NOC cannot be issued while balance is outstanding",
                               code="OUTSTANDING_BALANCE_EXISTS",
                               details={"outstanding_paise": outstanding})
            return {"executed": "NOC_CLOSURE_CERTIFICATE",
                    "certificate_number": f"NOC-{new('noc')[-10:].upper()}",
                    "account_id": account.account_id,
                    "issued_on": datetime.now(timezone.utc).date().isoformat(),
                    "status": "ISSUED"}
        if code == "LOAN_CONVERSION" and (params.get("quote_id") or params.get("entry_ids")):
            from cms.services.loans import LoanService

            loans = LoanService(self.session)
            quote_id = params.get("quote_id")
            if not quote_id:
                entry_ids = params.get("entry_ids") or []
                if isinstance(entry_ids, str):
                    entry_ids = [x.strip() for x in entry_ids.split(",") if x.strip()]
                q = loans.quote_conversion(
                    request.account_id, entry_ids=list(entry_ids),
                    tenure_months=int(params["tenure_months"]))
                quote_id = q.quote_id
            loan = loans.convert(request.account_id, quote_id=quote_id,
                                 consent_ref=request.service_request_id)
            return {"executed": "LOAN_CONVERSION", "loan_id": loan.loan_id,
                    "principal_paise": loan.principal_paise,
                    "emi_paise": loan.emi_amount_paise}
        if code == "LOAN_FORECLOSURE" and params.get("loan_id"):
            from cms.services.loans import LoanService

            loans = LoanService(self.session)
            fc = loans.quote_foreclosure(params["loan_id"])
            res = loans.execute_foreclosure(fc.loan_foreclosure_id,
                                            consent_ref=request.service_request_id)
            return {"executed": "LOAN_FORECLOSURE", "loan_id": params["loan_id"],
                    "foreclosure_id": fc.loan_foreclosure_id,
                    "settlement_paise": res.get("total_payable_paise") if isinstance(res, dict) else getattr(fc, "total_payable_paise", 0)}
        if code == "LOAN_CANCELLATION" and params.get("loan_id"):
            from cms.services.loans import LoanService

            res = LoanService(self.session).cancel(params["loan_id"], reason=reason)
            return {"executed": "LOAN_CANCELLATION", "loan_id": res.loan_id,
                    "loan_status": res.loan_status}
        if code == "FRAUD":
            from cms.models import LedgerEntry
            from cms.services.blockcodes import BlockCodeService
            from cms.services.disputes import DisputeService

            blocked_id = None
            if params.get("card_id"):
                applied = BlockCodeService(self.session).apply(
                    account_id=request.account_id, alias="CARD_FRAUD_BLOCK",
                    reason=reason, actor=actor_user_id, card_id=params["card_id"],
                    event="FRAUD_REPORTED", allow_permanent=True)
                blocked_id = applied.applied_block_code_id
            dispute_id = None
            amt = params.get("amount_paise")
            if not amt and params.get("entry_id"):
                e = self.session.get(LedgerEntry, params["entry_id"])
                amt = e.transaction_amount_paise if e else None
            if amt:
                d = DisputeService(self.session).open(
                    request.account_id, amount_paise=int(amt),
                    entry_id=params.get("entry_id") or None, reason=reason)
                dispute_id = d.dispute_id
            return {"executed": "FRAUD", "applied_block_code_id": blocked_id,
                    "dispute_id": dispute_id}
        if code == "INCORRECT_CHARGE" and params.get("fee_charge_id"):
            from cms.services.waivers import WaiverService

            w = WaiverService(self.session).waive_fee(
                params["fee_charge_id"], amount_paise=params.get("amount_paise"),
                reason=reason, approved_by=actor_user_id,
                approval_ref=request.service_request_id)
            return {"executed": "INCORRECT_CHARGE", "waiver_id": w.waiver_id,
                    "voucher_id": w.voucher_id}
        if code == "UNRECOGNISED_AUTHORISATION" and params.get("authorisation_id"):
            from cms.models import Authorisation
            from cms.services.limits import LimitsService

            auth = self.session.get(Authorisation, params["authorisation_id"])
            if not auth or auth.account_id != request.account_id:
                raise NotFound("authorisation not found on this account")
            if auth.authorisation_status != "AUTHORISED":
                raise Conflict("only pending authorised holds can be reversed",
                               code="AUTH_NOT_PENDING")
            if auth.hold_id:
                LimitsService(self.session).release(auth.hold_id, status="REVERSED")
            auth.authorisation_status = "REVERSED"
            self.session.flush()
            return {"executed": "UNRECOGNISED_AUTHORISATION",
                    "authorisation_id": auth.authorisation_id,
                    "released_paise": auth.authorisation_amount_paise}
        if code == "PAYMENT_LINK":
            from cms.models import CommunicationLog, Customer
            from cms.services.ledger import LedgerService

            cust = self.session.get(Customer, request.customer_id)
            email = (cust.customer_email_id if cust else None) or ""
            if not email:
                raise Conflict("customer has no registered email address for payment link",
                               code="NO_REGISTERED_EMAIL")
            bal = LedgerService(self.session).balance(request.account_id)
            amt = int(params.get("amount_paise") or bal.total_outstanding_paise or 0)
            link_token = new("pay")[-10:].upper()
            pay_url = f"https://pay.unhold.local/collect/{link_token}"
            now_utc = datetime.now(timezone.utc)
            comm = CommunicationLog(
                communication_id=new("comm"),
                account_id=request.account_id,
                customer_id=request.customer_id,
                channel="EMAIL",
                template="COLLECTION_PAYMENT_LINK",
                recipient=email,
                subject=f"Payment Link for Account — INR {amt / 100:,.2f} ({pay_url})",
                delivery_status="DELIVERED",
                trigger="PAYMENT_LINK_SR",
                triggered_by=actor_user_id,
                sent_at=now_utc,
                delivered_at=now_utc,
            )
            self.session.add(comm)
            self.session.flush()
            return {
                "executed": "PAYMENT_LINK",
                "communication_id": comm.communication_id,
                "emailed_to": email,
                "amount_paise": amt,
                "payment_link": pay_url,
                "delivery_status": "DELIVERED",
            }
        if code in ("TEMPORARY_ADDRESS_CHANGE", "PERMANENT_ADDRESS_CHANGE"):
            from cms.models import Customer

            cust = self.session.get(Customer, request.customer_id)
            if cust:
                addr_parts = [params.get("line1"), params.get("city"), params.get("state"), params.get("pincode")]
                addr_str = ", ".join(str(p) for p in addr_parts if p)
                if hasattr(cust, "customer_address") and addr_str:
                    cust.customer_address = addr_str
                self.session.flush()
            return {"executed": code, "address_type": "TEMPORARY" if code == "TEMPORARY_ADDRESS_CHANGE" else "PERMANENT",
                    "updated": {k: params.get(k) for k in ("line1", "city", "state", "pincode") if params.get(k)}}
        if code == "EMAIL_ADDRESS_CHANGE" and params.get("email"):
            from cms.models import Customer

            cust = self.session.get(Customer, request.customer_id)
            if not cust:
                raise NotFound("customer not found")
            cust.customer_email_id = str(params["email"]).strip()
            self.session.flush()
            return {"executed": "EMAIL_ADDRESS_CHANGE", "email": cust.customer_email_id}
        if code == "ACCOUNT_BLOCK_UNBLOCK":
            from cms.services.blockcodes import BlockCodeService

            action = str(params.get("action") or "BLOCK").upper()
            bcs = BlockCodeService(self.session)
            if action == "UNBLOCK":
                for bc in bcs.active_codes(request.account_id):
                    bcs.remove(bc.applied_block_code_id, reason=reason, actor=actor_user_id)
                return {"executed": "ACCOUNT_BLOCK_UNBLOCK", "action": "UNBLOCK"}
            applied = bcs.apply(
                account_id=request.account_id,
                alias="ACCOUNT_TEMP_BLOCK",
                reason=reason,
                actor=actor_user_id,
                level="ACCOUNT",
            )
            return {"executed": "ACCOUNT_BLOCK_UNBLOCK", "action": "BLOCK",
                    "applied_block_code_id": applied.applied_block_code_id}
        if code in ("TEMP_CARD_BLOCK_UNBLOCK", "PERM_CARD_BLOCK_UNBLOCK") and params.get("card_id"):
            from cms.services.blockcodes import BlockCodeService

            action = str(params.get("action") or "BLOCK").upper()
            bcs = BlockCodeService(self.session)
            if action == "UNBLOCK":
                if code == "PERM_CARD_BLOCK_UNBLOCK":
                    raise Conflict("permanently blocked cards cannot be unblocked", code="PERM_BLOCK_IRREVERSIBLE")
                for bc in bcs.active_codes(request.account_id):
                    if bc.card_id == params["card_id"]:
                        bcs.remove(bc.applied_block_code_id, reason=reason, actor=actor_user_id)
                return {"executed": code, "action": "UNBLOCK", "card_id": params["card_id"]}
            alias = "CARD_PERMANENT_BLOCK" if code == "PERM_CARD_BLOCK_UNBLOCK" else "CARD_TEMP_BLOCK"
            applied = bcs.apply(
                account_id=request.account_id,
                alias=alias,
                reason=reason,
                actor=actor_user_id,
                level="CARD",
                card_id=params["card_id"],
                allow_permanent=(code == "PERM_CARD_BLOCK_UNBLOCK"),
            )
            return {"executed": code, "action": "BLOCK", "card_id": params["card_id"],
                    "applied_block_code_id": applied.applied_block_code_id}
        if code == "DISPUTE_LOGGING" and params.get("entry_id"):
            from cms.services.disputes import DisputeService

            d = DisputeService(self.session).raise_dispute(
                request.account_id,
                ledger_entry_id=params["entry_id"],
                dispute_type="CHARGEBACK",
                amount_paise=int(params.get("amount_paise") or 0) or None,
                reason=reason,
                actor=actor_user_id,
            )
            return {"executed": "DISPUTE_LOGGING", "dispute_id": d.dispute_id}
        if code == "PAYMENT_NOT_REFLECTED" and params.get("amount_paise"):
            from cms.services.billing import BillingService

            res = BillingService(self.session).receive_repayment(
                request.account_id,
                amount_paise=int(params["amount_paise"]),
                external_ref=params.get("reference") or request.service_request_id)
            return {"executed": "PAYMENT_NOT_REFLECTED",
                    "amount_paise": int(params["amount_paise"]),
                    "repayment": res if isinstance(res, dict) else {"status": "POSTED"}}
        if code == "EXCESS_INTEREST_CHARGED" and params.get("entry_id"):
            from cms.services.waivers import WaiverService

            w = WaiverService(self.session).waive_emi_interest(
                params["entry_id"], amount_paise=params.get("amount_paise"),
                reason=reason, approved_by=actor_user_id,
                approval_ref=request.service_request_id)
            return {"executed": "EXCESS_INTEREST_CHARGED", "waiver_id": w.waiver_id,
                    "voucher_id": w.voucher_id}
        if code == "BILLING_CYCLE_CHANGE" and params.get("preferred_cycle_day") is not None:
            from datetime import date as _date
            from cms.core import clock
            from cms.services.cycles import CycleService

            day = int(params["preferred_cycle_day"])
            account = self.session.get(Account, request.account_id)
            cycle = CycleService(self.session).current(account)
            prev_end = cycle.period_end
            ref = max(clock.today(), cycle.period_start)
            year, month = ref.year, ref.month
            candidate = _date(year, month, day)
            if candidate <= ref:
                month += 1
                if month > 12:
                    month = 1
                    year += 1
                candidate = _date(year, month, day)
            cycle.period_end = candidate
            self.session.flush()
            return {
                "executed": "BILLING_CYCLE_CHANGE",
                "billing_cycle_id": cycle.billing_cycle_id,
                "previous_period_end": prev_end.isoformat(),
                "new_period_end": candidate.isoformat(),
                "preferred_cycle_day": day,
            }
        if code == "BLOCK_CODE_DISPUTE" and params.get("applied_block_code_id"):
            from cms.services.blockcodes import BlockCodeService

            BlockCodeService(self.session).remove(
                params["applied_block_code_id"], reason=reason, actor=actor_user_id)
            return {"executed": "BLOCK_CODE_DISPUTE",
                    "removed_block_code_id": params["applied_block_code_id"]}
        return None

    def get(self, request_id: str) -> ServiceRequest:
        request = self.session.get(ServiceRequest, request_id)
        if not request:
            raise NotFound("service request not found",
                           details={"service_request_id": request_id})
        return request

    def for_team(self, team_id: str, *, status: str | None = None
                 ) -> list[ServiceRequest]:
        stmt = select(ServiceRequest).where(ServiceRequest.assigned_team_id == team_id)
        if status:
            stmt = stmt.where(ServiceRequest.service_request_status == status)
        return list(self.session.scalars(stmt.order_by(ServiceRequest.created_at.desc())))


def maybe_queue_nstp_followup_campaign(session: Session, request: ServiceRequest):
    """If the program's active Agent/Support policy for this issue type enables
    `nstp_resolution_outbound_followup`, queue an outbound follow-up campaign task
    to inform the customer of the NSTP approval or rejection."""
    if not request or request.workflow_type != "NSTP":
        return None
    if request.service_request_status not in ("RESOLVED", "REJECTED") or not request.account_id:
        return None

    from datetime import date
    from cms.models import Account, OutboundCampaignTask, Policy

    acc = session.get(Account, request.account_id)
    if not acc:
        return None

    sr_code = (request.catalogue_code or request.service_request_type or "").upper()
    support_policies = list(session.scalars(
        select(Policy).where(
            Policy.program_id == acc.program_id,
            Policy.policy_category == "SUPPORT",
            Policy.policy_status == "ACTIVE",
        ).order_by(Policy.policy_version.desc())
    ))

    matched = None
    for p in support_policies:
        rules = p.rules or {}
        if not rules.get("nstp_resolution_outbound_followup"):
            continue
        p_code = str(rules.get("catalogue_code") or "*").upper()
        if p_code == sr_code:
            matched = p
            break
        if p_code == "*" and matched is None:
            matched = p

    if not matched:
        return None

    existing = session.scalar(
        select(OutboundCampaignTask).where(
            OutboundCampaignTask.campaign_type == "NSTP_RESOLUTION_FOLLOWUP",
            OutboundCampaignTask.reference_id == request.service_request_id,
        )
    )
    if existing:
        return existing

    sr_alias = f"SR-{request.request_number}" if request.request_number else request.service_request_id
    decision = "APPROVED" if request.service_request_status == "RESOLVED" else "REJECTED"
    remarks = (request.resolution_reason or request.resolution or "").strip()
    hint = str((matched.rules or {}).get("nstp_followup_message_hint") or "").strip()

    task = OutboundCampaignTask(
        task_id=new("campaign_task"),
        program_id=acc.program_id,
        account_id=acc.account_id,
        customer_id=acc.customer_id,
        campaign_type="NSTP_RESOLUTION_FOLLOWUP",
        policy_code=matched.policy_code,
        trigger_reason=(
            f"NSTP {sr_code} ({sr_alias}) {decision}"
            + (f": {remarks}" if remarks else "")
        )[:240],
        status="QUEUED",
        service_request_id=request.service_request_id,
        reference_type="SERVICE_REQUEST",
        reference_id=request.service_request_id,
        outcome_summary=hint[:400] if hint else None,
        scheduled_for=date.today(),
    )
    session.add(task)
    session.flush()
    return task
