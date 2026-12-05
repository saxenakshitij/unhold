"""Card upgrade, domestic/international usage, address update, statement re-send,
the unified eligibility checks and agent brief, and the two outbound calls:
surplus refund bank details and dispute form submission."""
from __future__ import annotations

import pytest

from cms.seed import PROGRAM_CC

API = "/api/cms/v1"
CRM = "/api/crm/v1"


def H(actor="admin", key=None):
    headers = {"X-Actor": actor}
    if key:
        headers["Idempotency-Key"] = key
    return headers


@pytest.fixture()
def demo(client):
    from cms.core.db import session_scope
    from cms.models import Client, Program
    from cms.seed import PROGRAM_CL, seed_scenarios
    from sqlalchemy import select

    with session_scope() as session:
        catalog = {"client": session.scalar(select(Client)),
                   "cc": session.get(Program, PROGRAM_CC),
                   "cl": session.get(Program, PROGRAM_CL)}
        return seed_scenarios(session, catalog)


def raise_sr(client, acc, code, params, actor="admin", key=None):
    return client.post(f"{API}/accounts/{acc}/service-requests", headers=H(actor, key),
                       json={"catalogue_code": code, "parameters": params,
                             "description": code})


def check(client, acc, code, amount=None):
    return client.post(f"{API}/unhold/policy-check", headers=H(),
                       json={"account_id": acc, "service_request_code": code,
                             "requested_amount_paise": amount}).json()


def test_card_upgrade_goes_to_approval_and_issues_next_variant(client, demo):
    acc = demo["account_a"]
    ev = check(client, acc, "CARD_UPGRADE")
    labels = {c["criterion"] for c in ev["gating_checks"]}
    assert {"min_account_age_days", "max_utilisation_pct", "cooldown_days",
            "disallow_open_duplicate"} <= labels
    assert ev["permitted"], ev["summary"]
    assert ev["decision"] == "REQUIRE_APPROVAL" and ev["approval_team"] == "CARD_OPS"

    bad = raise_sr(client, acc, "CARD_UPGRADE", {"target_variant": "CLASSIC"})
    assert bad.status_code == 409 and bad.json()["error"]["code"] == "NOT_AN_UPGRADE"

    r = raise_sr(client, acc, "CARD_UPGRADE", {})
    assert r.status_code == 201, r.text
    req = r.json()["request"]
    assert req["status"] == "PENDING_APPROVAL"
    assert req["parameters"]["target_variant"] == "GOLD"

    # an open upgrade blocks a second one under the policy
    assert check(client, acc, "CARD_UPGRADE")["permitted"] is False

    out = client.post(f"{API}/service-requests/{req['service_request_id']}/resolve",
                      headers=H("ops.two"),
                      json={"resolution": "APPROVED", "user_code": "ops.two",
                            "reason": "Eligible"})
    assert out.status_code == 200, out.text
    payload = out.json()["request"]["response_payload"]
    assert payload["from_variant"] == "CLASSIC" and payload["to_variant"] == "GOLD"
    cards = client.get(f"{API}/accounts/{acc}/cards", headers=H()).json()
    items = cards.get("items", cards)
    by_id = {c["card_id"]: c for c in items}
    assert by_id[payload["new_card_id"]]["variant"] == "GOLD"
    assert any(c["status"] == "REPLACED" for c in items)


def test_domestic_international_switch(client, demo):
    acc = demo["account_a"]
    bad = raise_sr(client, acc, "DOMESTIC_INTL_USAGE", {"scope": "MARS", "enabled": True})
    assert bad.status_code == 409
    on = raise_sr(client, acc, "DOMESTIC_INTL_USAGE", {"scope": "INTERNATIONAL", "enabled": True})
    assert on.status_code == 201, on.text
    body = on.json()["request"]
    assert body["status"] == "RESOLVED"
    assert body["response_payload"]["enabled"] is True
    cards = client.get(f"{API}/accounts/{acc}/cards", headers=H()).json()
    items = cards.get("items", cards)
    assert all(c["international_enabled"] for c in items if c["status"] == "ACTIVATED")
    off = raise_sr(client, acc, "DOMESTIC_INTL_USAGE", {"scope": "DOMESTIC", "enabled": "false"})
    assert off.json()["request"]["response_payload"]["enabled"] is False


def test_statement_retrigger_is_logged_and_capped(client, demo):
    acc = demo["account_a"]
    for i in range(3):
        assert check(client, acc, "STATEMENT_RETRIGGER")["permitted"]
        r = raise_sr(client, acc, "STATEMENT_RETRIGGER", {})
        assert r.status_code == 201, r.text
        assert r.json()["request"]["response_payload"]["delivery_status"] in (
            "DELIVERED", "OPENED", "SENT", "BOUNCED")
    ev = check(client, acc, "STATEMENT_RETRIGGER")
    assert ev["permitted"] is False
    assert any(c["criterion"] == "max_requests_count" and not c["passed"]
               for c in ev["gating_checks"])
    log = client.get(f"{API}/communications", headers=H()).json()
    assert sum(1 for i in log["items"] if i["trigger"] == "RETRIGGER") == 3


def test_address_update_cooldown(client, demo):
    acc = demo["account_a"]
    params = {"line1": "14 Palm Grove", "city": "Bengaluru", "state": "Karnataka",
              "pincode": "560038", "address_type": "CORRESPONDENCE"}
    assert check(client, acc, "ADDRESS_CHANGE")["permitted"]
    r = raise_sr(client, acc, "ADDRESS_CHANGE", params)
    assert r.json()["request"]["status"] == "RESOLVED"
    ev = check(client, acc, "ADDRESS_CHANGE")
    assert ev["permitted"] is False
    assert [c for c in ev["gating_checks"] if c["criterion"] == "cooldown_days"][0]["passed"] is False


def test_agent_brief_follows_policy_eligibility(client, demo):
    from cms.core.db import session_scope
    from cms.seed import seed_voice_platform

    with session_scope() as db:
        seed_voice_platform(db)
    checks = client.get(f"{API}/eligibility/checks", headers=H()).json()["items"]
    assert {"min_account_age_days", "cooldown_days", "max_requests_count"} <= {c["key"] for c in checks}

    preview = client.post(f"{API}/policies/agent-brief/preview", headers=H(), json={
        "policy_category": "SERVICE_REQUEST", "policy_name": "Upgrade",
        "rules": {"service_request_code": "CARD_UPGRADE", "default_action": "REQUIRE_APPROVAL",
                  "default_approval_team": "CARD_OPS",
                  "gating_criteria": {"min_account_age_days": 180, "cooldown_days": 90},
                  "agent_instructions": "Quote the annual fee."}}).json()
    assert "open for at least 180 days" in preview["text"]
    assert "at least 90 days have passed" in preview["text"]
    assert "Quote the annual fee." in preview["text"]
    assert [a["code"] for a in preview["agents"]] == ["card_specialist"]

    # what agents compile at session start contains the same sentences
    from agents.instructions import build_program_policy_brief
    brief = build_program_policy_brief(demo["account_a"])
    assert "Upgrade card variant [CARD_UPGRADE]" in brief
    assert "open for at least 60 days" in brief
    assert "Outbound surplus refund agent" in brief


def test_surplus_refund_call_captures_bank_details(client, demo):
    tasks = client.get(f"{API}/unhold/campaigns/tasks?campaign_type=SURPLUS_REFUND",
                       headers=H()).json()["items"]
    assert tasks, "seeded surplus is 10 days old and should be queued"
    task = tasks[0]
    bad = client.post(f"{API}/unhold/campaigns/tasks/{task['task_id']}/beneficiary", headers=H(),
                      json={"account_holder_name": "Aarav Mehta", "account_number": "50100234567891",
                            "ifsc_code": "HDFC1001234"})
    assert bad.status_code == 409 and bad.json()["error"]["code"] == "BAD_IFSC"

    res = client.post(f"{API}/unhold/campaigns/tasks/{task['task_id']}/call", headers=H(), json={
        "customer_response": "Refund please. Name is Aarav Mehta, account 50100234567891, "
                             "IFSC HDFC0001234, savings."}).json()
    assert res["task"]["status"] == "BANK_DETAILS_CAPTURED", res["agent_turn"]["reply"]
    sr_id = res["task"]["service_request_id"]
    sr = client.get(f"{CRM}/service-requests/{sr_id}", headers=H()).json()
    sr = sr["request"]
    assert sr["type"] == "SURPLUS_WITHDRAWAL" and sr["status"] == "PENDING_APPROVAL"
    again = client.post(f"{API}/unhold/campaigns/tasks/{task['task_id']}/call", headers=H(), json={})
    assert again.status_code == 409

    # the campaign does not queue the same account again while the refund is pending
    run = client.post(f"{API}/unhold/campaigns/run", headers=H(), json={}).json()
    assert run["surplus_refund_created"] == 0


def test_dispute_opens_form_call_and_form_submission(client, demo):
    disputes = client.get(f"{API}/disputes?status=OPEN", headers=H()).json()["items"]
    d = disputes[0]
    detail = client.get(f"{API}/disputes/{d['dispute_id']}", headers=H()).json()
    assert detail["form"] is None
    task = detail["outbound_tasks"][0]
    assert task["campaign_type"] == "DISPUTE_FORM" and task["status"] == "QUEUED"

    bad = client.post(f"{API}/disputes/{d['dispute_id']}/form", headers=H(key="f0"),
                      json={"reason_code": "ALIENS", "description": "no idea"})
    assert bad.status_code == 409

    res = client.post(f"{API}/unhold/campaigns/tasks/{task['task_id']}/call", headers=H(), json={
        "customer_response": "The parcel was never delivered. I contacted the merchant. "
                             "Card is with me."}).json()
    assert res["task"]["status"] == "FORM_SUBMITTED"
    detail = client.get(f"{API}/disputes/{d['dispute_id']}", headers=H()).json()
    assert detail["form"]["reason_code"] == "NOT_RECEIVED"
    assert detail["form"]["merchant_contacted"] is True
    assert detail["form"]["submitted_via"] == "VOICE"

    dup = client.post(f"{API}/disputes/{d['dispute_id']}/form", headers=H(key="f1"),
                      json={"reason_code": "OTHER", "description": "again"})
    assert dup.status_code == 409


def test_start_of_day_batch_queues_surplus_refund_calls(client, demo):
    from datetime import date

    from sqlalchemy import delete, select

    from cms.core.db import session_scope
    from cms.models import JobRun, OutboundCampaignTask
    from cms.services.jobs import JobService

    with session_scope() as session:
        session.execute(delete(OutboundCampaignTask).where(
            OutboundCampaignTask.campaign_type == "SURPLUS_REFUND"))
    with session_scope() as session:
        run = JobService(session).run_day(date.today(), actor="test")
        assert run.day_run_status == "COMPLETED", run.day_run_status
        job = session.scalar(select(JobRun).where(JobRun.day_run_id == run.day_run_id,
                                                  JobRun.job_code == "SURPLUS_REFUND_SCAN"))
        assert job.job_run_status == "COMPLETED"
        assert job.result["calls_queued"] == 1
    # a second day does not queue the same surplus again
    with session_scope() as session:
        tasks = list(session.scalars(select(OutboundCampaignTask).where(
            OutboundCampaignTask.campaign_type == "SURPLUS_REFUND")))
        assert len(tasks) == 1 and tasks[0].status == "QUEUED"
