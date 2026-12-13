"""Voice Footprint: operator-placed simulated outbound calls for Collections Voice and Offer Calls."""
from datetime import date, timedelta

from cms.tests.test_collections_voice import _launched
from cms.tests.test_offer_voice import _agent as of_agent
from cms.tests.test_offer_voice import _campaign as of_campaign
from cms.tests.test_offer_voice import _healthy, _launch as of_launch, _offers
from cms.tests.test_offer_voice import _publish as of_publish

CV = "/api/cms/v1/cv"
OF = "/api/cms/v1/of"
A = {"X-Actor": "ops.one"}


def _verify_line(call):
    c = call["contact"]
    return f"Yes, speaking. I'm {c['name']}, my registered mobile ends in {c['mobile_last4']}."


def test_collections_call_runs_the_campaign_agent_and_applies_the_outcome(client, session):
    cid = _launched(client, session, n=2)
    ov = client.get(f"{CV}/calls/overview").json()
    assert [c["campaign_id"] for c in ov["campaigns"]] == [cid]
    assert ov["campaigns"][0]["open_contacts"] == 2
    contacts = client.get(f"{CV}/calls/campaigns/{cid}/contacts").json()["items"]
    assert len(contacts) == 2 and all(c["blocked"] is None for c in contacts)

    r = client.post(f"{CV}/calls", headers=A, json={"campaign_id": cid, "contact_id": contacts[0]["contact_id"]})
    assert r.status_code == 201, r.text
    call = r.json()
    assert call["transcript"][0] == {"speaker": "CUSTOMER", "text": "Hello?"}
    assert call["transcript"][1]["speaker"] == "AGENT"
    assert call["status"] == "ACTIVE" and call["mode"] == "CV_COLLECTIONS"
    assert any(s["code"] == "WILLING_TO_PAY" for s in call["scripts"])
    url = f"{CV}/calls/{call['call_id']}"

    t1 = client.post(f"{url}/turn", json={"session_id": call["session_id"], "text": _verify_line(call)}).json()
    assert "overdue" in t1["reply"].lower()
    pay_day = (date.today() + timedelta(days=3)).strftime("%d %B %Y")
    t2 = client.post(f"{url}/turn", json={"session_id": call["session_id"],
                                          "text": f"Okay. I can pay ₹2,000 on {pay_day}."}).json()
    assert any(t["tool"] == "record_promise_to_pay" for t in t2["tools"])
    assert t2["suggest_end"] is True

    still_open = client.get(f"{CV}/calls/overview").json()["open_calls"]
    assert [x["call_id"] for x in still_open] == [call["call_id"]]       # resumable after a page reload
    assert client.get(url).json()["transcript"][-1]["speaker"] == "AGENT"
    end = client.post(f"{url}/end", headers=A, json={"session_id": call["session_id"]})
    assert end.status_code == 200, end.text
    out = end.json()
    assert out["disposition"] == "PTP_RECORDED", out
    assert out["action_status"].startswith("PTP"), out     # the campaign's STOP_AND_TRACK_PTP rule ran
    again = client.post(f"{url}/end", headers=A, json={"session_id": call["session_id"]}).json()
    assert again["repeated"] is True and again["attempt_id"] == out["attempt_id"]
    late = client.post(f"{url}/turn", json={"session_id": call["session_id"], "text": "hello"})
    assert late.status_code == 409

    from cms.models import VoiceSession
    from cms.models_collections import CvCallAttempt, CvCampaignContact
    session.expire_all()
    att = session.get(CvCallAttempt, out["attempt_id"])
    assert att.engine.startswith("operator") and att.connected and att.voice_session_id == call["session_id"]
    assert session.get(VoiceSession, call["session_id"]).session_status == "COMPLETED"
    ct = session.get(CvCampaignContact, contacts[0]["contact_id"])
    assert ct.status == "DONE" and ct.attempts == 1
    recent = client.get(f"{CV}/calls/overview").json()
    assert recent["open_calls"] == []
    assert recent["total_calls"] == 1 and recent["recent"][0]["disposition"] == "PTP_RECORDED"


def test_manual_no_answer_counts_an_attempt_and_schedules_a_retry(client, session):
    cid = _launched(client, session, n=1)
    call = client.post(f"{CV}/calls", headers=A, json={"campaign_id": cid}).json()
    url = f"{CV}/calls/{call['call_id']}"
    bad = client.post(f"{url}/end", headers=A, json={"session_id": call["session_id"], "disposition": "PTP_RECORDED"})
    assert bad.status_code == 422
    out = client.post(f"{url}/end", headers=A, json={"session_id": call["session_id"], "disposition": "NO_ANSWER"}).json()
    assert out["disposition"] == "NO_ANSWER"
    from cms.models_collections import CvCallAttempt, CvCampaignContact
    session.expire_all()
    assert session.get(CvCallAttempt, out["attempt_id"]).connected is False
    ct = session.get(CvCampaignContact, call["contact"]["contact_id"])
    assert ct.status == "PENDING" and ct.attempts == 1 and ct.next_attempt_at is not None


def test_only_launched_campaigns_and_open_contacts_can_be_called(client, session):
    cid = _launched(client, session, n=1)
    assert client.post(f"{CV}/campaigns/{cid}/state", json={"action": "STOP", "confirmed": True}).status_code == 200
    r = client.post(f"{CV}/calls", headers=A, json={"campaign_id": cid})
    assert r.status_code == 409
    assert client.get(f"{CV}/calls/overview").json()["campaigns"] == []
    # A collections campaign is not visible from Offer Calls.
    assert client.post(f"{OF}/calls", headers=A, json={"campaign_id": cid}).status_code == 404


def test_offer_call_records_confirmed_intent_without_fulfilling(client, session):
    _healthy(session, 2)
    offers = _offers(client)
    a = of_agent(client)
    of_publish(client, a, offers[0]["offer_id"])
    cid = of_campaign(client, a["agent"]["agent_id"])
    of_launch(client, cid)

    call = client.post(f"{OF}/calls", headers=A, json={"campaign_id": cid})
    assert call.status_code == 201, call.text
    call = call.json()
    assert call["mode"] == "OF_OFFERS" and call["contact"]["offer_type_label"]
    url, sid = f"{OF}/calls/{call['call_id']}", call["session_id"]
    for line in (_verify_line(call), "Yes, please tell me the details.",
                 "Okay, that sounds good. Yes, I'd like to go ahead."):
        r = client.post(f"{url}/turn", json={"session_id": sid, "text": line})
        assert r.status_code == 200, r.text
    last = client.post(f"{url}/turn", json={"session_id": sid, "text": "Yes, I confirm."}).json()
    assert any(t["tool"] == "record_offer_intent" for t in last["tools"]) and last["suggest_end"]
    out = client.post(f"{url}/end", headers=A, json={"session_id": sid}).json()
    assert out["disposition"] == "ACCEPTED"

    from cms.models import Offer
    from cms.models_collections import CvOfferIntent
    session.expire_all()
    intent = session.query(CvOfferIntent).one()
    assert intent.intent == "ACCEPTED"
    assert session.get(Offer, intent.offer_id).status not in ("ACCEPTED", "FULFILLED")   # intent only


def test_every_call_write_route_has_a_permission_rule():
    import re

    from cms.api import r_collections_voice, r_offer_voice
    from cms.core.permissions import rule_for

    seen = 0
    for mod in (r_collections_voice, r_offer_voice):
        for route in mod.router.routes:
            if "/calls" not in route.path:
                continue
            for m in route.methods - {"GET", "HEAD"}:
                rule_for(m, re.sub(r"\{[^}]+\}", "x", "/cms/v1" + route.path))
                seen += 1
    assert seen == 6


def test_voice_call_waits_for_the_live_bridge_to_open_the_conversation(client, session, monkeypatch):
    import agents.config as cfg
    monkeypatch.setattr(cfg, "has_gemini_api_key", lambda: True)
    cid = _launched(client, session, n=1)
    r = client.post(f"{CV}/calls", headers=A, json={"campaign_id": cid, "voice": True})
    assert r.status_code == 201, r.text
    call = r.json()
    assert call["voice"] is True and call["session_id"] is None and call["transcript"] == []
    assert client.get(f"{CV}/calls/{call['call_id']}").json()["session_id"] is None


def test_live_kickoff_places_outbound_calls_and_resumes_typed_ones(client, session):
    from agents.runtime import _ensure_voice_session, _live_kickoff, _relay_kickoff

    cid = _launched(client, session, n=1)
    call = client.post(f"{CV}/calls", headers=A, json={"campaign_id": cid}).json()
    assert "continues by voice" in _live_kickoff("CV_COLLECTIONS", call["session_id"], False)
    vs, _ = _ensure_voice_session(call["account_id"], session_id=None, mode="OF_OFFERS", channel="VOICE")
    assert "placing this outbound call" in _live_kickoff("OF_OFFERS", vs, False)
    # an inbound call opens through the relay: a greeting that asks for nothing
    assert "Greet the caller" in _relay_kickoff(vs) and "security" not in _relay_kickoff(vs).lower()


def test_offer_confirmation_cues_accept_specific_questions_only():
    from agents.offer_sim import _CONFIRM_CUES as cue

    assert cue.search("We can call you on 9 December at 5 pm. Would that be suitable for you?")
    assert cue.search("Does that work for you?")
    assert not cue.search("Would you like to go ahead with this offer, prefer not to, or take some time?")


def test_sessions_list_both_sources_with_outcome_and_filters(client, session):
    cid = _launched(client, session, n=3)                # the slot calls at most 2: one stays for us
    client.post(f"{CV}/campaigns/{cid}/run-slot")                         # dialler calls (scripted customer)
    call = client.post(f"{CV}/calls", headers=A, json={"campaign_id": cid}).json()
    client.post(f"{CV}/calls/{call['call_id']}/turn", json={"session_id": call["session_id"], "text": _verify_line(call)})
    client.post(f"{CV}/calls/{call['call_id']}/end", headers=A, json={"session_id": call["session_id"]})

    allr = client.get(f"{CV}/sessions").json()
    mine = client.get(f"{CV}/sessions?source=FOOTPRINT").json()
    dialler = client.get(f"{CV}/sessions?source=DIALLER").json()
    assert [r["session_id"] for r in mine["items"]] == [call["session_id"]]
    assert mine["items"][0]["source"] == "Voice Footprint · typed" and mine["items"][0]["campaign_id"] == cid
    assert allr["count"] == mine["count"] + dialler["count"]
    assert all(not r["operator"] for r in dialler["items"])
    assert allr["kpis"]["sessions"] == allr["count"] and allr["campaigns"][0]["campaign_id"] == cid
    # The shared session detail opens the same conversation.
    detail = client.get(f"/api/cms/v1/unhold/sessions/{call['session_id']}").json()
    assert detail["transcript"]
    # Offer Calls never lists collections sessions.
    assert client.get(f"{OF}/sessions").json()["count"] == 0


def test_sessions_screen_matches_voice_sessions_trends_filter_and_playback(client, session, tmp_path, monkeypatch):
    import agents.audio_recorder as rec

    monkeypatch.setattr(rec, "RECORDINGS_DIR", tmp_path)
    cid = _launched(client, session, n=1)
    call = client.post(f"{CV}/calls", headers=A, json={"campaign_id": cid}).json()
    client.post(f"{CV}/calls/{call['call_id']}/turn", json={"session_id": call["session_id"], "text": _verify_line(call)})
    client.post(f"{CV}/calls/{call['call_id']}/end", headers=A, json={"session_id": call["session_id"]})

    from cms.models_agent import AgentToolCall
    session.add(AgentToolCall(tool_call_id="atc_test_1", session_id=call["session_id"], agent_code="cv",
                              tool_name="record_promise_to_pay", status="ERROR", error_code="CONFIRMATION_REQUIRED"))
    session.commit()

    d = client.get(f"{CV}/sessions").json()
    row = d["items"][0]
    assert row["agent_name"] and row["has_audio"] is False and row["audio_url"] is None
    assert row["tool_calls"] >= 1
    series = d["trends"]["series"]
    assert len(series) == 14 and sum(x["sessions"] for x in series) == d["count"]
    assert sum(x["tool_calls"] for x in series) == row["tool_calls"]

    (tmp_path / f"{call['session_id']}.wav").write_bytes(b"RIFF")    # a recorded call can be replayed
    row = client.get(f"{CV}/sessions").json()["items"][0]
    assert row["has_audio"] and row["audio_url"].endswith(f"/sessions/{call['session_id']}/audio")

    assert client.get(f"{CV}/sessions?escalated=true").json()["count"] == 0
    detail = client.get(f"/api/cms/v1/unhold/sessions/{call['session_id']}").json()
    refused = [t for t in detail["tool_calls"] if t["tool_call_id"] == "atc_test_1"]
    assert refused and refused[0]["status"] == "ERROR" and refused[0]["error_code"] == "CONFIRMATION_REQUIRED"
