"""What the models must answer, validated before the harness believes any of it."""
from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator

LANGUAGE_MODES = ("en-IN", "hi-IN", "hinglish")
#: Intent codes that are not catalogue codes.
SPECIAL_INTENTS = ("GREETING", "GENERAL", "CLOSING", "HUMAN")


class Intent(BaseModel):
    code: str = Field(min_length=1, max_length=48)
    summary: str = Field(default="", max_length=240)

    @field_validator("code")
    @classmethod
    def _upper(cls, v: str) -> str:
        return v.strip().upper()


class Verification(BaseModel):
    """Details the caller just spoke, extracted raw. Never stored or traced."""
    dob: str | None = None
    card_last4: str | None = None
    mobile_last4: str | None = None


class CoordinatorOut(BaseModel):
    language: str = "en-IN"
    intents: list[Intent] = Field(default_factory=list)
    confirmation: Literal["yes", "no", "none"] = "none"
    topic_switch: bool = False
    verification: Verification | None = None
    reply: str = Field(default="", max_length=1200)

    @field_validator("language")
    @classmethod
    def _mode(cls, v: str) -> str:
        return v if v in LANGUAGE_MODES else "en-IN"


class SpecialistOut(BaseModel):
    status: Literal["DONE", "NEED_INFO", "NEEDS_CONFIRMATION", "DENIED", "HANDOFF", "FAILED"]
    say: str = Field(default="", max_length=1200)
    follow_up_intents: list[Intent] = Field(default_factory=list)
    entities: dict[str, Any] = Field(default_factory=dict)


class ContractError(ValueError):
    """The model's answer was not usable."""


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def extract_json(text: str) -> dict[str, Any]:
    """The JSON object in a model's text, tolerating code fences and chatter around it."""
    cleaned = _FENCE.sub("", (text or "").strip())
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start < 0 or end <= start:
            raise ContractError("no JSON object in the answer") from None
        try:
            value = json.loads(cleaned[start:end + 1])
        except json.JSONDecodeError as exc:
            raise ContractError(f"invalid JSON: {exc.msg}") from None
    if not isinstance(value, dict):
        raise ContractError("the answer is not a JSON object")
    return value


def parse(model: type[BaseModel], text: str) -> Any:
    try:
        return model.model_validate(extract_json(text))
    except ValidationError as exc:
        raise ContractError(f"answer does not match the contract: {exc.errors()[0]['msg']}") from None
