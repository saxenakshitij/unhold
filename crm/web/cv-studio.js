/* Collections Voice — shared helpers and Agent Studio (screens A1–A8).
   Loaded after enhance.js. Registers view loaders; never edits other files' internals. */

/* Two modules share these screens: Collections Voice (cv-*) and Offer Calls (of-*).
   Each keeps its own page state, API base and permission keys. */
const cvKind = () => (String(state.view || "").startsWith("of-") ? "OFFERS" : "COLLECTIONS");
const cvPfx = () => (cvKind() === "OFFERS" ? "of" : "cv");
const cvApi = () => `${CMS}/${cvPfx()}`;
/* Both modules render the same element ids into their own page: query the visible one. */
const cvq = (sel) => document.querySelector(`#view-${state.view} ${sel}`) || $(sel);
const cvStore = (state.cvByKind ||= {});
const cv = new Proxy({}, {
  get: (_, k) => (cvStore[cvKind()] ||= { agentStep: "profile", campaignStep: "details", agentFilters: {}, campaignFilters: {} })[k],
  set: (_, k, v) => { (cvStore[cvKind()] ||= { agentStep: "profile", campaignStep: "details", agentFilters: {}, campaignFilters: {} })[k] = v; return true; },
});

const CV_TONE = {
  DRAFT: "", PENDING_APPROVAL: "warn", APPROVED: "info", PUBLISHED: "ok", SUPERSEDED: "", ARCHIVED: "",
  REJECTED: "bad", SCHEDULED: "info", RUNNING: "ok", PAUSED: "warn", COMPLETED: "", STOPPED: "bad",
};
const cvBadge = (s) => badge(s, CV_TONE[s] ?? "");

async function cvCat(force = false) {
  if (!cv.cat || force) cv.cat = await api(`${cvApi()}/catalogue`);
  return cv.cat;
}
const cvLabel = (list, code) => (list || []).find((x) => x.code === code)?.label || humanize(code || "");
const cvOpts = (list, sel, blank) => (blank ? `<option value="">${esc(blank)}</option>` : "")
  + (list || []).map((x) => `<option value="${esc(x.code)}" ${String(x.code) === String(sel ?? "") ? "selected" : ""}>${esc(x.label)}</option>`).join("");

function cvChecks(name, list, selected, { locked = [], disabled = false, sub = {} } = {}) {
  const on = new Set(selected || []);
  return `<div class="cv-checks">${(list || []).map((x) => {
    const lock = locked.includes(x.code);
    return `<label class="cv-check ${lock ? "is-locked" : ""}"><input type="checkbox" name="${esc(name)}" value="${esc(x.code)}"
      ${on.has(x.code) || lock ? "checked" : ""} ${lock || disabled ? "disabled" : ""}/>
      <span>${esc(x.label)}${lock ? ` <span class="cv-tag">required</span>` : ""}${sub[x.code] ? `<span class="sub">${sub[x.code]}</span>` : ""}</span></label>`;
  }).join("")}</div>`;
}
const cvChecked = (root, name) => [...root.querySelectorAll(`input[name="${name}"]`)].filter((i) => i.checked).map((i) => i.value);

function cvFail(e) {
  const d = e.details || {};
  const items = d.failing ? d.failing.map((f) => `${f.label}${f.detail ? ` — ${f.detail}` : ""}`)
    : (d.blocked || d.campaigns || []);
  if (items.length) {
    showHtmlModal(e.message ? e.message.charAt(0).toUpperCase() + e.message.slice(1) : "Cannot continue",
      `<ul class="cv-checklist">${items.map((t) => `<li class="no"><span class="mark">!</span><span>${esc(t)}</span></li>`).join("")}</ul>`);
  } else {
    toast(`${e.code || "ERROR"}: ${e.message}`, "error");
  }
}

async function cvCall(path, method, body, okMsg) {
  try {
    const out = await api(path, { method, body });
    if (okMsg) toast(okMsg, "ok");
    return out;
  } catch (e) { cvFail(e); return null; }
}

function cvSteps(steps, current, attr, done = new Set()) {
  return `<nav class="cv-steps" aria-label="Steps">${steps.map(([k, l], i) => `<button type="button" ${attr}="${k}"
    class="${k === current ? "is-active" : ""} ${done.has(k) ? "is-done" : ""}" ${k === current ? 'aria-current="step"' : ""}>
    <span class="n">${done.has(k) && k !== current ? "✓" : i + 1}</span>${esc(l)}</button>`).join("")}</nav>`;
}

/* ---------------- Agent Studio ---------------- */

VIEW_LOADERS["cv-studio"] = VIEW_LOADERS["of-studio"] = () => { if (!state.actorSwitching) { cv.agentId = null; cv.creating = false; } renderCvStudio(); };

async function renderCvStudio() {
  const body = $(`#${cvPfx()}-studio-body`);
  if (!body) return;
  if (cv.creating) return renderCvCreate(body);
  if (cv.agentId) return renderCvAgent(body);
  body.innerHTML = skeleton("table", 6);
  try {
    await cvCat();
    const f = cv.agentFilters;
    const q = new URLSearchParams();
    if (f.status) q.set("status", f.status);
    if (f.q) q.set("q", f.q);
    const list = await api(`${cvApi()}/agents?${q}`);
    const canEdit = canFeature(`${cvPfx()}-studio`, "edit_agents");
    const items = list.items || [];
    body.innerHTML = `
      <div class="card" style="padding:0">
        <div class="toolbar" style="padding:12px 14px;flex-wrap:wrap;gap:8px">
          <input id="cv-agent-q" class="search-input" type="search" placeholder="Search agents by name" value="${esc(f.q || "")}" style="max-width:280px" aria-label="Search agents" />
          <select id="cv-agent-status" aria-label="Agent status" style="max-width:200px">
            ${cvOpts([{ code: "DRAFT", label: "Draft" }, { code: "PENDING_APPROVAL", label: "Pending approval" }, { code: "PUBLISHED", label: "Published" }, { code: "ARCHIVED", label: "Archived" }], f.status, "All statuses")}
          </select>
          <div class="btn-row" style="margin-left:auto">${canEdit ? `<button class="btn btn-sm" data-cv-create-agent="1">Create agent</button>` : ""}</div>
        </div>
        <div class="table-wrap"><table class="data">
          <thead><tr><th>Agent name</th><th>Use case / template</th><th>Primary language</th><th>Current version</th><th>Status</th><th></th></tr></thead>
          <tbody>${items.map((a) => `<tr>
            <td><a href="#/${cvPfx()}-studio" class="strong" data-cv-agent="${esc(a.agent_id)}">${esc(a.name)}</a>
              <div class="muted" style="font-size:11px">${esc(a.product_names.join(", "))}</div></td>
            <td>${esc(a.template_label)}<div class="muted" style="font-size:11px">${esc(a.objective_label)}</div></td>
            <td>${esc(cvLabel(cv.cat.languages, a.primary_language))}</td>
            <td class="mono">${a.current_version ? `v${a.current_version}` : "—"}${a.has_pending_changes ? `<div class="muted" style="font-size:11px;font-family:inherit">v${a.latest_version_no} ${esc(humanize(a.latest_version_status))}</div>` : ""}</td>
            <td>${cvBadge(a.status)}</td>
            <td><div class="btn-row" style="justify-content:flex-end">
              <button class="btn btn-secondary btn-sm" data-cv-agent="${esc(a.agent_id)}">${canEdit && a.status !== "ARCHIVED" ? "Edit" : "Open"}</button>
              ${canEdit ? `<button class="btn btn-quiet btn-sm" data-cv-clone="${esc(a.agent_id)}">Clone</button>` : ""}
              ${canEdit && a.status !== "ARCHIVED" ? `<button class="btn btn-quiet btn-sm" data-cv-archive="${esc(a.agent_id)}">Archive</button>` : ""}
            </div></td></tr>`).join("") || `<tr><td colspan="6">${emptyCta({ icon: "mic", title: f.q || f.status ? "No agents match" : "No collections agents yet",
              text: "Create an agent from a template, configure it, test it and publish it for campaigns.",
              cta: canEdit ? `<button class="btn btn-sm" data-cv-create-agent="1">Create agent</button>` : "" })}</td></tr>`}</tbody>
        </table></div>
      </div>`;
  } catch (e) { body.innerHTML = errorCard(e, `${cvPfx()}-studio`); }
}

function cvProfileFields(cat, a = {}, { creating = false, disabled = false } = {}) {
  const dis = disabled ? "disabled" : "";
  return `
    <div class="field"><label for="cv-a-name">Agent name</label><input id="cv-a-name" name="name" required maxlength="120" value="${esc(a.name || "")}" placeholder="e.g. Early Collections – Hindi" ${dis}/></div>
    <div class="field"><label for="cv-a-template">Agent template</label>
      <select id="cv-a-template" name="template" ${creating ? "" : "disabled"} required>${cvOpts(cat.templates, a.template, creating ? "Choose a template" : "")}</select>
      ${creating ? `<span class="hint">Pre-fills the conversation stages, instructions and suggested actions.</span>` : `<span class="hint">Fixed when the agent was created.</span>`}</div>
    <div class="field full"><label for="cv-a-desc">Description <span class="muted">(optional)</span></label><textarea id="cv-a-desc" name="description" rows="2" maxlength="500" ${dis}>${esc(a.description || "")}</textarea></div>
    <div class="field full"><label>Loan product</label>${cvChecks("products", cat.products, a.products, { disabled })}</div>
    <div class="field"><label for="cv-a-obj">Primary objective</label><select id="cv-a-obj" name="objective" required ${dis}>${cvOpts(cat.objectives, a.objective, creating ? "Choose an objective" : "")}</select></div>
    <div class="field"><label for="cv-a-team">Agent owner / team <span class="muted">(optional)</span></label><select id="cv-a-team" name="owner_team" ${dis}>${cvOpts(cat.teams, a.owner_team, "No owner team")}</select></div>`;
}

async function renderCvCreate(body) {
  if (cvKind() === "OFFERS") return ofRenderCreate(body);
  const cat = await cvCat();
  body.innerHTML = `<div class="card">
    <div class="card-head"><div><h2>Create agent — basic profile</h2><p class="hint">Define the agent's identity and collections use case. You configure language, conversation, data access, actions and guardrails next.</p></div>
      <button class="btn btn-quiet btn-sm" data-cv-back-agents="1">Cancel</button></div>
    <form data-form="x-cv-create-agent" class="form-grid">${cvProfileFields(cat, {}, { creating: true })}
      <div class="full btn-row"><button class="btn" type="submit">Create draft agent</button></div></form></div>`;
  cvq("#cv-a-template")?.addEventListener("change", (e) => {
    const t = cat.templates.find((x) => x.code === e.target.value);
    if (t && !cvq("#cv-a-obj").value) cvq("#cv-a-obj").value = t.objective;
    if (t) { cvq("#cv-a-obj").value = t.objective; cvq("#cv-a-obj").dispatchEvent(new Event("change")); }
  });
}

const CV_AGENT_STEPS = [["profile", "Basic profile"], ["language", "Language & voice"], ["conversation", "Conversation"],
  ["context", "Customer context"], ["actions", "Actions"], ["guardrails", "Guardrails"], ["test", "Test & publish"]];

async function renderCvAgent(body) {
  if (!body.querySelector(".cv-steps")) body.innerHTML = skeleton("table", 8);
  try {
    const [cat, d] = await Promise.all([cvCat(), api(`${cvApi()}/agents/${cv.agentId}`)]);
    cv.agent = d;
    cv.agentName = d.agent.name;
    renderCrumbs();
    const a = d.agent;
    const v = d.versions[0];
    const published = d.versions.find((x) => x.status === "PUBLISHED");
    const canEdit = canFeature(`${cvPfx()}-studio`, "edit_agents") && a.status !== "ARCHIVED";
    const locked = ["PENDING_APPROVAL", "APPROVED"].includes(v.status);
    const editable = canEdit && !locked;
    const step = cv.agentStep;
    let banner = "";
    if (a.status === "ARCHIVED") banner = `<div class="cv-banner bad">This agent is archived. It cannot be edited or used by new campaigns.</div>`;
    else if (v.status === "PENDING_APPROVAL") banner = `<div class="cv-banner warn">v${v.version_no} is waiting for approval and is read-only. Approve or reject it under <strong>Test &amp; publish</strong>.</div>`;
    else if (v.status === "APPROVED") banner = `<div class="cv-banner">v${v.version_no} is approved. Publish it under <strong>Test &amp; publish</strong> to make it available to campaigns.</div>`;
    else if (v.status !== "DRAFT" && published) banner = `<div class="cv-banner">v${published.version_no} is published${d.campaigns.length ? ` and used by ${d.campaigns.length} campaign${d.campaigns.length > 1 ? "s" : ""}` : ""}. Saving any change creates draft v${v.version_no + 1}; campaigns stay on v${published.version_no}.</div>`;
    else if (v.status === "REJECTED") banner = `<div class="cv-banner bad">v${v.version_no} was rejected by ${esc(v.decided_by)}: “${esc(v.decision_note || "")}”. Saving a change creates a new draft.</div>`;
    const offers = cvKind() === "OFFERS";
    const stepMap = offers
      ? { language: "profile", talk_track: "conversation", data_mapping: "fields", disclosure: "fields", intent_confirmation: "intent", outcome_write: "outcomes", tested: "test" }
      : { language: "language", instructions: "conversation", fields: "context", actions: "actions", guardrails: "guardrails", tested: "test" };
    const failing = new Set(v.checklist.filter((c) => !c.ok).map((c) => stepMap[c.key]));
    const done = new Set(v.checklist.filter((c) => c.ok).map((c) => stepMap[c.key]).filter((k) => k && !failing.has(k)));
    if (!offers) done.add("profile");
    body.innerHTML = `
      <div class="card" style="margin-bottom:14px">
        <div class="card-head" style="margin:0"><div>
          <h2 style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">${esc(a.name)} ${cvBadge(a.status)}</h2>
          <p class="hint">${esc(a.template_label)} · ${esc(a.objective_label)} · ${esc(a.product_names.join(", "))}</p></div>
          <div class="btn-row">
            <span class="muted" style="font-size:12px">Working on <strong class="mono">v${v.version_no}</strong> · ${esc(humanize(v.status))}${published && published.version_id !== v.version_id ? ` · published v${published.version_no}` : ""}</span>
            <button class="btn btn-quiet btn-sm" data-cv-back-agents="1">All agents</button>
            ${canFeature(`${cvPfx()}-studio`, "edit_agents") ? `<button class="btn btn-quiet btn-sm" data-cv-clone="${esc(a.agent_id)}">Clone</button>` : ""}
          </div></div>
      </div>
      ${banner}
      ${cvSteps(offers ? OF_AGENT_STEPS : CV_AGENT_STEPS, step, "data-cv-agent-step", done)}
      <div id="cv-agent-step-body">${offers ? ofAgentStep(step, cat, d, v, editable) : cvAgentStep(step, cat, d, v, editable)}</div>`;
    if (step === "test") (offers ? ofLoadTestProfiles(a, v) : cvLoadTestCustomers(a));
  } catch (e) { body.innerHTML = errorCard(e, `${cvPfx()}-studio`); }
}

function cvSaveRow(editable, label = "Save") {
  return editable ? `<div class="full btn-row"><button class="btn" type="submit">${esc(label)}</button>
    <span class="hint">Saving updates the draft version; nothing reaches campaigns until it is approved and published.</span></div>` : "";
}

function cvAgentStep(step, cat, d, v, editable) {
  const a = d.agent;
  const cfg = v.config;
  const dis = editable ? "" : "disabled";
  if (step === "profile") {
    return `<div class="card"><div class="card-head"><div><h2>Basic profile</h2><p class="hint">Identity and intended collections use case.</p></div></div>
      <form data-form="x-cv-profile" class="form-grid">${cvProfileFields(cat, { ...a }, { disabled: !canFeature(`${cvPfx()}-studio`, "edit_agents") || a.status === "ARCHIVED" })}
      ${canFeature(`${cvPfx()}-studio`, "edit_agents") && a.status !== "ARCHIVED" ? `<div class="full btn-row"><button class="btn" type="submit">Save profile</button></div>` : ""}</form></div>`;
  }
  if (step === "language") {
    const L = cfg.language || {};
    const others = cat.languages.filter((x) => x.code !== L.primary);
    return `<div class="card"><div class="card-head"><div><h2>Language and voice</h2><p class="hint">Only bank-enabled languages and pre-integrated voices. Model, pitch and speech-provider settings stay with the platform team.</p></div></div>
      <form data-form="x-cv-language" class="form-grid">
        <div class="field"><label for="cv-l-p">Primary language</label><select id="cv-l-p" name="primary" ${dis}>${cvOpts(cat.languages, L.primary)}</select></div>
        <div class="field"><label for="cv-l-h">Language handling</label><select id="cv-l-h" name="handling" ${dis}>${cvOpts(cat.language_handling, L.handling)}</select></div>
        <div class="field full"><label>Additional languages <span class="muted">(optional)</span></label>${cvChecks("additional", others, L.additional, { disabled: !editable })}</div>
        <div class="field"><label for="cv-l-v">Voice</label><select id="cv-l-v" name="voice" ${dis}>${cvOpts(cat.voices, L.voice)}</select><span class="hint">Sample preview is not available in this demo.</span></div>
        <div class="field"><label for="cv-l-s">Speaking style</label><select id="cv-l-s" name="style" ${dis}>${cvOpts(cat.styles, L.style)}</select></div>
        <div class="field"><label for="cv-l-sp">Speaking speed</label><select id="cv-l-sp" name="speed" ${dis}>${cvOpts(cat.speeds, L.speed || "NORMAL")}</select></div>
        ${cvSaveRow(editable)}</form></div>`;
  }
  if (step === "conversation") {
    const st = cfg.stages || {};
    return `<div class="card"><div class="card-head"><div><h2>Conversation instructions</h2><p class="hint">The six stages are fixed and run in order. Edit what the agent says and does at each one.</p></div></div>
      <form data-form="x-cv-conversation" class="form-grid">
        ${cat.stages.map((s, i) => `<div class="field full"><label for="cv-st-${s.key}">${i + 1}. ${esc(s.label)}</label>
          <span class="hint" style="margin:-2px 0 4px">${esc(s.stage)}</span>
          <textarea id="cv-st-${s.key}" name="${s.key}" rows="3" maxlength="3000" required ${dis}>${esc(st[s.key] || "")}</textarea></div>`).join("")}
        <div class="field full"><label for="cv-st-extra">Additional instructions <span class="muted">(optional; must not conflict with bank policy)</span></label>
          <textarea id="cv-st-extra" name="additional_instructions" rows="2" maxlength="3000" ${dis}>${esc(cfg.additional_instructions || "")}</textarea></div>
        <div class="field full"><label for="cv-st-doc">Approved FAQ / policy document <span class="muted">(optional)</span></label>
          <input id="cv-st-doc" type="file" disabled /><span class="hint">Knowledge retrieval is not enabled in this V1 demo, so documents cannot be attached.</span></div>
        ${cvSaveRow(editable, "Save instructions")}</form></div>`;
  }
  if (step === "context") {
    const t = cat.templates.find((x) => x.code === a.template);
    const locked = [...cat.required_identity, ...cat.required_account, ...(t?.required_fields || [])];
    const sel = cfg.cms_fields || [];
    const allFields = cat.field_groups.flatMap((g) => g.fields);
    return `<div class="card"><div class="card-head"><div><h2>Customer context (CMS fields)</h2><p class="hint">Choose which mapped fields the agent may read on a call. Data is read-only; it changes only through approved actions.</p></div></div>
      <form data-form="x-cv-context" class="form-grid">
        <div class="field full"><label>CMS connection</label><div class="mono" style="font-size:12.5px">Unstop Core CMS · local demo · ${badge("CONNECTED", "ok")}</div></div>
        ${cat.field_groups.map((g) => `<div class="field full"><label>${esc(g.label)} fields</label>${cvChecks("cms_fields", g.fields, sel, { locked: locked.filter((x) => g.fields.some((f) => f.code === x)), disabled: !editable })}</div>`).join("")}
        <div class="field full"><label>Selected field access</label><div class="chips">${[...new Set([...sel, ...locked])].map((c) => `<span class="chip" style="padding-right:10px">${esc(cvLabel(allFields, c))}</span>`).join("")}</div>
          <span class="hint">Sensitive fields (full mobile, date of birth, PAN, card number) are excluded by bank policy and cannot be exposed.</span></div>
        ${cvSaveRow(editable)}</form></div>`;
  }
  if (step === "actions") {
    const need = ["FETCH_DUES", "ESCALATE", ...(["OBTAIN_PTP", "BROKEN_PTP"].includes(a.objective) || a.template.includes("PTP") ? ["RECORD_PTP"] : [])];
    const sel = cfg.actions || [];
    const sub = Object.fromEntries(cat.actions.map((x) => [x.code, `<span class="cv-tag ${x.write ? "write" : ""}">${x.write ? "write" : "read"}</span>${x.approval ? ` ${esc(x.approval)}` : ""}${x.channel ? ` · ${esc(x.channel)}` : ""}`]));
    return `<div class="card"><div class="card-head"><div><h2>Actions and permissions</h2><p class="hint">Pick from the platform action catalogue. Each action has fixed validation, audit logging and error handling; write actions are idempotent.</p></div></div>
      <form data-form="x-cv-actions" class="form-grid">
        <div class="field full">${cvChecks("actions", cat.actions, sel, { locked: need, disabled: !editable, sub })}</div>
        <div class="field full"><label>Action permission summary</label>
          <div class="effect-box">${cat.actions.filter((x) => sel.includes(x.code) || need.includes(x.code)).map((x) => `<div class="list-row"><span>${esc(x.label)}</span><span class="muted">${x.approval ? esc(x.approval) : "No approval needed"}</span></div>`).join("")}
          <div class="list-row"><span>Flag customer vulnerability</span><span class="muted">Always on (mandatory care guardrail)</span></div></div></div>
        ${cvSaveRow(editable)}</form></div>`;
  }
  if (step === "guardrails") {
    const g = cfg.guardrails || {};
    return `<div class="card"><div class="card-head"><div><h2>Guardrails and escalation</h2><p class="hint">Mandatory restrictions are enforced centrally and cannot be switched off here.</p></div></div>
      <form data-form="x-cv-guardrails" class="form-grid">
        <div class="field"><label for="cv-g-p">Policy profile</label><select id="cv-g-p" name="policy_profile" ${dis}>${cvOpts(cat.policy_profiles, g.policy_profile)}</select></div>
        <div class="field"><label>Verification before disclosure</label><label class="switch"><input type="checkbox" checked disabled /> Enforced by bank policy</label></div>
        <div class="field full"><label>Prohibited behaviour</label><ul class="cv-checklist">${cat.prohibited.map((p) => `<li class="no"><span class="mark">✕</span><span>${esc(p)}</span></li>`).join("")}</ul></div>
        <div class="field full"><label>Escalation triggers</label>${cvChecks("escalation_triggers", cat.triggers, g.escalation_triggers, { locked: cat.mandatory_triggers, disabled: !editable })}</div>
        <div class="field"><label for="cv-g-d">Escalation destination</label><select id="cv-g-d" name="escalation_destination" ${dis}>${cvOpts(cat.destinations, g.escalation_destination)}</select></div>
        <div class="field"><label for="cv-g-l">Low-confidence fallback</label><select id="cv-g-l" name="low_confidence" ${dis}>${cvOpts(cat.low_confidence, g.low_confidence)}</select></div>
        <div class="field"><label for="cv-g-f">Action failure fallback</label><select id="cv-g-f" name="action_failure" ${dis}>${cvOpts(cat.action_failure, g.action_failure)}</select></div>
        ${cvSaveRow(editable)}</form></div>`;
  }
  return cvTestStep(cat, d, v);
}

function cvTranscript(test) {
  if (!test) return `<p class="hint">No simulation has been run on this version yet.</p>`;
  return `<div class="hint" style="margin-bottom:8px">${esc(test.scenario_label)} · ${esc(test.test_customer)} · ${esc(cvLabel(cv.cat.languages, test.language))} ·
      engine ${esc(humanize(test.engine || ""))}${test.model_error ? ` · model unavailable, fell back to the rules router (${esc(test.model_error)})` : ""} · run by ${esc(test.run_by || "")}</div>
    <div class="transcript">${(test.transcript || []).map((t) => `<div class="bubble ${t.speaker}"><div class="who">${t.speaker === "AGENT" ? "Agent" : "Customer"}</div>${esc(t.text)}</div>`).join("")}</div>`;
}

function cvActionResults(test) {
  const acts = test?.actions || [];
  if (!acts.length) return `<p class="hint">No actions were attempted.</p>`;
  return `<div class="table-wrap"><table class="data"><thead><tr><th>Action</th><th>Parameters / result</th><th>Outcome</th></tr></thead><tbody>
    ${acts.map((x) => {
      const r = x.result || {};
      const ok = r.ok !== false;
      const facts = Object.entries(r).filter(([k, val]) => !["ok", "dry_run", "message", "tool"].includes(k) && val !== null && typeof val !== "object")
        .map(([k, val]) => `${humanize(k)}: ${k.endsWith("_paise") ? money(val) : val}`).join(" · ");
      return `<tr><td class="mono">${esc(x.tool)}</td><td style="font-size:12px">${esc(facts || r.message || "—")}</td>
        <td>${ok ? badge(r.dry_run ? "Dry run OK" : "Success", "ok") : badge("Failed", "bad")}${!ok && r.message ? `<div class="muted" style="font-size:11px">${esc(r.message)}</div>` : ""}</td></tr>`;
    }).join("")}</tbody></table></div><p class="hint">Test runs validate each action but write nothing. Parameters are masked where sensitive.</p>`;
}

function cvChecklistCard(v) {
  return `<div class="card"><div class="card-head"><h2>Validation checklist</h2></div>
    <ul class="cv-checklist">${v.checklist.map((c) => `<li class="${c.ok ? "" : "no"}"><span class="mark">${c.ok ? "✓" : "!"}</span><span>${esc(c.label)}${c.detail ? `<div class="muted" style="font-size:11.5px">${esc(c.detail)}</div>` : ""}</span></li>`).join("")}</ul></div>`;
}

function cvApprovalCard(d, v) {
  const a = d.agent;
  const me = currentActor();
  const canEdit = canFeature(`${cvPfx()}-studio`, "edit_agents") && a.status !== "ARCHIVED";
  const canApprove = canFeature(`${cvPfx()}-studio`, "approve_agents");
  const canPublish = canFeature(`${cvPfx()}-studio`, "publish_agents");
  const allOk = v.checklist.every((c) => c.ok);
  let approval;
  if (v.status === "DRAFT") {
    approval = canEdit ? `<form data-form="x-cv-submit" class="form-grid" data-version="${esc(v.version_id)}">
      <div class="field full"><label for="cv-notes">Version notes</label><textarea id="cv-notes" name="notes" rows="2" maxlength="500" required placeholder="What changed in this version and why">${esc(v.version_notes || "")}</textarea></div>
      <div class="full btn-row"><button class="btn" type="submit" ${allOk ? "" : "disabled"} title="${allOk ? "" : "Complete the checklist first"}">Submit for approval</button>
      ${allOk ? "" : `<span class="hint">Complete every checklist item to submit.</span>`}</div></form>` : `<p class="hint">Draft — your role cannot submit.</p>`;
  } else if (v.status === "PENDING_APPROVAL") {
    const own = v.submitted_by === me;
    approval = `<div class="list-row"><span class="k">Submitted by</span><span class="v">${esc(v.submitted_by)} · ${shortDateTime(v.submitted_at)}</span></div>
      <div class="list-row"><span class="k">Version notes</span><span class="v">${esc(v.version_notes || "")}</span></div>
      <div class="btn-row" style="margin-top:10px">${canApprove && !own ? `<button class="btn btn-sm" data-cv-approve="${esc(v.version_id)}">Approve</button><button class="btn btn-danger btn-sm" data-cv-reject="${esc(v.version_id)}">Reject</button>`
        : `<span class="hint">${own ? "You submitted this version; another approver must decide." : "Your role cannot approve agent versions."}</span>`}</div>`;
  } else if (v.status === "APPROVED") {
    approval = `<div class="list-row"><span class="k">Approved by</span><span class="v">${esc(v.decided_by)} · ${shortDateTime(v.decided_at)}</span></div>
      <div class="btn-row" style="margin-top:10px">${canPublish ? `<button class="btn btn-sm" data-cv-publish="${esc(v.version_id)}">Publish v${v.version_no}</button>` : `<span class="hint">Your role cannot publish.</span>`}</div>`;
  } else {
    approval = `<div class="list-row"><span class="k">Status</span><span class="v">${esc(humanize(v.status))}</span></div>
      ${v.published_by ? `<div class="list-row"><span class="k">Published by</span><span class="v">${esc(v.published_by)} · ${shortDateTime(v.published_at)}</span></div>` : ""}
      <p class="hint">Edit any step to start a new draft version.</p>`;
  }
  return `<div class="card"><div class="card-head"><h2>Approval</h2>${cvBadge(v.status)}</div>${approval}</div>`;
}

function cvVersionsCard(d) {
  return `<div class="card"><div class="card-head"><h2>Versions</h2></div>
    <div class="table-wrap"><table class="data"><thead><tr><th>Version</th><th>Status</th><th>Notes</th><th>Approved by</th></tr></thead><tbody>
    ${d.versions.map((x) => `<tr><td class="mono strong">v${x.version_no}</td><td>${cvBadge(x.status)}</td><td style="font-size:12px">${esc(x.version_notes || "—")}${x.decision_note ? `<div class="muted">“${esc(x.decision_note)}”</div>` : ""}</td><td class="mono" style="font-size:12px">${esc(x.decided_by || "—")}</td></tr>`).join("")}
    </tbody></table></div>
    ${d.campaigns.length ? `<p class="hint" style="margin-top:8px">Used by: ${d.campaigns.map((c) => `${esc(c.name)} (${esc(humanize(c.status))})`).join(", ")}</p>` : ""}</div>`;
}

function cvTestStep(cat, d, v) {
  const a = d.agent;
  const me = currentActor();
  const canEdit = canFeature(`${cvPfx()}-studio`, "edit_agents") && a.status !== "ARCHIVED";
  const canApprove = canFeature(`${cvPfx()}-studio`, "approve_agents");
  const canPublish = canFeature(`${cvPfx()}-studio`, "publish_agents");
  const L = v.config.language || {};
  const langs = [L.primary, ...(L.additional || [])].map((c) => ({ code: c, label: cvLabel(cat.languages, c) }));
  const allOk = v.checklist.every((c) => c.ok);
  let approval = "";
  if (v.status === "DRAFT") {
    approval = canEdit ? `<form data-form="x-cv-submit" class="form-grid" data-version="${esc(v.version_id)}">
      <div class="field full"><label for="cv-notes">Version notes</label><textarea id="cv-notes" name="notes" rows="2" maxlength="500" required placeholder="What changed in this version and why">${esc(v.version_notes || "")}</textarea></div>
      <div class="full btn-row"><button class="btn" type="submit" ${allOk ? "" : "disabled"} title="${allOk ? "" : "Complete the checklist first"}">Submit for approval</button>
      ${allOk ? "" : `<span class="hint">Complete every checklist item to submit.</span>`}</div></form>` : `<p class="hint">Draft — your role cannot submit.</p>`;
  } else if (v.status === "PENDING_APPROVAL") {
    const own = v.submitted_by === me;
    approval = `<div class="list-row"><span class="k">Submitted by</span><span class="v">${esc(v.submitted_by)} · ${shortDateTime(v.submitted_at)}</span></div>
      <div class="list-row"><span class="k">Version notes</span><span class="v">${esc(v.version_notes || "")}</span></div>
      <div class="btn-row" style="margin-top:10px">${canApprove && !own ? `<button class="btn btn-sm" data-cv-approve="${esc(v.version_id)}">Approve</button><button class="btn btn-danger btn-sm" data-cv-reject="${esc(v.version_id)}">Reject</button>`
        : `<span class="hint">${own ? "You submitted this version; another approver must decide." : "Your role cannot approve agent versions."}</span>`}</div>`;
  } else if (v.status === "APPROVED") {
    approval = `<div class="list-row"><span class="k">Approved by</span><span class="v">${esc(v.decided_by)} · ${shortDateTime(v.decided_at)}</span></div>
      <div class="btn-row" style="margin-top:10px">${canPublish ? `<button class="btn btn-sm" data-cv-publish="${esc(v.version_id)}">Publish v${v.version_no}</button>` : `<span class="hint">Your role cannot publish.</span>`}</div>`;
  } else {
    approval = `<div class="list-row"><span class="k">Status</span><span class="v">${esc(humanize(v.status))}</span></div>
      ${v.published_by ? `<div class="list-row"><span class="k">Published by</span><span class="v">${esc(v.published_by)} · ${shortDateTime(v.published_at)}</span></div>` : ""}
      <p class="hint">Edit any step to start a new draft version.</p>`;
  }
  return `<div class="two-col">
    <div class="grid" style="gap:14px">
      <div class="card"><div class="card-head"><div><h2>Run a simulation</h2><p class="hint">A scripted customer talks to this exact version through the real agent runtime.</p></div></div>
        <form data-form="x-cv-test" class="form-grid" data-version="${esc(v.version_id)}">
          <div class="field"><label for="cv-t-s">Test scenario</label><select id="cv-t-s" name="scenario" required>${cvOpts(cat.scenarios, cv.lastScenario || "WILLING_TO_PAY")}</select></div>
          <div class="field"><label for="cv-t-l">Test language</label><select id="cv-t-l" name="language" required>${cvOpts(langs, L.primary)}</select></div>
          <div class="field full"><label for="cv-t-c">Test customer</label><select id="cv-t-c" name="account_id" required><option value="">Loading approved test profiles…</option></select>
            <span class="hint">Only bank-provided test profiles on this agent's loan products.</span></div>
          <div class="full btn-row">${canEdit && v.status === "DRAFT" ? `<button class="btn" type="submit">Run simulation</button>` : `<span class="hint">${v.status === "DRAFT" ? "Your role cannot run tests." : "Tests run on draft versions."}</span>`}</div>
        </form></div>
      <div class="card"><div class="card-head"><h2>Transcript</h2>${v.test_runs ? `<span class="muted">${v.test_runs} run${v.test_runs > 1 ? "s" : ""} on v${v.version_no}</span>` : ""}</div><div id="cv-transcript">${cvTranscript(v.last_test)}</div></div>
      <div class="card"><div class="card-head"><h2>Action results</h2></div><div id="cv-actions-res">${cvActionResults(v.last_test)}</div></div>
    </div>
    <div class="grid" style="gap:14px">
      <div class="card"><div class="card-head"><h2>Validation checklist</h2></div>
        <ul class="cv-checklist">${v.checklist.map((c) => `<li class="${c.ok ? "" : "no"}"><span class="mark">${c.ok ? "✓" : "!"}</span><span>${esc(c.label)}${c.detail ? `<div class="muted" style="font-size:11.5px">${esc(c.detail)}</div>` : ""}</span></li>`).join("")}</ul></div>
      <div class="card"><div class="card-head"><h2>Approval</h2>${cvBadge(v.status)}</div>${approval}</div>
      <div class="card"><div class="card-head"><h2>Versions</h2></div>
        <div class="table-wrap"><table class="data"><thead><tr><th>Version</th><th>Status</th><th>Notes</th><th>Approved by</th></tr></thead><tbody>
        ${d.versions.map((x) => `<tr><td class="mono strong">v${x.version_no}</td><td>${cvBadge(x.status)}</td><td style="font-size:12px">${esc(x.version_notes || "—")}${x.decision_note ? `<div class="muted">“${esc(x.decision_note)}”</div>` : ""}</td><td class="mono" style="font-size:12px">${esc(x.decided_by || "—")}</td></tr>`).join("")}
        </tbody></table></div>
        ${d.campaigns.length ? `<p class="hint" style="margin-top:8px">Used by: ${d.campaigns.map((c) => `${esc(c.name)} (${esc(humanize(c.status))})`).join(", ")}</p>` : ""}</div>
    </div></div>`;
}

async function cvLoadTestCustomers(a) {
  const sel = cvq("#cv-t-c");
  if (!sel) return;
  try {
    const out = await api(`${cvApi()}/test-customers?program_ids=${encodeURIComponent((a.products || []).join(","))}`);
    sel.innerHTML = (out.items || []).map((x) => `<option value="${esc(x.account_id)}" ${x.account_id === cv.lastTestAccount ? "selected" : ""}>${esc(x.label)}</option>`).join("")
      || `<option value="">No overdue test profiles on these products</option>`;
    window.upgradeDlsSelects?.(sel.parentElement);
  } catch { sel.innerHTML = `<option value="">Could not load test profiles</option>`; }
}

/* ---------------- Agent Studio events ---------------- */

document.addEventListener("input", (e) => {
  if (e.target.id === "cv-agent-q") {
    clearTimeout(cv.qTimer);
    cv.qTimer = setTimeout(() => { cv.agentFilters.q = e.target.value.trim(); renderCvStudio().then(() => { const i = cvq("#cv-agent-q"); if (i) { i.focus(); i.setSelectionRange(i.value.length, i.value.length); } }); }, 250);
  }
});

document.addEventListener("change", (e) => {
  if (e.target.id === "cv-agent-status") { cv.agentFilters.status = e.target.value; renderCvStudio(); }
});

document.addEventListener("click", async (e) => {
  const t = e.target;
  if (t.closest("[data-cv-create-agent]")) { cv.creating = true; cv.agentId = null; return renderCvStudio(); }
  if (t.closest("[data-cv-back-agents]")) { e.preventDefault(); cv.creating = false; cv.agentId = null; renderCrumbs(); return renderCvStudio(); }
  const open = t.closest("[data-cv-agent]");
  if (open) { e.preventDefault(); cv.agentId = open.dataset.cvAgent; cv.agentStep = "profile"; return renderCvStudio(); }
  const step = t.closest("[data-cv-agent-step]");
  if (step) { cv.agentStep = step.dataset.cvAgentStep; return renderCvStudio(); }
  const clone = t.closest("[data-cv-clone]");
  if (clone) {
    const out = await cvCall(`${cvApi()}/agents/${clone.dataset.cvClone}/clone`, "POST", {}, "Agent cloned as a new draft.");
    if (out) { cv.agentId = out.agent.agent_id; cv.agentStep = "profile"; renderCvStudio(); }
    return;
  }
  const arch = t.closest("[data-cv-archive]");
  if (arch) {
    const { confirmed } = await confirmDialog({ title: "Archive agent", message: "An archived agent cannot be edited or selected for new campaigns. Agents used by unfinished campaigns cannot be archived.", confirmLabel: "Archive", danger: true });
    if (!confirmed) return;
    if (await cvCall(`${cvApi()}/agents/${arch.dataset.cvArchive}/archive`, "POST", {}, "Agent archived.")) renderCvStudio();
    return;
  }
  const ap = t.closest("[data-cv-approve]");
  if (ap) {
    if (await cvCall(`${cvApi()}/versions/${ap.dataset.cvApprove}/decision`, "POST", { decision: "APPROVE" }, "Version approved. Publish it to make it available.")) renderCvStudio();
    return;
  }
  const rj = t.closest("[data-cv-reject]");
  if (rj) {
    const { confirmed, remarks } = await confirmDialog({ title: "Reject version", message: "The maker sees your reason and can change the agent in a new draft.", confirmLabel: "Reject", danger: true, requireRemarks: true, remarksPlaceholder: "Reason for rejection" });
    if (!confirmed) return;
    if (await cvCall(`${cvApi()}/versions/${rj.dataset.cvReject}/decision`, "POST", { decision: "REJECT", note: remarks }, "Version rejected.")) renderCvStudio();
    return;
  }
  const pub = t.closest("[data-cv-publish]");
  if (pub) {
    const { confirmed } = await confirmDialog({ title: "Publish version", message: "This version becomes available for campaign selection. Running campaigns keep the version they were launched with.", confirmLabel: "Publish" });
    if (!confirmed) return;
    if (await cvCall(`${cvApi()}/versions/${pub.dataset.cvPublish}/publish`, "POST", {}, "Version published.")) renderCvStudio();
  }
});

const _handleEnhanceFormCv = window.handleEnhanceForm;
window.handleEnhanceForm = async function handleCvForms(kind, data, form) {
  if (!kind.startsWith("x-cv-") || kind.startsWith("x-cv-camp")) return _handleEnhanceFormCv(kind, data, form);
  const fd = data;
  const btn = form.querySelector('button[type="submit"]');
  const agentPath = cv.agentId ? `${cvApi()}/agents/${cv.agentId}` : null;
  const saveSection = async (section, value, msg = "Saved to the draft version.") => {
    const out = await cvCall(`${agentPath}/config/${section}`, "PUT", { value }, msg);
    if (out) renderCvStudio();
    return out;
  };
  if (kind === "x-cv-create-agent" && cvKind() === "OFFERS") return ofCreateSubmit(form, fd);
  if (kind === "x-cv-create-agent") {
    const products = cvChecked(form, "products");
    if (!products.length) return toast("Choose at least one loan product.", "error");
    const out = await cvCall(`${cvApi()}/agents`, "POST", { name: fd.name, description: fd.description || null, template: fd.template, products, objective: fd.objective, owner_team: fd.owner_team || null }, "Draft agent created from the template.");
    if (out) { cv.creating = false; cv.agentId = out.agent.agent_id; cv.agentStep = "language"; renderCvStudio(); }
    return;
  }
  if (kind === "x-cv-profile") {
    const products = cvChecked(form, "products");
    if (!products.length) return toast("Choose at least one loan product.", "error");
    if (await cvCall(agentPath, "PATCH", { name: fd.name, description: fd.description || null, products, objective: fd.objective, owner_team: fd.owner_team || null }, "Profile saved.")) renderCvStudio();
    return;
  }
  if (kind === "x-cv-language") return saveSection("language", { primary: fd.primary, additional: cvChecked(form, "additional").filter((x) => x !== fd.primary), handling: fd.handling, voice: fd.voice, style: fd.style, speed: fd.speed });
  if (kind === "x-cv-conversation") {
    const stages = Object.fromEntries(cv.cat.stages.map((s) => [s.key, (fd[s.key] || "").trim()]));
    if (Object.values(stages).some((x) => !x)) return toast("Every stage needs an instruction.", "error");
    const ok = await cvCall(`${agentPath}/config/stages`, "PUT", { value: stages });
    if (ok) await saveSection("additional_instructions", (fd.additional_instructions || "").trim(), "Instructions saved to the draft version.");
    return;
  }
  if (kind === "x-cv-context") {
    const fixed = [...form.querySelectorAll('input[name="cms_fields"]:disabled:checked')].map((i) => i.value);
    return saveSection("cms_fields", [...new Set([...fixed, ...cvChecked(form, "cms_fields")])]);
  }
  if (kind === "x-cv-actions") {
    const fixed = [...form.querySelectorAll('input[name="actions"]:disabled:checked')].map((i) => i.value);
    return saveSection("actions", [...new Set([...fixed, ...cvChecked(form, "actions")])]);
  }
  if (kind === "x-cv-guardrails") {
    return saveSection("guardrails", { policy_profile: fd.policy_profile, escalation_triggers: cvChecked(form, "escalation_triggers"), escalation_destination: fd.escalation_destination, low_confidence: fd.low_confidence, action_failure: fd.action_failure });
  }
  if (kind === "x-cv-test") {
    if (!fd.account_id) return toast("Choose a test customer.", "error");
    cv.lastScenario = fd.scenario; cv.lastTestAccount = fd.account_id;
    if (btn) { btn.disabled = true; btn.textContent = "Running conversation…"; }
    cvq("#cv-transcript").innerHTML = `<p class="hint">The scripted customer is talking to the agent. This takes a few seconds per turn.</p>`;
    const out = await cvCall(`${cvApi()}/versions/${form.dataset.version}/test`, "POST", fd, "Simulation finished.");
    if (out) renderCvStudio();
    else if (btn) { btn.disabled = false; btn.textContent = "Run simulation"; }
    return;
  }
  if (kind === "x-cv-submit") {
    if (await cvCall(`${cvApi()}/versions/${form.dataset.version}/submit`, "POST", { notes: fd.notes }, "Submitted for approval.")) renderCvStudio();
    return;
  }
  return _handleEnhanceFormCv(kind, data, form);
};

/* breadcrumbs for the open agent / campaign */
const _renderCrumbsCv = renderCrumbs;
renderCrumbs = function renderCrumbsCvs() {
  _renderCrumbsCv();
  const host = $("#crumbs");
  if (!host) return;
  let tail = "";
  if (state.view === "cv-studio" && (cv.agentId || cv.creating)) tail = cv.creating ? "New agent" : (cv.agentName || "Agent");
  if (state.view === "cv-campaigns" && cv.campaignId) tail = cv.campaignId === "new" ? "New campaign" : (cv.campaignName || "Campaign");
  if (state.view === `${cvPfx()}-monitor` && cv.monitorId) tail = cv.monitorName || "Campaign";
  if (!tail) return;
  const { label } = viewMeta(state.view);
  const here = host.querySelector(".here");
  if (here && here.textContent === label) {
    here.outerHTML = `<a href="#/${esc(state.view)}" data-cv-crumb-root="1">${esc(label)}</a><span class="sep">/</span><span class="here">${esc(tail)}</span>`;
  }
  document.title = `${tail} — Unstop`;
};

document.addEventListener("click", (e) => {
  if (!e.target.closest("[data-cv-crumb-root]")) return;
  e.preventDefault();
  if (state.view === "cv-studio") { cv.agentId = null; cv.creating = false; renderCvStudio(); }
  if (state.view === "cv-campaigns") { cv.campaignId = null; renderCvCampaigns(); }
  if (state.view === `${cvPfx()}-monitor`) { cv.monitorId = null; renderCvMonitor(); }
  renderCrumbs();
});
