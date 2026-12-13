"""Campaign calls rung through to the customer's consumer app (Voice Footprint -> consumer app)."""
from datetime import timedelta

from cms.api.r_consumer import issue_token
from cms.tests.test_collections_voice import _launched

CV = "/api/cms/v1/cv"
APP = "/api/app/v1"
A = {"X-Actor": "ops.one"}


def _ring(client, session):
    cid = _launched(client, session, n=1)
    r = client.post(f"{CV}/calls", headers=A, json={"campaign_id": cid, "ring_app": True})
    assert r.status_code == 201, r.text
    call = r.json()
    from cms.models_collections import CvAppCall
    session.expire_all()
    app_call = session.query(CvAppCall).one()
    return call, app_call, {"X-Consumer-Token": issue_token(app_call.customer_id)}


def _outcome(session, call):
    from cms.models_collections import CvCallAttempt, CvCampaignContact
    session.expire_all()
    att = session.query(CvCallAttempt).one()
    return att, session.get(CvCampaignContact, call["contact"]["contact_id"])


def test_ringing_shows_on_the_customers_app_only(client, session):
    call, app_call, me = _ring(client, session)
    assert call["ring_app"] is True and call["app_call"]["status"] == "RINGING" and call["session_id"] is None
    inc = client.get(f"{APP}/calls/incoming", headers=me).json()["call"]
    assert inc["app_call_id"] == app_call.app_call_id and inc["status"] == "RINGING"
    assert inc["caller"] == "Unhold Bank" and inc["agent_name"] and 0 < inc["ring_seconds_left"] <= 45

    # Another customer sees nothing and cannot touch the call.
    from cms.models import Customer
    other = session.query(Customer).filter(Customer.customer_id != app_call.customer_id).first()
    them = {"X-Consumer-Token": issue_token(other.customer_id)}
    assert client.get(f"{APP}/calls/incoming", headers=them).json()["call"] is None
    assert client.post(f"{APP}/calls/{app_call.app_call_id}/answer", headers=them).status_code == 404
    # Ringing the same customer twice is refused.
    again = client.post(f"{CV}/calls", headers=A, json={"campaign_id": call["campaign"]["campaign_id"], "ring_app": True})
    assert again.status_code == 409


def test_pick_up_then_hang_up_records_the_conversation_outcome(client, session):
    call, app_call, me = _ring(client, session)
    r = client.post(f"{APP}/calls/{app_call.app_call_id}/answer", headers=me)
    assert r.status_code == 200 and r.json()["status"] == "ANSWERED"
    assert client.get(f"{CV}/calls/{call['call_id']}").json()["app_call"]["status"] == "ANSWERED"

    # The live bridge opens the conversation on the campaign task (as it does when the customer speaks).
    from agents.runtime import _ensure_voice_session
    sid, _ = _ensure_voice_session(app_call.account_id, session_id=None, mode="CV_COLLECTIONS",
                                   channel="VOICE", task_id=call["call_id"])
    op = client.get(f"{CV}/calls/{call['call_id']}").json()
    assert op["session_id"] == sid and op["app_call"]["session_id"] == sid

    out = client.post(f"{APP}/calls/{app_call.app_call_id}/hangup", headers=me).json()
    assert out["status"] == "ENDED"
    att, ct = _outcome(session, call)
    assert att.voice_session_id == sid and att.engine.startswith("operator") and ct.attempts == 1
    assert client.get(f"{APP}/calls/incoming", headers=me).json()["call"] is None
    state = client.get(f"{CV}/calls/{call['call_id']}").json()
    assert state["status"] == "ENDED" and state["app_call"]["ended_by"].startswith("consumer:")
    # Hanging up twice is harmless.
    assert client.post(f"{APP}/calls/{app_call.app_call_id}/hangup", headers=me).status_code == 200


def test_decline_is_recorded_as_rejected(client, session):
    call, app_call, me = _ring(client, session)
    out = client.post(f"{APP}/calls/{app_call.app_call_id}/decline", headers=me).json()
    assert out["status"] == "DECLINED" and out["disposition"] == "REJECTED"
    att, _ = _outcome(session, call)
    assert att.disposition == "REJECTED" and att.connected is False
    assert client.post(f"{APP}/calls/{app_call.app_call_id}/answer", headers=me).status_code == 409


def test_ringing_out_counts_as_no_answer(client, session):
    call, app_call, me = _ring(client, session)
    from cms.models_collections import CvAppCall
    row = session.get(CvAppCall, app_call.app_call_id)
    row.rang_at = row.rang_at - timedelta(seconds=60)
    session.commit()
    assert client.get(f"{APP}/calls/incoming", headers=me).json()["call"] is None
    att, ct = _outcome(session, call)
    assert att.disposition == "NO_ANSWER" and ct.status == "PENDING" and ct.next_attempt_at is not None
    state = client.get(f"{CV}/calls/{call['call_id']}").json()
    assert state["app_call"]["status"] == "MISSED" and state["result"]["disposition"] == "NO_ANSWER"


def test_operator_can_cancel_a_ringing_call(client, session):
    call, app_call, me = _ring(client, session)
    out = client.post(f"{CV}/calls/{call['call_id']}/end", headers=A, json={})
    assert out.status_code == 200, out.text
    assert out.json()["disposition"] == "NO_ANSWER"
    inc = client.get(f"{APP}/calls/{app_call.app_call_id}", headers=me).json()
    assert inc["status"] == "CANCELLED"
