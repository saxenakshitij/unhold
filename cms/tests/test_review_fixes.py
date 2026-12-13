"""Fixes from the reliability / security / usability review.

* every write endpoint has a role permission, enforced when RBAC is on;
* malformed input on the new request and outbound endpoints is a 4xx, never a 500.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app as application
from cms.core import permissions as perms

API = "/api/cms/v1"


def _write_routes():
    spec = application.app.openapi()
    for path, ops in spec["paths"].items():
        for method in ops:
            if method.upper() in perms.WRITE_METHODS:
                yield method.upper(), path


def test_every_write_route_has_a_permission_rule():
    missing = []
    for method, path in _write_routes():
        if path.startswith("/api/app/"):
            # The consumer surface authenticates with a customer token, not an
            # operator role; its write routes are covered by test_consumer.py.
            continue
        concrete = path.replace("{", "").replace("}", "")  # any segment value
        if perms.is_public_or_self_access(method, concrete[len("/api"):], actor=""):
            continue  # allowed before any role check, as the middleware does
        try:
            perms.rule_for(method, concrete[len("/api"):])
        except perms.Unmapped:
            missing.append(f"{method} {path}")
    assert not missing, "add these to cms/core/permissions.py: " + ", ".join(missing)


def test_every_rule_names_a_real_feature():
    from cms.services.rbac import MODULES

    features = {(m["key"], f["key"]) for m in MODULES for f in m["features"]}
    for method, path, pairs in perms.rules():
        for pair in pairs:
            assert pair in features, f"{method} {path} names unknown {pair}"


def test_literal_paths_win_over_placeholders():
    assert perms.rule_for("POST", "/cms/v1/policies/agent-brief/preview") == perms.READ
    assert perms.rule_for("POST", "/cms/v1/policies/pol_1/reject")
    assert perms.rule_for("GET", "/cms/v1/accounts/x") is None


@pytest.fixture()
def rbac_client(monkeypatch, db_ready):
    stub = SimpleNamespace(actor_secret=None, enforce_rbac=True, expose_docs=True,
                           allowed_origins=["*"], app_name="test", environment="test",
                           default_currency="INR")
    monkeypatch.setattr("cms.core.security.settings", stub)
    return TestClient(application.app)


def test_rbac_refuses_writes_outside_the_role(rbac_client):
    # A support agent cannot approve requests or write off accounts.
    for path in ("/service-requests/sr_x/resolve", "/collections/accounts/acc_x/write-off",
                 "/accounts/acc_x/surplus/payout", "/jobs/run-day"):
        r = rbac_client.post(API + path, headers={"X-Actor": "crm.agent"}, json={})
        assert r.status_code == 403, path
        assert r.json()["error"]["code"] == "FORBIDDEN"
        assert "needs_any_of" in r.json()["error"]["details"]


def test_rbac_lets_the_right_role_through(rbac_client):
    # Through the guard means the route ran: a 404/409/422, not a 403.
    r = rbac_client.post(API + "/service-requests/sr_missing/resolve",
                         headers={"X-Actor": "ops.approver"},
                         json={"resolution": "APPROVED", "reason": "x"})
    assert r.status_code != 403, r.text
    # previews change nothing and are open to every signed-in user
    r = rbac_client.post(API + "/policies/agent-brief/preview",
                         headers={"X-Actor": "crm.agent"},
                         json={"policy_category": "SERVICE_REQUEST", "rules": {}})
    assert r.status_code == 200, r.text


def test_rbac_refuses_unknown_actors(rbac_client):
    r = rbac_client.post(API + "/accounts/acc_x/repayments",
                         headers={"X-Actor": "someone.else"}, json={})
    assert r.status_code == 403


# ---- malformed input and closed calls -------------------------------------

def test_channel_limits_for_unknown_account_is_404(client):
    r = client.get(f"{API}/accounts/acc_nope/channel-limits", headers={"X-Actor": "admin"})
    assert r.status_code == 404


@pytest.fixture()
def demo(client):
    from sqlalchemy import select

    from cms.core.db import session_scope
    from cms.models import Client, Program
    from cms.seed import PROGRAM_CC, PROGRAM_CL, seed_scenarios

    with session_scope() as session:
        catalog = {"client": session.scalar(select(Client)),
                   "cc": session.get(Program, PROGRAM_CC),
                   "cl": session.get(Program, PROGRAM_CL)}
        return seed_scenarios(session, catalog)


def _surplus_task(client):
    tasks = client.get(f"{API}/unhold/campaigns/tasks?campaign_type=SURPLUS_REFUND",
                       headers={"X-Actor": "admin"}).json()["items"]
    return tasks[0]["task_id"]


def test_capture_calls_need_what_the_customer_said(client, demo):
    task_id = _surplus_task(client)
    r = client.post(f"{API}/unhold/campaigns/tasks/{task_id}/call",
                    headers={"X-Actor": "admin"}, json={})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "RESPONSE_REQUIRED"


def test_a_captured_call_cannot_be_reopened(client, demo):
    task_id = _surplus_task(client)
    ok = client.post(f"{API}/unhold/campaigns/tasks/{task_id}/beneficiary",
                     headers={"X-Actor": "admin"},
                     json={"account_holder_name": "Aarav Mehta", "bank_name": "",
                           "account_number": "50100234567891", "ifsc_code": "HDFC0001234"})
    assert ok.status_code == 201, ok.text
    again = client.post(f"{API}/unhold/campaigns/tasks/{task_id}/outcome",
                        headers={"X-Actor": "admin"}, json={"outcome": "CALLBACK"})
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "TASK_CLOSED"


# ---- agents stay on the account of the call -------------------------------

def test_agent_tools_refuse_another_account(client, demo, outbound_agent):
    from agents import tools

    token = tools.CURRENT_ACCOUNT_ID.set(demo["account_a"])
    try:
        other = demo["account_b"] if "account_b" in demo else "acc_other"
        assert tools.get_account_overview(other)["error"] == "ACCOUNT_MISMATCH"
        assert tools.log_service_request(other, "STATEMENT_RETRIGGER", "resend")["error"] == "ACCOUNT_MISMATCH"
        task_id = _surplus_task(client)
        owner = tools.DEFAULT_GATEWAY.task_account(task_id)
        if owner != demo["account_a"]:
            res = tools.capture_beneficiary_bank_details(
                task_id, "Someone", "50100234567891", "HDFC0001234")
            assert res["error"] == "ACCOUNT_MISMATCH"
        assert tools.get_account_overview(demo["account_a"]).get("error") != "ACCOUNT_MISMATCH"
    finally:
        tools.CURRENT_ACCOUNT_ID.reset(token)


def test_chat_refuses_a_task_from_another_account(client, demo):
    task_id = _surplus_task(client)
    owner = client.get(f"{API}/unhold/campaigns/tasks?campaign_type=SURPLUS_REFUND",
                       headers={"X-Actor": "admin"}).json()["items"][0]["account_id"]
    other = next(v for k, v in demo.items() if k.startswith("account_") and v != owner)
    r = client.post(f"{API}/unhold/chat", headers={"X-Actor": "admin"},
                    json={"account_id": other, "message": "hi", "task_id": task_id,
                          "mode": "OUTBOUND"})
    assert r.status_code == 404
    r = client.post(f"{API}/unhold/chat", headers={"X-Actor": "admin"},
                    json={"account_id": "acc_nope", "message": "hi"})
    assert r.status_code == 404


def test_validation_errors_use_the_common_error_shape(client):
    r = client.post(f"{API}/unhold/campaigns/tasks/x/outcome",
                    headers={"X-Actor": "admin"}, json={"outcome": "zz"})
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "VALIDATION_FAILED"
    assert err["message"].startswith("outcome:")
    assert err["details"]["fields"][0]["field"] == "outcome"
    r = client.post(f"{API}/unhold/campaigns/tasks/x/outcome",
                    headers={"X-Actor": "admin", "Content-Type": "application/json"},
                    content="not json")
    assert r.json()["error"]["code"] == "VALIDATION_FAILED"


def test_charges_list_for_an_account_with_fees(client, demo):
    r = client.get(f"{API}/accounts/{demo['account_a']}/charges", headers={"X-Actor": "admin"})
    assert r.status_code == 200, r.text


def test_rbac_still_lets_operators_sign_in(rbac_client):
    # Sign-in runs before anyone holds a role; refusing it locked everyone out.
    r = rbac_client.post(API + "/admin/auth/login", json={"identifier": "admin", "quick_demo": True})
    assert r.status_code == 200, r.text
    assert r.json()["token"]
    bad = rbac_client.post(API + "/admin/auth/login", json={"identifier": "admin", "password": "wrong"})
    assert bad.status_code == 401  # the route's own credential check, not the role guard
    assert rbac_client.post(API + "/admin/auth/logout").status_code == 200


def test_ringing_the_consumer_app_needs_a_calling_permission(rbac_client):
    body = {"account_id": "acc_missing"}
    # product makers configure programs; they do not place calls
    r = rbac_client.post(API + "/unhold/outbound/ring", headers={"X-Actor": "product.maker"}, json=body)
    assert r.status_code == 403, r.text
    r = rbac_client.post(API + "/unhold/outbound/ring", headers={"X-Actor": "admin"}, json=body)
    assert r.status_code != 403, r.text
