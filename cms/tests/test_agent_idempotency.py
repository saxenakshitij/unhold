"""Exactly-once execution for agent tools that change something."""
from __future__ import annotations

import pytest

from cms.core.errors import Conflict
from cms.core.ids import new
from cms.models import Operation
from cms.services.agent_idempotency import build_key, canonical_params, execute_once


def _key(**over) -> str:
    base = dict(account_id="acc_1", operation_type="VOICE_SR_CREATE", session_id="vsn_1",
                intent_id="tcf_1",
                params={"catalogue_code": "FEE_WAIVER", "fee_charge_id": "fee_9",
                        "amount_paise": 25000})
    base.update(over)
    return build_key(**base)


def test_free_text_does_not_change_the_key():
    a = _key(params={"catalogue_code": "FEE_WAIVER", "amount_paise": 25000,
                     "reason": "I was late because of travel"})
    b = _key(params={"amount_paise": 25000, "catalogue_code": "FEE_WAIVER",
                     "reason": "travelling, sorry", "description": "x"})
    assert a == b


def test_business_parameters_session_account_and_type_all_change_the_key():
    base = _key()
    assert _key(params={"catalogue_code": "FEE_WAIVER", "fee_charge_id": "fee_9",
                        "amount_paise": 30000}) != base
    assert _key(session_id="vsn_2") != base
    assert _key(account_id="acc_2") != base
    assert _key(operation_type="VOICE_COMPLAINT") != base
    assert _key(intent_id="tcf_2") != base          # a new confirmed action is a new key


def test_the_key_fits_the_operation_table():
    assert len(_key(operation_type="capture_beneficiary_bank_details",
                    account_id="acc_" + "x" * 24, session_id="vsn_" + "y" * 24)) <= 120


def test_canonical_params_ignores_empties_and_nested_order():
    assert (canonical_params({"b": 1, "a": {"y": 2, "x": 1}, "c": "", "d": None})
            == canonical_params({"a": {"x": 1, "y": 2}, "b": 1}))


def _run(session, key, payload, fn, **kw):
    return execute_once(session, operation_type="VOICE_SR_CREATE", key=key,
                        payload=payload, actor="adk.inbound", account_id="acc_1", fn=fn)


def test_a_retry_replays_the_stored_result_and_runs_nothing(session):
    calls = []

    def work(op):
        calls.append(op.operation_id)
        return {"service_request_id": "sr_1"}

    first = _run(session, _key(), {"code": "FEE_WAIVER"}, work)
    second = _run(session, _key(), {"code": "FEE_WAIVER"}, work)
    assert len(calls) == 1
    assert first["replayed"] is False and second["replayed"] is True
    assert second["service_request_id"] == "sr_1"
    assert second["operation_id"] == first["operation_id"]


def test_the_same_key_with_a_different_payload_is_refused(session):
    _run(session, _key(), {"code": "FEE_WAIVER"}, lambda op: {"ok": 1})
    with pytest.raises(Conflict) as err:
        _run(session, _key(), {"code": "LIMIT_INCREASE"}, lambda op: {"ok": 2})
    assert err.value.code == "IDEMPOTENCY_KEY_MISMATCH"


def test_an_attempt_still_in_flight_is_never_re_executed(session):
    key = _key()
    session.add(Operation(operation_id=new("operation"), operation_type="VOICE_SR_CREATE",
                          idempotency_key=key, status="IN_PROGRESS",
                          request_hash=__import__("cms.services.ledger", fromlist=["x"])
                          .fingerprint({"code": "FEE_WAIVER"})))
    session.flush()
    ran = []
    with pytest.raises(Conflict) as err:
        _run(session, key, {"code": "FEE_WAIVER"}, lambda op: ran.append(1) or {"ok": 1})
    assert err.value.code == "OPERATION_IN_PROGRESS" and ran == []


def test_a_failed_attempt_does_not_poison_the_key(session):
    attempts = []

    def flaky(op):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("downstream timeout")
        return {"service_request_id": "sr_2"}

    with pytest.raises(RuntimeError):
        _run(session, _key(), {"code": "FEE_WAIVER"}, flaky)
    retry = _run(session, _key(), {"code": "FEE_WAIVER"}, flaky)
    assert len(attempts) == 2 and retry["replayed"] is False
    assert retry["service_request_id"] == "sr_2"
