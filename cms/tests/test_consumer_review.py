"""Consumer app review fixes: full pages of activity, direct transaction
lookup, statement lines, product details, rewards, and a call reply that only
carries what a caller would hear."""
from __future__ import annotations

import asyncio

from cms.tests.test_api import _authorise_and_settle, _setup

APP = "/api/app/v1"


def _signed_in(client, mobile="9876512399"):
    from cms.tests.test_consumer import sign_in

    ids = _setup(client, mobile=mobile)
    data = sign_in(client, mobile)
    return ids, data["accounts"][0], {"X-Consumer-Token": data["token"]}


def test_activity_pages_are_full_and_hold_only_the_customers_side(client):
    ids, acc, h = _signed_in(client)
    for amount in (100_000, 200_000, 300_000):
        _authorise_and_settle(client, ids["account"], amount)
    items = client.get(f"{APP}/accounts/{acc['account_id']}/transactions?limit=2",
                       headers=h).json()["items"]
    # Filtering after the limit used to return short pages.
    assert len(items) == 2
    everything = client.get(f"{APP}/accounts/{acc['account_id']}/transactions",
                            headers=h).json()["items"]
    assert len(everything) == 3 and all(i["direction"] == "D" for i in everything)


def test_a_transaction_opens_by_id_or_number_but_not_the_banks_side(client):
    ids, acc, h = _signed_in(client)
    settled = _authorise_and_settle(client, ids["account"], 150_000)[1]
    legs = {e["ledger_code"]: e for e in settled["entries"]}
    base = f"{APP}/accounts/{acc['account_id']}/transactions"

    by_id = client.get(f"{base}/{legs['PRINCIPAL']['entry_id']}", headers=h)
    assert by_id.status_code == 200 and by_id.json()["amount_paise"] == 150_000
    by_number = client.get(f"{base}/{by_id.json()['number']}", headers=h)
    assert by_number.json()["entry_id"] == legs["PRINCIPAL"]["entry_id"]
    assert client.get(f"{base}/{legs['MERCHANT_PAYABLE']['entry_id']}", headers=h).status_code == 404


def test_account_summary_names_the_product(client):
    _, acc, _ = _signed_in(client)
    assert acc["program_name"]
    assert acc["product_type"] in ("CREDIT_CARD", "CREDIT_LINE", "PERSONAL_LOAN")
    assert "reward_points" in acc


def test_statement_lines_are_returned(client, session):
    from cms.models import BillLine
    from cms.services.billing import BillingService

    ids, acc, h = _signed_in(client)
    _authorise_and_settle(client, ids["account"], 120_000)
    session.expire_all()
    bill = BillingService(session).run_statement(ids["account"])
    session.commit()
    expected = session.query(BillLine).filter_by(bill_id=bill.bill_id).count()
    assert expected > 0
    r = client.get(f"{APP}/accounts/{acc['account_id']}/bills/{bill.bill_id}", headers=h)
    assert r.status_code == 200, r.text
    # The old code read a `lines` attribute Bill doesn't have, so this was always [].
    assert len(r.json()["lines"]) == expected


def test_call_reply_hides_internal_traces_and_times_out(client, monkeypatch, scripted_engine):
    """The app's support call runs on the voice harness. The reply carries only what a caller
    would hear: no tool traces, agent names or logged actions."""
    from agents.harness import orchestrator
    from cms.api import r_unhold
    from cms.tests.harness_support import coord

    _, acc, h = _signed_in(client)
    call = client.post(f"{APP}/support/calls", headers=h,
                       json={"account_id": acc["account_id"]}).json()

    scripted_engine.add(coord(intents=["GREETING"], reply="Hello! How can I help you today?"))
    r = client.post(f"{APP}/support/calls/{call['call_id']}/messages", headers=h,
                    json={"message": "hello"})
    assert r.status_code == 200, r.text
    assert set(r.json()) == {"reply", "language"}
    assert r.json() == {"reply": "Hello! How can I help you today?", "language": "en-IN"}
    # the call the app opened is the harness's call: its transcript has both sides
    transcript = client.get(f"{APP}/support/calls/{call['call_id']}", headers=h).json()["turns"]
    assert [t["speaker"] for t in transcript][-2:] == ["CUSTOMER", "AGENT"]

    async def stalled(*args, **kwargs):
        await asyncio.sleep(5)

    monkeypatch.setattr(orchestrator, "run_turn", stalled)
    monkeypatch.setattr(r_unhold, "_CHAT_TURN_TIMEOUT_S", 0.05)
    r = client.post(f"{APP}/support/calls/{call['call_id']}/messages", headers=h,
                    json={"message": "hello?"})
    assert r.status_code == 504 and r.json()["error"]["code"] == "AGENT_TIMEOUT"
