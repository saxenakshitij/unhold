"""The question a caller says yes to, built from what will actually run.

The model never words the read-back. The harness takes the *persisted* arguments of the
pending confirmation (the same ones it executes after the yes), the request's
specification and the caller's locale, and fills the locale's read-back template. So the
caller confirms exactly what will be done, in their own language, with amounts, dates and
digits rendered by the locale (never by a model).

A request with no specification (or no read-back template) falls back to the model's own
wording only while specs are being written; once ``request_specs.COVERAGE_COMPLETE`` is
set, such a request cannot reach confirmation at all.
"""
from __future__ import annotations

import json
from datetime import date
from typing import Any

from agents.harness import locale
from cms.domain import request_specs
from cms.models import Card
from cms.models_agent import ToolConfirmation

_NETWORKS = {"VISA": "Visa", "MASTERCARD": "Mastercard", "RUPAY": "RuPay", "AMEX": "Amex"}


class NoReadBack(Exception):
    """No complete read-back can be built for this confirmation."""


def code_of(exec_args: dict[str, Any]) -> str:
    return str(exec_args.get("service_request_code") or exec_args.get("complaint_code") or "").upper()


def _values(spec: request_specs.Spec, exec_args: dict[str, Any]) -> dict[str, Any]:
    try:
        params = json.loads(exec_args.get("parameters_json") or "{}")
    except json.JSONDecodeError:
        params = {}
    if not isinstance(params, dict):          # complaint tools take flat arguments
        params = {}
    values: dict[str, Any] = {}
    for field in spec.get("required", []):
        target, name = field.get("target", "parameters"), field["field"]
        if target == "parameters":
            values[name] = params.get(name, exec_args.get(name))
        else:
            values[name] = exec_args.get(target)
    return values


def _render(session, kind: str, raw: Any, language: str) -> str:
    if raw in (None, ""):
        raise NoReadBack("a value the read-back needs is missing")
    if kind == "card":
        card = session.get(Card, str(raw))
        if card is None:
            raise NoReadBack("the card is not on file")
        network = _NETWORKS.get(card.card_network.upper(), card.card_network.title())
        return locale.text("CARD_LABEL", language, variant=network,
                           last4=locale.digits(card.card_last_four_digits, language))
    if kind == "amount":
        return locale.amount(int(raw), language)
    if kind == "date":
        day = raw if isinstance(raw, date) else date.fromisoformat(str(raw)[:10])
        return locale.spoken_date(day, language, today=date.today())
    if kind == "digits":
        return locale.digits(str(raw), language)
    if kind == "percent":
        return locale.percent(raw, language)
    if kind == "number":
        return locale.indian_group(int(raw))
    return str(raw)                                            # text, enum


def build(session, confirmation: ToolConfirmation, language: str) -> str:
    """The spoken read-back for a pending confirmation, or ``NoReadBack``."""
    exec_args = confirmation.exec_args or {}
    spec = request_specs.get(code_of(exec_args))
    conf = spec.get("confirmation") if spec else None
    if not conf:
        raise NoReadBack("this request has no read-back template")
    template = locale.lookup("readbacks", conf["template"], language)
    if template is None:
        raise NoReadBack(f"read-back {conf['template']} does not exist")
    values = _values(spec, exec_args)
    rendered = {key: _render(session, arg["render"], values.get(arg["field"]), language)
                for key, arg in conf["args"].items()}
    return template.format(**rendered)
