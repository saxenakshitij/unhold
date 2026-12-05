"""Consumer app: sign-in with a one-time code, data isolation, simulated support call."""
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def app_client(client):
    """A customer created through the API, plus the mobile used to sign in."""
    from cms.tests.test_api import _setup

    mobile = "9876512345"
    ids = _setup(client, mobile=mobile)
    return {"client": client, "mobile": mobile, "account": ids["account"],
            "customer": ids["customer"]}


def sign_in(client, mobile):
    """Ask for a code, read it back (tests run in demo mode), get a session."""
    sent = client.post("/api/app/v1/login", json={"mobile": mobile})
    assert sent.status_code == 200, sent.text
    response = client.post("/api/app/v1/login/verify",
                           json={"challenge_id": sent.json()["challenge_id"],
                                 "code": sent.json()["dev_code"]})
    assert response.status_code == 200, response.text
    return response.json()


def _login(app_client):
    return sign_in(app_client["client"], app_client["mobile"])


def _auth(token):
    return {"X-Consumer-Token": token}


def test_login_with_an_unknown_mobile_is_refused(client):
    response = client.post("/api/app/v1/login", json={"mobile": "9000000000"})
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CONSUMER_NOT_FOUND"


def test_reads_require_a_token(client):
    assert client.get("/api/app/v1/me").status_code == 401
    assert client.get("/api/app/v1/accounts/acc_x/transactions").status_code == 401


def test_a_forged_token_is_refused(client):
    response = client.get("/api/app/v1/me",
                          headers={"X-Consumer-Token": "abc.def"})
    assert response.status_code == 401


def test_login_returns_the_customers_own_accounts(app_client):
    data = _login(app_client)
    assert data["customer"]["mobile"] == app_client["mobile"]
    assert data["accounts"]
    assert all(a["account_id"] != "acc_somebody_else" for a in data["accounts"])


def test_a_customer_cannot_read_another_account(app_client):
    data = _login(app_client)
    response = app_client["client"].get(
        "/api/app/v1/accounts/acc_not_mine/transactions",
        headers=_auth(data["token"]))
    assert response.status_code == 404


def test_activity_shows_one_row_per_event(app_client):
    data = _login(app_client)
    account_id = data["accounts"][0]["account_id"]
    items = app_client["client"].get(
        f"/api/app/v1/accounts/{account_id}/transactions",
        headers=_auth(data["token"])).json()["items"]
    # A purchase posts a receivable debit and a merchant-payable credit; the
    # customer only sees the first, so no (code, amount) pair repeats.
    pairs = [(i["code"], i["amount_paise"], i["direction"]) for i in items]
    assert len(pairs) == len(set(pairs))


def test_support_call_creates_a_session_the_bank_can_see(app_client):
    data = _login(app_client)
    account_id = data["accounts"][0]["account_id"]
    started = app_client["client"].post(
        "/api/app/v1/support/calls", json={"account_id": account_id},
        headers=_auth(data["token"]))
    assert started.status_code == 201, started.text
    call = started.json()
    assert call["agent"]["name"]
    assert "Hi" in call["greeting"]

    transcript = app_client["client"].get(
        f"/api/app/v1/support/calls/{call['call_id']}",
        headers=_auth(data["token"])).json()
    assert transcript["turns"][0]["speaker"] == "AGENT"

    from cms.core.db import SessionLocal
    from cms.models import VoiceSession

    session = SessionLocal()
    try:
        call_row = session.get(VoiceSession, call["call_id"])
        assert call_row is not None
        assert call_row.channel == "APP_CHAT"
        assert call_row.customer_id == data["customer"]["customer_id"]
    finally:
        session.close()

    ended = app_client["client"].post(
        f"/api/app/v1/support/calls/{call['call_id']}/end", json={},
        headers=_auth(data["token"]))
    assert ended.status_code == 200
    assert ended.json()["status"] == "COMPLETED"
