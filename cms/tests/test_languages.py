"""Agents serving Punjabi, Haryanvi, Marathi, Bengali, Tamil, Kannada and Telugu
alongside English, Hindi and Hinglish."""
from __future__ import annotations

import pytest
from sqlalchemy import select

from agents import multilingual
from agents.guardrails import detect_signals, score_utterance
from cms.domain import languages
from cms.models import Customer, VoiceSession

API = "/api/cms/v1"
H = {"X-Actor": "admin"}


@pytest.mark.parametrize("text, code", [
    ("What is my outstanding balance?", None),
    ("मेरा बकाया कितना है?", "hi"),
    ("मेरी सैलरी नहीं आई", "hi"),                     # "सैलरी" is not Haryanvi "सै"
    ("राम राम जी, थारा कार्ड कोनी चाल रया", "bgc"),
    ("माझं कार्ड ब्लॉक झालं आहे", "mr"),
    ("ਮੇਰਾ ਬਕਾਇਆ ਕਿੰਨਾ ਹੈ?", "pa"),
    ("আমার বকেয়া কত?", "bn"),
    ("என் நிலுவைத் தொகை எவ்வளவு?", "ta"),
    ("ನನ್ನ ಬಾಕಿ ಎಷ್ಟು?", "kn"),
    ("నా బకాయి ఎంత?", "te"),
    ("mera balance kya hai, batao", "hinglish"),
    ("vanakkam, enakku balance sollunga", "ta"),
])
def test_detects_the_language_a_customer_writes_in(text, code):
    assert languages.detect(text) == code


def test_choose_prefers_the_message_then_the_call_then_the_customer():
    assert languages.choose("ನನ್ನ ಬಾಕಿ ಎಷ್ಟು?", current="hi", preferred="pa") == "kn"
    assert languages.choose("ok", current="ta", preferred="pa") == "ta"
    assert languages.choose("ok", preferred="Punjabi") == "pa"
    assert languages.choose("ok") == "en"
    assert languages.normalise("ta-IN") == "ta" and languages.normalise("klingon") is None


def test_every_language_has_a_speech_code_and_instructions():
    for code, lang in languages.LANGUAGES.items():
        assert lang.speech_code.endswith("-IN")
        assert lang.label in multilingual.instruction(code)
    assert languages.get("bgc").speech_code == "hi-IN"           # Haryanvi speaks via Hindi
    assert "Haryanvi" in multilingual.instruction("bgc")


@pytest.mark.parametrize("text, signal", [
    ("என் அப்பா இறந்துவிட்டார்", "BEREAVEMENT"),
    ("ਮੇਰੇ ਪਿਤਾ ਜੀ ਗੁਜ਼ਰ ਗਏ", "BEREAVEMENT"),
    ("ਮੇਰੀ ਨੌਕਰੀ ਚਲੀ ਗਈ", "HARDSHIP"),
])
def test_care_signals_are_caught_in_indian_languages(text, signal):
    assert [s.signal_type for s in detect_signals(text)] == [signal]


def test_loan_questions_are_not_care_signals_and_score_normally():
    text = "ನನ್ನ ಸಾಲದ ಬಾಕಿ ಎಷ್ಟು ಇದೆ?"
    assert detect_signals(text) == []
    assert score_utterance(text).pct == 100
    assert not score_utterance("என் நிலுவைத் தொகை எவ்வளவு?").low


def test_care_replies_are_in_the_callers_language():
    english = {"BEREAVEMENT": "I am so sorry."}
    ta = multilingual.care_reply("BEREAVEMENT", "ta", english)
    assert any("஀" <= ch <= "௿" for ch in ta)
    assert multilingual.care_reply("BEREAVEMENT", "bgc", english) == \
        multilingual.care_reply("BEREAVEMENT", "hi", english)
    assert multilingual.care_reply("BEREAVEMENT", "en", english) == "I am so sorry."


def test_preferred_language_is_saved_for_the_whole_relationship(client, account, session):
    session.commit()
    acc = account["account"]
    r = client.get(f"{API}/accounts/{acc.account_id}/language", headers=H)
    assert r.status_code == 200 and r.json()["is_default"] is True
    r = client.put(f"{API}/accounts/{acc.account_id}/language", headers=H, json={"language": "Tamil"})
    assert r.status_code == 200, r.text
    assert r.json()["language"] == "ta" and r.json()["is_default"] is False
    session.expire_all()
    rel = session.get(Customer, acc.customer_id).relationship_id
    held = session.scalars(select(Customer).where(Customer.relationship_id == rel)).all()
    assert held and all(c.customer_preferred_language == "ta" for c in held)
    bad = client.put(f"{API}/accounts/{acc.account_id}/language", headers=H, json={"language": "xx"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "UNSUPPORTED_LANGUAGE"
    assert len(client.get(f"{API}/languages", headers=H).json()["items"]) == len(languages.LANGUAGES)


def test_tamil_bereavement_gets_a_tamil_reply_and_the_session_remembers(
        client, voice_world, scripted_engine, session):
    """The harness runs the guardrails before its coordinator: the scripted care reply is
    spoken in the caller's language (Tamil has no locale pack, so it is the guardrails' own),
    no model runs, and the session remembers the language."""
    acc = voice_world.acc
    r = client.post(f"{API}/unhold/chat", headers=H, json={
        "account_id": acc, "message": "என் அப்பா இறந்துவிட்டார், அவருடைய கார்டு பற்றி உதவி வேண்டும்"})
    assert r.status_code == 200, r.text
    turn = r.json()
    assert turn["language"] == "ta" and turn["engine"] == "care_handoff"
    assert turn["state"] == "ESCALATED" and turn["confidence"]["escalated"] is True
    assert any("஀" <= ch <= "௿" for ch in turn["reply"])
    assert scripted_engine.calls == []
    session.expire_all()
    assert session.get(VoiceSession, turn["session_id"]).language == "ta"


def test_chat_follows_the_saved_preference_and_rejects_unknown_languages(
        client, voice_world, scripted_engine):
    """A care reply is spoken in the language the guardrails chose: the one asked for, else the
    language the caller wrote in, else the call's, else the customer's saved preference."""
    acc = voice_world.acc
    father = "my father passed away"
    client.put(f"{API}/accounts/{acc}/language", headers=H, json={"language": "pa"})
    r = client.post(f"{API}/unhold/chat", headers=H, json={"account_id": acc, "message": father})
    assert r.status_code == 200 and r.json()["language"] == "pa"
    assert any("਀" <= ch <= "੿" for ch in r.json()["reply"])          # Gurmukhi
    forced = client.post(f"{API}/unhold/chat", headers=H,
                         json={"account_id": acc, "message": father, "language": "te"})
    assert forced.json()["language"] == "te"
    assert any("\u0c00" <= ch <= "\u0c7f" for ch in forced.json()["reply"])    # Telugu
    bad = client.post(f"{API}/unhold/chat", headers=H,
                      json={"account_id": acc, "message": "ok", "language": "xx"})
    assert bad.status_code == 422
    assert scripted_engine.calls == []


def test_a_care_reply_in_a_language_the_harness_has_a_pack_for_uses_its_mode(
        client, voice_world, scripted_engine, session):
    """Hindi is one of the harness's modes: the turn and the session say hi-IN, not hi."""
    r = client.post(f"{API}/unhold/chat", headers=H, json={
        "account_id": voice_world.acc, "message": "मेरे पापा का निधन हो गया"})
    turn = r.json()
    assert turn["engine"] == "care_handoff" and turn["language"] == "hi-IN"
    session.expire_all()
    assert session.get(VoiceSession, turn["session_id"]).language == "hi-IN"


def test_live_speech_config_leaves_the_language_free_to_switch_mid_call():
    """The live voice is not pinned to a locale, so it can follow the caller into
    another language; the opening language reaches the model through the prompt."""
    from agents import multilingual
    from agents.config import ADK_LIVE_VOICE_NAME, build_live_speech_config

    config = build_live_speech_config("ta-IN", voice_name="Puck")
    assert config.language_code is None
    assert config.voice_config.prebuilt_voice_config.voice_name == "Puck"
    default = build_live_speech_config()
    assert default.voice_config.prebuilt_voice_config.voice_name == ADK_LIVE_VOICE_NAME

    prompt = multilingual.instruction("ta")
    assert "Opening language" in prompt and "Tamil" in prompt
    assert "switch" in prompt.lower()


def test_preferred_language_learns_from_majority_of_sessions(session, account):
    """If no preferred language exists, sessions start in English; after sessions complete,
    customer_preferred_language updates automatically to the majority across sessions."""
    from datetime import datetime, timedelta, timezone
    from cms.core.ids import new
    from cms.models import VoiceAgent, VoiceSession, VoiceTurn
    from cms.services.preferences import PreferenceService, detect_session_language
    from agents.gateway import DEFAULT_GATEWAY

    acc = account["account"]
    cust = account["customer"]
    cust.customer_preferred_language = None
    agt = VoiceAgent(
        voice_agent_id=new("voice_agent"),
        agent_code="adk.lang_test",
        agent_name="Lang Test Agent",
        persona="Test agent",
        agent_status="ACTIVE",
    )
    session.add(agt)
    session.commit()

    # 1. No preferred language -> starts in English ("en")
    assert PreferenceService(session).language(acc.account_id)["language"] == "en"
    assert PreferenceService(session).language(acc.account_id)["is_default"] is True

    # 2. Simulate 2 Hindi sessions and 1 English session
    now = datetime.now(timezone.utc)
    for idx, (lang_text, expected_lang) in enumerate([
        ("मेरा कुल बकाया कितना है?", "hi"),
        ("What is my total outstanding balance?", "en"),
        ("मेरा पिछला बिल कितने का था?", "hi"),
    ]):
        vs = VoiceSession(
            voice_session_id=new("voice_session"),
            agent_id=agt.voice_agent_id,
            customer_id=cust.customer_id,
            account_id=acc.account_id,
            started_at=now + timedelta(minutes=idx),
            session_status="COMPLETED",
        )
        session.add(vs)
        t = VoiceTurn(
            turn_id=new("voice_turn"),
            session_id=vs.voice_session_id,
            sequence_no=1,
            speaker="CUSTOMER",
            text=lang_text,
            spoken_at=now + timedelta(minutes=idx),
        )
        session.add(t)
        session.flush()
        vs.language = detect_session_language([t])
        assert vs.language == expected_lang
        PreferenceService(session).update_from_session_majority(cust.customer_id)

    session.commit()

    # 3. Majority is Hindi (2 hi vs 1 en) -> customer_preferred_language is now "hi"
    pref = PreferenceService(session).language(acc.account_id)
    assert pref["language"] == "hi"
    assert pref["is_default"] is False

    # 4. Next new session automatically starts in Hindi ("hi")
    next_vs = VoiceSession(
        voice_session_id=new("voice_session"),
        agent_id=agt.voice_agent_id,
        customer_id=cust.customer_id,
        account_id=acc.account_id,
        started_at=now + timedelta(minutes=10),
        session_status="ACTIVE",
    )
    session.add(next_vs)
    session.commit()
    started_lang = DEFAULT_GATEWAY.session_language(acc.account_id, next_vs.voice_session_id, None, None)
    assert started_lang == "hi"


def test_a_chosen_language_is_not_overridden_by_call_history(session, account):
    from datetime import datetime, timezone

    from cms.core.ids import new
    from cms.models import VoiceAgent, VoiceSession
    from cms.services.preferences import PreferenceService

    acc, cust = account["account"], account["customer"]
    agt = VoiceAgent(voice_agent_id=new("voice_agent"), agent_code="adk.lang_pin",
                     agent_name="Pin", persona="Test", agent_status="ACTIVE")
    session.add(agt)
    session.flush()
    for _ in range(3):
        session.add(VoiceSession(voice_session_id=new("voice_session"), agent_id=agt.voice_agent_id,
                                 customer_id=cust.customer_id, account_id=acc.account_id,
                                 started_at=datetime.now(timezone.utc), session_status="COMPLETED",
                                 language="en"))
    svc = PreferenceService(session)
    svc.set_language(acc.account_id, "ta", actor="agent")
    assert svc.update_from_session_majority(cust.customer_id) == "ta"
    assert svc.language(acc.account_id)["language"] == "ta"


@pytest.mark.parametrize("text", [
    "Convert my last purchase to EMI. What EMI options do I have?",
    "naan khatai shop charged me twice, naan",
])
def test_english_with_repeated_marker_words_stays_english(text):
    assert languages.detect(text) is None


@pytest.mark.parametrize("text, bereaved", [
    ("मेरे खाते में पैसे नहीं रहे", False),          # no money left
    ("account mein paise nahi rahe, EMI kaise bharun", False),
    ("due date guzar gayi, late fee lagegi?", False),  # the date has passed
    ("mere saare EMI poore ho gaye", False),          # EMIs are complete
    ("dono cards expire ho gaye", False),
    ("ਮੇਰੇ ਖਾਤੇ ਵਿੱਚ ਪੈਸੇ ਨਹੀਂ ਰਹੇ", False),
    ("मेरे पापा नहीं रहे", True),
    ("papa ab nahi rahe", True),
    ("मेरे पति पिछले महीने गुज़र गए", True),
    ("ਮੇਰੇ ਪਿਤਾ ਜੀ ਗੁਜ਼ਰ ਗਏ", True),
    ("म्हारे बापू ना रहे", True),
])
def test_passed_or_no_more_means_a_death_only_after_a_family_member(text, bereaved):
    found = [s.signal_type for s in detect_signals(text)]
    assert (found == ["BEREAVEMENT"]) is bereaved, found
