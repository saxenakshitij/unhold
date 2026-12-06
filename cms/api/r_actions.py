"""Account and card actions, expressed as block codes.

Temporary card block, permanent card block and temporary account block are the
same primitive underneath: a block code applied at card or account level, with its
own expiry and an audit row. Wrapping them here gives the console one obvious
button each instead of asking the operator to pick an alias.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from cms.api.deps import actor, db, idempotency_key, run_operation
from cms.core.errors import Conflict, NotFound, PolicyDenied
from cms.models import Account, Card
from cms.services.blockcodes import BlockCodeService

router = APIRouter(tags=["Actions"])


class BlockRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=200)
    actor: str | None = None


ALIAS_OF = {
    ("CARD", "TEMPORARY"): "CARD_TEMP_BLOCK",
    ("CARD", "PERMANENT"): "CARD_PERMANENT_BLOCK",
    ("ACCOUNT", "TEMPORARY"): "ACCOUNT_TEMP_BLOCK",
}


def _apply(session: Session, *, level: str, mode: str, account_id: str,
           card_id: str | None, reason: str, actor_name: str):
    alias = ALIAS_OF.get((level, mode))
    if not alias:
        raise Conflict("unsupported block mode", code="BAD_BLOCK_MODE",
                       details={"level": level, "mode": mode})
    applied = BlockCodeService(session).apply(
        account_id=account_id, alias=alias, reason=reason, actor=actor_name,
        level=level, card_id=card_id, allow_permanent=True)
    return applied


@router.post("/cards/{card_id}/block", status_code=201,
             summary="Block a card temporarily or permanently")
def block_card(card_id: str, payload: BlockRequest, mode: str = "TEMPORARY",
               session: Session = Depends(db), actor_name: str = Depends(actor),
               key: str | None = Depends(idempotency_key)):
    card = session.get(Card, card_id)
    if not card:
        raise NotFound("card not found", details={"card_id": card_id})

    def work(op):
        applied = _apply(session, level="CARD", mode=mode.upper(),
                         account_id=card.account_id, card_id=card_id,
                         reason=payload.reason, actor_name=payload.actor or actor_name)
        return {"applied_block_code_id": applied.applied_block_code_id,
                "alias": ALIAS_OF[("CARD", mode.upper())],
                "mode": mode.upper(), "status": applied.status,
                "card_id": card_id}

    return run_operation(session, operation_type="CARD_BLOCK", key=key,
                         payload={**payload.model_dump(), "card_id": card_id,
                                  "mode": mode},
                         actor_name=actor_name, account_id=card.account_id, fn=work)


@router.post("/cards/{card_id}/unblock", summary="Lift a card block")
def unblock_card(card_id: str, session: Session = Depends(db),
                 actor_name: str = Depends(actor)):
    card = session.get(Card, card_id)
    if not card:
        raise NotFound("card not found", details={"card_id": card_id})
    service = BlockCodeService(session)
    released, refused = [], []
    for applied in service.active_codes(card.account_id):
        if applied.block_code_level != "CARD" or applied.card_id != card_id:
            continue
        try:
            service.remove(applied.applied_block_code_id, reason="card unblocked",
                           actor=actor_name)
            released.append(applied.applied_block_code_id)
        except PolicyDenied:
            # permanent codes are refused by design
            refused.append(applied.applied_block_code_id)
    return {"released": released, "kept": refused}


@router.post("/cards/{card_id}/pin/reset",
             summary="Clear a card PIN so the customer can set a new one")
def reset_card_pin(card_id: str, session: Session = Depends(db),
                   actor_name: str = Depends(actor)):
    from cms.services.card_pin import CardPinService
    from cms.services.ledger import record_operation

    card = session.get(Card, card_id)
    if not card:
        raise NotFound("card not found", details={"card_id": card_id})
    result = CardPinService(session).reset(card_id, actor=actor_name)
    record_operation(session, "CARD_PIN_RESET", actor=actor_name, account_id=card.account_id,
                     payload={"card_id": card_id}, result=result)
    session.commit()
    return result


@router.post("/accounts/{account_id}/block", status_code=201,
             summary="Block an account temporarily or permanently")
def block_account(account_id: str, payload: BlockRequest, mode: str = "TEMPORARY",
                  session: Session = Depends(db), actor_name: str = Depends(actor),
                  key: str | None = Depends(idempotency_key)):
    if not session.get(Account, account_id):
        raise NotFound("account not found", details={"account_id": account_id})

    def work(op):
        applied = _apply(session, level="ACCOUNT", mode=mode.upper(),
                         account_id=account_id, card_id=None,
                         reason=payload.reason, actor_name=payload.actor or actor_name)
        return {"applied_block_code_id": applied.applied_block_code_id,
                "alias": ALIAS_OF[("ACCOUNT", mode.upper())],
                "mode": mode.upper(), "status": applied.status,
                "account_id": account_id}

    return run_operation(session, operation_type="ACCOUNT_BLOCK", key=key,
                         payload={**payload.model_dump(), "account_id": account_id,
                                  "mode": mode},
                         actor_name=actor_name, account_id=account_id, fn=work)


@router.post("/accounts/{account_id}/unblock", summary="Lift account-level blocks")
def unblock_account(account_id: str, session: Session = Depends(db),
                    actor_name: str = Depends(actor)):
    if not session.get(Account, account_id):
        raise NotFound("account not found", details={"account_id": account_id})
    service = BlockCodeService(session)
    released, refused = [], []
    for applied in service.active_codes(account_id):
        if applied.block_code_level != "ACCOUNT":
            continue
        try:
            service.remove(applied.applied_block_code_id, reason="account unblocked",
                           actor=actor_name)
            released.append(applied.applied_block_code_id)
        except PolicyDenied:
            # write-off and closure are permanent
            refused.append(applied.applied_block_code_id)
    return {"released": released, "kept": refused}
