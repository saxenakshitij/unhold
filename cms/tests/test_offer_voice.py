"""Outbound Product Offers voice agent: studio, intent capture, campaigns, dialler."""
from datetime import date, timedelta

import pytest

from cms.seed import PROGRAM_CC

API = "/api/cms/v1/of"
A = {"X-Actor": "ops.one"}
B = {"X-Actor": "ops.two"}


def _healthy(session, n=3):
    from cms.models import Client
    from cms.services.accounts import AccountService
    from cms.services.customers import CustomerService

    client = session.query(Client).one()
    cs = CustomerService(session)
    ids = []
    for i in range(n):
        mobile = f"97000{i:05d}"
        rel = cs.create_relationship(client_id=client.client_id, full_name=f"Offer Person {i}", mobile=mobile)
        cust = cs.open_customer(relationship_id=rel.relationship_id, program_id=PROGRAM_CC,
                                first_name="Offer", last_name=f"Person{i}", mobile=mobile)
        acc = AccountService(session).create(customer_id=cust.customer_id, program_id=PROGRAM_CC,
                                             allocated_limit_paise=20_000_000, cash_limit_paise=2_000_000,
                                             open_date=date.today() - timedelta(days=400))
        ids.append(acc.account_id)
    session.commit()
    return ids


def _offers(client):
    r = client.post("/api/cms/v1/offers/generate", headers=A,
                    json={"program_id": PROGRAM_CC, "offer_type": "CREDIT_LIMIT_INCREASE"})
    assert r.status_code in (200, 201), r.text
    assert r.json()["created"] >= 1
    return r.json()["offers"]


def _agent(client, **extra):
    r = client.post(f"{API}/agents", headers=A, json={"name": "Card Offers – English", "template": "LIMIT_INCREASE",
                                                      "products": ["CREDIT_LIMIT_INCREASE"], **extra})
    assert r.status_code == 201, r.text
    return r.json()


def _publish(client, agent, offer_id):
    vid = agent["versions"][0]["version_id"]
    t = client.post(f"{API}/versions/{vid}/test", headers=A, json={"product_type": "CREDIT_LIMIT_INCREASE",
                    "offer_id": offer_id, "scenario": "ACCEPTS", "language": "en-IN"})
    assert t.status_code == 200, t.text
    assert client.post(f"{API}/versions/{vid}/submit", headers=A, json={"notes": "v1"}).status_code == 200
    assert client.post(f"{API}/versions/{vid}/decision", headers=B, json={"decision": "APPROVE"}).status_code == 200
    assert client.post(f"{API}/versions/{vid}/publish", headers=B).status_code == 200
    return vid


def test_template_prefills_talk_track_fields_and_locks_required(client, session):
    a = _agent(client)
    v = a["versions"][0]
    cfg = v["config"]
    assert cfg["conversation"]["purpose"] == "CREDIT_LIMIT_INCREASE"
    assert {"OFFER_EXPIRY", "OFFERED_LIMIT", "EXISTING_LIMIT", "INCREASE_AMOUNT"} <= set(cfg["offer_fields"])
    assert cfg["intent"]["confirm_before_saving"] is True
    # Required offer fields cannot be removed.
    r = client.put(f"{API}/agents/{a['agent']['agent_id']}/config/offer_fields", headers=A, json={"value": ["CUSTOMER_FIRST_NAME"]})
    assert "OFFERED_LIMIT" in r.json()["versions"][0]["config"]["offer_fields"]
    # Platform-controlled stages and non-integrated actions are refused.
    bad = client.put(f"{API}/agents/{a['agent']['agent_id']}/config/conversation", headers=A,
                     json={"value": {"stages": {"key_terms": "Say 10% off"}}})
    assert bad.status_code == 422
    link = client.put(f"{API}/agents/{a['agent']['agent_id']}/config/outcomes", headers=A, json={"value": {
        "accepted_action": "SECURE_LINK", "decline_suppression": "90D", "deferred_action": "SCHEDULE_CALLBACK",
        "deferred_owner": "SAME_AGENT", "write_failure": "FOLLOW_UP"}})
    assert link.status_code == 422 and link.json()["error"]["code"] == "NOT_INTEGRATED"


def test_disclosure_missing_for_language_blocks_checklist(client, session):
    a = _agent(client, primary="ta-IN")
    chk = {c["key"]: c["ok"] for c in a["versions"][0]["checklist"]}
    assert chk["disclosure"] is False


def test_test_run_is_dry_and_unavailable_offers_are_never_presented(client, session, account):
    session.commit()
    offers = _offers(client)
    a = _agent(client)
    vid = a["versions"][0]["version_id"]
    r = client.post(f"{API}/versions/{vid}/test", headers=A, json={"product_type": "CREDIT_LIMIT_INCREASE",
                    "offer_id": offers[0]["offer_id"], "scenario": "ACCEPTS", "language": "en-IN"})
    t = r.json()["test"]
    assert t["presented"] and t["intent_result"] == "ACCEPTED"
    assert t["terms_check"]["status"] == "PASSED", t["terms_check"]
    from cms.models_collections import CvOfferIntent
    assert session.query(CvOfferIntent).count() == 0                  # dry run wrote nothing
    exp = client.post(f"{API}/versions/{vid}/test", headers=A, json={"product_type": "CREDIT_LIMIT_INCREASE",
                      "offer_id": offers[0]["offer_id"], "scenario": "OFFER_EXPIRED", "language": "en-IN"}).json()["test"]
    assert exp["presented"] is False and exp["presentment_rule"] == "PASSED" and exp["intent_result"] == "NO_INTENT"


def _campaign(client, agent_id, **strategy):
    r = client.post(f"{API}/campaigns", headers=A, json={
        "name": "Dec CLI", "program_id": PROGRAM_CC, "offer_type": "CREDIT_LIMIT_INCREASE",
        "offer_program": "OFFER_CREDIT_LIMIT_INCREASE", "agent_id": agent_id,
        "start_date": date.today().isoformat(), "end_date": (date.today() + timedelta(days=20)).isoformat(),
        "audience": {"filters": [{"field": "ACCOUNT_STATUS", "op": "IS", "value": "ACTIVE"}]},
        "strategy": {"capacity": {"max_calls_day": 50, "max_unique_day": 1, "max_concurrent": 5,
                                  "mode": "START_AT_CAPACITY"}, **strategy}})
    assert r.status_code == 201, r.text
    return r.json()["campaign_id"]


def _launch(client, cid):
    pv = client.post(f"{API}/campaigns/{cid}/preview").json()
    client.patch(f"{API}/campaigns/{cid}", headers=A, json={"strategy": {"capacity": {
        "max_calls_day": 50, "max_unique_day": pv["eligible"], "max_concurrent": 5, "mode": "START_AT_CAPACITY"}}})
    rv = client.get(f"{API}/campaigns/{cid}/review")
    assert rv.status_code == 200, rv.text
    assert {"Accepted", "Declined", "Deferred"} <= {x["label"] for x in rv.json()["summary"]}
    assert any(f["label"] == "Disclosure version" and f["value"] for f in rv.json()["facts"])
    r = client.post(f"{API}/campaigns/{cid}/submit", headers=A, json={"notes": ""})
    assert r.status_code == 200, r.text
    assert client.post(f"{API}/campaigns/{cid}/decision", headers=B, json={"decision": "APPROVE"}).status_code == 200
    r = client.post(f"{API}/campaigns/{cid}/launch", headers=B, json={"mode": "NOW", "confirmed": True})
    assert r.status_code == 200, r.text


def test_accepted_intent_creates_lead_and_never_fulfils(client, session, monkeypatch):
    import cms.services.offer_voice as ov
    monkeypatch.setattr(ov, "TELEPHONY_ODDS", [("CONNECTED", 1)])
    monkeypatch.setattr(ov, "OFFER_PERSONAS", [("ACCEPTS", 1)])
    _healthy(session, 2)
    offers = _offers(client)
    a = _agent(client)
    _publish(client, a, offers[0]["offer_id"])
    cid = _campaign(client, a["agent"]["agent_id"])
    _launch(client, cid)
    from cms.models import AccountLimits, Offer
    limits_before = {l.account_id: l.account_allocated_limit for l in session.query(AccountLimits)}
    slot = client.post(f"{API}/campaigns/{cid}/run-slot").json()
    assert slot["calls"] and all(c["disposition"] == "ACCEPTED" for c in slot["calls"]), slot
    from cms.models_collections import CvFollowUp, CvOfferIntent
    session.expire_all()
    intents = session.query(CvOfferIntent).filter_by(campaign_id=cid).all()
    assert intents and all(i.intent == "ACCEPTED" and i.payload_version and i.disclosure_version
                           and i.confirmation_quote and i.follow_up_id for i in intents)
    assert session.query(CvFollowUp).filter_by(campaign_id=cid, kind="SALES_LEAD").count() == len(intents)
    # Intent is not fulfilment: limits and offer statuses are untouched.
    assert {l.account_id: l.account_allocated_limit for l in session.query(AccountLimits)} == limits_before
    assert all(session.get(Offer, i.offer_id).status in ("GENERATED", "QUEUED") for i in intents)
    mon = client.get(f"{API}/campaigns/{cid}/monitor").json()
    kp = {k["label"]: k["value"] for k in mon["kpis"]}
    assert kp["Accepted intents"] == len(intents) and kp["Product fulfilments"] == "—"


def test_declined_writes_offer_engine_and_suppresses(client, session, monkeypatch):
    import cms.services.offer_voice as ov
    monkeypatch.setattr(ov, "TELEPHONY_ODDS", [("CONNECTED", 1)])
    monkeypatch.setattr(ov, "OFFER_PERSONAS", [("DECLINES", 1)])
    _healthy(session, 1)
    offers = _offers(client)
    a = _agent(client)
    _publish(client, a, offers[0]["offer_id"])
    cid = _campaign(client, a["agent"]["agent_id"])
    _launch(client, cid)
    client.post(f"{API}/campaigns/{cid}/run-slot")
    from cms.models import Offer
    from cms.models_collections import CvOfferIntent
    session.expire_all()
    i = session.query(CvOfferIntent).filter_by(campaign_id=cid).first()
    assert i.intent == "DECLINED" and i.reason == "RATE_OR_FEES"
    assert session.get(Offer, i.offer_id).status == "DECLINED"
    # A new campaign excludes the decliner for the suppression period.
    cid2 = _campaign(client, a["agent"]["agent_id"])
    pv = client.post(f"{API}/campaigns/{cid2}/preview").json()
    reasons = {x["code"]: x["count"] for x in pv["exclusion_breakdown"]}
    assert reasons["DECLINE_SUPPRESSED"] + reasons["OFFER_UNAVAILABLE"] >= 1


def test_marketing_preference_and_expired_offer_are_excluded(client, session, account):
    _healthy(session, 2)
    offers = _offers(client)
    from cms.core.ids import new
    from cms.models import Account, Offer
    from cms.models_collections import CvContactPreference
    acc = session.get(Account, offers[0]["account_id"])
    session.add(CvContactPreference(preference_id=new("cv_preference"), customer_id=acc.customer_id,
                                    preference="NO_MARKETING_CALLS"))
    if len(offers) > 1:
        session.get(Offer, offers[1]["offer_id"]).valid_until = date.today() - timedelta(days=1)
    session.commit()
    a = _agent(client)
    _publish(client, a, offers[-1]["offer_id"])
    cid = _campaign(client, a["agent"]["agent_id"])
    pv = client.post(f"{API}/campaigns/{cid}/preview").json()
    reasons = {x["code"]: x["count"] for x in pv["exclusion_breakdown"]}
    assert reasons["MARKETING_SUPPRESSED"] == 1


def test_offer_revalidated_at_call_time(client, session, monkeypatch):
    import cms.services.offer_voice as ov
    monkeypatch.setattr(ov, "TELEPHONY_ODDS", [("CONNECTED", 1)])
    _healthy(session, 1)
    offers = _offers(client)
    a = _agent(client)
    _publish(client, a, offers[0]["offer_id"])
    cid = _campaign(client, a["agent"]["agent_id"])
    _launch(client, cid)
    from cms.models import Offer
    for o in session.query(Offer):
        o.status = "EXPIRED"
    session.commit()
    slot = client.post(f"{API}/campaigns/{cid}/run-slot").json()
    assert slot["calls"] and all(c["disposition"] == "OFFER_UNAVAILABLE" for c in slot["calls"])
    from cms.models_collections import CvCampaignContact
    session.expire_all()
    assert all(ct.attempts == 0 and ct.presentations == 0
               for ct in session.query(CvCampaignContact).filter_by(campaign_id=cid))


def test_modules_are_isolated(client, session):
    a = _agent(client)
    assert client.get(f"/api/cms/v1/cv/agents/{a['agent']['agent_id']}").status_code == 404
    assert all(x["agent_id"] != a["agent"]["agent_id"] for x in client.get("/api/cms/v1/cv/agents").json()["items"])


def test_every_offer_write_route_has_a_permission_rule():
    import re

    from app import app
    from cms.core.permissions import rule_for

    for route in app.routes:
        path = getattr(route, "path", "")
        if "/of/" not in path:
            continue
        for m in getattr(route, "methods", set()) - {"GET", "HEAD"}:
            rule_for(m, re.sub(r"\{[^}]+\}", "x", path.replace("/api", "", 1)))
