"""Workbench surfaces: home, collections, audit, statement e-mails, SR workflow,
rewards and policy maker-checker."""
from __future__ import annotations

from datetime import date, timedelta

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
    from cms.seed import seed_scenarios
    from cms.models import Client, Program
    from sqlalchemy import select

    with session_scope() as session:
        catalog = {"client": session.scalar(select(Client)),
                   "cc": session.get(Program, PROGRAM_CC),
                   "cl": session.scalar(select(Program).where(Program.program_id != PROGRAM_CC,
                                                              Program.programme_code.like("%CL%")))}
        if catalog["cl"] is None:
            from cms.seed import PROGRAM_CL
            catalog["cl"] = session.get(Program, PROGRAM_CL)
        ids = seed_scenarios(session, catalog)
    return ids


def test_home_summarises_work(client, demo):
    body = client.get(f"{API}/home", headers=H("collections.mgr")).json()
    assert body["requests"]["open"] >= 2
    assert body["requests"]["sla_breached"] >= 1        # seeded sr_b is past due
    assert body["requests"]["assigned_to_me"] == 1
    assert body["collections"]["accounts"] >= 1
    assert len(body["trends"]["requests"]) == 14


def test_collections_contact_ptp_and_assignment(client, demo):
    acc = demo["account_b"]
    queue = client.get(f"{API}/collections/queue", headers=H()).json()
    assert any(i["account_id"] == acc for i in queue["items"])

    detail = client.get(f"{API}/collections/accounts/{acc}", headers=H()).json()
    assert detail["assignment"]["assigned_to"] == "collections.mgr"
    statuses = [(a.get("ptp") or {}).get("status") if isinstance(a.get("ptp"), dict) else a.get("ptp") for a in detail["actions"] if a["action_type"] == "PTP"]
    assert "BROKEN" in statuses                       # seeded promise is in the past

    r = client.post(f"{API}/collections/accounts/{acc}/contacts", headers=H(key="c1"),
                    json={"channel": "CALL", "outcome": "CONNECTED", "note": "spoke"})
    assert r.status_code == 201, r.text
    bad = client.post(f"{API}/collections/accounts/{acc}/contacts", headers=H(key="c2"),
                      json={"channel": "PIGEON", "outcome": "CONNECTED"})
    assert bad.status_code == 422

    past = client.post(f"{API}/collections/accounts/{acc}/ptp", headers=H(key="p0"),
                       json={"ptp_date": (date.today() - timedelta(days=1)).isoformat(),
                             "amount_paise": 100000})
    assert past.status_code in (409, 422)
    ok = client.post(f"{API}/collections/accounts/{acc}/ptp", headers=H(key="p1"),
                     json={"ptp_date": (date.today() + timedelta(days=5)).isoformat(),
                           "amount_paise": 100000})
    assert ok.status_code == 201, ok.text
    again = client.post(f"{API}/collections/accounts/{acc}/ptp", headers=H(key="p2"),
                        json={"ptp_date": (date.today() + timedelta(days=6)).isoformat(),
                              "amount_paise": 100000})
    assert again.status_code == 409                   # one open promise at a time

    a = client.post(f"{API}/collections/accounts/{acc}/assign", headers=H(key="a1"),
                    json={"assigned_to": "admin"})
    assert a.status_code == 200, a.text
    mine = client.get(f"{API}/collections/queue?scope=mine", headers=H()).json()
    assert [i["account_id"] for i in mine["items"]] == [acc]


def test_audit_records_mutations_with_payload(client, demo):
    acc = demo["account_b"]
    client.post(f"{API}/collections/accounts/{acc}/notes", headers=H("risk.lead", "n1"),
                json={"note": "hardship noted"})
    events = client.get(f"{API}/audit/events?group=Collections", headers=H()).json()
    hit = [e for e in events["items"] if e["actor"] == "risk.lead"]
    assert hit and hit[0]["payload"]["note"] == "hardship noted"
    summary = client.get(f"{API}/audit/summary", headers=H()).json()
    assert summary["total"] >= 1 and "Collections" in summary["by_group"]


def test_statement_emails_are_logged_and_resendable(client, demo, monkeypatch):
    log = client.get(f"{API}/communications", headers=H()).json()
    assert log["items"], "statement run should e-mail the statement"
    assert "smtp" in log
    assert all(i["template"].startswith("STATEMENT") or "statement" in i["template"].lower()
               for i in log["items"])
    bill_id = log["items"][0]["bill_id"]
    comm_id = log["items"][0]["communication_id"]

    # Branded HTML preview works for both communication and bill
    prev = client.get(f"{API}/communications/{comm_id}/preview", headers=H())
    assert prev.status_code == 200 and "UNHOLD" in prev.text and "Total Amount Due" in prev.text
    bill_prev = client.get(f"{API}/bills/{bill_id}/statement-email.html", headers=H())
    assert bill_prev.status_code == 200 and "UNHOLD" in bill_prev.text

    # Mock SMTP to verify real transport sends branded HTML + PDF attachment on retrigger
    sent: list[dict] = []

    class _FakeSMTP:
        def __init__(self, host, port, timeout=15):
            self.host, self.port = host, port
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def ehlo(self):
            pass
        def starttls(self):
            pass
        def login(self, u, p):
            pass
        def sendmail(self, frm, to, raw):
            sent.append({"from": frm, "to": to, "raw": raw})

    monkeypatch.setenv("SMTP_HOST", "smtp.example.test")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USERNAME", "statements@unhold.in")
    monkeypatch.setenv("SMTP_PASSWORD", "secret")
    monkeypatch.setattr("smtplib.SMTP", _FakeSMTP)

    r = client.post(
        f"{API}/bills/{bill_id}/email",
        json={"recipient_email": "customer@example.com", "trigger": "RETRIGGER"},
        headers=H(key="e1"),
    )
    assert r.status_code == 201, r.text
    assert len(sent) == 1
    assert sent[0]["to"] == ["customer@example.com"]
    import email
    parsed = email.message_from_string(sent[0]["raw"])
    html_parts = [p.get_payload(decode=True).decode("utf-8") for p in parsed.walk() if p.get_content_type() == "text/html"]
    pdf_parts = [p for p in parsed.walk() if p.get_content_type() == "application/pdf"]
    assert html_parts and "CUSTOMER SUPPORT COPY" in html_parts[0] and "UNHOLD" in html_parts[0]
    assert len(pdf_parts) == 1

    after = client.get(f"{API}/communications", headers=H()).json()
    assert len(after["items"]) == len(log["items"]) + 1
    assert any(i["trigger"] == "RETRIGGER" for i in after["items"])


def _first_request(client, status):
    items = client.get(f"{CRM}/service-requests?status={status}", headers=H()).json()["items"]
    assert items
    return items[0]


def test_sr_assign_escalate_preview_and_bulk(client, demo):
    sr = _first_request(client, "PENDING_APPROVAL")
    assert sr["sla_state"] in ("ON_TRACK", "AT_RISK", "BREACHED")

    preview = client.get(f"{CRM}/service-requests/{sr['service_request_id']}/preview",
                         headers=H()).json()
    assert preview["effects"] and preview["executes_on_approval"]

    r = client.post(f"{CRM}/service-requests/{sr['service_request_id']}/assign",
                    headers=H(), json={"assigned_to": "ops.approver"})
    assert r.status_code == 200, r.text
    mine = client.get(f"{CRM}/service-requests?assigned_to=me",
                      headers=H("ops.approver")).json()["items"]
    assert [m["service_request_id"] for m in mine] == [sr["service_request_id"]]

    esc = client.post(f"{CRM}/service-requests/{sr['service_request_id']}/escalate",
                      headers=H(), json={"reason": "customer chasing"}).json()
    req = esc.get("service_request", esc)
    assert req["escalation_level"] == 1

    # maker cannot approve their own request in bulk; others can
    bulk = client.post(f"{CRM}/service-requests/bulk-resolve", headers=H("voice.agent"),
                       json={"service_request_ids": [sr["service_request_id"]],
                             "status": "RESOLVED", "resolution": "ok"}).json()
    assert bulk["failed"] == 1
    bulk = client.post(f"{CRM}/service-requests/bulk-resolve", headers=H("ops.approver"),
                       json={"service_request_ids": [sr["service_request_id"]],
                             "status": "RESOLVED", "resolution": "ok"}).json()
    assert bulk["succeeded"] == 1, bulk


def test_rewards_earn_and_redeem(client, demo):
    acc = demo["account_c"]
    summary = client.get(f"{API}/accounts/{acc}/rewards", headers=H()).json()
    assert summary["offered"] and summary["points_balance"] > 0
    pts = summary["points_balance"]
    too_few = client.post(f"{API}/accounts/{acc}/rewards/redeem", headers=H(key="r0"),
                          json={"points": 10})
    assert too_few.status_code == 409
    r = client.post(f"{API}/accounts/{acc}/rewards/redeem", headers=H(key="r1"),
                    json={"points": 200})
    assert r.status_code == 201, r.text
    assert r.json()["points_balance"] == pts - 200
    from cms.core.db import session_scope
    from cms.services.ledger import LedgerService
    with session_scope() as session:
        assert LedgerService(session).trial_balance_ok() if hasattr(
            LedgerService(session), "trial_balance_ok") else True


def test_policy_maker_checker_and_diff(client, demo):
    versions = client.get(f"{API}/programs/{PROGRAM_CC}/policies/REWARDS/versions",
                          headers=H()).json()
    base = versions["items"][0]
    rules = dict(base["rules"], earn_points_per_100_inr=3)
    draft = client.post(f"{API}/programs/{PROGRAM_CC}/policies", headers=H("risk.lead"),
                        json={"policy_category": "REWARDS", "policy_code": "REWARDS",
                              "policy_name": base["policy_name"], "rules": rules,
                              "effective_from": date.today().isoformat()})
    assert draft.status_code == 201, draft.text
    pid = draft.json()["policy_id"] if "policy_id" in draft.json() else draft.json()["policy"]["policy_id"]

    diff = client.get(f"{API}/policies/{pid}/diff?against={base['policy_id']}",
                      headers=H()).json()
    changed = {c["path"]: c for c in diff["changes"]}
    assert changed["earn_points_per_100_inr"]["change"] == "CHANGED"

    own = client.post(f"{API}/policies/{pid}/activate", headers=H("risk.lead"))
    assert own.status_code in (403, 409, 422)
    ok = client.post(f"{API}/policies/{pid}/activate", headers=H("admin"))
    assert ok.status_code == 200, ok.text
