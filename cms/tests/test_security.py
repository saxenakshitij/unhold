"""Authentication and authorisation are enforced server-side, not just in the UI."""
from types import SimpleNamespace

from fastapi.testclient import TestClient

import app as application
from cms.core.security import _signature

ACTOR = "crm.agent"


def _client(monkeypatch, db_ready, *, secret=None, enforce=False):
    stub = SimpleNamespace(actor_secret=secret, enforce_rbac=enforce,
                           expose_docs=True, allowed_origins=["*"],
                           app_name="test", environment="test",
                           default_currency="INR")
    monkeypatch.setattr("cms.core.security.settings", stub)
    return TestClient(application.app)


def test_demo_mode_accepts_unsigned_requests(monkeypatch, db_ready):
    client = _client(monkeypatch, db_ready)
    assert client.get("/health").status_code == 200


def test_a_secret_requires_a_signature(monkeypatch, db_ready):
    client = _client(monkeypatch, db_ready, secret="s3cret")
    unsigned = client.get("/api/cms/v1/clients")
    assert unsigned.status_code == 401
    assert unsigned.json()["error"]["code"] == "UNAUTHENTICATED"

    signed = client.get("/api/cms/v1/clients",
                        headers={"X-Actor": ACTOR,
                                 "X-Actor-Signature": _signature("s3cret", ACTOR)})
    assert signed.status_code == 200


def test_a_wrong_signature_is_rejected(monkeypatch, db_ready):
    client = _client(monkeypatch, db_ready, secret="s3cret")
    response = client.get("/api/cms/v1/clients",
                          headers={"X-Actor": ACTOR,
                                   "X-Actor-Signature": _signature("other", ACTOR)})
    assert response.status_code == 401


def test_rbac_blocks_an_admin_call_for_an_unknown_actor(monkeypatch, db_ready):
    client = _client(monkeypatch, db_ready, enforce=True)
    response = client.put("/api/cms/v1/admin/access/crm.agent",
                          json={"permissions": {"admin": {"enabled": True}}},
                          headers={"X-Actor": "someone.else"})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"


def test_unknown_actor_has_no_permissions(session):
    from cms.services.rbac import RbacService

    data = RbacService(session).get_by_code("nobody.at.all")
    assert data["role"] is None
    assert not any(module["enabled"] for module in data["permissions"].values())


def test_known_admin_keeps_admin(session):
    from cms.services.rbac import RbacService

    service = RbacService(session)
    admin = service.ensure_defaults()
    data = service.get_by_code("admin")
    assert any(module["enabled"] for module in data["permissions"].values())


def test_partial_admin_updates_do_not_clear_membership(client):
    """A name-only edit must not drop a user's direct role or team."""
    role = client.post("/api/cms/v1/admin/roles", json={
        "role_code": "PATCH_TEST_ROLE", "role_name": "Patch Test Role",
        "permissions": {"support": {"enabled": True, "features": {"view_details": True}}},
    }).json()["role"]

    user = client.post("/api/cms/v1/admin/users", json={
        "user_code": "patch.test", "full_name": "Patch Test",
        "direct_role_id": role["role_id"]}).json()["user"]

    response = client.put(f"/api/cms/v1/admin/users/{user['access_user_id']}",
                          json={"full_name": "Patched Name"})
    assert response.status_code == 200
    body = response.json()["user"]
    assert body["full_name"] == "Patched Name"
    assert body["direct_role_id"] == role["role_id"]
