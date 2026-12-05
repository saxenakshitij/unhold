"""Configuration rules for product-offer agents (Agent Studio, screens A1–A6)."""
from __future__ import annotations

from typing import Any

from cms.core.errors import ValidationFailed
from cms.domain import collections_voice as C
from cms.domain import offer_voice as O

OFFER_SECTIONS = {"language", "conversation", "offer_fields", "intent", "outcomes"}
EDITABLE_STAGES = [k for k, _, _, editable in O.STAGES if editable]


def _types(agent_or_template) -> list[str]:
    if isinstance(agent_or_template, str):
        return O.TEMPLATES[agent_or_template]["types"]
    return list(agent_or_template.products or [])


def required_fields(types: list[str]) -> list[str]:
    req = [f for f, _, r in O.COMMON_FIELDS if r]
    for t in types:
        req += [f for f, _, r in O.PRODUCT_FIELDS.get(t, []) if r]
    return list(dict.fromkeys(req))


def all_fields(types: list[str]) -> list[str]:
    out = [f for f, _, _ in O.COMMON_FIELDS]
    for t in types:
        out += [f for f, _, _ in O.PRODUCT_FIELDS.get(t, [])]
    return list(dict.fromkeys(out))


def default_offer_config(template: str) -> dict[str, Any]:
    types = O.TEMPLATES[template]["types"]
    stages = {k: O.DEFAULT_TEXT.get(k, "") for k in EDITABLE_STAGES}
    stages.update(O.TEMPLATE_TEXT.get(template, {}))
    if template == "MULTI_PRODUCT":
        stages["benefit"] = "Explain the benefit of the specific offer using the approved benefit points only."
    optional = ["CUSTOMER_FIRST_NAME", "MERCHANT", "NET_DISBURSAL", "FIRST_EMI_DATE", "PREPAYMENT_TERMS"]
    return {
        "language": {"primary": "en-IN", "additional": [], "handling": "PRIMARY_ONLY", "voice": "Aoede",
                     "style": "CONSULTATIVE", "speed": "NORMAL"},
        "conversation": {"purpose": types[0], "stages": stages, "explanation_style": "STANDARD",
                         "objection_style": "ACKNOWLEDGE",
                         "faqs": [code for t in types for code, _, _ in O.FAQS.get(t, [])],
                         "additional_instructions": ""},
        "offer_fields": list(dict.fromkeys(required_fields(types) + [f for f in optional if f in all_fields(types)])),
        "intent": {"confirm_before_saving": True, "capture_decline_reason": True,
                   "decline_reasons": list(O.DECLINE_REASONS), "capture_deferral_reason": True,
                   "deferral_reasons": list(O.DEFERRAL_REASONS), "capture_callback": True},
        "outcomes": {"accepted_action": "SALES_LEAD", "accepted_destination": "SALES_QUEUE",
                     "decline_suppression": "90D", "deferred_action": "SCHEDULE_CALLBACK",
                     "deferred_owner": "SAME_AGENT", "write_failure": "FOLLOW_UP"},
    }


def apply_profile_language(cfg: dict, data: dict) -> None:
    lang = {k: data[k] for k in ("primary", "additional", "voice", "style", "speed", "handling") if data.get(k)}
    if lang:
        merged = {**cfg["language"], **lang}
        check_offer_section("language", merged, None)
        cfg["language"] = merged


def check_offer_section(section: str, value: Any, agent) -> None:
    types = _types(agent) if agent is not None else list(O.OFFER_TYPES)
    if section == "language":
        if value.get("primary") not in C.LANGUAGES:
            raise ValidationFailed("unsupported primary language")
        if any(x not in C.LANGUAGES for x in value.get("additional") or []):
            raise ValidationFailed("unsupported additional language")
        if value.get("voice") not in C.VOICES:
            raise ValidationFailed("voice is not an approved voice")
        if value.get("style") not in O.SPEAKING_STYLES or value.get("speed") not in C.SPEAKING_SPEEDS:
            raise ValidationFailed("unknown speaking style or speed")
        if value.get("handling", "PRIMARY_ONLY") not in C.LANGUAGE_HANDLING:
            raise ValidationFailed("unknown language handling")
    elif section == "conversation":
        if value.get("purpose") not in types:
            raise ValidationFailed("purpose of call must be one of the agent's offer types")
        st = value.get("stages") or {}
        bad = [k for k in st if k not in EDITABLE_STAGES]
        if bad:
            raise ValidationFailed("those stages are platform-controlled and cannot be edited", details={"stages": bad})
        if any(len(str(x or "")) > 3000 for x in st.values()) or len(str(value.get("additional_instructions") or "")) > 3000:
            raise ValidationFailed("instructions are too long (max 3,000 characters)")
        if value.get("explanation_style") not in O.EXPLANATION_STYLES:
            raise ValidationFailed("unknown offer explanation style")
        if value.get("objection_style") not in O.OBJECTION_STYLES:
            raise ValidationFailed("unknown objection handling style")
        allowed_faqs = {code for t in types for code, _, _ in O.FAQS.get(t, [])}
        if any(f not in allowed_faqs for f in value.get("faqs") or []):
            raise ValidationFailed("FAQ is not approved for this agent's products")
    elif section == "offer_fields":
        if any(f not in all_fields(types) for f in value):
            raise ValidationFailed("field is not available from the bank offer source for these products")
    elif section == "intent":
        if any(r not in O.DECLINE_REASONS for r in value.get("decline_reasons") or []):
            raise ValidationFailed("unknown decline reason")
        if any(r not in O.DEFERRAL_REASONS for r in value.get("deferral_reasons") or []):
            raise ValidationFailed("unknown deferral reason")
        if value.get("capture_decline_reason") and not value.get("decline_reasons"):
            raise ValidationFailed("choose at least one decline reason, or switch reason capture off")
        if value.get("capture_deferral_reason") and not value.get("deferral_reasons"):
            raise ValidationFailed("choose at least one deferral reason, or switch reason capture off")
    elif section == "outcomes":
        checks = (("accepted_action", O.ACCEPTED_ACTIONS), ("decline_suppression", O.SUPPRESSION_OPTIONS),
                  ("deferred_action", O.DEFERRED_ACTIONS), ("deferred_owner", O.DEFERRED_OWNERS),
                  ("write_failure", O.WRITE_FAILURE))
        for k, allowed in checks:
            if value.get(k) not in allowed:
                raise ValidationFailed(f"choose a valid {k.replace('_', ' ')}")
        if value.get("accepted_action") in ("SALES_LEAD", "FOLLOW_UP") and value.get("accepted_destination") not in O.DESTINATIONS:
            raise ValidationFailed("choose the Accepted destination")
        if value.get("accepted_action") == "SECURE_LINK" or value.get("accepted_destination") == "DIGITAL_JOURNEY":
            raise ValidationFailed("secure links and digital journeys are not integrated in this V1",
                                   code="NOT_INTEGRATED")


def normalise_offer_section(section: str, value: Any, current: Any, agent) -> Any:
    if section == "offer_fields":
        return list(dict.fromkeys(required_fields(_types(agent)) + list(value)))
    if section == "intent":
        return {**(current or {}), **value, "confirm_before_saving": True}
    if section == "conversation":
        merged = {**(current or {}), **value}
        merged["stages"] = {**(current or {}).get("stages", {}), **(value.get("stages") or {})}
        return merged
    return value


def offer_checklist(agent, v) -> list[dict]:
    cfg = v.config or {}
    types = _types(agent)
    lang = (cfg.get("language") or {})
    conv = cfg.get("conversation") or {}
    st = conv.get("stages") or {}
    fields = set(cfg.get("offer_fields") or [])
    ic = cfg.get("intent") or {}
    oc = cfg.get("outcomes") or {}
    missing_fields = [f for f in required_fields(types) if f not in fields]
    langs = [lang.get("primary")] + list(lang.get("additional") or [])
    missing_disc = [f"{O.OFFER_TYPES[t]} / {C.LANGUAGES.get(l, l)}" for t in types for l in langs
                    if not O.DISCLOSURES.get((t, l))]
    missing_stage = [label for k, label, _, ed in O.STAGES if ed and not str(st.get(k) or "").strip()]
    outcome_ok = all(oc.get(k) for k in ("accepted_action", "decline_suppression", "deferred_action",
                                          "deferred_owner", "write_failure"))
    return [
        {"key": "language", "label": "Language, voice and style configured",
         "ok": bool(lang.get("primary") and lang.get("voice") and lang.get("style"))},
        {"key": "talk_track", "label": "Talk track complete for every editable stage", "ok": not missing_stage,
         "detail": ("Missing: " + ", ".join(missing_stage)) if missing_stage else None},
        {"key": "data_mapping", "label": "Data mapping: required offer fields readable", "ok": not missing_fields,
         "detail": ("Missing: " + ", ".join(missing_fields)) if missing_fields else None},
        {"key": "disclosure", "label": "Required disclosure approved for every product and language",
         "ok": not missing_disc, "detail": ("No disclosure for " + "; ".join(missing_disc)) if missing_disc else None},
        {"key": "verification", "label": "Verification before disclosure (bank policy, enforced)", "ok": True},
        {"key": "intent_confirmation", "label": "Intent confirmation question set; confirm-before-saving on",
         "ok": bool(str(st.get("intent_question") or "").strip()) and ic.get("confirm_before_saving", True)},
        {"key": "outcome_write", "label": "Outcome handling configured for Accepted, Declined and Deferred",
         "ok": outcome_ok},
        {"key": "expiry_check", "label": "Offer expiry readable and revalidated before presentment",
         "ok": "OFFER_EXPIRY" in fields and "OFFER_STATUS" in fields},
        {"key": "tested", "label": "Test run completed on this version", "ok": (v.test_runs or 0) > 0,
         "detail": None if v.test_runs else "Run at least one simulation after the last change"},
    ]
