"""Tests for Gemini Live API persistence (VoiceSession, VoiceTurn, VoiceAction,
created ServiceRequest issues) and Twilio Media Streams telephony connector."""
from __future__ import annotations

import struct

from agents.telephony import (
    normalize_phone_last10,
    pcm16_24k_to_ulaw_8k,
    resolve_account_by_phone,
    ulaw_8k_to_pcm16_16k,
)


def _script_a_balance_answer(engine, world):
    """Two scripted turns: the question (the harness asks the caller to verify) and then the
    caller's verification, after which the query specialist answers from Core CMS."""
    from cms.tests.harness_support import coord, done, spec, tool, verify_details

    engine.add(coord(intents=["OUTSTANDING_BALANCE"]))
    engine.add(coord(verification=verify_details()),
               spec("query_specialist",
                    tool("answer_customer_query",
                         {"account_id": world.acc, "query_code": "OUTSTANDING_BALANCE"}),
                    done("DONE", "Your total outstanding is shown on your statement.")))


def test_ulaw_pcm_audio_transcoding_roundtrip():
    # Generate 24 kHz sine-like PCM16 signal (300 samples -> 100 8kHz mu-law bytes)
    samples_24k = [int(8000 * ((i % 24) / 12.0 - 1.0)) for i in range(300)]
    pcm_24k = struct.pack(f"<{len(samples_24k)}h", *samples_24k)

    ulaw_8k = pcm16_24k_to_ulaw_8k(pcm_24k)
    assert len(ulaw_8k) == 100

    pcm_16k = ulaw_8k_to_pcm16_16k(ulaw_8k)
    # 100 samples at 8kHz upsampled 2x -> 200 samples (400 bytes) at 16kHz
    assert len(pcm_16k) == 400
    decoded = struct.unpack("<200h", pcm_16k)
    assert max(abs(x) for x in decoded) > 2000


def test_phone_normalization_and_account_lookup(session, account):
    acc = account["account"]
    cust = account["customer"]
    assert normalize_phone_last10("+91-99999 99999") == "9999999999"
    assert normalize_phone_last10("09999999999") == "9999999999"

    hit = resolve_account_by_phone(session, f"+91{cust.customer_mobile_number}")
    assert hit is not None
    assert hit["account_id"] == acc.account_id
    assert hit["customer_id"] == cust.customer_id
    assert resolve_account_by_phone(session, "+911234567890") is None


def test_twilio_inbound_webhook_and_config(client, session, account):
    acc = account["account"]
    cust = account["customer"]
    session.commit()

    # 1. Config endpoint returns webhook URLs without leaking secrets
    cfg = client.get("/api/cms/v1/telephony/config")
    assert cfg.status_code == 200
    body = cfg.json()
    assert body["provider"] == "twilio_media_streams"
    assert "/api/cms/v1/telephony/twilio/inbound" in body["webhooks"]["inbound_voice_url"]
    assert "/api/cms/v1/telephony/twilio/stream" in body["webhooks"]["media_stream_wss"]

    # 2. Known caller -> TwiML <Connect><Stream> carrying resolved account_id
    r_known = client.post(
        "/api/cms/v1/telephony/twilio/inbound",
        data={"From": f"+91{cust.customer_mobile_number}", "CallSid": "CA1234567890"},
    )
    assert r_known.status_code == 200
    assert "application/xml" in r_known.headers["content-type"]
    assert "<Connect><Stream" in r_known.text
    assert acc.account_id in r_known.text
    assert "CA1234567890" in r_known.text

    # 3. Unknown caller -> polite Hangup TwiML
    r_unknown = client.post(
        "/api/cms/v1/telephony/twilio/inbound",
        data={"From": "+911111111111", "CallSid": "CA0000000000"},
    )
    assert r_unknown.status_code == 200
    assert "<Hangup/>" in r_unknown.text


def test_twilio_media_stream_ws_and_session_issues_persistence(client, voice_world, scripted_engine):
    """An inbound phone call runs on the voice harness (text events until the voice layer
    returns): the caller is asked to verify, the query is answered and logged, and the call is
    on the TELEPHONY channel."""
    from cms.tests.harness_support import DOB, MOBILE_LAST4

    acc = type("Acc", (), {"account_id": voice_world.acc})
    _script_a_balance_answer(scripted_engine, voice_world)

    session_id = None
    with client.websocket_connect("/api/cms/v1/telephony/twilio/stream") as ws:
        ws.send_json({"event": "connected", "protocol": "Call", "version": "1.0.0"})
        ws.send_json({
            "event": "start",
            "streamSid": "MZ_TEST_STREAM_01",
            "start": {
                "streamSid": "MZ_TEST_STREAM_01",
                "customParameters": {
                    "account_id": acc.account_id,
                    "mode": "INBOUND",
                    "caller_phone": "+919999999999",
                },
            },
        })
        ws.send_json({"event": "text", "text": "What is my current balance?"})
        asked = ws.receive_json()
        assert asked["event"] == "transcript" and "date of birth" in asked["text"]
        ws.send_json({"event": "text", "text": f"{DOB} {MOBILE_LAST4}"})
        resp = ws.receive_json()
        assert resp["event"] == "transcript" and resp["session_id"] == asked["session_id"]
        session_id = resp["session_id"]
        assert session_id
        ws.send_json({"event": "stop"})

    # Verify full conversation persistence: session + transcript + actions + issues
    detail = client.get(f"/api/cms/v1/unhold/sessions/{session_id}")
    assert detail.status_code == 200
    d = detail.json()
    assert d["session"]["channel"] == "TELEPHONY"
    assert d["session"]["status"] == "COMPLETED"
    assert d["agent"]["name"] and len(d["transcript"]) >= 4
    assert len(d["actions"]) >= 1
    assert d["issue_counts"]["total"] >= 1
    assert d["issue_counts"]["queries"] >= 1
    assert len(d["issues"]) >= 1

    # Dedicated issues endpoint
    issues_resp = client.get(f"/api/cms/v1/unhold/sessions/{session_id}/issues")
    assert issues_resp.status_code == 200
    ij = issues_resp.json()
    assert ij["count"] >= 1
    assert len(ij["queries"]) >= 1


def test_inr_humanization_prevents_paise_as_lakhs(session, account, outbound_agent):
    """Tool outputs must replace raw *_paise integers with formatted INR strings."""
    from agents.tools import _format_inr, _humanize_inr_payload, answer_customer_query

    assert _format_inr(3407648) == "INR 34,076.48"
    assert _format_inr(10000000) == "INR 1,00,000"
    assert _format_inr(500000) == "INR 5,000"
    assert _format_inr(-250050) == "-INR 2,500.50"

    sample = _humanize_inr_payload({
        "total_outstanding_paise": 3407648,
        "nested": [{"minimum_amount_due_paise": 500000}],
    })
    assert "total_outstanding_paise" not in sample
    assert sample["total_outstanding_inr"] == "INR 34,076.48"
    assert sample["nested"][0]["minimum_amount_due_inr"] == "INR 5,000"

    session.commit()
    res = answer_customer_query(account["account"].account_id, "OUTSTANDING_BALANCE")
    assert res["ok"] is True
    assert "total_outstanding_paise" not in res["result"]
    assert res["result"]["total_outstanding_inr"].startswith("INR ")


def test_kba_randomized_security_verification_and_fallback(session, account, outbound_agent):
    """Live voice KBA (outbound live calls) blocks account tools until caller answers a
    randomized security question (with automatic fallback to another question on miss)."""
    from agents.tools import (
        CURRENT_ACCOUNT_ID,
        CURRENT_CALLER_VERIFIED,
        CURRENT_LIVE_KBA_REQUIRED,
        CURRENT_VOICE_SESSION_ID,
        _clear_kba_state,
        answer_customer_query,
        get_caller_security_question,
        verify_caller_security_answer,
    )
    from cms.core.ids import new
    from cms.models import CustomerAddress

    acc = account["account"]
    cust = account["customer"]
    cust.customer_father_name = "Rajesh Mehta"
    cust.customer_mother_name = "Sunita Mehta"
    session.add(CustomerAddress(
        customer_address_id=new("addr"),
        customer_id=cust.customer_id,
        customer_address_type="PERMANENT",
        customer_address_line1="12 MG Road",
        customer_address_city="Bengaluru",
        customer_address_state="Karnataka",
        customer_address_pincode="560038",
    ))
    session.add(CustomerAddress(
        customer_address_id=new("addr"),
        customer_id=cust.customer_id,
        customer_address_type="CURRENT",
        customer_address_line1="88 Cyber City",
        customer_address_city="Gurugram",
        customer_address_state="Haryana",
        customer_address_pincode="122002",
    ))
    session.commit()

    acc_id = acc.account_id
    truth = {
        "father_name": "Rajesh Mehta",
        "mother_name": "Sunita Mehta",
        "permanent_pincode": "560038",
        "delivery_pincode": "122002",
    }

    sid = "vsn_test_kba_001"
    t1 = CURRENT_VOICE_SESSION_ID.set(sid)
    t2 = CURRENT_ACCOUNT_ID.set(acc_id)
    t3 = CURRENT_CALLER_VERIFIED.set(False)
    t4 = CURRENT_LIVE_KBA_REQUIRED.set(True)
    try:
        # 1. Account query blocked before KBA verification
        blocked = answer_customer_query(acc_id, "OUTSTANDING_BALANCE")
        assert blocked["ok"] is False
        assert blocked["error"] == "CALLER_NOT_VERIFIED"

        # 2. Fetch first randomized security question
        q1 = get_caller_security_question(acc_id)
        assert q1["ok"] is True
        assert q1["verified"] is False
        assert q1["question_key"] in truth
        assert q1["remaining_fallback_questions"] == 3

        # 3. Wrong answer triggers fallback to a different question
        miss = verify_caller_security_answer(acc_id, q1["question_key"], "I do not remember")
        assert miss["ok"] is False
        assert miss["verified"] is False
        assert miss["locked"] is False
        assert miss["next_question_key"] != q1["question_key"]
        assert miss["next_question_key"] in truth

        # 4. Correct answer on fallback question verifies caller & unlocks tools
        hit = verify_caller_security_answer(acc_id, miss["next_question_key"], truth[miss["next_question_key"]])
        assert hit["ok"] is True
        assert hit["verified"] is True

        # 5. Account query now succeeds
        allowed = answer_customer_query(acc_id, "OUTSTANDING_BALANCE")
        assert allowed["ok"] is True
        assert allowed["answered"] is True
    finally:
        _clear_kba_state(sid)
        CURRENT_VOICE_SESSION_ID.reset(t1)
        CURRENT_ACCOUNT_ID.reset(t2)
        CURRENT_CALLER_VERIFIED.reset(t3)
        CURRENT_LIVE_KBA_REQUIRED.reset(t4)


def test_live_ws_by_mobile_number_without_account_selection(client, voice_world, session, account):
    """Connecting to /unhold/live?caller_phone=... resolves the customer by mobile
    number and starts the session with KBA verification required (outbound agents). An inbound
    live call is the Gemini Live relay over the voice harness: it starts, with no KBA of its own
    (the harness decides what the caller is asked); a mode nobody knows is refused."""
    import pytest
    from starlette.websockets import WebSocketDisconnect

    acc = account["account"]
    cust = account["customer"]
    session.commit()

    # Unregistered number returns structured error
    with client.websocket_connect("/api/cms/v1/unhold/live?caller_phone=9999900000&actor=ops.one") as ws:
        err = ws.receive_json()
        assert err["type"] == "error"
        assert err["code"] == "PHONE_NOT_REGISTERED"

    # Registered number connects directly without account_id and requires KBA
    with client.websocket_connect(
        f"/api/cms/v1/unhold/live?caller_phone={cust.customer_mobile_number}&actor=ops.one"
        "&mode=PRE_DUE_REMINDER"
    ) as ws:
        sess = ws.receive_json()
        assert sess["type"] == "session"
        assert sess["account_id"] == acc.account_id
        assert sess["caller_name"] == cust.customer_full_name
        assert sess["kba_required"] is True
        ws.send_json({"type": "close"})

    # an inbound live call starts on the relay, bound to the number's account, with no KBA
    with client.websocket_connect(
        f"/api/cms/v1/unhold/live?caller_phone={cust.customer_mobile_number}&actor=ops.one"
    ) as ws:
        sess = ws.receive_json()
        assert sess["type"] == "session" and sess["mode"] == "INBOUND"
        assert sess["account_id"] == acc.account_id and sess["kba_required"] is False
        assert sess["caller_name"] == cust.customer_full_name
        ws.send_json({"type": "close"})

    # a mode nobody knows is refused
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(
            f"/api/cms/v1/unhold/live?caller_phone={cust.customer_mobile_number}&actor=ops.one"
            "&mode=NO_SUCH_AGENT"
        ):
            pass
    assert exc.value.code == 4409


def test_session_detail_mood_csat_action_confidence_and_human_eval(client, voice_world,
                                                                    scripted_engine):
    """Session detail returns mood, agent CSAT, per-action confidence, issues, transcript,
    and supports human QA evaluation + model learning eval export."""
    from cms.tests.harness_support import DOB, MOBILE_LAST4

    _script_a_balance_answer(scripted_engine, voice_world)
    first = client.post(
        "/api/cms/v1/unhold/chat",
        json={"account_id": voice_world.acc,
              "message": "What is my total outstanding balance? Thank you!"})
    assert first.status_code == 200
    sid = first.json()["session_id"]
    chat = client.post("/api/cms/v1/unhold/chat", json={
        "account_id": voice_world.acc, "session_id": sid, "message": f"{DOB} {MOBILE_LAST4}"})
    assert chat.status_code == 200 and chat.json()["state"] == "LISTENING"

    # 1. Fetch session detail -> mood, agent CSAT, action confidence, issues, transcript
    det = client.get(f"/api/cms/v1/unhold/sessions/{sid}")
    assert det.status_code == 200
    body = det.json()
    s = body["session"]
    assert s["overall_mood"] in ("POSITIVE", "CALM", "NEUTRAL", "CONCERNED", "FRUSTRATED", "DISTRESSED")
    assert 1 <= s["agent_csat_score"] <= 5
    assert s["agent_csat_rationale"]
    assert len(body["transcript"]) >= 2
    assert len(body["actions"]) >= 1
    assert all(a["confidence_pct"] is not None for a in body["actions"])
    assert body["issue_counts"]["queries"] >= 1

    # 2. Submit human QA evaluator rating
    ev = client.post(
        f"/api/cms/v1/unhold/sessions/{sid}/evaluate",
        json={"rating": 5, "verdict": "PASS", "notes": "Clear Indian English, accurate INR balance, query SR logged."},
    )
    assert ev.status_code == 200
    ev_s = ev.json()["session"]
    assert ev_s["human_eval_rating"] == 5
    assert ev_s["human_eval_verdict"] == "PASS"
    assert "Clear Indian English" in ev_s["human_eval_notes"]
    assert ev_s["human_evaluated_by"]
    assert ev_s["human_evaluated_at"]

    # 3. Export eval dataset for model learning
    exp = client.get("/api/cms/v1/unhold/evals/export")
    assert exp.status_code == 200
    items = exp.json()["items"]
    assert any(x["session_id"] == sid and x["human_eval_rating"] == 5 for x in items)


def test_nstp_resolution_outbound_followup_policy_toggle(client, session, account):
    """When an issue's active SUPPORT policy enables `nstp_resolution_outbound_followup`,
    resolving (approving or rejecting) an NSTP Service Request automatically queues an
    NSTP_RESOLUTION_FOLLOWUP outbound campaign task."""
    from datetime import date
    from sqlalchemy import select
    from cms.core.ids import new
    from cms.models import OutboundCampaignTask, Policy
    from cms.services.service_requests import ServiceRequestService
    from agents.instructions import build_outbound_task_brief

    acc = account["account"]
    sr_svc = ServiceRequestService(session)

    # 1. Without policy toggle -> rejecting an NSTP request does NOT queue a follow-up task
    sr1 = sr_svc.create(
        account_id=acc.account_id,
        catalogue_code="CARD_REPLACEMENT",
        parameters={"card_id": account["card"].card_id, "reason": "Damaged card"},
        actor="crm.agent",
    )
    session.commit()
    r1 = client.patch(
        f"/api/crm/v1/service-requests/{sr1.service_request_id}",
        json={"status": "REJECTED", "resolution": "Card is already blocked"},
        headers={"X-Actor": "ops.approver"},
    )
    assert r1.status_code == 200
    assert session.scalar(
        select(OutboundCampaignTask).where(OutboundCampaignTask.reference_id == sr1.service_request_id)
    ) is None

    # 2. Enable `nstp_resolution_outbound_followup` on an active SUPPORT policy for CARD_REPLACEMENT
    pol = Policy(
        policy_id=new("policy"),
        program_id=acc.program_id,
        policy_category="SUPPORT",
        policy_code="SUP_CARD_REPL_FOLLOWUP",
        policy_name="Card Replacement NSTP Follow-Up",
        policy_version=1,
        policy_status="ACTIVE",
        effective_from=date.today(),
        rules={
            "applies_to_category": "SUPPORT",
            "catalogue_code": "CARD_REPLACEMENT",
            "agent_instructions": "Disclose card replacement fee upfront before logging.",
            "nstp_resolution_outbound_followup": True,
            "nstp_followup_message_hint": "Inform customer warmly about their card replacement decision.",
        },
    )
    session.add(pol)
    sr2 = sr_svc.create(
        account_id=acc.account_id,
        catalogue_code="CARD_REPLACEMENT",
        parameters={"card_id": account["card"].card_id, "reason": "Chip worn out"},
        actor="crm.agent",
    )
    session.commit()

    # 3. Resolve (approve) NSTP request -> automatically queues NSTP_RESOLUTION_FOLLOWUP campaign task
    r2 = client.patch(
        f"/api/crm/v1/service-requests/{sr2.service_request_id}",
        json={"status": "RESOLVED", "resolution": "Replacement card dispatched"},
        headers={"X-Actor": "ops.approver"},
    )
    assert r2.status_code == 200
    task = session.scalar(
        select(OutboundCampaignTask).where(
            OutboundCampaignTask.campaign_type == "NSTP_RESOLUTION_FOLLOWUP",
            OutboundCampaignTask.reference_id == sr2.service_request_id,
        )
    )
    assert task is not None
    assert task.status == "QUEUED"
    assert task.policy_code == "SUP_CARD_REPL_FOLLOWUP"
    brief = build_outbound_task_brief(task.task_id)
    assert "APPROVED" in brief
    assert "Replacement card dispatched" in brief
