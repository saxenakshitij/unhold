"""Channel limits and the service-request path that changes them."""
import pytest

from cms.core.errors import Conflict, IllegalState
from cms.services.authorisations import AuthorisationService
from cms.services.channel_limits import CHANNELS, ChannelLimitService
from cms.services.service_requests import ServiceRequestService
from cms.services.teams import TeamService


def test_every_channel_is_configured(account, session):
    acc = account["account"].account_id
    snap = ChannelLimitService(session).snapshot(acc)
    assert [i["channel"] for i in snap["items"]] == list(CHANNELS)
    assert all(i["enabled"] for i in snap["items"])


def test_per_transaction_cap_is_enforced(account, session):
    acc = account["account"].account_id
    service = ChannelLimitService(session)
    service.apply(acc, "UPI", per_transaction_paise=100_000, daily_paise=500_000)

    with pytest.raises(Conflict) as exc:
        AuthorisationService(session).authorise(account_id=acc,
                                                amount_paise=150_000, channel="UPI")
    assert exc.value.code == "CHANNEL_LIMIT_EXCEEDED"


def test_daily_cap_accumulates(account, session):
    acc = account["account"].account_id
    service = ChannelLimitService(session)
    service.apply(acc, "POS", per_transaction_paise=300_000, daily_paise=500_000)
    AuthorisationService(session).authorise(account_id=acc, amount_paise=300_000,
                                            channel="POS")

    with pytest.raises(Conflict) as exc:
        AuthorisationService(session).authorise(account_id=acc, amount_paise=300_000,
                                                channel="POS")
    assert exc.value.code == "CHANNEL_DAILY_LIMIT_EXCEEDED"
    assert exc.value.details["used_paise"] == 300_000


def test_a_switched_off_channel_is_refused(account, session):
    acc = account["account"].account_id
    ChannelLimitService(session).apply(acc, "CONTACTLESS", enabled=False)

    with pytest.raises(Conflict) as exc:
        AuthorisationService(session).authorise(account_id=acc, amount_paise=10_000,
                                                channel="CONTACTLESS")
    assert exc.value.code == "CHANNEL_DISABLED"


def test_per_transaction_cannot_exceed_daily(account, session):
    acc = account["account"].account_id
    with pytest.raises(Conflict) as exc:
        ChannelLimitService(session).apply(acc, "ATM", per_transaction_paise=900_000,
                                           daily_paise=500_000)
    assert exc.value.code == "CHANNEL_LIMIT_ORDERING"


def test_a_toggle_lands_at_once(account, session):
    """Switching a channel on or off is immediate (product decision PD-05)."""
    acc = account["account"].account_id
    service = ChannelLimitService(session)
    requests = ServiceRequestService(session)

    request = requests.create(
        account_id=acc, catalogue_code="CHANNEL_LIMIT_TOGGLE", actor="ops.one",
        parameters={"channel": "POS", "enabled": False, "reason": "lost card"})
    assert service.get(acc, "POS").is_enabled is False
    assert request.service_request_status == "RESOLVED"


def test_rejection_leaves_the_channel_untouched(account, session):
    acc = account["account"].account_id
    service = ChannelLimitService(session)
    requests = ServiceRequestService(session)

    request = requests.create(
        account_id=acc, catalogue_code="CHANNEL_LIMIT_SET", actor="ops.one",
        parameters={"channel": "ONLINE", "per_transaction_paise": 999_000,
                    "daily_paise": 999_000, "reason": "customer request"})
    before = service.get(acc, "ONLINE").per_transaction_paise

    approver = TeamService(session).user_by_code("ops.two")
    requests.resolve(request.service_request_id, resolution="REJECTED",
                     actor_user_id=approver.user_id, reason="not supported")
    assert service.get(acc, "ONLINE").per_transaction_paise == before


def test_set_limits_through_an_approved_request(account, session):
    acc = account["account"].account_id
    service = ChannelLimitService(session)
    requests = ServiceRequestService(session)

    request = requests.create(
        account_id=acc, catalogue_code="CHANNEL_LIMIT_SET", actor="ops.one",
        parameters={"channel": "UPI", "per_transaction_paise": 50_000,
                    "daily_paise": 200_000, "reason": "customer request"})
    approver = TeamService(session).user_by_code("ops.two")
    requests.resolve(request.service_request_id, resolution="APPROVED",
                     actor_user_id=approver.user_id, reason="ok")

    row = service.get(acc, "UPI")
    assert row.per_transaction_paise == 50_000
    assert row.daily_paise == 200_000
    with pytest.raises(Conflict) as exc:
        AuthorisationService(session).authorise(account_id=acc,
                                                amount_paise=60_000, channel="UPI")
    assert exc.value.code == "CHANNEL_LIMIT_EXCEEDED"


def test_a_closed_request_cannot_be_re_resolved(account, session):
    acc = account["account"].account_id
    requests = ServiceRequestService(session)
    request = requests.create(account_id=acc, catalogue_code="CHANNEL_LIMIT_TOGGLE",
                              actor="ops.one",
                              parameters={"channel": "ATM", "enabled": False,
                                          "reason": "test"})              # immediate: already closed
    user = TeamService(session).user_by_code("ops.two")
    with pytest.raises(IllegalState):
        requests.resolve(request.service_request_id, resolution="REJECTED",
                         actor_user_id=user.user_id, reason="again")
