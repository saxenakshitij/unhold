"""Collections Voice Agent platform: Agent Studio, campaigns and the simulated dialler."""
from datetime import date, timedelta

import pytest

from cms.seed import PROGRAM_CC

API = "/api/cms/v1/cv"


def _delinquent(session, *, n=3, overdue=500_000):
    """Card accounts with overdue balances (and one with none)."""
    from cms.core.ids import new
    from cms.models import Client, Delinquency
    from cms.services.accounts import AccountService
    from cms.services.customers import CustomerService

    client = session.query(Client).one()
    svc = CustomerService(session)
    out = []
    for i in range(n + 1):
        mobile = f"98765{i:05d}"
        rel = svc.create_relationship(client_id=client.client_id, full_name=f"Debtor {i}", mobile=mobile)
        cust = svc.open_customer(relationship_id=rel.relationship_id, program_id=PROGRAM_CC,
                                 first_name="Debtor", last_name=str(i), mobile=mobile)
        acc = AccountService(session).create(customer_id=cust.customer_id, program_id=PROGRAM_CC,
                                             allocated_limit_paise=10_000_000, cash_limit_paise=1_000_000,
                                             open_date=date.today() - timedelta(days=400))
        session.add(Delinquency(delinquency_id=new("delinquency"), account_id=acc.account_id,
                                dpd=15 + 20 * i, bucket="BUCKET_1_29" if i == 0 else "BUCKET_30_59",
                                overdue_amount_paise=0 if i == n else overdue + i * 1000,
                                oldest_due_date=date.today() - timedelta(days=15 + 20 * i),
                                delinquency_status="DELINQUENT", as_of=date.today()))
        out.append(acc.account_id)
    session.commit()
    return out


def _agent(client, actor="ops.one"):
    r = client.post(f"{API}/agents", headers={"X-Actor": actor}, json={
        "name": "Early Collections – English", "template": "EARLY_DPD_REMINDER",
        "products": [PROGRAM_CC], "objective": "OBTAIN_PTP"})
    assert r.status_code == 201, r.text
    return r.json()


def _publish(client, agent, account_id):
    vid = agent["versions"][0]["version_id"]
    t = client.post(f"{API}/versions/{vid}/test", headers={"X-Actor": "ops.one"},
                    json={"scenario": "WILLING_TO_PAY", "language": "en-IN", "account_id": account_id})
    assert t.status_code == 200, t.text
    assert client.post(f"{API}/versions/{vid}/submit", headers={"X-Actor": "ops.one"},
                       json={"notes": "First version"}).status_code == 200
    assert client.post(f"{API}/versions/{vid}/decision", headers={"X-Actor": "ops.two"},
                       json={"decision": "APPROVE"}).status_code == 200
    r = client.post(f"{API}/versions/{vid}/publish", headers={"X-Actor": "ops.two"})
    assert r.status_code == 200, r.text
    return vid


def test_agent_defaults_to_every_field_action_and_language_and_publishes_directly(client, session):
    _delinquent(session, n=1)
    a = _agent(client)
    v = a["versions"][0]
    cfg = v["config"]
    assert v["status"] == "DRAFT" and v["version_no"] == 1
    assert "Customer verification:" in cfg["instructions"]                 # one plain-English instruction
    from cms.domain import collections_voice as C
    assert set(cfg["actions"]) == set(C.ACTIONS) and set(cfg["cms_fields"]) == set(C.CMS_FIELDS)
    assert "language" not in cfg
    assert {c["key"] for c in v["checklist"]} == {"instructions", "guardrails"}
    aid = a["agent"]["agent_id"]
    assert client.put(f"{API}/agents/{aid}/config/language", json={"value": {}}).status_code == 422
    assert client.put(f"{API}/agents/{aid}/config/instructions", json={"value": "  "}).status_code == 422
    r = client.put(f"{API}/agents/{aid}/config/instructions", json={"value": "Greet, verify, then ask when they can pay."})
    assert r.json()["versions"][0]["config"]["instructions"] == "Greet, verify, then ask when they can pay."
    pub = client.post(f"{API}/versions/{v['version_id']}/publish", headers={"X-Actor": "ops.one"})
    assert pub.status_code == 200, pub.text
    assert pub.json()["versions"][0]["status"] == "PUBLISHED" and pub.json()["agent"]["status"] == "PUBLISHED"

    from agents.collections_sim import role_header, tool_map
    ctx = {"config": pub.json()["versions"][0]["config"], "agent_name": "A", "objective": "OBTAIN_PTP",
           "version_no": 1, "dry_run": False}
    head = role_header(ctx)
    assert "Greet, verify, then ask when they can pay." in head and "Tamil" in head
    assert {"record_promise_to_pay", "schedule_callback", "send_payment_link", "log_complaint_or_dispute"} <= set(tool_map(ctx))


def test_test_run_is_a_dry_run_and_maker_checker_applies(client, session):
    accs = _delinquent(session, n=1)
    a = _agent(client)
    vid = a["versions"][0]["version_id"]
    r = client.post(f"{API}/versions/{vid}/test", json={"scenario": "WILLING_TO_PAY", "language": "en-IN",
                                                       "account_id": accs[0]})
    assert r.status_code == 200, r.text
    test = r.json()["test"]
    assert test["transcript"][0] == {"speaker": "CUSTOMER", "text": "Hello?"}
    ptp = [x for x in test["actions"] if x["tool"] == "record_promise_to_pay"]
    assert ptp and ptp[0]["result"]["dry_run"] is True        # nothing written on a test
    from cms.models import CollectionAction
    assert session.query(CollectionAction).filter_by(action_type="PTP").count() == 0

    assert client.post(f"{API}/versions/{vid}/submit", headers={"X-Actor": "ops.one"},
                       json={"notes": "v1"}).status_code == 200
    same = client.post(f"{API}/versions/{vid}/decision", headers={"X-Actor": "ops.one"},
                       json={"decision": "APPROVE"})
    assert same.status_code == 409 and same.json()["error"]["code"] == "MAKER_CHECKER_VIOLATION"
    # Collections agents no longer wait for an approver: the Publish button publishes directly.
    assert client.post(f"{API}/versions/{vid}/publish").status_code == 200


def test_editing_a_published_agent_creates_a_new_draft_and_campaign_keeps_its_version(client, session):
    accs = _delinquent(session, n=2)
    a = _agent(client)
    v1 = _publish(client, a, accs[0])
    camp = client.post(f"{API}/campaigns", json={
        "name": "Dec early", "program_id": PROGRAM_CC, "objective": "OBTAIN_PTP", "agent_id": a["agent"]["agent_id"],
        "start_date": date.today().isoformat(), "end_date": (date.today() + timedelta(days=14)).isoformat()}).json()
    assert camp["agent_version_id"] == v1
    r = client.put(f"{API}/agents/{a['agent']['agent_id']}/config/instructions",
                   json={"value": "Mention the festive offer."})
    vs = r.json()["versions"]
    assert vs[0]["version_no"] == 2 and vs[0]["status"] == "DRAFT"
    assert vs[1]["status"] == "PUBLISHED"
    assert client.get(f"{API}/campaigns/{camp['campaign_id']}").json()["agent_version_id"] == v1


def test_mandatory_guardrails_cannot_be_removed(client, session):
    _delinquent(session, n=1)
    a = _agent(client)
    r = client.put(f"{API}/agents/{a['agent']['agent_id']}/config/guardrails",
                   json={"value": {"escalation_triggers": ["CANNOT_RESOLVE"], "verification_before_disclosure": False}})
    g = r.json()["versions"][0]["config"]["guardrails"]
    assert g["verification_before_disclosure"] is True
    assert {"CUSTOMER_REQUESTS_HUMAN", "DISPUTE_OR_COMPLAINT", "HARDSHIP_OR_VULNERABILITY"} <= set(g["escalation_triggers"])
    bad = client.put(f"{API}/agents/{a['agent']['agent_id']}/config/cms_fields", json={"value": ["PAN"]})
    assert bad.status_code == 422


def test_audience_applies_mandatory_exclusions(client, session):
    accs = _delinquent(session, n=3)
    from cms.core.ids import new
    from cms.models import Account, CustomerSignal
    acc = session.get(Account, accs[1])
    session.add(CustomerSignal(signal_id=new("signal"), account_id=acc.account_id, customer_id=acc.customer_id,
                               signal_type="BEREAVEMENT", severity="HIGH", status="ACTIVE"))
    session.commit()
    a = _agent(client)
    _publish(client, a, accs[0])
    camp = client.post(f"{API}/campaigns", json={
        "name": "Audience", "program_id": PROGRAM_CC, "objective": "OBTAIN_PTP", "agent_id": a["agent"]["agent_id"],
        "start_date": date.today().isoformat(), "end_date": (date.today() + timedelta(days=14)).isoformat(),
        "audience": {"logic": "AND", "filters": [{"field": "DPD", "op": "GT", "value": 0}]}}).json()
    p = client.post(f"{API}/campaigns/{camp['campaign_id']}/preview").json()
    reasons = {x["code"]: x["count"] for x in p["exclusion_breakdown"]}
    assert reasons["NO_OVERDUE"] == 1 and reasons["CONTACT_RESTRICTED"] == 1
    assert p["eligible"] == 2
    # Collections shows the customer's full name and registered mobile; nothing is masked.
    assert all(s["mobile"] and s["mobile"].isdigit() and len(s["mobile"]) >= 10 and s["name"] for s in p["sample"])


def test_campaign_validation_enforces_central_policy(client, session):
    accs = _delinquent(session, n=2)
    a = _agent(client)
    _publish(client, a, accs[0])
    camp = client.post(f"{API}/campaigns", json={
        "name": "Bad", "program_id": PROGRAM_CC, "objective": "OBTAIN_PTP", "agent_id": a["agent"]["agent_id"],
        "start_date": date.today().isoformat(), "end_date": (date.today() + timedelta(days=7)).isoformat(),
        "audience": {"filters": [{"field": "DPD", "op": "GT", "value": 0}]},
        "strategy": {"window": {"start": "07:00", "end": "21:00"}, "calendar": {"days": ["SUN"]},
                     "attempts": {"max_campaign": 9, "max_day": 5}}}).json()
    rv = client.get(f"{API}/campaigns/{camp['campaign_id']}/review").json()["validation"]
    text = " ".join(rv["blocked"])
    assert rv["status"] == "BLOCKED"
    assert "08:00–19:00" in text and "SUN" in text and "Maximum attempts" in text
    r = client.post(f"{API}/campaigns/{camp['campaign_id']}/submit", json={"notes": ""})
    assert r.status_code == 422 and r.json()["error"]["code"] == "CAMPAIGN_BLOCKED"


def _launched(client, session, n=3):
    accs = _delinquent(session, n=n)
    a = _agent(client)
    _publish(client, a, accs[0])
    camp = client.post(f"{API}/campaigns", headers={"X-Actor": "ops.one"}, json={
        "name": "Launch", "program_id": PROGRAM_CC, "objective": "OBTAIN_PTP", "agent_id": a["agent"]["agent_id"],
        "start_date": date.today().isoformat(), "end_date": (date.today() + timedelta(days=21)).isoformat(),
        "audience": {"filters": [{"field": "DPD", "op": "GT", "value": 0}]},
        "strategy": {"capacity": {"max_calls_day": 50, "max_unique_day": min(2, n), "max_concurrent": 4,
                                  "mode": "START_AT_CAPACITY"},
                     "attempts": {"max_campaign": 2, "max_day": 1, "min_gap": "24H"}}}).json()
    cid = camp["campaign_id"]
    client.post(f"{API}/campaigns/{cid}/preview")
    r = client.post(f"{API}/campaigns/{cid}/submit", headers={"X-Actor": "ops.one"}, json={"notes": "go"})
    assert r.status_code == 200, r.text
    assert client.post(f"{API}/campaigns/{cid}/decision", headers={"X-Actor": "ops.one"},
                       json={"decision": "APPROVE"}).status_code == 409
    sb = client.post(f"{API}/campaigns/{cid}/decision", headers={"X-Actor": "ops.two"},
                     json={"decision": "SEND_BACK"})
    assert sb.status_code == 422                                    # comments required
    assert client.post(f"{API}/campaigns/{cid}/decision", headers={"X-Actor": "ops.two"},
                       json={"decision": "APPROVE"}).status_code == 200
    nc = client.post(f"{API}/campaigns/{cid}/launch", json={"mode": "NOW", "confirmed": False})
    assert nc.status_code == 422
    r = client.post(f"{API}/campaigns/{cid}/launch", headers={"X-Actor": "ops.two"},
                    json={"mode": "NOW", "confirmed": True})
    assert r.status_code == 200 and r.json()["status"] == "RUNNING"
    return cid


def test_dialler_respects_unique_customer_cap_and_records_attempts(client, session):
    cid = _launched(client, session, n=3)
    slot = client.post(f"{API}/campaigns/{cid}/run-slot").json()
    assert slot["simulated"] is True
    assert 1 <= len(slot["calls"]) <= 2                             # max 2 unique customers per day
    mon = client.get(f"{API}/campaigns/{cid}/monitor").json()
    assert mon["metrics"]["audience"] == 3
    assert mon["recent"] and all(r["simulated"] for r in mon["recent"])
    for call in slot["calls"]:
        assert call["disposition"] in {
            "NO_ANSWER", "BUSY", "UNREACHABLE", "REJECTED", "WRONG_NUMBER", "TECHNICAL_FAILURE",
            "PTP_RECORDED", "DISPUTE_RAISED", "CALLBACK_REQUESTED", "HUMAN_REQUESTED", "CLAIMS_PAID",
            "NOT_VERIFIED", "UNABLE_OR_REFUSES", "PAYMENT_CONFIRMED"}


def test_attempt_cap_is_a_hard_stop(client, session):
    cid = _launched(client, session, n=2)
    for _ in range(12):
        r = client.post(f"{API}/campaigns/{cid}/run-slot")
        if r.json()["campaign"]["status"] == "COMPLETED":
            break
    from cms.models_collections import CvCallAttempt, CvCampaignContact
    session.expire_all()
    for ct in session.query(CvCampaignContact).filter_by(campaign_id=cid):
        placed = session.query(CvCallAttempt).filter(
            CvCallAttempt.contact_id == ct.contact_id, CvCallAttempt.disposition != "TECHNICAL_FAILURE").count()
        assert placed <= 2
        assert ct.status in ("DONE", "STOPPED", "SUPPRESSED", "EXHAUSTED", "PENDING", "CALLBACK")


def test_pause_resume_stop(client, session):
    cid = _launched(client, session, n=1)
    assert client.post(f"{API}/campaigns/{cid}/state", json={"action": "PAUSE"}).json()["status"] == "PAUSED"
    assert client.post(f"{API}/campaigns/{cid}/run-slot").status_code == 409
    assert client.post(f"{API}/campaigns/{cid}/state", json={"action": "RESUME"}).json()["status"] == "RUNNING"
    assert client.post(f"{API}/campaigns/{cid}/state", json={"action": "STOP"}).status_code == 422
    assert client.post(f"{API}/campaigns/{cid}/state",
                       json={"action": "STOP", "confirmed": True}).json()["status"] == "STOPPED"


def test_archive_blocked_while_campaign_active(client, session):
    cid = _launched(client, session, n=1)
    agent_id = client.get(f"{API}/campaigns/{cid}").json()["agent_id"]
    r = client.post(f"{API}/agents/{agent_id}/archive")
    assert r.status_code == 409 and r.json()["error"]["code"] == "AGENT_IN_USE"


def test_every_cv_write_route_has_a_permission_rule():
    from app import app
    from cms.core.permissions import rule_for

    for route in app.routes:
        path = getattr(route, "path", "")
        if "/cv/" not in path:
            continue
        for m in getattr(route, "methods", set()) - {"GET", "HEAD"}:
            rel = path.replace("/api", "", 1)
            import re
            rule_for(m, re.sub(r"\{[^}]+\}", "x", rel))      # raises Unmapped if missing


def test_collections_campaign_launches_from_draft_without_approval(client, session):
    accs = _delinquent(session, n=2)
    a = _agent(client)
    _publish(client, a, accs[0])
    camp = client.post(f"{API}/campaigns", headers={"X-Actor": "ops.one"}, json={
        "name": "Direct launch", "program_id": PROGRAM_CC, "objective": "OBTAIN_PTP", "agent_id": a["agent"]["agent_id"],
        "start_date": date.today().isoformat(), "end_date": (date.today() + timedelta(days=21)).isoformat(),
        "audience": {"filters": [{"field": "DPD", "op": "GT", "value": 0}]},
        "strategy": {"capacity": {"max_calls_day": 50, "max_unique_day": 2, "max_concurrent": 2, "mode": "START_AT_CAPACITY"}}}).json()
    cid = camp["campaign_id"]
    assert camp["status"] == "DRAFT"
    nc = client.post(f"{API}/campaigns/{cid}/launch", json={"mode": "NOW", "confirmed": False})
    assert nc.status_code == 422                                     # the launch still needs confirming
    r = client.post(f"{API}/campaigns/{cid}/launch", headers={"X-Actor": "ops.one"}, json={"mode": "NOW", "confirmed": True})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "RUNNING" and r.json()["launched_by"] == "ops.one"
    from cms.models_collections import CvCampaignContact
    assert session.query(CvCampaignContact).filter_by(campaign_id=cid).count() == 2


def test_daily_cap_above_audience_no_longer_blocks_but_bad_dates_do(client, session):
    accs = _delinquent(session, n=1)
    a = _agent(client)
    _publish(client, a, accs[0])
    camp = client.post(f"{API}/campaigns", json={
        "name": "Too wide", "program_id": PROGRAM_CC, "objective": "OBTAIN_PTP", "agent_id": a["agent"]["agent_id"],
        "start_date": date.today().isoformat(), "end_date": (date.today() + timedelta(days=21)).isoformat(),
        "audience": {"filters": [{"field": "DPD", "op": "GT", "value": 0}]}}).json()
    # The default cap (50 unique customers a day) is larger than this 1-customer audience: that is fine.
    ok = client.post(f"{API}/campaigns/{camp['campaign_id']}/launch", json={"mode": "NOW", "confirmed": True})
    assert ok.status_code == 200, ok.text
    bad = client.post(f"{API}/campaigns", json={
        "name": "Backwards", "program_id": PROGRAM_CC, "objective": "OBTAIN_PTP", "agent_id": a["agent"]["agent_id"],
        "start_date": (date.today() + timedelta(days=5)).isoformat(), "end_date": date.today().isoformat(),
        "audience": {"filters": [{"field": "DPD", "op": "GT", "value": 0}]}})
    if bad.status_code == 201:
        r = client.post(f"{API}/campaigns/{bad.json()['campaign_id']}/launch", json={"mode": "NOW", "confirmed": True})
        assert r.status_code == 422 and r.json()["error"]["code"] == "CAMPAIGN_BLOCKED"
    else:
        assert bad.status_code == 422
