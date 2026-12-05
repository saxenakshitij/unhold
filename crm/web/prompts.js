/* Agent prompts: components, releases, adoption and a live preview.
 *
 * Loaded after enhance.js. It registers one view ("prompts") with the loaders the other
 * screens use; it does not change any existing function.
 *
 * What the screen shows, and why:
 *  - an agent's ten prompt components with the exact version each live release pins
 *    (shared ones too: a shared change never reaches an agent until it adopts it);
 *  - releases (agent versions) with the maker-checker steps;
 *  - the adoption report: which agents still pin an older shared component;
 *  - a preview of the exact text the model would receive (same assembly as the runtime,
 *    read-only and masked).
 * Everything written to the page goes through esc(); prompt text is data, never markup.
 */
(function () {
  const TYPES = ["system", "persona", "objective", "guidelines", "guardrails", "tools",
    "recovery", "escalation", "closing", "context"];
  const LANGS = ["*", "en-IN", "hi-IN", "hinglish"];
  const ps = { agent: "coordinator", tab: "components", picked: null, diffA: null,
    agents: [], versions: [], components: [], adoption: null, preview: null, error: "" };

  const root = () => document.getElementById("prompts-body");
  const can = (feature) => (typeof canFeature === "function" ? canFeature("agents", feature) : true);

  async function load() {
    const body = root();
    if (!body) return;
    if (typeof canModule === "function" && !canModule("agents")) {
      body.innerHTML = `<div class="card"><p class="hint">Prompts are part of the Voice Agents module, which your role does not include.</p></div>`;
      return;
    }
    body.innerHTML = skeleton("table", 8);
    try {
      const [agents, versions, comps, adoption] = await Promise.all([
        api(`${CMS}/unhold/agents`),
        api(`${CMS}/unhold/agents/${encodeURIComponent(ps.agent)}/versions`),
        api(`${CMS}/unhold/prompts/components?agent_code=${encodeURIComponent(ps.agent)}`),
        api(`${CMS}/unhold/prompts/adoption`),
      ]);
      const shared = await api(`${CMS}/unhold/prompts/components?agent_code=_shared`);
      // Only the versioned voice-harness agents (coordinator and specialists) have prompts.
      ps.agents = (agents.items || []).filter((a) => a.kind === "coordinator" || a.kind === "specialist");
      ps.versions = versions.items || [];
      ps.components = [...(comps.items || []), ...(shared.items || [])];
      ps.adoption = adoption;
      ps.error = "";
    } catch (e) {
      ps.error = e.message || "Could not load prompts";
    }
    render();
  }

  const activeVersion = () => ps.versions.find((v) => v.status === "ACTIVE");
  const compById = (id) => ps.components.find((c) => c.prompt_component_id === id);

  function pinnedRows() {
    const v = activeVersion();
    if (!v) return "";
    const pins = v.config.prompt_components || {};
    return TYPES.map((t) => {
      const langs = pins[t] || {};
      const cells = Object.entries(langs).map(([lang, id]) => {
        const c = compById(id);
        const behind = latestFor(c) && latestFor(c).version > c.version;
        const owner = c ? (c.agent_code === "_shared" ? "shared" : "own") : "?";
        return `<button class="pill ${ps.picked === id ? "is-active" : ""}" data-prompt-pick="${esc(id)}" title="${esc(owner)} · v${esc(String(c?.version ?? "?"))}">
          ${esc(lang)} · ${esc(owner)} v${esc(String(c?.version ?? "?"))}${behind ? " ⟳" : ""}</button>`;
      }).join(" ");
      return `<tr><td><strong>${esc(humanize(t))}</strong></td><td>${cells || '<span class="muted">not pinned</span>'}</td></tr>`;
    }).join("");
  }

  function latestFor(c) {
    if (!c) return null;
    return ps.components.filter((x) => x.agent_code === c.agent_code && x.type === c.type
      && x.language === c.language && x.status === "ACTIVE")
      .sort((a, b) => b.version - a.version)[0] || null;
  }

  function versionRows() {
    return ps.versions.map((v) => `<tr>
      <td>v${esc(String(v.version))}</td><td>${badge(v.status)}</td>
      <td>${esc(v.created_by || "—")}</td><td>${esc(v.activated_by || "—")}</td>
      <td class="muted">${esc(v.change_note || "")}${v.bootstrap ? " (seed)" : ""}</td>
      <td>${actionsFor(v)}</td></tr>`).join("");
  }

  function actionsFor(v) {
    const out = [];
    if (v.status === "DRAFT" && can("edit_prompts"))
      out.push(`<button class="btn btn-secondary btn-sm" data-version-act="validate" data-id="${esc(v.agent_version_id)}">Validate</button>`);
    if (v.status === "VALIDATED" && can("edit_prompts") && !v.eval_run_id)
      out.push(`<span class="muted" title="An evaluation run is required before activation">needs eval</span>`);
    if (v.status === "VALIDATED" && can("activate_version") && v.created_by !== currentActor())
      out.push(`<button class="btn btn-sm" data-version-act="activate" data-id="${esc(v.agent_version_id)}">Activate</button>`);
    if (v.status === "VALIDATED" && v.created_by === currentActor())
      out.push(`<span class="muted" title="A different person must approve">awaiting a second person</span>`);
    return out.join(" ");
  }

  function adoptionCard() {
    const rows = (ps.adoption?.items || []).filter((i) => !i.up_to_date);
    if (!rows.length) return `<p class="hint">Every agent is on the latest published components.</p>`;
    return `<table class="table"><thead><tr><th>Agent</th><th>Behind on</th></tr></thead><tbody>${
      rows.map((r) => `<tr><td>${esc(r.agent_code)} · v${esc(String(r.agent_version))}</td><td>${
        r.behind.map((b) => `${esc(humanize(b.type))}/${esc(b.language)} v${esc(String(b.pinned.version))} → v${esc(String(b.latest.version))}${b.shared ? " (shared)" : ""}`).join("<br>")
      }</td></tr>`).join("")}</tbody></table>
      <p class="hint">A newer shared component changes nothing live. An agent adopts it by drafting a new version, which is evaluated and approved by a second person.</p>`;
  }

  function pickedPanel() {
    const c = compById(ps.picked);
    if (!c) return `<p class="hint">Choose a component to read it. Live text is never edited: drafting creates a new version.</p>`;
    const history = ps.components.filter((x) => x.agent_code === c.agent_code && x.type === c.type
      && x.language === c.language).sort((a, b) => b.version - a.version);
    return `<div class="card-head"><h2 style="font-size:14px">${esc(humanize(c.type))} · ${esc(c.language)} · ${esc(c.agent_code === "_shared" ? "shared" : "own")} v${esc(String(c.version))}</h2>
        ${badge(c.status)}</div>
      <pre class="mono" style="white-space:pre-wrap;max-height:260px;overflow:auto" id="prompt-text">Loading…</pre>
      <div class="btn-row" style="margin-top:8px">
        ${history.map((h) => `<button class="pill ${h.prompt_component_id === c.prompt_component_id ? "is-active" : ""}" data-prompt-pick="${esc(h.prompt_component_id)}">v${esc(String(h.version))} ${esc(h.status.toLowerCase())}</button>`).join(" ")}
        ${history.length > 1 ? `<button class="btn btn-quiet btn-sm" data-prompt-diff="${esc(c.prompt_component_id)}">Compare with previous</button>` : ""}
        ${can("edit_prompts") ? `<button class="btn btn-secondary btn-sm" data-prompt-edit="${esc(c.prompt_component_id)}">${c.status === "DRAFT" ? "Edit draft" : "Draft a new version"}</button>` : ""}
        ${can("edit_prompts") && c.status === "DRAFT" ? `<button class="btn btn-sm" data-prompt-publish="${esc(c.prompt_component_id)}">Publish</button>` : ""}
      </div><div id="prompt-diff"></div><div id="prompt-edit"></div>`;
  }

  function previewCard() {
    const p = ps.preview;
    return `<div class="card-head"><h2 style="font-size:14px">Preview</h2></div>
      <div class="grid grid-3" style="gap:10px">
        <div class="field"><label>Account id</label><input id="pv-account" placeholder="acc_…" value="${esc(ps.previewAccount || "")}" /></div>
        <div class="field"><label>Language</label><select id="pv-lang"><option value="en-IN">English</option><option value="hi-IN">Hindi</option><option value="hinglish">Hinglish</option></select></div>
        <div class="field"><label>Active task (optional)</label><input id="pv-task" placeholder="e.g. FEE_WAIVER" /></div>
      </div>
      <div class="btn-row" style="margin:8px 0"><button class="btn btn-secondary btn-sm" data-prompt-preview="1">Preview prompt</button></div>
      ${p ? `<div class="hint">≈${esc(String(p.token_estimate))} of ${esc(String(p.budget_tokens))} tokens (estimate) · hash ${esc(p.prompt_hash.slice(0, 12))} · ${esc(String(p.policy_ids.length))} policies${p.warnings.length ? ` · ${esc(p.warnings.join("; "))}` : ""}</div>
        ${p.manifest.policies.map((x) => `<div class="hint">• ${esc(x.policy_code)} v${esc(String(x.version))}: ${esc(x.reason)}</div>`).join("")}
        <pre class="mono" style="white-space:pre-wrap;max-height:380px;overflow:auto;margin-top:8px">${esc(p.text)}</pre>` : ""}`;
  }

  function render() {
    const body = root();
    if (!body) return;
    if (ps.error) { body.innerHTML = errorCard({ message: ps.error }, "prompts"); return; }
    const agentOpts = ps.agents.map((a) => `<option value="${esc(a.code)}" ${a.code === ps.agent ? "selected" : ""}>${esc(a.name)}</option>`).join("");
    const v = activeVersion();
    body.innerHTML = `
      <div class="card"><div class="card-head"><div>
          <h2>Agent</h2><div class="muted" style="font-size:11.5px">Live: ${v ? `v${esc(String(v.version))} · ${esc(String(v.config_hash || "").slice(0, 10))}` : "no active version"}</div></div>
        <select id="prompt-agent" style="min-width:240px">${agentOpts}</select></div>
        <div class="btn-row">
          ${["components", "releases", "adoption", "preview"].map((t) => `<button class="pill ${ps.tab === t ? "is-active" : ""}" data-prompt-tab="${t}">${esc(humanize(t))}</button>`).join(" ")}
        </div></div>
      ${ps.tab === "components" ? `<div class="grid grid-2" style="gap:12px">
          <div class="card"><div class="card-head"><h2 style="font-size:14px">Pinned by the live version</h2></div>
            <table class="table"><tbody>${pinnedRows()}</tbody></table>
            <p class="hint">⟳ marks a pin with a newer published version. It changes nothing live until adopted.</p></div>
          <div class="card" id="prompt-picked">${pickedPanel()}</div></div>` : ""}
      ${ps.tab === "releases" ? `<div class="card"><div class="card-head"><h2 style="font-size:14px">Releases</h2>
          ${can("edit_prompts") ? `<button class="btn btn-secondary btn-sm" data-version-draft="1">Draft a version with the latest components</button>` : ""}</div>
          <table class="table"><thead><tr><th>Version</th><th>Status</th><th>Author</th><th>Activated by</th><th>Note</th><th></th></tr></thead>
          <tbody>${versionRows()}</tbody></table>
          <p class="hint">Activation needs an evaluation run that passed on this exact configuration, and a person other than the author.</p></div>` : ""}
      ${ps.tab === "adoption" ? `<div class="card"><div class="card-head"><h2 style="font-size:14px">Adoption</h2></div>${adoptionCard()}</div>` : ""}
      ${ps.tab === "preview" ? `<div class="card">${previewCard()}</div>` : ""}`;
    if (ps.tab === "components" && ps.picked) loadPicked();
  }

  async function loadPicked() {
    const el = document.getElementById("prompt-text");
    if (!el) return;
    try {
      const full = await api(`${CMS}/unhold/prompts/components/${encodeURIComponent(ps.picked)}`);
      el.textContent = full.content;
    } catch (e) { el.textContent = e.message; }
  }

  async function act(fn, ok) {
    try { await fn(); if (ok) toast(ok, "ok"); await load(); }
    catch (e) { toast(`${e.code || "ERROR"}: ${e.message}`, "error"); }
  }

  document.addEventListener("change", (e) => {
    if (e.target.id === "prompt-agent") { ps.agent = e.target.value; ps.picked = null; load(); }
  });

  document.addEventListener("click", async (e) => {
    const t = e.target.closest("[data-prompt-tab],[data-prompt-pick],[data-prompt-diff],[data-prompt-edit],[data-prompt-edit-save],[data-prompt-publish],[data-version-act],[data-version-draft],[data-prompt-preview]");
    if (!t || !root()?.contains(t)) return;
    if (t.dataset.promptTab) { ps.tab = t.dataset.promptTab; render(); return; }
    if (t.dataset.promptPick) { ps.picked = t.dataset.promptPick; render(); return; }
    if (t.dataset.promptDiff) {
      const c = compById(t.dataset.promptDiff);
      const prev = ps.components.filter((x) => x.agent_code === c.agent_code && x.type === c.type
        && x.language === c.language && x.version < c.version).sort((a, b) => b.version - a.version)[0];
      const el = document.getElementById("prompt-diff");
      if (!prev) { el.innerHTML = `<p class="hint">No earlier version.</p>`; return; }
      const d = await api(`${CMS}/unhold/prompts/diff?a=${encodeURIComponent(prev.prompt_component_id)}&b=${encodeURIComponent(c.prompt_component_id)}`);
      el.innerHTML = `<pre class="mono" style="white-space:pre-wrap;margin-top:8px">${esc(d.same ? "No difference." : d.unified)}</pre>`;
      return;
    }
    if (t.dataset.promptEdit) {
      const c = compById(t.dataset.promptEdit);
      const full = await api(`${CMS}/unhold/prompts/components/${encodeURIComponent(c.prompt_component_id)}`);
      document.getElementById("prompt-edit").innerHTML = `<div class="field full" style="margin-top:8px">
        <label>${c.status === "DRAFT" ? "Edit draft" : "New version"} (what changed?)</label>
        <textarea id="prompt-edit-text" rows="10">${esc(full.content)}</textarea>
        <input id="prompt-edit-note" placeholder="Change note" />
        <div class="btn-row"><button class="btn btn-sm" data-prompt-edit-save="${esc(c.prompt_component_id)}" data-status="${esc(c.status)}">Save draft</button></div></div>`;
      return;
    }
    if (t.dataset.promptEditSave) {
      const c = compById(t.dataset.promptEditSave);
      const content = document.getElementById("prompt-edit-text").value;
      const note = document.getElementById("prompt-edit-note").value;
      await act(async () => {
        if (c.status === "DRAFT") {
          await api(`${CMS}/unhold/prompts/components/${encodeURIComponent(c.prompt_component_id)}`, { method: "PUT", body: { content } });
        } else {
          const row = await api(`${CMS}/unhold/prompts/components`, { method: "POST", body: {
            agent_code: c.agent_code, type: c.type, language: c.language, content, change_note: note || null } });
          ps.picked = row.prompt_component_id;
        }
      }, "Draft saved. It is not live until published, pinned in a version, evaluated and approved.");
      return;
    }
    if (t.dataset.promptPublish) {
      await act(() => api(`${CMS}/unhold/prompts/components/${encodeURIComponent(t.dataset.promptPublish)}/publish`, { method: "POST" }),
        "Published. No agent uses it until a new version adopts it.");
      return;
    }
    if (t.dataset.versionDraft) {
      await act(() => api(`${CMS}/unhold/agents/${encodeURIComponent(ps.agent)}/versions`, { method: "POST", body: { change_note: "Adopt latest components" } }),
        "Draft version created.");
      return;
    }
    if (t.dataset.versionAct) {
      const id = encodeURIComponent(t.dataset.id);
      await act(() => api(`${CMS}/unhold/agent-versions/${id}/${t.dataset.versionAct}`, { method: "POST" }),
        t.dataset.versionAct === "activate" ? "Version activated." : "Version validated.");
      return;
    }
    if (t.dataset.promptPreview) {
      ps.previewAccount = document.getElementById("pv-account").value.trim();
      try {
        ps.preview = await api(`${CMS}/unhold/prompts/preview`, { method: "POST", body: {
          agent_code: ps.agent, account_id: ps.previewAccount,
          language: document.getElementById("pv-lang").value,
          task_ref: document.getElementById("pv-task").value.trim() || null } });
        render();
      } catch (err) { toast(`${err.code || "ERROR"}: ${err.message}`, "error"); }
    }
  });

  if (typeof VIEW_LOADERS !== "undefined") VIEW_LOADERS.prompts = () => load();
  // A page opened straight at #/prompts has already routed by the time this script runs.
  if (typeof state !== "undefined" && state.view === "prompts") load();
})();
