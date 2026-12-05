"""Consumer app self-service: sign-in codes, paying, cards, statements,
disputes, requests, rewards, EMI conversion and profile."""
from __future__ import annotations

from cms.tests.test_api import _authorise_and_settle, _setup
from cms.tests.test_consumer import sign_in

APP = "/api/app/v1"


def _signed_in(client, mobile="9876512477"):
    ids = _setup(client, mobile=mobile)
    data = sign_in(client, mobile)
    return ids, data["accounts"][0]["account_id"], {"X-Consumer-Token": data["token"]}


# -- sign-in -------------------------------------------------------------------
def test_sign_in_needs_the_code_and_a_code_works_once(client):
    _setup(client, mobile="9876512401")
    sent = client.post(f"{APP}/login", json={"mobile": "9876512401"}).json()
    assert "token" not in sent and sent["sent_to"].endswith("2401")
    wrong = client.post(f"{APP}/login/verify",
                        json={"challenge_id": sent["challenge_id"], "code": "000000"
                              if sent["dev_code"] != "000000" else "111111"})
    assert wrong.status_code == 422
    assert wrong.json()["error"]["details"]["attempts_left"] == 4
    ok = client.post(f"{APP}/login/verify",
                     json={"challenge_id": sent["challenge_id"], "code": sent["dev_code"]})
    assert ok.status_code == 200 and ok.json()["token"]
    again = client.post(f"{APP}/login/verify",
                        json={"challenge_id": sent["challenge_id"], "code": sent["dev_code"]})
    assert again.status_code == 409 and again.json()["error"]["code"] == "OTP_USED"


def test_wrong_codes_lock_the_challenge(client):
    _setup(client, mobile="9876512402")
    sent = client.post(f"{APP}/login", json={"mobile": "9876512402"}).json()
    bad = "000000" if sent["dev_code"] != "000000" else "111111"
    for _ in range(5):
        r = client.post(f"{APP}/login/verify",
                        json={"challenge_id": sent["challenge_id"], "code": bad})
    assert r.json()["error"]["code"] == "OTP_LOCKED"
    r = client.post(f"{APP}/login/verify",
                    json={"challenge_id": sent["challenge_id"], "code": sent["dev_code"]})
    assert r.status_code == 409 and r.json()["error"]["code"] == "OTP_LOCKED"


def test_sign_in_codes_are_rate_limited(client):
    _setup(client, mobile="9876512403")
    codes = [client.post(f"{APP}/login", json={"mobile": "9876512403"}).status_code
             for _ in range(4)]
    assert codes == [200, 200, 200, 429]


def test_demo_helpers_are_off_outside_demo_mode(client, monkeypatch):
    from cms.api import r_consumer

    _setup(client, mobile="9876512404")
    monkeypatch.setattr(r_consumer, "DEMO_MODE", False)
    assert client.get(f"{APP}/demo-customers").status_code == 404
    sent = client.post(f"{APP}/login", json={"mobile": "9876512404"}).json()
    assert "dev_code" not in sent


# -- pay -----------------------------------------------------------------------
def test_paying_reduces_what_is_owed_and_replays_on_retry(client):
    ids, acc, h = _signed_in(client)
    _authorise_and_settle(client, ids["account"], 400_000)
    before = client.get(f"{APP}/me", headers=h).json()["accounts"][0]["outstanding_paise"]
    headers = {**h, "Idempotency-Key": "pay-once-1"}
    first = client.post(f"{APP}/accounts/{acc}/payments", headers=headers,
                        json={"amount_paise": 150_000})
    assert first.status_code == 201, first.text
    assert first.json()["outstanding_paise"] == before - 150_000
    again = client.post(f"{APP}/accounts/{acc}/payments", headers=headers,
                        json={"amount_paise": 150_000})
    assert again.json().get("replayed") is True
    after = client.get(f"{APP}/me", headers=h).json()["accounts"][0]["outstanding_paise"]
    assert after == before - 150_000


def test_a_retried_full_payment_replays_instead_of_saying_nothing_is_due(client):
    ids, acc, h = _signed_in(client)
    _authorise_and_settle(client, ids["account"], 100_000)
    owed = client.get(f"{APP}/me", headers=h).json()["accounts"][0]["outstanding_paise"]
    headers = {**h, "Idempotency-Key": "pay-all-1"}
    first = client.post(f"{APP}/accounts/{acc}/payments", headers=headers,
                        json={"amount_paise": owed})
    assert first.status_code == 201, first.text
    again = client.post(f"{APP}/accounts/{acc}/payments", headers=headers,
                        json={"amount_paise": owed})
    assert again.status_code == 201 and again.json()["replayed"] is True
    assert again.json()["reference"] == first.json()["reference"]


def test_paying_more_than_owed_or_nothing_owed_is_refused(client):
    ids, acc, h = _signed_in(client)
    nothing = client.post(f"{APP}/accounts/{acc}/payments", headers=h,
                          json={"amount_paise": 100})
    assert nothing.status_code == 409 and nothing.json()["error"]["code"] == "NOTHING_DUE"
    _authorise_and_settle(client, ids["account"], 100_000)
    over = client.post(f"{APP}/accounts/{acc}/payments", headers=h,
                       json={"amount_paise": 100_001})
    assert over.status_code == 422
    assert over.json()["error"]["code"] == "AMOUNT_ABOVE_OUTSTANDING"


def test_cannot_pay_someone_elses_account(client):
    other = _setup(client, mobile="9876512405")
    _, _, h = _signed_in(client)
    r = client.post(f"{APP}/accounts/{other['account']}/payments", headers=h,
                    json={"amount_paise": 100})
    assert r.status_code == 404


# -- cards ---------------------------------------------------------------------
def _first_card(client, acc, h):
    items = client.get(f"{APP}/accounts/{acc}/cards", headers=h).json()["items"]
    if not items:  # accounts made through the API start without a card
        issued = client.post(f"/api/cms/v1/accounts/{acc}/cards?category=PHYSICAL")
        assert issued.status_code == 201, issued.text
        items = client.get(f"{APP}/accounts/{acc}/cards", headers=h).json()["items"]
    assert items, "the account should have a card"
    return items[0]


def test_freeze_and_unfreeze_a_card(client):
    _, acc, h = _signed_in(client)
    card = _first_card(client, acc, h)
    assert card["frozen"] is False and "number" not in card
    frozen = client.post(f"{APP}/cards/{card['card_id']}/freeze", headers=h)
    assert frozen.status_code == 200, frozen.text
    assert frozen.json()["frozen"] is True
    # Freezing twice is harmless.
    assert client.post(f"{APP}/cards/{card['card_id']}/freeze", headers=h).json()["frozen"]
    thawed = client.post(f"{APP}/cards/{card['card_id']}/unfreeze", headers=h)
    assert thawed.status_code == 200 and thawed.json()["frozen"] is False


def test_a_bank_hold_is_not_the_customers_to_lift(client):
    ids, acc, h = _signed_in(client)
    card = _first_card(client, acc, h)
    from cms.core.db import SessionLocal
    from cms.services.blockcodes import BlockCodeService

    session = SessionLocal()
    try:
        BlockCodeService(session).apply(account_id=ids["account"], alias="CARD_LOST",
                                        reason="lost, reported by phone", actor="ops",
                                        level="CARD", card_id=card["card_id"])
        session.commit()
    finally:
        session.close()
    view = _first_card(client, acc, h)
    assert view["held_by_bank"] is True and view["frozen"] is False
    r = client.post(f"{APP}/cards/{card['card_id']}/unfreeze", headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "CARD_HELD_BY_BANK"
    assert _first_card(client, acc, h)["held_by_bank"] is True


def test_card_controls_change_only_what_was_sent(client):
    _, acc, h = _signed_in(client)
    card = _first_card(client, acc, h)
    r = client.patch(f"{APP}/cards/{card['card_id']}/controls", headers=h,
                     json={"international_ecom": True})
    assert r.status_code == 200, r.text
    assert r.json()["controls"]["international_ecom"] is True
    assert r.json()["controls"]["domestic_atm"] == card["controls"]["domestic_atm"]
    empty = client.patch(f"{APP}/cards/{card['card_id']}/controls", headers=h, json={})
    assert empty.status_code == 422


def test_reporting_a_card_lost_blocks_it_and_issues_a_new_one(client):
    _, acc, h = _signed_in(client)
    card = _first_card(client, acc, h)
    r = client.post(f"{APP}/cards/{card['card_id']}/report", headers=h,
                    json={"reason": "LOST", "replace": True})
    assert r.status_code == 201, r.text
    assert r.json()["blocked"]["status"] == "PERM_BLOCKED"
    assert r.json()["replacement"]["card_id"] != card["card_id"]
    items = client.get(f"{APP}/accounts/{acc}/cards", headers=h).json()["items"]
    assert items[0]["card_id"] == r.json()["replacement"]["card_id"]  # live card first
    again = client.post(f"{APP}/cards/{card['card_id']}/report", headers=h,
                        json={"reason": "LOST"})
    assert again.status_code == 409
    # The same request retried with its key gets the original answer back.
    key = {**h, "Idempotency-Key": "report-1"}
    other = _first_card(client, acc, h)
    first = client.post(f"{APP}/cards/{other['card_id']}/report", headers=key,
                        json={"reason": "STOLEN", "replace": False})
    replay = client.post(f"{APP}/cards/{other['card_id']}/report", headers=key,
                         json={"reason": "STOLEN", "replace": False})
    assert first.status_code == 201 and replay.json()["replayed"] is True
    assert client.post(f"{APP}/cards/{card['card_id']}/freeze", headers=h).status_code == 409


def test_cannot_touch_someone_elses_card(client):
    other = _setup(client, mobile="9876512406")
    other_h = {"X-Consumer-Token": sign_in(client, "9876512406")["token"]}
    other_card = _first_card(client, other["account"], other_h)
    _, _, h = _signed_in(client)
    assert client.post(f"{APP}/cards/{other_card['card_id']}/freeze",
                       headers=h).status_code == 404


# -- statements ----------------------------------------------------------------
def test_statement_pdf_downloads_for_the_owner_only(client, session):
    from cms.services.billing import BillingService

    ids, acc, h = _signed_in(client)
    _authorise_and_settle(client, ids["account"], 120_000)
    session.expire_all()
    bill = BillingService(session).run_statement(ids["account"])
    session.commit()
    r = client.get(f"{APP}/accounts/{acc}/bills/{bill.bill_id}/statement.pdf", headers=h)
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/pdf" and r.content[:4] == b"%PDF"
    other = _setup(client, mobile="9876512407")
    other_h = {"X-Consumer-Token": sign_in(client, "9876512407")["token"]}
    assert client.get(f"{APP}/accounts/{other['account']}/bills/{bill.bill_id}/statement.pdf",
                      headers=other_h).status_code == 404


# -- disputes and requests -----------------------------------------------------
def test_dispute_a_purchase_and_see_it_under_requests(client):
    ids, acc, h = _signed_in(client)
    settled = _authorise_and_settle(client, ids["account"], 250_000)[1]
    entry = next(e for e in settled["entries"] if e["ledger_code"] == "PRINCIPAL")
    base = f"{APP}/accounts/{acc}/transactions/{entry['entry_id']}/dispute"
    r = client.post(base, headers=h, json={"reason": "NOT_RECOGNISED"})
    assert r.status_code == 201, r.text
    assert r.json()["status"] == "OPEN" and r.json()["amount_paise"] == 250_000
    dup = client.post(base, headers=h, json={"reason": "NOT_RECOGNISED"})
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "DISPUTE_ALREADY_OPEN"
    reqs = client.get(f"{APP}/accounts/{acc}/requests", headers=h).json()["items"]
    assert any(i["kind"] == "DISPUTE" and i["entry_id"] == entry["entry_id"] for i in reqs)


def test_a_payment_cannot_be_disputed(client):
    ids, acc, h = _signed_in(client)
    _authorise_and_settle(client, ids["account"], 100_000)
    client.post(f"{APP}/accounts/{acc}/payments", headers=h, json={"amount_paise": 50_000})
    credit = next(i for i in client.get(f"{APP}/accounts/{acc}/transactions",
                                        headers=h).json()["items"] if i["direction"] == "C")
    r = client.post(f"{APP}/accounts/{acc}/transactions/{credit['entry_id']}/dispute",
                    headers=h, json={"reason": "WRONG_AMOUNT"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "ENTRY_NOT_DISPUTABLE"
    bad = client.post(f"{APP}/accounts/{acc}/transactions/{credit['entry_id']}/dispute",
                      headers=h, json={"reason": "BECAUSE"})
    assert bad.status_code == 422


# -- rewards -------------------------------------------------------------------
def test_redeem_points_as_a_statement_credit(client):
    ids, acc, h = _signed_in(client)
    _authorise_and_settle(client, ids["account"], 2_500_000)
    before = client.get(f"{APP}/accounts/{acc}/rewards", headers=h).json()
    assert before["points"] >= before["min_redemption_points"] > 1
    low = client.post(f"{APP}/accounts/{acc}/rewards/redeem", headers=h, json={"points": 1})
    assert low.status_code == 409 and low.json()["error"]["code"] == "BELOW_MIN_REDEMPTION"
    too_many = client.post(f"{APP}/accounts/{acc}/rewards/redeem", headers=h,
                           json={"points": before["points"] + 1})
    assert too_many.json()["error"]["code"] == "INSUFFICIENT_POINTS"
    points = before["min_redemption_points"]
    ok = client.post(f"{APP}/accounts/{acc}/rewards/redeem", headers=h,
                     json={"points": points})
    assert ok.status_code == 201, ok.text
    after = client.get(f"{APP}/accounts/{acc}/rewards", headers=h).json()
    assert after["points"] == before["points"] - points


# -- EMI -----------------------------------------------------------------------
def test_convert_a_purchase_to_emi(client):
    ids, acc, h = _signed_in(client)
    settled = _authorise_and_settle(client, ids["account"], 2_500_000)[1]
    entry = next(e for e in settled["entries"] if e["ledger_code"] == "PRINCIPAL")
    assert client.get(f"{APP}/me", headers=h).json()["accounts"][0]["emi_offered"] is True
    offers = client.get(f"{APP}/accounts/{acc}/emi-offers", headers=h).json()
    assert offers["eligible"] is True, offers
    assert entry["entry_id"] in {i["entry_id"] for i in offers["items"]}
    months = offers["tenures"][0]["months"]
    quote = client.post(f"{APP}/accounts/{acc}/emi/quote", headers=h,
                        json={"entry_id": entry["entry_id"], "tenure_months": months})
    assert quote.status_code == 201, quote.text
    q = quote.json()
    assert q["principal_paise"] == 2_500_000 and q["emi_paise"] > 0
    refused = client.post(f"{APP}/accounts/{acc}/emi", headers=h,
                          json={"quote_id": q["quote_id"], "accept_terms": False})
    assert refused.status_code == 422
    done = client.post(f"{APP}/accounts/{acc}/emi", headers=h,
                       json={"quote_id": q["quote_id"], "accept_terms": True})
    assert done.status_code == 201, done.text
    assert done.json()["tenure_months"] == months
    offers = client.get(f"{APP}/accounts/{acc}/emi-offers", headers=h).json()
    assert entry["entry_id"] not in {i["entry_id"] for i in offers["items"]}


# -- profile -------------------------------------------------------------------
def test_profile_masks_contact_details_and_language_can_change(client):
    _, _, h = _signed_in(client, mobile="9876512488")
    p = client.get(f"{APP}/profile", headers=h).json()
    assert p["mobile"].endswith("2488") and "98765" not in p["mobile"]
    assert any(lang["code"] == "hi" for lang in p["languages"])
    r = client.put(f"{APP}/profile/language", headers=h, json={"language": "hi"})
    assert r.status_code == 200 and r.json()["language"] == "hi"
    assert client.get(f"{APP}/profile", headers=h).json()["language"] == "hi"
    bad = client.put(f"{APP}/profile/language", headers=h, json={"language": "klingon"})
    assert bad.status_code == 422


def test_a_program_without_block_codes_gets_a_plain_refusal(client):
    from cms.core.db import SessionLocal
    from cms.models import Account, BlockCode

    ids, acc, h = _signed_in(client)
    card = _first_card(client, acc, h)
    session = SessionLocal()
    try:
        program_id = session.get(Account, ids["account"]).program_id
        row = session.query(BlockCode).filter_by(program_id=program_id,
                                                 block_code_alias_name="CARD_TEMP_BLOCK").one()
        row.block_code_alias_name = "CARD_TEMP_BLOCK_X"
        session.commit()
        r = client.post(f"{APP}/cards/{card['card_id']}/freeze", headers=h)
        assert r.status_code == 409 and r.json()["error"]["code"] == "CARD_ACTION_UNAVAILABLE"
    finally:
        row.block_code_alias_name = "CARD_TEMP_BLOCK"
        session.commit()
        session.close()
