"""A fresh, isolated account for one eval case (never the demo data)."""
from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import select

from cms.core.db import session_scope
from cms.core.ids import new
from cms.models import AccountFormFactor, Card, Client
from cms.seed import PROGRAM_CC
from cms.services.accounts import AccountService
from cms.services.customers import CustomerService

from agents.evals.cases import Persona


@dataclass
class EvalWorld:
    account_id: str
    customer_id: str
    card_id: str
    persona: Persona
    #: ids a setup created, for spec examples and cases (``{fee_charge_id}``)
    ids: dict = field(default_factory=dict)


def _unused_mobile(session, client_id: str, template: str) -> str:
    """A mobile no relationship uses yet that ends in the persona's last four digits (the
    digits the caller will say to verify)."""
    from cms.models import CustomerRelationship

    for _ in range(50):
        candidate = f"9{secrets.randbelow(100_000):05d}{template[-4:]}"
        taken = session.scalar(select(CustomerRelationship.relationship_id).where(
            CustomerRelationship.client_id == client_id,
            CustomerRelationship.primary_mobile == candidate))
        if taken is None:
            return candidate
    raise RuntimeError("could not find an unused mobile number")


def make_world(persona: Persona, setup: list[str] | None = None) -> EvalWorld:
    with session_scope() as session:
        client = session.query(Client).one()
        service = CustomerService(session)
        first, _, last = persona.name.partition(" ")
        mobile = _unused_mobile(session, client.client_id, persona.mobile)
        relationship = service.create_relationship(
            client_id=client.client_id, full_name=persona.name, mobile=mobile)
        customer = service.open_customer(
            relationship_id=relationship.relationship_id, program_id=PROGRAM_CC,
            first_name=first, last_name=last or "User", mobile=mobile,
            dob=date.fromisoformat(persona.dob), father_name=persona.father_name)
        account = AccountService(session).create(
            customer_id=customer.customer_id, program_id=PROGRAM_CC,
            allocated_limit_paise=10_000_000, cash_limit_paise=2_000_000,
            open_date=date.today() - timedelta(days=180))
        card = Card(card_id=new("card"), account_id=account.account_id, program_id=PROGRAM_CC,
                    card_network="VISA", card_category="VIRTUAL", card_status="ACTIVATED",
                    card_last_four_digits=persona.card_last4, card_expiry_date=date(2030, 12, 31),
                    card_customer_name=persona.name.upper())
        session.add(card)
        session.add(AccountFormFactor(
            account_form_factor_id=new("form_factor"), account_id=account.account_id,
            account_form_factor_type="CARD", account_form_factor_entity_id=card.card_id))
        session.flush()
        world = EvalWorld(account.account_id, customer.customer_id, card.card_id, persona)
        for name in setup or []:
            SETUPS[name](session, world)
        return world


def _apply_block(session, world: EvalWorld, alias: str, *, permanent: bool = False) -> None:
    from cms.services.blockcodes import BlockCodeService

    BlockCodeService(session).apply(
        account_id=world.account_id, alias=alias, reason="eval setup", actor="eval",
        card_id=world.card_id, event="CRM_STP", allow_permanent=permanent)


def _card_blocked(session, world: EvalWorld) -> None:
    """A real temporary block on the card, as a customer's earlier block would leave it."""
    _apply_block(session, world, "CARD_TEMP_BLOCK")


def _card_perm_blocked(session, world: EvalWorld) -> None:
    _apply_block(session, world, "CARD_PERMANENT_BLOCK", permanent=True)


def _card_issued(session, world: EvalWorld) -> None:
    session.get(Card, world.card_id).card_status = "ISSUED"


def _card_replaced(session, world: EvalWorld) -> None:
    session.get(Card, world.card_id).card_status = "REPLACED"


def _second_card(session, world: EvalWorld) -> None:
    """A second active card (last four 1111) so 'which card?' is a real question."""
    card = Card(card_id=new("card"), account_id=world.account_id, program_id=PROGRAM_CC,
                card_network="MASTERCARD", card_category="VIRTUAL", card_status="ACTIVATED",
                card_last_four_digits="1111", card_expiry_date=date(2030, 12, 31),
                card_customer_name=world.persona.name.upper())
    session.add(card)
    session.add(AccountFormFactor(
        account_form_factor_id=new("form_factor"), account_id=world.account_id,
        account_form_factor_type="CARD", account_form_factor_entity_id=card.card_id))


#: Named starting states a case or a spec example can ask for. Each slice adds the ones its
#: journeys need (an open late fee, a delinquent account, a loan, ...).
SETUPS = {"card_blocked": _card_blocked, "card_perm_blocked": _card_perm_blocked,
          "card_issued": _card_issued, "card_replaced": _card_replaced, "second_card": _second_card}

from agents.evals.setups import SETUPS as _MORE  # noqa: E402  (one module per specialist)

SETUPS.update(_MORE)
