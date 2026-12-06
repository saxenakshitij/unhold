"""Locale packs: completeness, fallback, number rendering, and adding a language with no code."""
from __future__ import annotations

import re
import shutil
from datetime import date
from pathlib import Path

import pytest
import yaml

from agents.harness import locale

CODE_DIR = Path(__file__).resolve().parents[2] / "agents" / "harness"


@pytest.fixture()
def packs(tmp_path, monkeypatch):
    """A writable copy of the packs the registry reads from."""
    copy = tmp_path / "locales"
    shutil.copytree(locale.LOCALES_DIR, copy)
    monkeypatch.setattr(locale, "LOCALES_DIR", copy)
    locale.reload()
    yield copy
    monkeypatch.undo()
    locale.reload()


def test_every_shipped_locale_is_complete():
    assert set(locale.ids()) == {"en-IN", "hi-IN", "hinglish"}
    assert locale.all_problems() == {}


def test_every_phrase_the_harness_says_exists_in_every_locale():
    keys = set()
    for path in CODE_DIR.glob("*.py"):
        keys |= set(re.findall(r'say\(\s*"([A-Z_]+)"', path.read_text()))
        keys |= set(re.findall(r'"([A-Z_]+)"\s+if\b', path.read_text()))   # say("A" if x else "B")
    keys = {k for k in keys if k.isupper()} & set(locale.get("en-IN").table("phrases")) | {
        k for k in keys if k in ("GOODBYE", "HOW_CAN_I_HELP", "CLARIFY")}
    assert keys, "no phrase keys found"
    for loc in locale.ids():
        missing = [k for k in keys if k not in locale.get(loc).table("phrases")]
        assert not missing, (loc, missing)


def test_every_request_has_a_spoken_name_in_every_locale():
    for loc in locale.ids():
        names = locale.get(loc).table("request_names")
        assert set(locale.required_request_codes()) <= set(names), loc
        assert all(v.strip() for v in names.values())


def test_a_gap_a_wrong_placeholder_or_a_missing_name_is_reported(packs):
    hinglish = packs / "hinglish"
    phrases = yaml.safe_load((hinglish / "phrases.yaml").read_text(encoding="utf-8"))
    del phrases["APOLOGY"]
    phrases["DONE_ACTION"] = "Ho gaya {action}."                 # lost {ref}
    (hinglish / "phrases.yaml").write_text(yaml.safe_dump(phrases, allow_unicode=True), encoding="utf-8")
    names = yaml.safe_load((hinglish / "request_names.yaml").read_text(encoding="utf-8"))
    del names["CARD_BLOCK"]
    (hinglish / "request_names.yaml").write_text(yaml.safe_dump(names, allow_unicode=True), encoding="utf-8")
    locale.reload()
    found = locale.problems("hinglish")
    assert "phrases.APOLOGY is missing" in found
    assert any(p.startswith("phrases.DONE_ACTION uses placeholders") for p in found)
    assert "request_names.CARD_BLOCK is missing" in found


def test_a_gap_falls_back_to_english_and_is_logged_once(packs, caplog):
    path = packs / "hi-IN" / "phrases.yaml"
    phrases = yaml.safe_load(path.read_text(encoding="utf-8"))
    del phrases["GOODBYE"]
    path.write_text(yaml.safe_dump(phrases, allow_unicode=True), encoding="utf-8")
    locale.reload()
    with caplog.at_level("WARNING"):
        first = locale.text("GOODBYE", "hi-IN")
        second = locale.text("GOODBYE", "hi-IN")
    assert first == second == locale.text("GOODBYE", "en-IN")
    assert sum("hi-IN has no phrases.GOODBYE" in r.message for r in caplog.records) == 1


def test_a_new_language_is_a_folder_not_a_code_change(packs):
    ta = packs / "ta-IN"
    shutil.copytree(packs / "hi-IN", ta)
    meta = yaml.safe_load((ta / "locale.yaml").read_text(encoding="utf-8"))
    meta.update(id="ta-IN", name="Tamil", script="Taml", aliases=["ta"])
    meta["speech"] = {"stt": "ta-IN", "tts": "ta-IN"}
    (ta / "locale.yaml").write_text(yaml.safe_dump(meta, allow_unicode=True), encoding="utf-8")
    locale.reload()
    assert "ta-IN" in locale.ids() and locale.problems("ta-IN") == []
    assert locale.normalise("ta") == "ta-IN"
    from agents.harness.contracts import CoordinatorOut
    assert CoordinatorOut(language="ta-IN").language == "ta-IN"       # the contract follows the registry


def test_unknown_languages_become_english_and_aliases_resolve():
    assert locale.normalise("ta") == "en-IN" and locale.normalise(None) == "en-IN"
    assert locale.normalise("hi") == "hi-IN" and locale.normalise("en-US") == "en-IN"
    assert locale.normalise("HINGLISH") == "hinglish"


def test_the_pack_hash_changes_when_any_text_changes(packs):
    before = locale.pack_hash("hi-IN")
    path = packs / "hi-IN" / "glossary.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "extra: नया\n", encoding="utf-8")
    locale.reload()
    assert locale.pack_hash("hi-IN") != before
    assert locale.pack_hash("hinglish") == locale.get("hinglish").hash


@pytest.mark.parametrize("value,expected", [
    (0, "0"), (999, "999"), (1000, "1,000"), (123456, "1,23,456"), (12345678, "1,23,45,678"),
    (-100000, "-1,00,000")])
def test_indian_grouping(value, expected):
    assert locale.indian_group(value) == expected


def test_amounts_are_spoken_with_the_locale_words():
    assert locale.amount(452000, "en-IN") == "4,520 rupees"
    assert locale.amount(452050, "en-IN") == "4,520 rupees and 50 paise"
    assert locale.amount(100, "en-IN") == "1 rupee"
    assert locale.amount(10000000, "hi-IN") == "1,00,000 रुपये"
    assert locale.amount(150, "hinglish") == "1 rupaya aur 50 paise"
    assert locale.amount(5, "en-IN") == "0 rupees and 5 paise"


def test_dates_cards_references_and_percentages():
    today = date(2026, 12, 5)
    assert locale.spoken_date(date(2026, 12, 9), "en-IN", today) == "9 December"
    assert locale.spoken_date(date(2027, 1, 9), "en-IN", today) == "9 January 2027"
    assert locale.spoken_date(date(2026, 12, 9), "hi-IN", today) == "9 December"   # English month names, as numbers are (PD-19)
    assert locale.spoken_date(date(2026, 3, 1), "hinglish", today) == "1 March"
    assert locale.digits("4242") == "4 2 4 2"
    assert locale.reference(10000000000001) == "1 0 0 0, 0 0 0 0, 0 0 0 0, 0 1"
    assert locale.percent("12.50") == "12.5 percent" and locale.percent(18, "hi-IN") == "18 प्रतिशत"


def test_outcome_sentences_use_the_callers_language_names_and_dates():
    from datetime import datetime, timezone

    from agents.harness.orchestrator import _outcome_sentence

    facts = {"number": 10000000000007, "code": "CARD_BLOCK", "action": "Card block",
             "status": "PENDING_APPROVAL", "due": datetime(2099, 3, 4, tzinfo=timezone.utc)}
    hi = _outcome_sentence(facts, "hi-IN")
    assert "कार्ड ब्लॉक" in hi and "March" in hi and "1 0 0 0" in hi
    en = _outcome_sentence(facts, "en-IN")
    assert "Card block" in en and "4 March 2099" in en
    done = _outcome_sentence({**facts, "status": "RESOLVED"}, "hinglish")
    assert done.startswith("Ho gaya. Card block.")


# ---- locale packs are pinned by agent versions -------------------------------
def test_a_version_pins_its_locale_packs_and_a_changed_pack_blocks_activation(session, packs):
    from cms.models_agent import AgentVersion
    from cms.seed import seed_voice_platform
    from cms.services.agent_registry import drift_problems
    from cms.services.agent_versions import AgentVersionService

    seed_voice_platform(session)
    session.commit()
    svc = AgentVersionService(session)
    active = svc.active("waiver_specialist")
    assert active.config["locales"] == {lang: locale.pack_hash(lang)
                                        for lang in ("en-IN", "hi-IN", "hinglish")}
    assert drift_problems(session) == []

    draft = svc.create_draft("waiver_specialist", dict(active.config), actor="maker",
                             change_note="same config")
    assert svc.problems(draft) == []

    path = packs / "hi-IN" / "glossary.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "extra: नया\n", encoding="utf-8")
    locale.reload()
    assert any("hi-IN changed since this version pinned it" in p for p in svc.problems(draft))
    assert any("locale pack hi-IN differs" in p for p in drift_problems(session))


def test_a_version_for_a_language_with_a_gap_is_refused(session, packs):
    from cms.seed import seed_voice_platform
    from cms.services.agent_versions import AgentVersionService

    seed_voice_platform(session)
    session.commit()
    svc = AgentVersionService(session)
    config = dict(svc.active("query_specialist").config)

    path = packs / "hinglish" / "phrases.yaml"
    phrases = yaml.safe_load(path.read_text(encoding="utf-8"))
    del phrases["ANYTHING_ELSE"]
    path.write_text(yaml.safe_dump(phrases, allow_unicode=True), encoding="utf-8")
    locale.reload()
    config["locales"] = {lang: locale.pack_hash(lang) for lang in config["languages"]}
    draft = svc.create_draft("query_specialist", config, actor="maker", change_note="gap")
    assert any("phrases.ANYTHING_ELSE is missing" in p for p in svc.problems(draft))


def test_a_version_without_locale_pins_is_refused(session):
    from cms.seed import seed_voice_platform
    from cms.services.agent_versions import AgentVersionService

    seed_voice_platform(session)
    session.commit()
    svc = AgentVersionService(session)
    config = dict(svc.active("loan_specialist").config)
    config.pop("locales")
    draft = svc.create_draft("loan_specialist", config, actor="maker", change_note="no pins")
    assert svc.problems(draft) == ["config is missing 'locales'"]


# ---- the script a caller writes in decides the language where it can -------------------------
@pytest.mark.parametrize("text,expected", [
    ("मेरा कार्ड खो गया है", "hi-IN"), ("मेरा card block कर दो", "hi-IN"), ("मेरा card kho gaya hai", None),
    ("my card is lost", None), ("Mera card kho gaya hai", None), ("1234 4242", None), ("", None)])
def test_devanagari_is_hindi_and_latin_text_is_left_to_the_model(text, expected):
    assert locale.locale_for_script(text) == expected


def test_another_script_resolves_only_when_one_locale_uses_it(packs):
    ta = packs / "ta-IN"
    shutil.copytree(packs / "hi-IN", ta)
    meta = yaml.safe_load((ta / "locale.yaml").read_text(encoding="utf-8"))
    meta.update(id="ta-IN", name="Tamil", script="Taml")
    (ta / "locale.yaml").write_text(yaml.safe_dump(meta, allow_unicode=True), encoding="utf-8")
    locale.reload()
    assert locale.locale_for_script("என் அட்டை தொலைந்துவிட்டது") == "ta-IN"
    assert locale.locale_for_script("मेरा कार्ड खो गया है") == "hi-IN"
