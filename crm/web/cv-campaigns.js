/* Collections Voice — Campaign Manager (B1–B6), Live Monitoring (B7) and Bank Settings (C1).
   Loaded after cv-studio.js, whose helpers (cv, cvCat, cvOpts, cvChecks, cvCall…) it uses. */

const CAMP_STEPS = [["details", "Campaign details"], ["audience", "Audience"], ["strategy", "Calling strategy"],
  ["review", "Review"], ["approval", "Approval & launch"]];
/* Campaigns (collections and offers) have no review or approval step: a Launch button in the header
   refreshes the audience, checks validation and starts calling. */
const CV_CAMP_STEPS = CAMP_STEPS.slice(0, 3);
const cvCampSteps = () => CV_CAMP_STEPS;
const CAMP_EDITABLE = ["DRAFT", "REJECTED", "APPROVED"];
const LAUNCHED = ["SCHEDULED", "RUNNING", "PAUSED", "COMPLETED", "STOPPED"];

/* Campaigns holds the list, each campaign's configuration and, once launched, its monitoring. */
VIEW_LOADERS["cv-campaigns"] = VIEW_LOADERS["of-campaigns"] = () => { if (!state.actorSwitching) { cv.campaignId = null; cv.monitorId = null; } renderCvCampaigns(); };

const rupees = (p) => (p === null || p === undefined || p === "" ? "" : String(Math.round(Number(p) / 100)));
const toPaise = (r) => Math.round(Number(String(r).replace(/,/g, "")) * 100);

/* ---------------- campaign list ---------------- */

async function renderCvCampaigns() {
  const body = $(`#${cvPfx()}-campaigns-body`);
  if (!body) return;
  if (cv.monitorId) return renderCvCampaignMonitor(body);
  if (cv.campaignId) return renderCvCampaign(body);
  body.innerHTML = skeleton("table", 6);
  try {
    await cvCat();
    const f = cv.campaignFilters;
    const q = new URLSearchParams();
    if (f.status) q.set("status", f.status);
    if (f.q) q.set("q", f.q);
    if (f.offer_type) q.set("offer_type", f.offer_type);
    const [list, ov] = await Promise.all([api(`${cvApi()}/campaigns?${q}`), api(`${cvApi()}/overview`).catch(() => null)]);
    const offers = cvKind() === "OFFERS";
    const canEdit = canFeature(`${cvPfx()}-campaigns`, "edit_campaigns");
    const canLaunch = canFeature(`${cvPfx()}-campaigns`, "launch_campaigns");
    const items = list.items || [];
    const statuses = ["DRAFT", "PENDING_APPROVAL", "APPROVED", "SCHEDULED", "RUNNING", "PAUSED", "COMPLETED", "STOPPED", "REJECTED"];
    body.innerHTML = `${ov ? cvOverviewKpis(ov, offers) : ""}
      <div class="card" style="padding:0">
        <div class="toolbar" style="padding:12px 14px;flex-wrap:wrap;gap:8px">
          <input id="cv-camp-q" class="search-input" type="search" placeholder="Search campaigns by name" value="${esc(f.q || "")}" style="max-width:280px" aria-label="Search campaigns" />
          ${offers ? `<select id="cv-camp-type" aria-label="Product type" style="max-width:220px">${cvOpts(cv.cat.offer_types, f.offer_type, "All product types")}</select>` : ""}
          <select id="cv-camp-status" aria-label="Campaign status" style="max-width:200px">${cvOpts(statuses.map((s) => ({ code: s, label: humanize(s) })), f.status, "All statuses")}</select>
          <div class="btn-row" style="margin-left:auto">${canEdit ? `<button class="btn btn-sm" data-cv-new-campaign="1">Create campaign</button>` : ""}</div>
        </div>
        <div class="table-wrap"><table class="data">
          <thead><tr><th>Campaign</th><th>Agent and version</th><th class="num">${offers ? "Eligible" : "Audience"}</th>${offers ? "<th>Accepted / Declined / Deferred</th>" : ""}<th>Scheduled period</th><th>Status</th><th></th></tr></thead>
          <tbody>${items.map((c) => `<tr>
            <td><a href="#/${cvPfx()}-campaigns" class="strong" data-cv-campaign="${esc(c.campaign_id)}">${esc(c.name)}</a><div class="muted" style="font-size:11px">${offers ? `${esc(c.offer_type_label || "")} · ${esc(c.offer_program || "")} · ${esc(c.product)}` : `${esc(c.product)} · ${esc(c.objective_label)}`}${c.priority === "HIGH" ? " · High priority" : ""}</div></td>
            <td>${esc(c.agent_name || "—")} <span class="mono muted">v${c.agent_version_no ?? "—"}</span></td>
            <td class="num">${c.audience_size ?? "—"}</td>
            ${offers ? `<td class="mono">${c.intents?.ACCEPTED ?? 0} / ${c.intents?.DECLINED ?? 0} / ${c.intents?.DEFERRED ?? 0}</td>` : ""}
            <td class="muted">${shortDate(c.start_date)} – ${shortDate(c.end_date)}</td>
            <td>${cvBadge(c.status)}</td>
            <td><div class="btn-row" style="justify-content:flex-end">
              <button class="btn btn-secondary btn-sm" data-cv-campaign="${esc(c.campaign_id)}">Open</button>
              ${LAUNCHED.includes(c.status) ? `<button class="btn btn-quiet btn-sm" data-cv-monitor="${esc(c.campaign_id)}">Monitor</button>` : ""}
              ${canLaunch && ["RUNNING", "SCHEDULED"].includes(c.status) ? `<button class="btn btn-quiet btn-sm" data-cv-state="PAUSE" data-id="${esc(c.campaign_id)}">Pause</button>` : ""}
              ${canLaunch && c.status === "PAUSED" ? `<button class="btn btn-quiet btn-sm" data-cv-state="RESUME" data-id="${esc(c.campaign_id)}">Resume</button>` : ""}
              ${canLaunch && ["RUNNING", "SCHEDULED", "PAUSED"].includes(c.status) ? `<button class="btn btn-quiet btn-sm" data-cv-state="STOP" data-id="${esc(c.campaign_id)}">Stop</button>` : ""}
            </div></td></tr>`).join("") || `<tr><td colspan="${offers ? 7 : 6}">${emptyCta({ icon: "phone", title: f.q || f.status ? "No campaigns match" : "No campaigns yet",
              text: "A campaign calls a CMS segment with a published agent, inside your calling strategy and bank policy.",
              cta: canEdit ? `<button class="btn btn-sm" data-cv-new-campaign="1">Create campaign</button>` : "" })}</td></tr>`}</tbody>
        </table></div>
      </div>`;
  } catch (e) { body.innerHTML = errorCard(e, `${cvPfx()}-campaigns`); }
}

/* ---------------- campaign editor ---------------- */

async function renderCvCampaign(body) {
  if (!body.querySelector(".cv-steps")) body.innerHTML = skeleton("table", 8);
  try {
    const cat = await cvCat();
    const agents = (await api(`${cvApi()}/agents`)).items.filter((a) => a.published_version_id && a.status !== "ARCHIVED");
    let c;
    if (cv.campaignId === "new" && cv.camp && !cv.camp.campaign_id && cv.workingFor === "new") {
      c = cv.camp;                       // keep the unsaved draft across re-renders
    } else if (cv.campaignId === "new") {
      c = { status: "DRAFT", priority: "NORMAL", owner: currentActor(), start_date: new Date().toISOString().slice(0, 10),
            end_date: new Date(Date.now() + 14 * 864e5).toISOString().slice(0, 10), audience: { logic: "AND", filters: [], exclusions: [] },
            strategy: structuredClone(cat.default_strategy) };
      if (cvKind() === "OFFERS") {
        const p = (cat.programs || [])[0];
        Object.assign(c, { offer_type: p?.offer_type, offer_program: p?.policy_code, program_id: p?.program_id, objective: "PRESENT_OFFER" });
      }
      cv.campaignStep = "details";
    } else {
      c = await api(`${cvApi()}/campaigns/${cv.campaignId}`);
    }
    cv.camp = c;
    cv.campaignName = c.name;
    renderCrumbs();
    if (cv.workingFor !== (c.campaign_id || "new")) {
      cv.aud = structuredClone(c.audience || { logic: "AND", filters: [], exclusions: [] });
      cv.strat = structuredClone(c.strategy || cat.default_strategy);
      cv.workingFor = c.campaign_id || "new";
      cv.preview = c.last_preview || null;
    }
    const editable = CAMP_EDITABLE.includes(c.status) && canFeature(`${cvPfx()}-campaigns`, "edit_campaigns");
    if (!cvCampSteps().some(([k]) => k === cv.campaignStep)) cv.campaignStep = "details";
    const step = cv.campaignStep;
    const offers = cvKind() === "OFFERS";
    let banner = "";
    if (c.status === "APPROVED") banner = `<div class="cv-banner">Approved by ${esc(c.decided_by)}. Launch it under <strong>Approval &amp; launch</strong>. Any change to the audience, agent or strategy sends it back for re-approval.</div>`;
    if (c.status === "PENDING_APPROVAL") banner = `<div class="cv-banner warn">Waiting for approval; read-only until a decision.</div>`;
    if (c.status === "REJECTED") banner = `<div class="cv-banner bad">Rejected by ${esc(c.decided_by)}: “${esc(c.decision_note || "")}”. Edit and submit again.</div>`;
    if (LAUNCHED.includes(c.status)) banner = `<div class="cv-banner ${c.status === "RUNNING" ? "ok" : ""}">This campaign is ${esc(humanize(c.status).toLowerCase())}; its configuration is locked. <a href="#/${cvPfx()}-campaigns" data-cv-monitor="${esc(c.campaign_id)}">Open monitoring</a>.</div>`;
    if (c.status === "DRAFT" && c.decision_note && c.decided_by) banner = `<div class="cv-banner warn">Sent back by ${esc(c.decided_by)}: “${esc(c.decision_note)}”.</div>`;
    if (["APPROVED", "PENDING_APPROVAL", "REJECTED"].includes(c.status)) banner = `<div class="cv-banner">Campaigns no longer need approval. Check the audience and calling strategy, then launch it with the button above.</div>`;
    body.innerHTML = `
      <div class="card" style="margin-bottom:14px"><div class="card-head" style="margin:0"><div>
        <h2 style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">${esc(c.name || "New campaign")} ${c.campaign_id ? cvBadge(c.status) : ""}</h2>
        <p class="hint">${c.campaign_id ? `${esc(c.product)} · ${esc(c.offer_type_label || c.objective_label)} · ${esc(c.agent_name)} v${c.agent_version_no}` : "Fill in the details to save a draft."}</p></div>
        <div class="btn-row">${c.campaign_id ? cvLaunchButton(c) : ""}
        <button class="btn btn-quiet btn-sm" data-cv-back-campaigns="1">All campaigns</button></div></div></div>
      ${banner}
      ${c.campaign_id ? cvSteps(cvCampSteps(), step, "data-cv-camp-step") : ""}
      <div id="cv-camp-body">${cvCampStep(step, cat, c, agents, editable)}</div>`;
    if (step === "review" && c.campaign_id) cvLoadReview();
  } catch (e) { body.innerHTML = errorCard(e, `${cvPfx()}-campaigns`); }
}

function cvCampStep(step, cat, c, agents, editable) {
  const dis = editable ? "" : "disabled";
  const save = (label) => (editable ? `<div class="full btn-row"><button class="btn" type="submit">${esc(label)}</button></div>` : "");
  if (step === "details" && cvKind() === "OFFERS") return ofCampDetails(cat, c, agents, editable);
  if (step === "details") {
    const prog = c.program_id || cat.products[0]?.code;
    const compatible = agents.filter((a) => (a.products || []).includes(prog));
    const sel = compatible.find((a) => a.agent_id === c.agent_id) || compatible[0];
    return `<div class="card"><div class="card-head"><div><h2>Campaign details</h2><p class="hint">Only published agents for the chosen loan product can be selected. The version is fixed for the campaign's life.</p></div></div>
      <form data-form="x-cv-camp-details" class="form-grid">
        <div class="field"><label for="cv-c-n">Campaign name</label><input id="cv-c-n" name="name" required maxlength="120" value="${esc(c.name || "")}" placeholder="e.g. December Early Bucket – Credit Card" ${dis}/></div>
        <div class="field"><label for="cv-c-p">Loan product</label><select id="cv-c-p" name="program_id" data-cv-camp-product="1" ${dis}>${cvOpts(cat.products, prog)}</select></div>
        <div class="field full"><label for="cv-c-d">Description <span class="muted">(optional)</span></label><textarea id="cv-c-d" name="description" rows="2" maxlength="500" ${dis}>${esc(c.description || "")}</textarea></div>
        <div class="field"><label for="cv-c-o">Campaign objective</label><select id="cv-c-o" name="objective" ${dis}>${cvOpts(cat.campaign_objectives, c.objective || "OBTAIN_PTP")}</select></div>
        <div class="field"><label for="cv-c-a">Voice agent</label><select id="cv-c-a" name="agent_id" ${dis}>${compatible.length ? compatible.map((a) => `<option value="${esc(a.agent_id)}" ${a.agent_id === sel?.agent_id ? "selected" : ""}>${esc(a.name)}</option>`).join("") : `<option value="">No published agent for this product</option>`}</select></div>
        <div class="field"><label>Agent version</label><div class="mono" style="font-size:13px;padding-top:6px">${c.agent_version_no ? `v${c.agent_version_no} (${esc(humanize(c.agent_version_status))})` : sel ? `v${sel.current_version} (published)` : "—"}</div></div>
        <div class="field"><label for="cv-c-pr">Priority</label><select id="cv-c-pr" name="priority" ${dis}>${cvOpts([{ code: "NORMAL", label: "Normal" }, { code: "HIGH", label: "High" }], c.priority)}</select></div>
        <div class="field"><label for="cv-c-s">Campaign start date</label><input id="cv-c-s" type="date" name="start_date" required value="${esc(c.start_date)}" min="${new Date().toISOString().slice(0, 10)}" ${dis}/></div>
        <div class="field"><label for="cv-c-e">Campaign end date</label><input id="cv-c-e" type="date" name="end_date" required value="${esc(c.end_date)}" ${dis}/></div>
        <div class="field"><label for="cv-c-ow">Campaign owner</label><select id="cv-c-ow" name="owner" ${dis}>${cvOpts(cat.users, c.owner)}</select></div>
        ${save(c.campaign_id ? "Save details" : "Create draft campaign")}</form></div>`;
  }
  if (step === "audience") return cvAudienceStep(cat, c, editable);
  if (step === "strategy") return cvStrategyStep(cat, c, editable);
  if (step === "review") return `<div id="cv-review">${skeleton("table", 6)}</div>`;
  return cvApprovalStep(cat, c);
}

/* ---------------- audience (B3) ---------------- */

function cvFilterRow(cat, kind, f, i, editable) {
  const spec = cat.audience_fields.find((x) => x.code === f.field) || cat.audience_fields[0];
  const dis = editable ? "" : "disabled";
  const ops = spec.ops.map((o) => ({ code: o, label: cvLabel(cat.operators, o) }));
  const at = (k) => `data-cv-f="${kind}" data-i="${i}" data-k="${k}"`;
  const values = spec.code === "PRODUCT" ? (cat.products || [])
    : spec.code === "STATE" ? (cat.states || []).map((s) => ({ code: s, label: s }))
    : spec.code === "LAST_DISPOSITION" ? cat.dispositions.map((d) => ({ code: d.code, label: d.label }))
    : spec.code === "LANGUAGE" ? cat.languages
    : (spec.values || []).map((v) => ({ code: v, label: humanize(v) }));
  let val;
  if (spec.type === "multi") {
    const on = new Set(Array.isArray(f.value) ? f.value : []);
    val = `<div class="chips">${values.map((v) => `<label class="cv-check" style="padding:3px 8px"><input type="checkbox" ${at("multi")} value="${esc(v.code)}" ${on.has(v.code) ? "checked" : ""} ${dis}/>${esc(v.label)}</label>`).join("")}</div>`;
  } else if (spec.type === "enum") {
    val = `<select ${at("value")} ${dis}>${cvOpts(values, f.value, "Choose…")}</select>`;
  } else {
    const type = spec.type === "date" ? "date" : "number";
    const show = (v) => (spec.type === "amount" ? rupees(v) : (v ?? ""));
    const ph = spec.type === "amount" ? "₹" : "";
    val = f.op === "BETWEEN"
      ? `<div style="display:flex;gap:6px"><input type="${type}" ${at("v0")} value="${esc(show(f.value?.[0]))}" placeholder="${ph} from" ${dis}/><input type="${type}" ${at("v1")} value="${esc(show(f.value?.[1]))}" placeholder="${ph} to" ${dis}/></div>`
      : `<input type="${type}" ${at("value")} value="${esc(show(f.value))}" placeholder="${ph}" ${dis}/>`;
  }
  return `<div class="cv-rule-row" style="grid-template-columns:minmax(150px,1fr) minmax(120px,.8fr) minmax(220px,2.4fr) 32px">
    <div class="field"><label>Field</label><select ${at("field")} ${dis}>${cvOpts(cat.audience_fields.filter((x) => !x.product || x.product === cv.camp?.offer_type).map((x) => ({ code: x.code, label: x.label })), spec.code)}</select></div>
    <div class="field"><label>Operator</label><select ${at("op")} ${dis}>${cvOpts(ops, f.op || spec.ops[0])}</select></div>
    <div class="field"><label>Value${spec.type === "amount" ? " (₹)" : ""}</label>${val}</div>
    ${editable ? `<button type="button" class="btn btn-quiet btn-sm" aria-label="Remove filter" data-cv-f-del="${kind}" data-i="${i}">✕</button>` : "<span></span>"}</div>`;
}

function cvAudienceStep(cat, c, editable) {
  const a = cv.aud;
  const pv = cv.preview;
  return `<div class="two-col"><div class="card"><div class="card-head"><div><h2>Audience and customer filters</h2><p class="hint">Build the segment from mapped CMS fields. Mandatory exclusions always apply.</p></div></div>
    <form data-form="x-cv-camp-audience" class="form-grid">
      <div class="field"><label for="cv-au-src">Customer source</label><select id="cv-au-src" disabled><option>CMS segment</option></select><span class="hint">CSV upload is not enabled in this V1.</span></div>
      <div class="field"><label>${cvKind() === "OFFERS" ? "Offer source" : "CMS connection"}</label><div class="mono" style="font-size:12.5px;padding-top:6px">${cvKind() === "OFFERS" ? "Bank offer engine + CMS" : "Unstop Core CMS"} · local demo · ${badge("CONNECTED", "ok")}</div></div>
      <div class="field"><label for="cv-au-logic">Filter logic</label><select id="cv-au-logic" data-cv-logic="1" ${editable ? "" : "disabled"}>${cvOpts([{ code: "AND", label: "Match all conditions (AND)" }, { code: "OR", label: "Match any condition (OR)" }], a.logic)}</select></div>
      <div class="full"><h3 style="margin:6px 0">Filters</h3>${(a.filters || []).map((f, i) => cvFilterRow(cat, "filters", f, i, editable)).join("") || `<p class="hint">Add at least one filter.</p>`}
        ${editable ? `<button type="button" class="btn btn-secondary btn-sm" data-cv-f-add="filters">Add filter</button>` : ""}</div>
      <div class="full"><h3 style="margin:10px 0 6px">Exclusion filters <span class="muted" style="font-weight:400">(optional)</span></h3>${(a.exclusions || []).map((f, i) => cvFilterRow(cat, "exclusions", f, i, editable)).join("") || `<p class="hint">None.</p>`}
        ${editable ? `<button type="button" class="btn btn-secondary btn-sm" data-cv-f-add="exclusions">Add exclusion</button>` : ""}</div>
      <div class="full"><h3 style="margin:10px 0 6px">Always excluded</h3><div class="chips">${cat.mandatory_exclusions.map((x) => `<span class="chip" style="padding-right:10px">${esc(x.label)}</span>`).join("")}</div></div>
      <div class="full btn-row">${editable ? `<button class="btn" type="submit">Save and preview audience</button>` : `<button class="btn btn-secondary" type="button" data-cv-preview="1">Preview audience</button>`}</div>
    </form></div>
    <div class="card"><div class="card-head"><h2>Audience preview</h2>${pv ? `<span class="muted" style="font-size:11.5px">as of ${shortDateTime(pv.as_of)}</span>` : ""}</div>${cvPreviewHtml(pv)}</div></div>`;
}

function cvPreviewHtml(pv) {
  if (!pv) return `<p class="hint">Save the filters to count eligible and excluded customers.</p>`;
  const max = Math.max(1, ...pv.exclusion_breakdown.map((x) => x.count));
  return `<div class="kpis" style="grid-template-columns:repeat(2,1fr)">
      <div class="kpi"><span class="l">Eligible</span><span class="v">${pv.eligible}</span><span class="n">of ${pv.matched} matching the filters</span></div>
      <div class="kpi"><span class="l">Excluded</span><span class="v">${pv.excluded}</span><span class="n">${pv.excluded_by_filters} by your exclusions</span></div></div>
    ${pv.exclusion_breakdown.map((x) => `<div class="cv-bar"><span>${esc(x.label)}</span><span class="track"><span class="fill" style="width:${(x.count / max) * 100}%;background:var(--amber)"></span></span><span class="num">${x.count}</span></div>`).join("")}
    ${pv.offer_unavailable !== undefined ? `<p class="hint">Offer unavailable or expired: <strong>${pv.offer_unavailable}</strong>. The preview is indicative: every offer is revalidated before it is presented.</p>` : ""}
    <h3 style="margin:12px 0 6px">Sample (masked)</h3>
    ${pv.sample.length ? cvSampleTable(pv) : `<p class="hint">No eligible customers.</p>`}`;
}

function cvSampleTable(pv) {
  const cols = pv.sample_columns || [{ key: "name_masked", label: "Customer" }, { key: "account_ref", label: "Account" },
    { key: "dpd", label: "DPD", type: "num" }, { key: "overdue_paise", label: "Overdue", type: "money" },
    { key: "language", label: "Language", type: "lang" }, { key: "mobile_masked", label: "Contact number" }];
  const cell = (s, c) => c.type === "money" ? money(s[c.key]) : c.type === "date" ? shortDate(s[c.key]) : c.type === "lang" ? esc(cvLabel(cv.cat.languages, s[c.key])) : esc(s[c.key] ?? "—");
  return `<div class="table-wrap"><table class="data"><thead><tr>${cols.map((c) => `<th class="${["money", "num"].includes(c.type) ? "num" : ""}">${esc(c.label)}</th>`).join("")}</tr></thead><tbody>
    ${pv.sample.map((s) => `<tr>${cols.map((c) => `<td class="${["money", "num"].includes(c.type) ? "num" : c.key.includes("ref") || c.key.includes("mobile") ? "mono" : ""}" style="${c.key.includes("mobile") ? "font-size:11.5px" : ""}">${cell(s, c)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`;
}

function cvReadFilters(form) {
  for (const kind of ["filters", "exclusions"]) {
    (cv.aud[kind] || []).forEach((f, i) => {
      const spec = cv.cat.audience_fields.find((x) => x.code === f.field);
      const get = (k) => form.querySelector(`[data-cv-f="${kind}"][data-i="${i}"][data-k="${k}"]`);
      if (spec.type === "multi") {
        f.value = [...form.querySelectorAll(`[data-cv-f="${kind}"][data-i="${i}"][data-k="multi"]`)].filter((x) => x.checked).map((x) => x.value);
      } else if (f.op === "BETWEEN") {
        const conv = (v) => (spec.type === "amount" ? toPaise(v) : spec.type === "number" ? Number(v) : v);
        const a = get("v0")?.value, b = get("v1")?.value;
        f.value = a !== "" && b !== "" && a !== undefined ? [conv(a), conv(b)] : null;
      } else {
        const v = get("value")?.value;
        f.value = v === "" || v === undefined ? null : spec.type === "amount" ? toPaise(v) : spec.type === "number" ? Number(v) : v;
      }
    });
  }
}

/* ---------------- calling strategy (B4) ---------------- */

const getPath = (o, p) => p.split(".").reduce((x, k) => (x == null ? x : x[k]), o);
function setPath(o, p, v) { const ks = p.split("."); const last = ks.pop(); const t = ks.reduce((x, k) => (x[k] ??= {}), o); t[last] = v; }

function cvStrategyStep(cat, c, editable) {
  const s = cv.strat;
  const L = cat.policy_limits;
  const dis = editable ? "" : "disabled";
  const inp = (path, type = "text", extra = "") => `<input type="${type}" data-s="${path}" value="${esc(getPath(s, path) ?? "")}" ${dis} ${extra}/>`;
  const sel = (path, list, blank) => `<select data-s="${path}" ${dis}>${cvOpts(list, getPath(s, path), blank)}</select>`;
  const tog = (path, label) => `<label class="switch"><input type="checkbox" data-s="${path}" ${getPath(s, path) ? "checked" : ""} ${dis}/> ${esc(label)}</label>`;
  const open = (k) => (cv.openSections ||= new Set(["calendar"])).has(k) ? "open" : "";
  const sec = (k, title, inner) => `<details class="cv-section" data-cv-sec="${k}" ${open(k)}><summary>${esc(title)}</summary><div class="cv-section-body"><div class="form-grid">${inner}</div></div></details>`;
  const delays = cat.delays.map((d) => ({ code: d, label: d === "CUSTOM" ? "Custom" : d.replace("H", " hours") }));
  const units = cat.units.map((u) => ({ code: u, label: humanize(u) }));
  const days = s.calendar.days || [];
  const retry = cat.dispositions.map((d) => {
    const r = s.retry[d.code] || {};
    const needsDelay = ["RETRY", "RETRY_LATER"].includes(r.action);
    return `<div class="cv-rule-row" style="grid-template-columns:minmax(170px,1.3fr) minmax(180px,1.4fr) minmax(130px,1fr) minmax(150px,1.2fr)">
      <div style="font-size:12.5px;font-weight:600;padding-bottom:8px">${esc(d.label)}</div>
      <div class="field"><select data-s="retry.${d.code}.action" ${dis} aria-label="Next action for ${esc(d.label)}">${cvOpts(d.actions.map((a) => ({ code: a, label: cvLabel(cat.next_actions, a) })), r.action)}</select></div>
      <div class="field">${needsDelay ? `<select data-s="retry.${d.code}.delay" ${dis} aria-label="Retry delay">${cvOpts(delays, r.delay, "Retry delay…")}</select>` : `<span class="muted" style="font-size:12px">${d.code === "CALLBACK_REQUESTED" ? "Time captured on the call" : d.code === "PTP_RECORDED" ? "PTP captured by the action" : "No retry delay"}</span>`}</div>
      <div class="field">${needsDelay && r.delay === "CUSTOM" ? `<div style="display:flex;gap:6px"><input type="number" min="1" data-s="retry.${d.code}.custom_value" value="${esc(r.custom_value ?? "")}" ${dis} aria-label="Custom delay"/><select data-s="retry.${d.code}.custom_unit" ${dis}>${cvOpts(units, r.custom_unit || "HOURS")}</select></div>` : ""}</div></div>`;
  }).join("");
  return `<form data-form="x-cv-camp-strategy">
    ${sec("calendar", "Calling days and campaign calendar", `
      <div class="field full"><label>Calling days</label><div class="cv-checks">${cat.weekdays.map((d) => {
        const allowed = L.permitted_days.includes(d);
        return `<label class="cv-check ${allowed ? "" : "is-locked"}"><input type="checkbox" data-s-day="${d}" ${days.includes(d) ? "checked" : ""} ${allowed ? dis : "disabled"}/>${d}${allowed ? "" : `<span class="sub">Not permitted by bank policy</span>`}</label>`;
      }).join("")}</div></div>
      <div class="field">${tog("calendar.exclude_holidays", "Exclude public / bank holidays")}</div>
      <div class="field"><label>Holiday calendar</label>${sel("calendar.holiday_calendar", cat.holiday_calendars)}</div>
      <div class="field"><label>Campaign timezone</label>${sel("calendar.timezone", cat.timezones)}</div>`)}
    ${sec("window", "Calling time window", `
      <div class="field"><label>Calling start time</label>${inp("window.start", "time", `min="${L.calling_hours[0]}" max="${L.calling_hours[1]}"`)}</div>
      <div class="field"><label>Calling end time</label>${inp("window.end", "time", `min="${L.calling_hours[0]}" max="${L.calling_hours[1]}"`)}</div>
      <div class="field full">${tog("window.same_all_days", "Apply the same window to all selected days")}<span class="hint">Central policy permits ${L.calling_hours[0]}–${L.calling_hours[1]} IST.</span></div>
      ${!s.window.same_all_days && days.includes("SAT") ? `<div class="field"><label>Saturday start</label>${inp("window.saturday.start", "time")}</div><div class="field"><label>Saturday end</label>${inp("window.saturday.end", "time")}</div>` : ""}
      ${!s.window.same_all_days ? `<div class="field full"><span class="hint">Sunday calling is not permitted by bank policy, so no Sunday window is offered.</span></div>` : ""}`)}
    ${sec("attempts", "Call attempt limits", `
      <div class="field"><label>Maximum attempts per customer (campaign)</label>${inp("attempts.max_campaign", "number", `min="1" max="${L.max_attempts_campaign}"`)}<span class="hint">Bank maximum ${L.max_attempts_campaign}; suggested 3.</span></div>
      <div class="field"><label>Maximum attempts per customer per day</label>${inp("attempts.max_day", "number", `min="1" max="${L.max_attempts_day}"`)}<span class="hint">Bank-wide cap ${L.max_attempts_day}.</span></div>
      <div class="field"><label>Minimum gap between attempts</label>${sel("attempts.min_gap", delays)}</div>
      ${s.attempts.min_gap === "CUSTOM" ? `<div class="field"><label>Custom minimum gap</label><div style="display:flex;gap:6px">${inp("attempts.custom_gap_value", "number", 'min="1"')}${sel("attempts.custom_gap_unit", units)}</div></div>` : ""}
      <div class="field full">${tog("attempts.count_unanswered", "Count unanswered calls as attempts")}<span class="hint">Technical failures before a call is placed never consume the customer's allowance (platform-managed).</span></div>`)}
    ${sec("retry", "Retry strategy by call outcome", `<div class="full">${retry}<p class="hint">The campaign maximum attempts is a hard cap, even when an outcome says retry. Dispositions are fixed by the platform.</p></div>`)}
    ${sec("callbacks", "Callback handling", `
      <div class="field full">${tog("callbacks.enabled", "Enable customer-requested callbacks")}</div>
      ${s.callbacks.enabled ? `
      <div class="field"><label>Callback scheduling</label>${sel("callbacks.scheduling", [{ code: "CUSTOMER_SELECTED", label: "Customer-selected date and time" }, { code: "NEXT_SLOT", label: "Next available permitted slot" }])}</div>
      <div class="field"><label>Maximum callback horizon</label>${sel("callbacks.horizon", [{ code: "SAME_DAY", label: "Same day" }, { code: "1D", label: "Within 1 day" }, { code: "3D", label: "Within 3 days" }, { code: "7D", label: "Within 7 days" }])}</div>
      <div class="field"><label>Callback owner</label>${sel("callbacks.owner", [{ code: "SAME_AGENT", label: "Same campaign agent" }, { code: "HUMAN_QUEUE", label: "Human follow-up queue" }])}</div>
      <div class="field"><label>If the callback is missed</label>${sel("callbacks.missed", [{ code: "RETRY_ONCE", label: "Retry once in the next permitted slot" }, { code: "HUMAN_FOLLOW_UP", label: "Create human follow-up" }, { code: "CLOSE", label: "Close callback task" }])}</div>` : ""}`)}
    ${sec("capacity", "Campaign volume and capacity", `
      <div class="field"><label>Maximum calls per day</label>${inp("capacity.max_calls_day", "number", `min="1" max="${L.max_calls_per_day}"`)}</div>
      <div class="field"><label>Maximum unique customers per day</label>${inp("capacity.max_unique_day", "number", 'min="1"')}<span class="hint">Cannot exceed the eligible audience.</span></div>
      <div class="field"><label>Maximum concurrent calls</label>${inp("capacity.max_concurrent", "number", `min="1" max="${L.max_concurrent_calls}"`)}<span class="hint">Provisioned limit ${L.max_concurrent_calls}.</span></div>
      <div class="field"><label>Call initiation mode</label>${sel("capacity.mode", [{ code: "GRADUAL", label: "Gradual ramp-up" }, { code: "START_AT_CAPACITY", label: "Start at configured capacity" }])}</div>`)}
    ${sec("priority", "Customer prioritisation", `
      <div class="field"><label>Primary sort field</label>${sel("priority.sort", cat.sort_fields)}</div>
      <div class="field"><label>Sort order</label>${sel("priority.order", [{ code: "DESC", label: "Descending" }, { code: "ASC", label: "Ascending" }])}</div>
      ${(cat.tie_breakers || []).length ? `<div class="field"><label>Tie-breaker <span class="muted">(optional)</span></label>${sel("priority.tie", cat.tie_breakers, "None")}</div>` : ""}`)}
    ${cvKind() === "OFFERS" ? ofStrategySections(cat, s, editable, sec, sel, inp, tog) : ""}
    ${sec("numbers", "Contact number selection", `
      <div class="field"><label>Contact number source</label><select disabled><option>CMS registered mobile</option></select></div>
      <div class="field"><label>Number sequence</label><select disabled><option>Primary number only</option></select><span class="hint">No alternate number is mapped in the CMS, so "Primary then alternate" is unavailable.</span></div>
      <div class="field"><label>Maximum numbers per customer</label><select disabled><option>1</option></select></div>
      <div class="field">${tog("numbers.stop_alternate_after_rpc", "Stop using alternate numbers after right-party contact")}</div>`)}
    ${sec("stops", "Stop and exit conditions", `<div class="full"><ul class="cv-checklist">${cat.mandatory_stops.map((x) => `<li><span class="mark">✓</span><span><strong>${esc(x.label)}</strong><div class="muted" style="font-size:11.5px">${esc(x.behaviour)} · mandatory</div></span></li>`).join("")}
      <li><span class="mark" style="background:var(--brand)">→</span><span>PTP recorded, dispute raised and customer-requests-human follow the retry table above.</span></li></ul></div>`)}
    ${editable ? `<div class="btn-row" style="margin-top:6px"><button class="btn" type="submit">Save calling strategy</button><span class="hint">The summary appears on Review.</span></div>` : ""}
  </form>`;
}

/* ---------------- launch (collections) ---------------- */

function cvLaunchButton(c) {
  if (!["DRAFT", "REJECTED", "PENDING_APPROVAL", "APPROVED"].includes(c.status)) return "";
  if (!canFeature(`${cvPfx()}-campaigns`, "launch_campaigns")) return "";
  return `<button class="btn btn-sm" data-cv-launch="${esc(c.campaign_id)}">Launch campaign</button>`;
}

async function cvLaunch(id, btn) {
  if (btn) btn.disabled = true;
  try {
    const pv = await cvCall(`${cvApi()}/campaigns/${id}/preview`, "POST", {});
    const r = pv && await api(`${cvApi()}/campaigns/${id}/review`);
    if (!r) return;
    const v = r.validation;
    if (v.blocked.length) {
      return showHtmlModal("Fix these before launching",
        `<ul class="cv-checklist">${v.blocked.map((b) => `<li class="no"><span class="mark">!</span><span>${esc(b)}</span></li>`).join("")}</ul>`);
    }
    const c = r.campaign;
    const warn = v.warnings.length ? `<ul class="cv-checklist">${v.warnings.map((w) => `<li><span class="mark" style="background:var(--amber)">!</span><span>${esc(w)}</span></li>`).join("")}</ul>` : "";
    const { confirmed } = await confirmDialog({
      title: `Launch “${c.name}”`,
      message: `${pv.eligible} eligible customer${pv.eligible === 1 ? "" : "s"} will be called by ${c.agent_name} v${c.agent_version_no}, inside the calling strategy and bank calling hours. Telephony is simulated; ${cvKind() === "OFFERS" ? "every offer is revalidated before the call, and Accepted, Declined or Deferred intents are recorded (intent only, nothing is fulfilled)" : "promises, cases and callbacks are written to the CMS"}.`,
      detailHtml: warn,
      confirmLabel: "Launch now",
    });
    if (!confirmed) return;
    const out = await cvCall(`${cvApi()}/campaigns/${id}/launch`, "POST", { mode: "NOW", at: null, confirmed: true }, "Campaign launched.");
    if (out) { cv.monitorId = id; cv.campaignId = null; renderCvCampaigns(); }
  } finally { if (btn) btn.disabled = false; }
}

document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-cv-launch]");
  if (b) cvLaunch(b.dataset.cvLaunch, b);
});

/* ---------------- review (B5) ---------------- */

async function cvLoadReview() {
  const host = cvq("#cv-review");
  if (!host) return;
  try {
    const r = await api(`${cvApi()}/campaigns/${cv.campaignId}/review`);
    const c = r.campaign;
    const pv = c.last_preview || {};
    cv.preview = pv;
    const v = r.validation;
    const editable = ["DRAFT", "REJECTED"].includes(c.status) && canFeature(`${cvPfx()}-campaigns`, "edit_campaigns");
    const invalid = pv.invalid_contact ?? 0;
    host.innerHTML = `<div class="two-col"><div class="grid" style="gap:14px">
      <div class="card"><div class="card-head"><h2>Audience</h2><span class="muted" style="font-size:11.5px">as of ${shortDateTime(pv.as_of)}</span></div>
        <div class="kpis" style="grid-template-columns:repeat(4,1fr)">
          <div class="kpi"><span class="l">Eligible</span><span class="v">${pv.eligible ?? 0}</span></div>
          <div class="kpi"><span class="l">Excluded</span><span class="v">${pv.excluded ?? 0}</span></div>
          ${pv.offer_unavailable !== undefined ? `<div class="kpi"><span class="l">Offer unavailable / expired</span><span class="v">${pv.offer_unavailable}</span></div>` : ""}
          <div class="kpi"><span class="l">Invalid / missing contact</span><span class="v">${invalid}</span></div>
          <div class="kpi"><span class="l">Duplicates</span><span class="v">${pv.duplicates ?? 0}</span></div></div>
        ${(pv.exclusion_breakdown || []).filter((x) => x.count).map((x) => `<div class="list-row"><span class="k">${esc(x.label)}</span><span class="v">${x.count}</span></div>`).join("")}
        <h3 style="margin:12px 0 6px">Sample audience (masked)</h3>
        ${(pv.sample || []).length ? cvSampleTable(pv) : `<p class="hint">No eligible customers.</p>`}</div>
      <div class="card"><div class="card-head"><h2>Calling strategy summary</h2></div>
        ${r.summary.map((x) => `<div class="list-row" style="align-items:flex-start"><span class="k">${esc(x.label)}</span><span class="v" style="font-family:inherit;max-width:70%">${esc(x.value)}</span></div>`).join("")}</div>
    </div><div class="grid" style="gap:14px">
      <div class="card"><div class="card-head"><h2>Validation</h2>${badge(v.status, v.status === "PASSED" ? "ok" : v.status === "WARNING" ? "warn" : "bad")}</div>
        ${v.blocked.length || v.warnings.length ? `<ul class="cv-checklist">${v.blocked.map((b) => `<li class="no"><span class="mark">!</span><span>${esc(b)}</span></li>`).join("")}${v.warnings.map((w) => `<li><span class="mark" style="background:var(--amber)">!</span><span>${esc(w)}</span></li>`).join("")}</ul>` : `<p class="hint">Every check passed.</p>`}</div>
      <div class="card"><div class="card-head"><h2>Agent and version</h2></div>
        <div class="list-row"><span class="k">Agent</span><span class="v">${esc(c.agent_name)}</span></div>
        <div class="list-row"><span class="k">Version</span><span class="v">v${c.agent_version_no} · ${esc(humanize(c.agent_version_status))}</span></div>
        ${(r.facts || []).map((x) => `<div class="list-row"><span class="k">${esc(x.label)}</span><span class="v">${esc(x.value || "—")}</span></div>`).join("")}</div>
      <div class="card"><div class="card-head"><h2>Submit</h2></div>
        <form data-form="x-cv-camp-submit" class="form-grid">
          <div class="field full"><label for="cv-c-notes">Campaign notes <span class="muted">(optional, for the approver and operations)</span></label><textarea id="cv-c-notes" name="notes" rows="3" maxlength="1000" ${editable ? "" : "disabled"}>${esc(c.notes || "")}</textarea></div>
          ${editable ? `<div class="full btn-row"><button class="btn btn-secondary" type="button" data-cv-save-notes="1">Save draft</button>
            <button class="btn" type="submit" ${v.blocked.length ? "disabled" : ""}>Submit for approval</button></div>` : `<p class="hint full">${esc(humanize(c.status))}.</p>`}
        </form></div>
    </div></div>`;
  } catch (e) { host.innerHTML = errorCard(e, `${cvPfx()}-campaigns`); }
}

/* ---------------- approval and launch (B6) ---------------- */

function cvApprovalStep(cat, c) {
  const me = currentActor();
  const canApprove = canFeature(`${cvPfx()}-campaigns`, "approve_campaigns");
  const canLaunch = canFeature(`${cvPfx()}-campaigns`, "launch_campaigns");
  let main;
  if (c.status === "PENDING_APPROVAL") {
    const own = c.submitted_by === me;
    main = canApprove && !own ? `<form data-form="x-cv-camp-decision" class="form-grid">
        <div class="field"><label for="cv-dec">Approval decision</label><select id="cv-dec" name="decision">${cvOpts([{ code: "APPROVE", label: "Approve" }, { code: "REJECT", label: "Reject" }, { code: "SEND_BACK", label: "Send back for changes" }], "APPROVE")}</select></div>
        <div class="field full"><label for="cv-dec-c">Approver comments <span class="muted">(required to reject or send back)</span></label><textarea id="cv-dec-c" name="comments" rows="3" maxlength="500"></textarea></div>
        <div class="full btn-row"><button class="btn" type="submit">Record decision</button></div></form>`
      : `<p class="hint">${own ? "You submitted this campaign; another approver must decide." : "Your role cannot approve campaigns."}</p>`;
  } else if (c.status === "APPROVED") {
    main = canLaunch ? `<form data-form="x-cv-camp-launch" class="form-grid">
        <div class="field"><label for="cv-lm">Launch mode</label><select id="cv-lm" name="mode" data-cv-launch-mode="1">${cvOpts([{ code: "NOW", label: "Start now" }, { code: "SCHEDULED", label: "Schedule for date and time" }], cv.launchMode || "NOW")}</select></div>
        ${cv.launchMode === "SCHEDULED" ? `<div class="field"><label for="cv-lat">Launch date and time (IST)</label><input id="cv-lat" type="datetime-local" name="at" required min="${c.start_date}T00:00" max="${c.end_date}T23:59"/></div>` : ""}
        <label class="switch full"><input type="checkbox" name="confirmed" value="1" required/> I have reviewed the audience, ${cvKind() === "OFFERS" ? "product offer, disclosure, " : ""}agent version (v${c.agent_version_no})${cvKind() === "OFFERS" ? ", calling strategy and intent handling" : " and calling strategy"}.</label>
        <div class="full btn-row"><button class="btn" type="submit">Launch campaign</button></div></form>` : `<p class="hint">Approved. Your role cannot launch campaigns.</p>`;
  } else if (["DRAFT", "REJECTED"].includes(c.status)) {
    main = `<p class="hint">Submit the campaign from <strong>Review</strong> first.</p>`;
  } else {
    main = `<p>${cvBadge(c.status)} ${c.status === "SCHEDULED" ? `Starts ${shortDateTime(c.scheduled_launch_at)}.` : ""} Launched by ${esc(c.launched_by || "—")} ${c.launched_at ? `on ${shortDateTime(c.launched_at)}` : ""}.</p>
      <div class="btn-row"><button class="btn btn-sm" data-cv-monitor="${esc(c.campaign_id)}">Open monitoring</button></div>`;
  }
  return `<div class="two-col"><div class="card"><div class="card-head"><h2>Approval, schedule and launch</h2>${cvBadge(c.status)}</div>${main}</div>
    <div class="card"><div class="card-head"><h2>History</h2></div>
      <div class="list-row"><span class="k">Created by</span><span class="v">${esc(c.created_by)}</span></div>
      <div class="list-row"><span class="k">Submitted by</span><span class="v">${esc(c.submitted_by || "—")}</span></div>
      <div class="list-row"><span class="k">Decided by</span><span class="v">${esc(c.decided_by || "—")}${c.decision_note ? ` · “${esc(c.decision_note)}”` : ""}</span></div>
      <div class="list-row"><span class="k">Launched by</span><span class="v">${esc(c.launched_by || "—")}</span></div>
      <p class="hint" style="margin-top:8px">Every change, approval, launch, pause and stop is in the Audit Trail.</p></div></div>`;
}

/* ---------------- Live monitoring (B7) ---------------- */

/* Headline figures above the campaign list (the former monitoring overview). */
function cvOverviewKpis(o, offers) {
  const it = o.intents || {};
  const fourth = offers
    ? `<div class="kpi"><span class="l">Intents</span><span class="v">${(it.ACCEPTED || 0) + (it.DECLINED || 0) + (it.DEFERRED || 0)}</span><span class="n">${it.ACCEPTED || 0} accepted · ${it.DECLINED || 0} declined · ${it.DEFERRED || 0} deferred</span></div>`
    : `<div class="kpi"><span class="l">Promises to pay</span><span class="v">${o.totals.ptp_count}</span><span class="n">${money(o.totals.ptp_amount_paise)} promised</span></div>`;
  return `<div class="kpis">
    <div class="kpi"><span class="l">Published agents</span><span class="v">${o.agents.published}</span><span class="n">${o.agents.pending} version${o.agents.pending === 1 ? "" : "s"} waiting approval</span></div>
    <div class="kpi"><span class="l">Running campaigns</span><span class="v">${o.counts.RUNNING}</span><span class="n">${o.counts.SCHEDULED} scheduled · ${o.counts.PAUSED} paused · ${o.counts.PENDING_APPROVAL} waiting approval</span></div>
    <div class="kpi"><span class="l">Calls attempted</span><span class="v">${o.totals.attempted}</span><span class="n">${o.totals.connected} connected</span></div>
    ${fourth}</div>`;
}

/* Kept for callers that still say "monitor": monitoring now lives inside Campaigns. */
function renderCvMonitor() { return renderCvCampaigns(); }

function cvRecentTable(rows, withCampaign) {
  if (!rows.length) return `<p class="hint">No calls yet.</p>`;
  return `<div class="table-wrap"><table class="data"><thead><tr>${withCampaign ? "<th>Campaign</th>" : ""}<th>Customer</th><th>Time</th><th>Disposition</th><th class="num">Duration</th><th>Action status</th><th></th></tr></thead><tbody>
    ${rows.map((r) => `<tr>${withCampaign ? `<td>${esc(r.campaign || "")}</td>` : ""}<td>${esc(r.customer || "—")}${r.account_ref ? `<div class="mono muted" style="font-size:11px">${esc(r.account_ref)}${r.attempt_no ? ` · attempt ${r.attempt_no}` : ""}</div>` : ""}</td>
      <td class="muted">${shortDateTime(r.time)}</td><td>${esc(r.disposition_label)}</td><td class="num">${r.duration_seconds ? `${Math.floor(r.duration_seconds / 60)}:${String(r.duration_seconds % 60).padStart(2, "0")}` : "—"}</td>
      <td style="font-size:12px">${esc(r.action_status || "—")}</td>
      <td>${r.attempt_id && r.voice_session_id ? `<button class="btn btn-quiet btn-sm" data-cv-transcript="${esc(r.attempt_id)}">Transcript</button>` : ""}</td></tr>`).join("")}</tbody></table></div>`;
}

async function renderCvCampaignMonitor(body) {
  if (cvKind() === "OFFERS") return ofRenderCampaignMonitor(body);
  if (!body.querySelector(".kpis")) body.innerHTML = skeleton("kpis") + skeleton("table", 5);
  try {
    const m = await api(`${cvApi()}/campaigns/${cv.monitorId}/monitor`);
    const c = m.campaign;
    cv.monitorName = c.name;
    renderCrumbs();
    const x = m.metrics;
    const canLaunch = canFeature(`${cvPfx()}-campaigns`, "launch_campaigns");
    const max = Math.max(1, ...m.by_disposition.map((d) => d.count));
    const slot = cv.lastSlot && cv.lastSlot.campaign?.campaign_id === c.campaign_id ? cv.lastSlot : null;
    body.innerHTML = `
      <div class="card" style="margin-bottom:14px"><div class="card-head" style="margin:0"><div>
        <h2 style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">${esc(c.name)} ${cvBadge(c.status)} <span class="cv-tag sim">Simulated dialler</span></h2>
        <p class="hint">${esc(c.product)} · ${esc(c.agent_name)} v${c.agent_version_no} · ${shortDate(c.start_date)}–${shortDate(c.end_date)} · last slot ${c.last_slot_at ? shortDateTime(c.last_slot_at) : "not run"}${m.next_due ? ` · next customer due ${shortDateTime(m.next_due)}` : ""}</p></div>
        <div class="btn-row">
          ${canLaunch && ["RUNNING", "SCHEDULED"].includes(c.status) ? `<button class="btn btn-sm" data-cv-slot="${esc(c.campaign_id)}">Run next calling slot</button>` : ""}
          ${canLaunch && ["RUNNING", "SCHEDULED"].includes(c.status) ? `<button class="btn btn-secondary btn-sm" data-cv-state="PAUSE" data-id="${esc(c.campaign_id)}">Pause</button>` : ""}
          ${canLaunch && c.status === "PAUSED" ? `<button class="btn btn-secondary btn-sm" data-cv-state="RESUME" data-id="${esc(c.campaign_id)}">Resume</button>` : ""}
          ${canLaunch && ["RUNNING", "SCHEDULED", "PAUSED"].includes(c.status) ? `<button class="btn btn-danger btn-sm" data-cv-state="STOP" data-id="${esc(c.campaign_id)}">Stop</button>` : ""}
          <button class="btn btn-quiet btn-sm" data-cv-campaign="${esc(c.campaign_id)}">Configuration</button>
          <button class="btn btn-quiet btn-sm" data-cv-back-campaigns="1">All campaigns</button></div></div>
        <p class="hint" style="margin:8px 0 0">Each slot advances a simulated clock to the next permitted calling time, then dials due customers up to the concurrency and daily limits. Telephony outcomes are simulated; connected calls are real agent conversations with a scripted customer.</p></div>
      ${slot ? `<div class="card" style="margin-bottom:14px"><div class="card-head"><h2>Last slot: ${slot.slot_at ? shortDateTime(slot.slot_at) : "—"}</h2><span class="muted">${slot.calls.length} call${slot.calls.length === 1 ? "" : "s"}</span></div>
        ${slot.note ? `<p class="hint">${esc(slot.note)}</p>` : ""}
        ${slot.calls.map((k) => `<div class="list-row"><span class="k">${esc(k.customer || "")} · ${esc(k.disposition_label)}${k.persona ? ` <span class="muted">(${esc(k.persona)})</span>` : ""}</span><span class="v" style="font-family:inherit">${esc(k.action_status || k.next_action || "")}</span></div>`).join("")}
        ${slot.skipped?.length ? `<p class="hint">${slot.skipped.length} customer${slot.skipped.length === 1 ? "" : "s"} skipped: ${esc([...new Set(slot.skipped.map((s) => s.reason))].join("; "))}</p>` : ""}</div>` : ""}
      <div class="kpis" style="grid-template-columns:repeat(4,1fr)">
        <div class="kpi"><span class="l">Customers in audience</span><span class="v">${x.audience}</span><span class="n">${Object.entries(m.contacts_by_status).map(([k, n]) => `${n} ${humanize(k).toLowerCase()}`).join(" · ")}</span></div>
        <div class="kpi"><span class="l">Calls attempted</span><span class="v">${x.attempted}</span><span class="n">${x.connected} connected · ${x.technical_failures} technical failures</span></div>
        <div class="kpi"><span class="l">Right-party contacts</span><span class="v">${x.right_party}</span><span class="n">Active calls: ${x.active_calls}</span></div>
        <div class="kpi"><span class="l">PTPs recorded</span><span class="v">${x.ptp_count}</span><span class="n">${money(x.ptp_amount_paise)} promised</span></div></div>
      <div class="two-col"><div class="card"><div class="card-head"><h2>Calls by disposition</h2></div>
          ${m.by_disposition.map((d) => `<div class="cv-bar"><span>${esc(d.label)}</span><span class="track"><span class="fill" style="width:${(d.count / max) * 100}%"></span></span><span class="num">${d.count}</span></div>`).join("") || `<p class="hint">No calls yet. Run a calling slot.</p>`}</div>
        <div class="card"><div class="card-head"><h2>Payments verified</h2></div>
          <div class="kpi" style="border:0;padding:0"><span class="v">${x.payments_count}</span><span class="n">${money(x.payments_amount_paise)} reconciled from the CMS ledger since the first call</span></div>
          <p class="hint">A spoken promise is never counted as recovered; only repayments in the CMS are.</p></div></div>
      <div class="card" style="margin-top:14px"><div class="card-head"><h2>Recent call activity</h2></div>${cvRecentTable(m.recent, false)}</div>`;
  } catch (e) { body.innerHTML = errorCard(e, `${cvPfx()}-campaigns`); }
}

/* ---------------- Settings (C1) ---------------- */

async function renderCvSettings() {
  const body = $(`#${cvPfx()}-studio-body`);
  if (!body) return;
  body.innerHTML = skeleton("table", 8);
  try {
    const cat = await cvCat(true);
    const L = cat.policy_limits;
    const I = cat.integration;
    const st = (s) => badge(s, s === "CONNECTED" ? "ok" : s === "SIMULATED" || s === "FALLBACK_ROUTER" ? "warn" : "bad");
    body.innerHTML = `${cvStudioTabs()}<div class="cv-banner">Configured by the platform implementation team with the bank. Campaign users see these read-only. Credentials, API secrets, raw endpoints and provider keys are never shown here.</div>
      <div class="two-col"><div class="grid" style="gap:14px">
        <div class="card"><div class="card-head"><h2>Integrations</h2></div>
          <div class="list-row"><span class="k">CMS connection</span><span class="v">${esc(I.cms.name)} · ${esc(I.cms.environment)} ${st(I.cms.status)}</span></div>
          <div class="list-row"><span class="k">Speech / agent runtime</span><span class="v">${esc(I.speech.name)} · ${esc(I.speech.model)} ${st(I.speech.status)}</span></div>
          <div class="list-row"><span class="k">Telephony</span><span class="v">${esc(I.telephony.name)} ${st(I.telephony.status)}</span></div>
          <div class="list-row"><span class="k">SMS (payment links)</span><span class="v">${esc(I.sms.name)} ${st(I.sms.status)}</span></div></div>
        <div class="card"><div class="card-head"><h2>Standard CMS field mapping</h2></div>
          <div class="table-wrap"><table class="data"><thead><tr><th>Platform field</th><th>CMS source</th></tr></thead><tbody>
            ${cat.field_mapping.map((f) => `<tr><td>${esc(f.label)}</td><td class="mono" style="font-size:11.5px">${esc(f.source)}</td></tr>`).join("")}</tbody></table></div></div>
        <div class="card"><div class="card-head"><h2>Available actions</h2></div>
          ${cat.actions.map((a) => `<div class="list-row"><span class="k">${esc(a.label)}</span><span class="v"><span class="cv-tag ${a.write ? "write" : ""}">${a.write ? "write" : "read"}</span> enabled</span></div>`).join("")}</div>
      </div><div class="grid" style="gap:14px">
        <div class="card"><div class="card-head"><h2>Policy limits</h2></div>
          <div class="list-row"><span class="k">Permitted calling hours</span><span class="v">${L.calling_hours[0]}–${L.calling_hours[1]} ${esc(L.timezone)}</span></div>
          <div class="list-row"><span class="k">Permitted days</span><span class="v">${L.permitted_days.join(", ")}</span></div>
          <div class="list-row"><span class="k">Max attempts per customer (campaign)</span><span class="v">${L.max_attempts_campaign}</span></div>
          <div class="list-row"><span class="k">Max attempts per customer per day</span><span class="v">${L.max_attempts_day}</span></div>
          <div class="list-row"><span class="k">Max calls per day (bank)</span><span class="v">${L.max_calls_per_day.toLocaleString("en-IN")}</span></div>
          <div class="list-row"><span class="k">Provisioned concurrent calls</span><span class="v">${L.max_concurrent_calls}</span></div>
          <div class="list-row"><span class="k">Max callback horizon</span><span class="v">${L.max_callback_horizon_days} days</span></div>
          <div class="list-row"><span class="k">Restricted block-code categories</span><span class="v">${L.restrictive_block_categories.join(", ")}</span></div>
          <h3 style="margin:12px 0 6px">Mandatory stop rules</h3>
          ${cat.mandatory_stops.map((x) => `<div class="list-row" style="align-items:flex-start"><span class="k">${esc(x.label)}</span><span class="v" style="font-family:inherit;max-width:60%">${esc(x.behaviour)}</span></div>`).join("")}</div>
        <div class="card"><div class="card-head"><h2>Supported products, languages and voices</h2></div>
          <div class="list-row" style="align-items:flex-start"><span class="k">Loan products</span><span class="v" style="font-family:inherit;max-width:65%">${esc(cat.products.map((p) => p.label).join(", "))}</span></div>
          <div class="list-row" style="align-items:flex-start"><span class="k">Languages</span><span class="v" style="font-family:inherit;max-width:65%">${esc(cat.languages.map((p) => p.label).join(", "))}</span></div>
          <div class="list-row" style="align-items:flex-start"><span class="k">Approved voices</span><span class="v" style="font-family:inherit;max-width:65%">${esc(cat.voices.map((p) => p.label).join("; "))}</span></div>
          <div class="list-row"><span class="k">Human follow-up queues</span><span class="v" style="font-family:inherit">${esc(cat.destinations.map((d) => d.label).join("; "))}</span></div></div>
        <div class="card"><div class="card-head"><h2>Holiday calendar</h2></div>
          ${cat.holiday_calendars.map((h) => `<p class="strong" style="margin:0 0 6px">${esc(h.label)}</p><div class="chips">${h.dates.map((d) => `<span class="chip" style="padding-right:10px">${shortDate(d)}</span>`).join("")}</div>`).join("")}</div>
      </div></div>`;
  } catch (e) { body.innerHTML = errorCard(e, "cv-studio"); }
}

/* ---------------- events ---------------- */

document.addEventListener("input", (e) => {
  if (e.target.id === "cv-camp-q") {
    clearTimeout(cv.cqTimer);
    cv.cqTimer = setTimeout(() => { cv.campaignFilters.q = e.target.value.trim(); renderCvCampaigns().then(() => { const i = cvq("#cv-camp-q"); if (i) { i.focus(); i.setSelectionRange(i.value.length, i.value.length); } }); }, 250);
  }
});

function cvRerenderStep() {
  const host = cvq("#cv-camp-body");
  if (!host || !cv.camp) return;
  const editable = CAMP_EDITABLE.includes(cv.camp.status) && canFeature(`${cvPfx()}-campaigns`, "edit_campaigns");
  const y = window.scrollY;
  host.innerHTML = cv.campaignStep === "audience" ? cvAudienceStep(cv.cat, cv.camp, editable) : cvStrategyStep(cv.cat, cv.camp, editable);
  window.scrollTo({ top: y });
}

document.addEventListener("change", (e) => {
  const t = e.target;
  if (t.id === "cv-camp-status") { cv.campaignFilters.status = t.value; return renderCvCampaigns(); }
  if (t.id === "cv-camp-type") { cv.campaignFilters.offer_type = t.value; return renderCvCampaigns(); }
  if (t.dataset.cvCampProduct) {
    cv.camp.program_id = t.value;
    const form = t.closest("form");
    const fd = Object.fromEntries(new FormData(form).entries());
    Object.assign(cv.camp, { name: fd.name, description: fd.description, objective: fd.objective, start_date: fd.start_date, end_date: fd.end_date, owner: fd.owner, priority: fd.priority, agent_id: null });
    return renderCvCampaign($(`#${cvPfx()}-campaigns-body`));
  }
  if (t.dataset.cvLaunchMode) { cv.launchMode = t.value; return renderCvCampaign($(`#${cvPfx()}-campaigns-body`)); }
  if (t.dataset.cvLogic) { cv.aud.logic = t.value; return; }
  if (t.dataset.cvF) {
    const form = t.closest("form");
    cvReadFilters(form);
    const f = cv.aud[t.dataset.cvF][Number(t.dataset.i)];
    if (t.dataset.k === "field") {
      const spec = cv.cat.audience_fields.find((x) => x.code === t.value);
      Object.assign(f, { field: t.value, op: spec.ops[0], value: spec.type === "multi" ? [] : null });
      return cvRerenderStep();
    }
    if (t.dataset.k === "op") { f.op = t.value; f.value = null; return cvRerenderStep(); }
    return;
  }
  if (t.dataset.sDay) {
    const days = new Set(cv.strat.calendar.days || []);
    t.checked ? days.add(t.dataset.sDay) : days.delete(t.dataset.sDay);
    cv.strat.calendar.days = cv.cat.weekdays.filter((d) => days.has(d));
    return cvRerenderStep();
  }
  if (t.dataset.s) {
    const p = t.dataset.s;
    let v = t.type === "checkbox" ? t.checked : t.value;
    if (t.type === "number") v = t.value === "" ? null : Number(t.value);
    if (p === "priority.tie" && v === "") v = null;
    setPath(cv.strat, p, v);
    if (t.tagName === "SELECT" || t.type === "checkbox") cvRerenderStep();
  }
});

document.addEventListener("toggle", (e) => {
  const d = e.target;
  if (!(d instanceof HTMLDetailsElement) || !d.dataset.cvSec) return;
  (cv.openSections ||= new Set())[d.open ? "add" : "delete"](d.dataset.cvSec);
}, true);

async function cvRunSlot(id, btn) {
  if (btn) { btn.disabled = true; btn.textContent = "Dialling…"; }
  toast("Running the calling slot. Connected calls are real agent conversations and take a few seconds each.", "");
  const out = await cvCall(`${cvApi()}/campaigns/${id}/run-slot`, "POST", {});
  if (out) {
    cv.lastSlot = out;
    toast(out.calls.length ? `Slot ${shortDateTime(out.slot_at)}: ${out.calls.length} call${out.calls.length === 1 ? "" : "s"} placed.` : (out.note || "No customer was due."), "ok");
    cv.monitorId = id;
    cv.campaignId = null;
    if (state.view !== `${cvPfx()}-campaigns`) { history.pushState(null, "", `#/${cvPfx()}-campaigns`); setView(`${cvPfx()}-campaigns`, { noLoad: true }); }
    renderCvCampaigns();
  } else if (btn) { btn.disabled = false; btn.textContent = "Run next calling slot"; }
}

document.addEventListener("click", async (e) => {
  const t = e.target;
  if (t.closest("[data-cv-new-campaign]")) { cv.campaignId = "new"; cv.workingFor = null; return renderCvCampaigns(); }
  if (t.closest("[data-cv-back-campaigns]")) { e.preventDefault(); cv.campaignId = null; cv.monitorId = null; renderCrumbs(); return renderCvCampaigns(); }
  const open = t.closest("[data-cv-campaign]");
  if (open) {
    e.preventDefault();
    cv.campaignId = open.dataset.cvCampaign; cv.monitorId = null; cv.workingFor = null; cv.campaignStep = "details";
    if (state.view !== `${cvPfx()}-campaigns`) { history.pushState(null, "", `#/${cvPfx()}-campaigns`); setView(`${cvPfx()}-campaigns`, { noLoad: true }); }
    return renderCvCampaigns();
  }
  const mon = t.closest("[data-cv-monitor]");
  if (mon) {
    e.preventDefault();
    cv.monitorId = mon.dataset.cvMonitor; cv.campaignId = null;
    if (state.view !== `${cvPfx()}-campaigns`) { history.pushState(null, "", `#/${cvPfx()}-campaigns`); setView(`${cvPfx()}-campaigns`, { noLoad: true }); }
    return renderCvCampaigns();
  }
  const step = t.closest("[data-cv-camp-step]");
  if (step) {
    const form = cvq("#cv-camp-body form");
    if (form && cv.campaignStep === "audience") cvReadFilters(form);
    cv.campaignStep = step.dataset.cvCampStep;
    return renderCvCampaign($(`#${cvPfx()}-campaigns-body`));
  }
  const add = t.closest("[data-cv-f-add]");
  if (add) {
    cvReadFilters(add.closest("form"));
    const offers = cvKind() === "OFFERS";
    const first = cv.cat.audience_fields.find((x) => x.code === (offers ? "ACCOUNT_STATUS" : "DPD"));
    (cv.aud[add.dataset.cvFAdd] ||= []).push(offers ? { field: first.code, op: "IS", value: "ACTIVE" } : { field: first.code, op: "GT", value: null });
    return cvRerenderStep();
  }
  const del = t.closest("[data-cv-f-del]");
  if (del) {
    cvReadFilters(del.closest("form"));
    cv.aud[del.dataset.cvFDel].splice(Number(del.dataset.i), 1);
    return cvRerenderStep();
  }
  if (t.closest("[data-cv-preview]")) {
    const pv = await cvCall(`${cvApi()}/campaigns/${cv.campaignId}/preview`, "POST", {});
    if (pv) { cv.preview = pv; cvRerenderStep(); }
    return;
  }
  if (t.closest("[data-cv-save-notes]")) {
    const notes = cvq("#cv-c-notes")?.value || "";
    if (await cvCall(`${cvApi()}/campaigns/${cv.campaignId}`, "PATCH", { notes }, "Draft saved.")) cvLoadReview();
    return;
  }
  const slot = t.closest("[data-cv-slot]");
  if (slot) return cvRunSlot(slot.dataset.cvSlot, slot);
  const stc = t.closest("[data-cv-state]");
  if (stc) {
    const action = stc.dataset.cvState;
    let confirmed = false;
    if (action === "STOP") {
      ({ confirmed } = await confirmDialog({ title: "Stop campaign", message: "No further calls will be placed. Customers not yet reached are marked stopped. This cannot be undone.", confirmLabel: "Stop campaign", danger: true }));
      if (!confirmed) return;
    }
    const out = await cvCall(`${cvApi()}/campaigns/${stc.dataset.id}/state`, "POST", { action, confirmed }, `Campaign ${action === "PAUSE" ? "paused" : action === "RESUME" ? "resumed" : "stopped"}.`);
    if (out) renderCvCampaigns();
    return;
  }
  const tr = t.closest("[data-cv-transcript]");
  if (tr) {
    const a = await cvCall(`${cvApi()}/attempts/${tr.dataset.cvTranscript}`, "GET");
    if (!a) return;
    const turns = (a.transcript || []).map((x) => ({ who: x.speaker, text: x.text }));
    showHtmlModal("Call transcript", `<p class="hint">${esc(humanize(a.disposition))} · engine ${esc(humanize(a.engine || ""))} · <span class="cv-tag sim">simulated call</span></p>
      <div class="transcript">${turns.map((x) => `<div class="bubble ${esc(x.who)}"><div class="who">${x.who === "AGENT" ? "Agent" : "Customer"}</div>${esc(x.text)}</div>`).join("") || `<p class="hint">No conversation (the call did not connect).</p>`}</div>`);
  }
});

const _handleEnhanceFormCamp = window.handleEnhanceForm;
window.handleEnhanceForm = async function handleCvCampaignForms(kind, data, form) {
  if (!kind.startsWith("x-cv-camp")) return _handleEnhanceFormCamp(kind, data, form);
  const id = cv.campaignId;
  if (kind === "x-cv-camp-details" && cvKind() === "OFFERS") return ofCampDetailsSubmit(form, data);
  if (kind === "x-cv-camp-details") {
    if (!data.agent_id) return toast("Choose a published voice agent for this product.", "error");
    if (data.end_date < data.start_date) return toast("End date must be on or after the start date.", "error");
    const body = { name: data.name, description: data.description || null, program_id: data.program_id, objective: data.objective,
                   agent_id: data.agent_id, start_date: data.start_date, end_date: data.end_date, owner: data.owner, priority: data.priority };
    if (id === "new") {
      const out = await cvCall(`${cvApi()}/campaigns`, "POST", { ...body, strategy: cv.strat }, "Draft campaign created.");
      if (out) { cv.campaignId = out.campaign_id; cv.workingFor = null; cv.campaignStep = "audience"; renderCvCampaigns(); }
    } else if (await cvCall(`${cvApi()}/campaigns/${id}`, "PATCH", body, "Details saved.")) {
      cv.workingFor = null; renderCvCampaigns();
    }
    return;
  }
  if (kind === "x-cv-camp-audience") {
    cvReadFilters(form);
    const bad = [...cv.aud.filters, ...cv.aud.exclusions].find((f) => f.value === null || (Array.isArray(f.value) && !f.value.length));
    if (bad) return toast(`Give a value for the ${cvLabel(cv.cat.audience_fields.map((x) => ({ code: x.code, label: x.label })), bad.field)} filter.`, "error");
    if (!cv.aud.filters.length) return toast("Add at least one filter.", "error");
    const ok = await cvCall(`${cvApi()}/campaigns/${id}`, "PATCH", { audience: cv.aud });
    if (!ok) return;
    const pv = await cvCall(`${cvApi()}/campaigns/${id}/preview`, "POST", {}, "Audience saved and previewed.");
    if (pv) { cv.preview = pv; cv.camp = { ...cv.camp, status: ok.status }; cvRerenderStep(); }
    return;
  }
  if (kind === "x-cv-camp-strategy") {
    if (await cvCall(`${cvApi()}/campaigns/${id}`, "PATCH", { strategy: cv.strat }, "Calling strategy saved. Launch the campaign when you're ready.")) { cv.workingFor = null; renderCvCampaigns(); }
    return;
  }
  if (kind === "x-cv-camp-submit") {
    if (await cvCall(`${cvApi()}/campaigns/${id}/submit`, "POST", { notes: data.notes || "" }, "Submitted for approval.")) { cv.workingFor = null; cv.campaignStep = "approval"; renderCvCampaigns(); }
    return;
  }
  if (kind === "x-cv-camp-decision") {
    if (data.decision !== "APPROVE" && !(data.comments || "").trim()) return toast("Comments are required to reject or send back.", "error");
    if (await cvCall(`${cvApi()}/campaigns/${id}/decision`, "POST", { decision: data.decision, comments: data.comments || null }, "Decision recorded.")) { cv.workingFor = null; renderCvCampaigns(); }
    return;
  }
  if (kind === "x-cv-camp-launch") {
    const out = await cvCall(`${cvApi()}/campaigns/${id}/launch`, "POST", { mode: data.mode, at: data.at || null, confirmed: Boolean(data.confirmed) },
      data.mode === "NOW" ? "Campaign launched." : "Campaign scheduled.");
    if (out) { cv.monitorId = id; cv.campaignId = null; renderCvCampaigns(); }
    return;
  }
  return _handleEnhanceFormCamp(kind, data, form);
};
