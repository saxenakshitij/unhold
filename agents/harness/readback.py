"""The question a caller says yes to, built from what will actually run.

The model never words the read-back. The harness takes the *persisted* arguments of the
pending confirmation (the same ones it executes after the yes), the request's
specification and the caller's locale, and fills the locale's read-back template. So the
caller confirms exactly what will be done, in their own language, with amounts, dates and
digits rendered by the locale (never by a model).

What the change will *do* (straight away, or after approval and how long) is not written
into a template: the ``effect`` placeholder is computed from the same policy evaluation the
request will go through, so a request that needs approval is never described as immediate and
the other way round.

A request with no specification (or no read-back template) falls back to the model's own
wording only while specs are being written; once ``request_specs.COVERAGE_COMPLETE`` is
set, such a request cannot reach confirmation at all.
"""
from __future__ import annotations

import json
import string
from datetime import date
from typing import Any

from agents.harness import locale
from cms.core.errors import ApiError
from cms.domain import request_specs
from cms.domain.catalogue import BY_CODE
from cms.models import Card
from cms.models_agent import ToolConfirmation

NETWORKS = {"VISA": "Visa", "MASTERCARD": "Mastercard", "RUPAY": "RuPay", "AMEX": "Amex"}
_TRUE = ("1", "true", "yes", "on")


class NoReadBack(Exception):
    """No complete read-back can be built for this confirmation."""


def code_of(exec_args: dict[str, Any]) -> str:
    return str(exec_args.get("service_request_code") or exec_args.get("complaint_code") or "").upper()


def _params(exec_args: dict[str, Any]) -> dict[str, Any]:
    try:
        params = json.loads(exec_args.get("parameters_json") or "{}")
    except json.JSONDecodeError:
        params = {}
    return params if isinstance(params, dict) else {}


def values_of(spec: request_specs.Spec, exec_args: dict[str, Any]) -> dict[str, Any]:
    params = _params(exec_args)
    values: dict[str, Any] = {}
    for field in spec.get("required", []):
        target, name = field.get("target", "parameters"), field["field"]
        if target == "parameters":
            values[name] = params.get(name, exec_args.get(name))
        else:
            values[name] = exec_args.get(target)
    return values


def _truthy(raw: Any) -> bool:
    return raw if isinstance(raw, bool) else str(raw).strip().lower() in _TRUE


def _card_label(session, card_id: Any, language: str) -> str:
    card = session.get(Card, str(card_id))
    if card is None:
        raise NoReadBack("the card is not on file")
    network = NETWORKS.get(card.card_network.upper(), card.card_network.title())
    return locale.text("CARD_LABEL", language, variant=network,
                       last4=locale.digits(card.card_last_four_digits, language))


def _effect(session, code: str, exec_args: dict[str, Any], language: str) -> str:
    """Straight away, or needs approval and for how long, from the real policy evaluation."""
    from cms.services.voice_requests import VoiceRequestService

    entry = BY_CODE.get(code)
    if entry is None:
        raise NoReadBack("unknown request")
    try:
        pre = VoiceRequestService(session).preflight(
            account_id=exec_args["account_id"], code=code, parameters=_params(exec_args),
            requested_amount_paise=exec_args.get("requested_amount_paise") or None,
            fee_policy_code=exec_args.get("fee_policy_code") or None,
            reason=exec_args.get("reason"))
    except ApiError as exc:
        raise NoReadBack(f"the request is not allowed: {exc.code}") from exc
    workflow = pre.get("workflow") or entry.workflow
    if workflow == "STP":
        return locale.text("EFFECT_NOW", language)
    return locale.text("EFFECT_APPROVAL", language, sla=locale.duration_hours(entry.sla_hours, language))


def _fee(session, fee_code: str, exec_args: dict[str, Any], language: str) -> str:
    """The flat fee the program's policy charges for this (e.g. the replacement delivery fee), so
    the caller hears the amount that will really be charged."""
    from cms.models import Account
    from cms.services.fees import FeeService

    account = session.get(Account, exec_args.get("account_id"))
    if account is None:
        raise NoReadBack("the account is not on file")
    service = FeeService(session)
    try:
        amount = service.compute(service.fee_policy(account.program_id, fee_code), 0)
    except Exception as exc:                                    # no such policy: say nothing wrong
        raise NoReadBack(f"no {fee_code} fee policy") from exc
    return locale.amount(int(amount), language)


def _render(session, kind: str, raw: Any, language: str) -> str:
    if kind == "card_or_all":
        return locale.text("CARD_ALL", language) if raw in (None, "") else _card_label(session, raw, language)
    if raw in (None, ""):
        raise NoReadBack("a value the read-back needs is missing")
    if kind == "card":
        return _card_label(session, raw, language)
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
    if kind == "onoff":
        return locale.text("STATE_ON" if _truthy(raw) else "STATE_OFF", language)
    if kind.startswith("term:"):
        return locale.lookup("glossary", f"{kind[5:]}_{str(raw).lower()}", language) or str(raw)
    return str(raw)                                            # text, enum


def _template_key(conf: dict[str, Any], values: dict[str, Any]) -> str:
    """The base template, or the first variant whose condition holds."""
    variants = conf.get("variants")
    if not variants:
        return conf["template"]
    for variant in variants:
        if "when" in variant:
            (field, wanted), = variant["when"].items()
            if str(values.get(field) or "").upper() == str(wanted).upper():
                return f"{conf['template']}_{variant['suffix']}"
        elif "present" in variant:
            if values.get(variant["present"]) not in (None, ""):
                return f"{conf['template']}_{variant['suffix']}"
        else:
            return f"{conf['template']}_{variant['suffix']}"
    raise NoReadBack("no read-back variant applies")


def variant_suffix(code: str, parameters: dict[str, Any] | None) -> str:
    """Which variant of a two-way request was actually raised (``UNBLOCK``, ``BLOCK``...), from its
    stored parameters; empty when the spec has none. Outcome names follow it, so an unblock is never
    reported as a block."""
    spec = request_specs.get(code)
    conf = spec.get("confirmation") if spec else None
    if not conf or not conf.get("variants"):
        return ""
    try:
        return _template_key(conf, dict(parameters or {}))[len(conf["template"]) + 1:]
    except NoReadBack:
        return ""


def build(session, confirmation: ToolConfirmation, language: str) -> str:
    """The spoken read-back for a pending confirmation, or ``NoReadBack``."""
    exec_args = confirmation.exec_args or {}
    code = code_of(exec_args)
    spec = request_specs.get(code)
    conf = spec.get("confirmation") if spec else None
    if not conf:
        raise NoReadBack("this request has no read-back template")
    values = values_of(spec, exec_args)
    key = _template_key(conf, values)
    template = locale.lookup("readbacks", key, language)
    if template is None:
        raise NoReadBack(f"read-back {key} does not exist")
    wanted = {n for _, n, _, _ in string.Formatter().parse(template) if n}
    rendered: dict[str, str] = {}
    for name, arg in conf["args"].items():
        if name not in wanted:
            continue                                            # this variant does not use it
        if arg["render"] == "effect":
            rendered[name] = _effect(session, code, exec_args, language)
        elif arg["render"].startswith("fee:"):
            rendered[name] = _fee(session, arg["render"][4:], exec_args, language)
        else:
            rendered[name] = _render(session, arg["render"], values.get(arg["field"]), language)
    return template.format(**rendered)
