"""Prompt and agent-version API: permissions, maker-checker, preview, adoption."""
from __future__ import annotations

from sqlalchemy import func, select

from cms.core import config
from cms.core.db import Base, session_scope
from cms.core.ids import new
from cms.models_agent import AgentVersion, EvalRun
from cms.seed import seed_voice_platform
from cms.services.agent_registry import agent_ownership

API = "/api/cms/v1/unhold"


def H(actor: str = "admin") -> dict:
    return {"X-Actor": actor}


def boot(session, account) -> str:
    seed_voice_platform(session)
    from cms.services.rbac import RbacService

    RbacService(session).ensure_defaults()
    session.commit()
    return account["account"].account_id


def enforce(monkeypatch) -> None:
    import cms.core.security as sec

    monkeypatch.setattr(config, "settings", config.Settings(enforce_rbac=True))
    monkeypatch.setattr(sec, "settings", config.settings)


def passed_run_for(version_id: str) -> str:
    with session_scope() as db:
        version = db.get(AgentVersion, version_id)
        run = EvalRun(eval_run_id=new("eval_run"), engine="FAKE", status="PASSED",
                      config_hashes=[version.config_hash])
        db.add(run)
        return run.eval_run_id


def draft_close(client, actor="agent.maker", text="A new closing line.") -> dict:
    r = client.post(f"{API}/prompts/components", headers=H(actor), json={
        "agent_code": "waiver_specialist", "type": "closing", "content": text,
        "change_note": "tighter closing"})
    assert r.status_code == 201, r.text
    return r.json()


def test_components_can_be_listed_read_diffed_and_filtered(client, session, account):
    boot(session, account)
    items = client.get(f"{API}/prompts/components?agent_code=_shared&type=persona").json()["items"]
    assert {i["language"] for i in items} == {"*", "hi-IN", "hinglish"}      # shared base + two variants
    items = [i for i in items if i["language"] == "*"]
    assert len(items) == 1 and items[0]["status"] == "ACTIVE" and "content" not in items[0]
    full = client.get(f"{API}/prompts/components/{items[0]['prompt_component_id']}").json()
    assert "voice of Unstop" in full["content"]

    first = draft_close(client)
    client.put(f"{API}/prompts/components/{first['prompt_component_id']}", headers=H("agent.maker"),
               json={"content": "A newer closing line."})
    client.post(f"{API}/prompts/components/{first['prompt_component_id']}/publish",
                headers=H("agent.maker"))
    shared_closing = client.get(f"{API}/prompts/components?agent_code=_shared&type=closing"
                                ).json()["items"][0]
    diff = client.get(f"{API}/prompts/diff", params={
        "a": shared_closing["prompt_component_id"], "b": first["prompt_component_id"]}).json()
    assert diff["same"] is False and diff["unified"]
    assert client.get(f"{API}/prompts/components", params={"status": "draft"}).json()["count"] == 0


def test_the_full_release_flow_over_http_needs_two_people_and_a_passed_eval(client, session,
                                                                            account, monkeypatch):
    boot(session, account)
    enforce(monkeypatch)

    comp = draft_close(client)
    pub = client.post(f"{API}/prompts/components/{comp['prompt_component_id']}/publish",
                      headers=H("agent.maker"))
    assert pub.status_code == 200 and pub.json()["status"] == "ACTIVE"

    draft = client.post(f"{API}/agents/waiver_specialist/versions", headers=H("agent.maker"),
                        json={"change_note": "new closing"})
    assert draft.status_code == 201 and draft.json()["status"] == "DRAFT"
    vid = draft.json()["agent_version_id"]
    assert comp["prompt_component_id"] in draft.json()["pinned_components"]

    assert client.post(f"{API}/agent-versions/{vid}/validate", headers=H("agent.maker")
                       ).json()["status"] == "VALIDATED"

    # no evaluation yet: nobody can activate it
    no_eval = client.post(f"{API}/agent-versions/{vid}/activate", headers=H("agent.checker"))
    assert no_eval.status_code == 409 and no_eval.json()["error"]["code"] == "EVAL_REQUIRED"

    run_id = passed_run_for(vid)
    attached = client.post(f"{API}/agent-versions/{vid}/eval", headers=H("agent.maker"),
                           json={"eval_run_id": run_id})
    assert attached.status_code == 200 and attached.json()["eval_run_id"] == run_id

    # the maker has no activate permission at all, the checker has no edit permission
    assert client.post(f"{API}/agent-versions/{vid}/activate", headers=H("agent.maker")
                       ).status_code == 403
    assert client.post(f"{API}/prompts/components", headers=H("agent.checker"), json={
        "agent_code": "waiver_specialist", "type": "closing", "content": "x"}).status_code == 403

    done = client.post(f"{API}/agent-versions/{vid}/activate", headers=H("agent.checker"))
    assert done.status_code == 200 and done.json()["rollback"] is False
    versions = client.get(f"{API}/agents/waiver_specialist/versions", headers=H("agent.checker")).json()["items"]
    assert [v["status"] for v in versions][:2] == ["ACTIVE", "RETIRED"]
    assert versions[0]["activated_by"] == "agent.checker"


def test_the_author_cannot_approve_their_own_version_even_with_both_permissions(client, session,
                                                                               account, monkeypatch):
    boot(session, account)
    enforce(monkeypatch)
    comp = draft_close(client, actor="admin")                # admin holds every feature
    client.post(f"{API}/prompts/components/{comp['prompt_component_id']}/publish", headers=H())
    vid = client.post(f"{API}/agents/waiver_specialist/versions", headers=H(),
                      json={}).json()["agent_version_id"]
    client.post(f"{API}/agent-versions/{vid}/validate", headers=H())
    client.post(f"{API}/agent-versions/{vid}/eval", headers=H(),
                json={"eval_run_id": passed_run_for(vid)})
    own = client.post(f"{API}/agent-versions/{vid}/activate", headers=H())
    assert own.status_code == 409 and own.json()["error"]["code"] == "MAKER_CHECKER"


def test_rollback_needs_a_different_approver(client, session, account, monkeypatch):
    boot(session, account)
    enforce(monkeypatch)
    comp = draft_close(client)
    client.post(f"{API}/prompts/components/{comp['prompt_component_id']}/publish",
                headers=H("agent.maker"))
    vid = client.post(f"{API}/agents/waiver_specialist/versions", headers=H("agent.maker"),
                      json={}).json()["agent_version_id"]
    client.post(f"{API}/agent-versions/{vid}/validate", headers=H("agent.maker"))
    client.post(f"{API}/agent-versions/{vid}/eval", headers=H("agent.maker"),
                json={"eval_run_id": passed_run_for(vid)})
    client.post(f"{API}/agent-versions/{vid}/activate", headers=H("agent.checker"))

    same = client.post(f"{API}/agents/waiver_specialist/rollback", headers=H("agent.checker"),
                       json={"requested_by": "agent.checker"})
    assert same.status_code == 409 and same.json()["error"]["code"] == "MAKER_CHECKER"
    ok = client.post(f"{API}/agents/waiver_specialist/rollback", headers=H("agent.checker"),
                     json={"requested_by": "agent.maker"})
    assert ok.status_code == 200 and ok.json()["rollback"] is True


def test_previewing_works_for_any_viewer_and_is_masked_and_read_only(client, session, account,
                                                                    monkeypatch):
    acc = boot(session, account)
    enforce(monkeypatch)

    def counts():
        with session_scope() as db:
            return {t.name: db.scalar(select(func.count()).select_from(t))
                    for t in Base.metadata.sorted_tables}

    before = counts()
    r = client.post(f"{API}/prompts/preview", headers=H("admin"), json={
        "agent_code": "waiver_specialist", "account_id": acc, "language": "hinglish",
        "task_ref": "FEE_WAIVER"})
    assert r.status_code == 200
    body = r.json()
    assert body["language_mode"] == "hinglish" and body["token_estimate"] <= body["budget_tokens"]
    assert body["manifest"]["agent_code"] == "waiver_specialist" and body["prompt_hash"]
    assert [s["name"] for s in body["sections"]][-2:] == ["PROGRAM POLICIES", "LIVE CONTEXT"]
    assert acc in body["text"] and "9999999999" not in body["text"]
    assert counts() == before                                  # read-only

    # the same assembly the runtime uses
    with session_scope() as db:
        from cms.services.prompt_manager import assemble

        direct = assemble(db, agent_code="waiver_specialist", account_id=acc,
                          language="hinglish", task_ref="FEE_WAIVER")
    assert direct.manifest["components"] == body["manifest"]["components"]
    assert direct.manifest["policies"] == body["manifest"]["policies"]
    assert dict(direct.sections)["PROGRAM POLICIES"] == next(
        s["text"] for s in body["sections"] if s["name"] == "PROGRAM POLICIES")

    # a caller with no agents permission cannot preview
    assert client.post(f"{API}/prompts/preview", headers=H("product.maker"), json={
        "agent_code": "waiver_specialist", "account_id": acc}).status_code == 403


def test_preview_errors_use_the_common_shape(client, session, account):
    acc = boot(session, account)
    assert client.post(f"{API}/prompts/preview", json={
        "agent_code": "nobody", "account_id": acc}).status_code == 404
    assert client.post(f"{API}/prompts/preview", json={
        "agent_code": "waiver_specialist", "account_id": "acc_nope"}).status_code == 404


def test_the_adoption_report_lists_who_is_behind(client, session, account):
    boot(session, account)
    assert client.get(f"{API}/prompts/adoption").json()["behind"] == 0
    shared = client.post(f"{API}/prompts/components", headers=H("admin"), json={
        "agent_code": "_shared", "type": "closing", "content": "Shared closing v2."}).json()
    client.post(f"{API}/prompts/components/{shared['prompt_component_id']}/publish", headers=H())
    report = client.get(f"{API}/prompts/adoption").json()
    assert report["behind"] == 8
    waiver = next(i for i in report["items"] if i["agent_code"] == "waiver_specialist")
    assert waiver["behind"][0]["type"] == "closing" and waiver["behind"][0]["shared"] is True


def test_the_console_policy_preview_names_the_new_owners(client, session, account):
    boot(session, account)
    preview = client.post("/api/cms/v1/policies/agent-brief/preview", headers=H(), json={
        "policy_category": "SERVICE_REQUEST", "policy_name": "Upgrade",
        "rules": {"service_request_code": "CARD_UPGRADE", "default_action": "REQUIRE_APPROVAL",
                  "default_approval_team": "CARD_OPS"}}).json()
    assert [a["code"] for a in preview["agents"]] == ["card_specialist"]
    with session_scope() as db:
        owners = agent_ownership(db)
    assert owners["by_code"]["FEE_WAIVER"] == ["waiver_specialist"]
