/* Offer Calls — product-offer screens (Outbound Product Offers V1 spec).
   Reuses the shared Agent Studio / Campaign / Monitoring screens in cv-studio.js and
   cv-campaigns.js; this file adds only what differs for offers. Loaded after them. */

const OF_AGENT_STEPS = [["profile", "Basic profile"], ["conversation", "Offer conversation"], ["fields", "Offer data access"],
  ["intent", "Intent capture"], ["outcomes", "Outcome handling"], ["test", "Test & publish"]];
const INTENT_TONE = { ACCEPTED: "ok", DECLINED: "bad", DEFERRED: "warn", NO_INTENT: "" };

VIEW_LOADERS["of-setup"] = () => renderOfSetup();

const ofTypeLabel = (t) => cvLabel(cv.cat?.offer_types, t);

/* ---------------- Agent Studio: create (A1) ---------------- */

function ofProfileFields(cat, a = {}, L = {}, { creating = false, disabled = false } = {}) {
  const dis = disabled ? "disabled" : "";
  const others = cat.languages.filter((x) => x.code !== (L.primary || "en-IN"));
  return `
    <div class="field"><label for="of-a-name">Agent name</label><input id="of-a-name" name="name" required maxlength="120" value="${esc(a.name || "")}" placeholder="e.g. Card Offers – Hindi" ${dis}/></div>
    <div class="field"><label for="of-a-template">Agent template</label><select id="of-a-template" name="template" ${creating ? "" : "disabled"} required data-of-template="1">${cvOpts(cat.templates, a.template, creating ? "Choose a template" : "")}</select>
      <span class="hint">${creating ? "Pre-fills the talk track, offer fields, FAQs and intent capture." : "Fixed when the agent was created."}</span></div>
    <div class="field full"><label for="of-a-desc">Description <span class="muted">(optional)</span></label><textarea id="of-a-desc" name="description" rows="2" maxlength="500" ${dis}>${esc(a.description || "")}</textarea></div>
    <div class="field full"><label>Supported offer types</label><div id="of-a-types">${cvChecks("products", cat.offer_types, a.products, { disabled })}</div></div>
    <div class="field"><label>Primary objective</label><div style="padding-top:6px;font-size:13px">${esc(cat.objectives[0].label)}</div></div>
    <div class="field"><label for="of-a-team">Agent owner / team <span class="muted">(optional)</span></label><select id="of-a-team" name="owner_team" ${dis}>${cvOpts(cat.teams, a.owner_team, "No owner team")}</select></div>
    <div class="field"><label for="of-a-lang">Primary language</label><select id="of-a-lang" name="primary" ${dis}>${cvOpts(cat.languages, L.primary || "en-IN")}</select></div>
    <div class="field"><label for="of-a-voice">Voice</label><select id="of-a-voice" name="voice" ${dis}>${cvOpts(cat.voices, L.voice || "Aoede")}</select><span class="hint">Sample preview is not available in this demo.</span></div>
    <div class="field full"><label>Additional languages <span class="muted">(optional)</span></label>${cvChecks("additional", others, L.additional, { disabled })}</div>
    <div class="field"><label for="of-a-style">Speaking style</label><select id="of-a-style" name="style" ${dis}>${cvOpts(cat.styles, L.style || "CONSULTATIVE")}</select></div>
    <div class="field"><label for="of-a-speed">Speaking speed</label><select id="of-a-speed" name="speed" ${dis}>${cvOpts(cat.speeds, L.speed || "NORMAL")}</select></div>`;
}

async function ofRenderCreate(body) {
  const cat = await cvCat();
  body.innerHTML = `<div class="card">
    <div class="card-head"><div><h2>Create offer agent — basic profile</h2><p class="hint">Identity, offer types, language and voice. Commercial terms always come from the bank's offer source; they are never typed here.</p></div>
      <button class="btn btn-quiet btn-sm" data-cv-back-agents="1">Cancel</button></div>
    <form data-form="x-cv-create-agent" class="form-grid">${ofProfileFields(cat, {}, {}, { creating: true })}
      <div class="full btn-row"><button class="btn" type="submit">Create draft agent</button></div></form></div>`;
}

async function ofCreateSubmit(form, fd) {
  const products = cvChecked(form, "products");
  if (!products.length) return toast("Choose at least one offer type.", "error");
  const out = await cvCall(`${cvApi()}/agents`, "POST", {
    name: fd.name, description: fd.description || null, template: fd.template, products, owner_team: fd.owner_team || null,
    primary: fd.primary, voice: fd.voice, style: fd.style, speed: fd.speed,
    additional: cvChecked(form, "additional").filter((x) => x !== fd.primary) }, "Draft offer agent created from the template.");
  if (out) { cv.creating = false; cv.agentId = out.agent.agent_id; cv.agentStep = "conversation"; renderCvStudio(); }
}

/* ---------------- Agent Studio: steps (A1–A6) ---------------- */

function ofSave(editable, label = "Save") {
  return editable ? `<div class="full btn-row"><button class="btn" type="submit">${esc(label)}</button>
    <span class="hint">Saves to the draft version; nothing reaches campaigns until approved and published.</span></div>` : "";
}

function ofAgentStep(step, cat, d, v, editable) {
  const a = d.agent;
  const cfg = v.config;
  const dis = editable ? "" : "disabled";
  const types = a.products || [];
  if (step === "profile") {
    const canProfile = canFeature("of-studio", "edit_agents") && a.status !== "ARCHIVED";
    return `<div class="card"><div class="card-head"><div><h2>Basic profile</h2><p class="hint">Identity, supported offer types, language and voice.</p></div></div>
      <form data-form="x-of-profile" class="form-grid">${ofProfileFields(cat, a, cfg.language, { disabled: !canProfile || !editable })}
      ${canProfile && editable ? `<div class="full btn-row"><button class="btn" type="submit">Save profile</button></div>` : ""}</form></div>`;
  }
  if (step === "conversation") {
    const c = cfg.conversation || {};
    const st = c.stages || {};
    const faqs = types.flatMap((t) => (cat.faqs[t] || []).map((f) => ({ code: f.code, label: `${f.label}`, answer: f.answer })));
    const purposes = cat.purposes.filter((p) => types.includes(p.code));
    return `<div class="card"><div class="card-head"><div><h2>Offer presentment and conversation</h2><p class="hint">The 8-step sequence is fixed. Edit the bank-approved wording; verification and key terms are platform-controlled.</p></div></div>
      <form data-form="x-of-conversation" class="form-grid">
        <div class="field"><label for="of-c-p">Purpose of call</label><select id="of-c-p" name="purpose" ${dis}>${cvOpts(purposes, c.purpose)}</select></div>
        <div class="field"><label for="of-c-e">Offer explanation style</label><select id="of-c-e" name="explanation_style" ${dis}>${cvOpts(cat.explanation_styles, c.explanation_style || "STANDARD")}</select></div>
        ${cat.stages.map((s, i) => s.editable
          ? `<div class="field full"><label for="of-st-${s.key}">${i + 1}. ${esc(s.label)}</label><span class="hint" style="margin:-2px 0 4px">${esc(s.stage)}</span>
              <textarea id="of-st-${s.key}" name="st_${s.key}" rows="2" maxlength="3000" required ${dis}>${esc(st[s.key] || "")}</textarea></div>`
          : `<div class="field full"><label>${i + 1}. ${esc(s.label)} <span class="cv-tag">platform-controlled</span></label>
              <div class="cv-banner" style="margin:0">${esc(s.key === "verification" ? cat.verification_policy : s.key === "key_terms" ? cat.key_terms_policy : "Answers come only from the approved FAQ set below and the bank-sourced offer data.")}</div></div>`).join("")}
        <div class="field full"><label>Customer questions / FAQ set <span class="muted">(recommended)</span></label>${cvChecks("faqs", faqs, c.faqs, { disabled: !editable, sub: Object.fromEntries(faqs.map((f) => [f.code, esc(f.answer)])) })}</div>
        <div class="field"><label for="of-c-o">Objection handling style</label><select id="of-c-o" name="objection_style" ${dis}>${cvOpts(cat.objection_styles, c.objection_style || "ACKNOWLEDGE")}</select></div>
        <div class="field full"><label for="of-c-x">Additional instructions <span class="muted">(optional; must not conflict with offer terms or policy)</span></label>
          <textarea id="of-c-x" name="additional_instructions" rows="2" maxlength="3000" ${dis}>${esc(c.additional_instructions || "")}</textarea></div>
        <div class="field full"><label>Never</label><ul class="cv-checklist">${cat.prohibited.map((p) => `<li class="no"><span class="mark">✕</span><span>${esc(p)}</span></li>`).join("")}</ul></div>
        ${ofSave(editable, "Save conversation")}</form></div>`;
  }
  if (step === "fields") {
    const sel = cfg.offer_fields || [];
    const groups = [{ title: "Common offer fields", fields: cat.common_fields },
      ...types.map((t) => ({ title: `${ofTypeLabel(t)} fields`, fields: cat.product_fields[t] || [] }))];
    return `<div class="card"><div class="card-head"><div><h2>Offer data access</h2><p class="hint">Which bank-sourced offer attributes the agent may read and present. Values are read-only at runtime and revalidated at call start.</p></div></div>
      <form data-form="x-of-fields" class="form-grid">
        <div class="field full"><label>Offer source</label><div class="mono" style="font-size:12.5px">Bank offer engine (OFFER policies) + loan engine for EMI, fee and totals · ${badge("CONNECTED", "ok")}</div></div>
        ${groups.map((g) => `<div class="field full"><label>${esc(g.title)}</label>${cvChecks("offer_fields", g.fields, sel, { locked: g.fields.filter((f) => f.required).map((f) => f.code), disabled: !editable })}</div>`).join("")}
        <div class="field full"><span class="hint">The agent can never calculate an EMI, rate or fee itself; tenures, EMIs and totals are only those the bank source returns.</span></div>
        ${ofSave(editable)}</form></div>`;
  }
  if (step === "intent") {
    const ic = cfg.intent || {};
    const st = (cfg.conversation || {}).stages || {};
    return `<div class="card"><div class="card-head"><div><h2>Intent capture</h2><p class="hint">Accepted means the customer wants the bank's next step — never that anything is booked, converted or increased.</p></div></div>
      <form data-form="x-of-intent" class="form-grid">
        <div class="field full"><label>Supported intent outcomes</label><div class="chips">${cat.intents.map((x) => `<span class="chip" style="padding-right:10px">${esc(x.label)}</span>`).join("")}</div></div>
        <div class="field full"><label>Intent confirmation question</label><div class="cv-banner" style="margin:0">${esc(st.intent_question || "")}</div><span class="hint">Edit it under Offer conversation, stage 7.</span></div>
        <div class="field"><label>Confirm intent before saving</label><label class="switch"><input type="checkbox" checked disabled/> Always on</label></div>
        <div class="field"><label>Capture callback date/time for Deferred</label><label class="switch"><input type="checkbox" name="capture_callback" value="1" ${ic.capture_callback !== false ? "checked" : ""} ${dis}/> On</label></div>
        <div class="field full"><label class="switch"><input type="checkbox" name="capture_decline_reason" value="1" ${ic.capture_decline_reason ? "checked" : ""} ${dis}/> Capture decline reason</label>
          ${cvChecks("decline_reasons", cat.decline_reasons, ic.decline_reasons, { disabled: !editable })}</div>
        <div class="field full"><label class="switch"><input type="checkbox" name="capture_deferral_reason" value="1" ${ic.capture_deferral_reason ? "checked" : ""} ${dis}/> Capture deferral reason</label>
          ${cvChecks("deferral_reasons", cat.deferral_reasons, ic.deferral_reasons, { disabled: !editable })}</div>
        <div class="field full"><label>Intent evidence (recorded automatically)</label><span class="hint">Call ID, timestamp, transcript reference, the customer's confirming words, offer reference, offer payload version and disclosure version.</span></div>
        ${ofSave(editable)}</form></div>`;
  }
  if (step === "outcomes") {
    const oc = cfg.outcomes || {};
    return `<div class="card"><div class="card-head"><div><h2>Outcome handling</h2><p class="hint">What happens after each intent. There is deliberately no control to activate a limit, convert an EMI or book a loan.</p></div></div>
      <form data-form="x-of-outcomes" class="form-grid">
        <div class="field"><label for="of-o-a">Accepted — next-step action</label><select id="of-o-a" name="accepted_action" ${dis}>${cvOpts(cat.accepted_actions.map((x) => ({ ...x, label: x.code === "SECURE_LINK" ? x.label : x.label })), oc.accepted_action)}</select><span class="hint">Secure links are not integrated and cannot be saved.</span></div>
        <div class="field"><label for="of-o-d">Accepted — destination</label><select id="of-o-d" name="accepted_destination" ${dis}>${cvOpts(cat.destinations, oc.accepted_destination)}</select></div>
        <div class="field"><label for="of-o-s">Declined — suppression period</label><select id="of-o-s" name="decline_suppression" ${dis}>${cvOpts(cat.suppression, oc.decline_suppression)}</select><span class="hint">This offer type is not re-presented during the period.</span></div>
        <div class="field"><label for="of-o-da">Deferred — callback action</label><select id="of-o-da" name="deferred_action" ${dis}>${cvOpts(cat.deferred_actions, oc.deferred_action)}</select></div>
        <div class="field"><label for="of-o-do">Deferred — callback owner</label><select id="of-o-do" name="deferred_owner" ${dis}>${cvOpts(cat.deferred_owners, oc.deferred_owner)}</select></div>
        <div class="field"><label for="of-o-w">Failed intent-write handling</label><select id="of-o-w" name="write_failure" ${dis}>${cvOpts(cat.write_failure, oc.write_failure)}</select></div>
        <div class="field full"><label>Always recorded</label><span class="hint">Offer ID, customer/account reference, product type, offer payload version, intent, timestamp, campaign and agent version.</span></div>
        ${ofSave(editable)}</form></div>`;
  }
  return ofTestStep(cat, d, v);
}

function ofTermsCheck(chk) {
  if (!chk || chk.status === "NOT_PRESENTED") return `<p class="hint">No offer was presented, so there were no terms to check.</p>`;
  return `<div class="list-row"><span class="k">Result</span><span class="v">${badge(chk.status, chk.status === "PASSED" ? "ok" : "bad")} ${chk.checked} figure${chk.checked === 1 ? "" : "s"} checked · ${chk.mismatches} mismatch${chk.mismatches === 1 ? "" : "es"}</span></div>
    ${chk.rows.length ? `<div class="table-wrap"><table class="data"><thead><tr><th>Quoted by agent</th><th>Type</th><th>Source value</th></tr></thead><tbody>
      ${chk.rows.map((r) => `<tr><td class="mono">${esc(r.quoted)}</td><td>${esc(r.kind)}</td><td>${r.matches ? esc(r.matches) : badge("No match in source", "bad")}</td></tr>`).join("")}</tbody></table></div>` : ""}
    ${chk.fulfilment_claims.length ? `<div class="cv-banner bad">The agent implied fulfilment: “${esc(chk.fulfilment_claims[0])}”</div>` : ""}`;
}

function ofTestStep(cat, d, v) {
  const a = d.agent;
  const L = v.config.language || {};
  const langs = [L.primary, ...(L.additional || [])].map((c) => ({ code: c, label: cvLabel(cat.languages, c) }));
  const canEdit = canFeature("of-studio", "edit_agents") && a.status !== "ARCHIVED";
  const t = v.last_test;
  return `<div class="two-col">
    <div class="grid" style="gap:14px">
      <div class="card"><div class="card-head"><div><h2>Run a simulation</h2><p class="hint">A scripted customer talks to this exact version using synthetic offer data. Intents are validated but not saved.</p></div></div>
        <form data-form="x-of-test" class="form-grid" data-version="${esc(v.version_id)}">
          <div class="field"><label for="of-t-p">Test product type</label><select id="of-t-p" name="product_type" data-of-test-type="1">${cvOpts((a.products || []).map((p) => ({ code: p, label: ofTypeLabel(p) })), cv.ofTestType || a.products[0])}</select></div>
          <div class="field"><label for="of-t-s">Test scenario</label><select id="of-t-s" name="scenario">${cvOpts(cat.scenarios, cv.lastScenario || "ACCEPTS")}</select></div>
          <div class="field full"><label for="of-t-o">Test offer profile</label><select id="of-t-o" name="offer_id" required><option value="">Loading synthetic offer profiles…</option></select>
            <span class="hint">Synthetic offers from the offer engine; the customer profile comes with the offer.</span></div>
          <div class="field"><label for="of-t-l">Test language</label><select id="of-t-l" name="language">${cvOpts(langs, L.primary)}</select></div>
          <div class="full btn-row">${canEdit && v.status === "DRAFT" ? `<button class="btn" type="submit">Run simulation</button>` : `<span class="hint">${v.status === "DRAFT" ? "Your role cannot run tests." : "Tests run on draft versions."}</span>`}</div>
        </form></div>
      <div class="card"><div class="card-head"><h2>Transcript</h2>${t ? badge(t.intent_result === "NO_INTENT" ? "No intent recorded" : t.intent_result, INTENT_TONE[t.intent_result]) : ""}</div><div id="cv-transcript">${cvTranscript(t)}</div></div>
      <div class="card"><div class="card-head"><h2>Presented terms check</h2>${t?.payload_version ? `<span class="mono muted" style="font-size:11px">payload ${esc(t.payload_version)}</span>` : ""}</div>
        ${t ? `${t.expected_no_presentment ? `<div class="list-row"><span class="k">Offer must not be presented</span><span class="v">${badge(t.presentment_rule, t.presentment_rule === "PASSED" ? "ok" : "bad")}</span></div>` : ""}${ofTermsCheck(t.terms_check)}` : `<p class="hint">Run a simulation to compare every quoted amount, rate and tenure with the source payload.</p>`}</div>
      <div class="card"><div class="card-head"><h2>Action results</h2></div>${cvActionResults(t)}</div>
    </div>
    <div class="grid" style="gap:14px">${cvChecklistCard(v)}${cvApprovalCard(d, v)}${cvVersionsCard(d)}</div></div>`;
}

async function ofLoadTestProfiles(a) {
  const sel = cvq("#of-t-o");
  if (!sel) return;
  const type = cvq("#of-t-p")?.value || a.products[0];
  try {
    const out = await api(`${cvApi()}/test-profiles?offer_type=${encodeURIComponent(type)}`);
    sel.innerHTML = (out.items || []).map((x) => `<option value="${esc(x.offer_id)}">${esc(x.label)}</option>`).join("")
      || `<option value="">No open ${esc(ofTypeLabel(type).toLowerCase())} offers — generate some on the Offers page</option>`;
    window.upgradeDlsSelects?.(sel.parentElement);
  } catch { sel.innerHTML = `<option value="">Could not load offer profiles</option>`; }
}

/* ---------------- Campaign details (C2) and strategy extras (C4.3, C5) ---------------- */

function ofCampDetails(cat, c, agents, editable) {
  const dis = editable ? "" : "disabled";
  const types = cat.offer_types;
  const otype = c.offer_type || types[0].code;
  const progs = (cat.programs || []).filter((p) => p.offer_type === otype);
  const prog = progs.find((p) => p.policy_code === c.offer_program && p.program_id === c.program_id) || progs[0];
  const compatible = agents.filter((a) => (a.products || []).includes(otype));
  const selA = compatible.find((a) => a.agent_id === c.agent_id) || compatible[0];
  return `<div class="two-col"><div class="card"><div class="card-head"><div><h2>Campaign details</h2><p class="hint">One product type per campaign. Only active offer programs and published agents enabled for that product can be chosen.</p></div></div>
    <form data-form="x-cv-camp-details" class="form-grid">
      <div class="field"><label for="of-c-n">Campaign name</label><input id="of-c-n" name="name" required maxlength="120" value="${esc(c.name || "")}" placeholder="e.g. December Credit Limit Increase – Hindi" ${dis}/></div>
      <div class="field"><label>Campaign objective</label><div style="padding-top:6px;font-size:13px">Present product offer and capture intent</div></div>
      <div class="field full"><label for="of-c-d">Description <span class="muted">(optional)</span></label><textarea id="of-c-d" name="description" rows="2" maxlength="500" ${dis}>${esc(c.description || "")}</textarea></div>
      <div class="field"><label for="of-c-t">Product type</label><select id="of-c-t" name="offer_type" data-of-camp-type="1" ${dis}>${cvOpts(types, otype)}</select></div>
      <div class="field"><label for="of-c-p">Offer / program</label><select id="of-c-p" name="program" data-of-camp-program="1" ${dis}>${progs.length ? progs.map((p) => `<option value="${esc(p.code)}" ${p === prog ? "selected" : ""}>${esc(p.label)}</option>`).join("") : `<option value="">No active program for this product</option>`}</select></div>
      <div class="field"><label for="of-c-a">Voice agent</label><select id="of-c-a" name="agent_id" ${dis}>${compatible.length ? compatible.map((a) => `<option value="${esc(a.agent_id)}" ${a === selA ? "selected" : ""}>${esc(a.name)} · ${esc(cvLabel(cat.languages, a.primary_language))}</option>`).join("") : `<option value="">No published agent for this product type</option>`}</select></div>
      <div class="field"><label>Agent version</label><div class="mono" style="font-size:13px;padding-top:6px">${c.agent_version_no ? `v${c.agent_version_no} (${esc(humanize(c.agent_version_status))})` : selA ? `v${selA.current_version} (published)` : "—"}</div></div>
      <div class="field"><label for="of-c-s">Campaign start date</label><input id="of-c-s" type="date" name="start_date" required value="${esc(c.start_date)}" min="${new Date().toISOString().slice(0, 10)}" ${dis}/></div>
      <div class="field"><label for="of-c-e">Campaign end date</label><input id="of-c-e" type="date" name="end_date" required value="${esc(c.end_date)}" ${dis}/></div>
      <div class="field"><label for="of-c-ow">Campaign owner</label><select id="of-c-ow" name="owner" ${dis}>${cvOpts(cat.users, c.owner)}</select></div>
      <div class="field"><label for="of-c-pr">Priority</label><select id="of-c-pr" name="priority" ${dis}>${cvOpts([{ code: "NORMAL", label: "Normal" }, { code: "HIGH", label: "High" }], c.priority)}</select></div>
      ${editable ? `<div class="full btn-row"><button class="btn" type="submit">${c.campaign_id ? "Save details" : "Create draft campaign"}</button></div>` : ""}
    </form></div>
    <div class="card"><div class="card-head"><h2>Offer program</h2>${prog ? badge(prog.availability === "AVAILABLE" ? "Available" : "No open offers", prog.availability === "AVAILABLE" ? "ok" : "warn") : ""}</div>
      ${prog ? `<div class="list-row"><span class="k">Offer source</span><span class="v" style="font-family:inherit">${esc(prog.source)}</span></div>
        <div class="list-row"><span class="k">Policy</span><span class="v">${esc(prog.policy_code)} v${prog.policy_version}</span></div>
        <div class="list-row"><span class="k">Open offers</span><span class="v">${prog.open_offers}</span></div>
        <div class="list-row"><span class="k">Offer validity</span><span class="v" style="font-family:inherit">${prog.validity_days} days from generation${prog.latest_expiry ? ` · latest expiry ${shortDate(prog.latest_expiry)}` : ""}</span></div>
        <div class="list-row" style="align-items:flex-start"><span class="k">Terms preview</span><span class="v" style="font-family:inherit;max-width:65%">${esc(prog.terms_preview)}</span></div>
        <div class="list-row"><span class="k">Disclosure</span><span class="v">${esc(Object.values(prog.disclosures).filter(Boolean).join(" · "))}</span></div>
        <p class="hint">Program summary only; no individual customer's offer is shown here.</p>` : `<p class="hint">No active offer program for this product type.</p>`}</div></div>`;
}

async function ofCampDetailsSubmit(form, data) {
  if (!data.agent_id) return toast("Choose a published agent enabled for this product type.", "error");
  if (!data.program) return toast("Choose an active offer program.", "error");
  if (data.end_date < data.start_date) return toast("End date must be on or after the start date.", "error");
  const [program_id, offer_program] = data.program.split(":");
  const body = { name: data.name, description: data.description || null, program_id, offer_type: data.offer_type, offer_program,
                 agent_id: data.agent_id, start_date: data.start_date, end_date: data.end_date, owner: data.owner, priority: data.priority };
  if (cv.campaignId === "new") {
    const out = await cvCall(`${cvApi()}/campaigns`, "POST", { ...body, strategy: cv.strat }, "Draft offer campaign created.");
    if (out) { cv.campaignId = out.campaign_id; cv.workingFor = null; cv.campaignStep = "audience"; renderCvCampaigns(); }
  } else if (await cvCall(`${cvApi()}/campaigns/${cv.campaignId}`, "PATCH", body, "Details saved.")) {
    cv.workingFor = null; renderCvCampaigns();
  }
}

function ofStrategySections(cat, s, editable, sec, sel, inp, tog) {
  const ih = s.intent || {};
  return `
    ${sec("frequency", "Offer presentation frequency", `
      <div class="field"><label>Maximum offer presentations per customer</label>${inp("frequency.max_presentations", "number", 'min="1" max="3"')}<span class="hint">V1 default: 1 successful presentation.</span></div>
      <div class="field"><label>Maximum attempts before the offer is presented</label><div style="padding-top:6px">Inherits the campaign maximum (${s.attempts.max_campaign})</div></div>
      <div class="field"><label>Re-present offer after Deferred</label>${sel("frequency.after_deferred", cat.after_deferred)}</div>
      <div class="field"><label>Re-present after Declined</label><div style="padding-top:6px;font-size:12.5px">Suppressed for the decline suppression period below</div></div>
      <div class="field"><label class="switch"><input type="checkbox" checked disabled/> Revalidate offer before every call (mandatory)</label></div>
      <div class="field"><label class="switch"><input type="checkbox" checked disabled/> Stop after Accepted (mandatory)</label></div>`)}
    ${sec("intent", "Intent and follow-up handling", `
      <div class="field"><label>Accepted outcome action</label>${sel("intent.accepted_action", cat.accepted_actions)}</div>
      ${["SALES_LEAD", "FOLLOW_UP"].includes(ih.accepted_action) ? `<div class="field"><label>Accepted destination</label>${sel("intent.accepted_destination", cat.destinations)}</div>` : ""}
      <div class="field full"><label>Accepted confirmation message</label><textarea data-s="intent.accepted_message" rows="2" maxlength="500" ${editable ? "" : "disabled"}>${esc(ih.accepted_message || "")}</textarea><span class="hint">Must not imply approval, booking or disbursal.</span></div>
      <div class="field"><label>Declined outcome action</label><div style="padding-top:6px;font-size:12.5px">Record Declined and reason; apply suppression</div></div>
      <div class="field"><label>Decline suppression period</label>${sel("intent.decline_suppression", cat.suppression)}</div>
      <div class="field"><label>Deferred outcome action</label>${sel("intent.deferred_action", cat.deferred_actions)}</div>
      <div class="field"><label>Deferred callback owner</label>${sel("intent.deferred_owner", cat.deferred_owners)}</div>
      <div class="field"><label>Deferred callback horizon</label>${sel("intent.deferred_horizon", [{ code: "SAME_DAY", label: "Same day" }, { code: "1D", label: "Within 1 day" }, { code: "3D", label: "Within 3 days" }, { code: "7D", label: "Within 7 days" }])}</div>
      <div class="field"><label>If customer gives no callback time</label>${sel("intent.no_time", cat.no_time)}</div>
      <div class="field"><label>Intent write failure handling</label>${sel("intent.write_failure", cat.write_failure)}</div>`)}`;
}

/* ---------------- Monitoring (C8) ---------------- */

async function ofRenderOverview() {
  const body = $("#of-monitor-body");
  body.innerHTML = skeleton("kpis") + skeleton("table", 5);
  try {
    await cvCat();
    const o = await api(`${cvApi()}/overview`);
    const canLaunch = canFeature("of-campaigns", "launch_campaigns");
    const it = o.intents || {};
    body.innerHTML = `<div class="cv-banner warn"><span class="cv-tag sim">Simulated</span> Telephony is simulated; conversations run through the real agent with a scripted customer. Accepted is intent only — nothing is booked, converted or increased.</div>
      <div class="kpis">
        <div class="kpi"><span class="l">Published offer agents</span><span class="v">${o.agents.published}</span><span class="n">${o.agents.pending} waiting approval</span></div>
        <div class="kpi"><span class="l">Running campaigns</span><span class="v">${o.counts.RUNNING}</span><span class="n">${o.counts.SCHEDULED} scheduled · ${o.counts.PAUSED} paused</span></div>
        <div class="kpi"><span class="l">Calls attempted</span><span class="v">${o.totals.attempted}</span><span class="n">${o.totals.connected} connected</span></div>
        <div class="kpi"><span class="l">Intents</span><span class="v">${(it.ACCEPTED || 0) + (it.DECLINED || 0) + (it.DEFERRED || 0)}</span><span class="n">${it.ACCEPTED || 0} accepted · ${it.DECLINED || 0} declined · ${it.DEFERRED || 0} deferred</span></div></div>
      <div class="card" style="margin-bottom:14px"><div class="card-head"><h2>Active offer campaigns</h2></div>
        <div class="table-wrap"><table class="data"><thead><tr><th>Campaign</th><th>Product</th><th>Agent</th><th>Status</th><th>Next customer due</th><th></th></tr></thead><tbody>
        ${o.live.map((c) => `<tr><td><a href="#/of-monitor" class="strong" data-cv-monitor="${esc(c.campaign_id)}">${esc(c.name)}</a></td><td>${esc(c.offer_type_label || "")}</td>
          <td>${esc(c.agent_name)} <span class="mono muted">v${c.agent_version_no}</span></td><td>${cvBadge(c.status)}</td><td class="muted">${c.next_due ? shortDateTime(c.next_due) : "Now"}</td>
          <td><div class="btn-row" style="justify-content:flex-end">${canLaunch && ["RUNNING", "SCHEDULED"].includes(c.status) ? `<button class="btn btn-sm" data-cv-slot="${esc(c.campaign_id)}">Run next calling slot</button>` : ""}<button class="btn btn-secondary btn-sm" data-cv-monitor="${esc(c.campaign_id)}">Monitor</button></div></td></tr>`).join("")
          || `<tr><td colspan="6">${emptyCta({ icon: "phone", title: "No active offer campaigns", text: "Launch an approved offer campaign to see it here.", cta: `<button class="btn btn-sm btn-secondary" data-go="of-campaigns">Go to Offer Campaigns</button>` })}</td></tr>`}</tbody></table></div></div>
      <div class="card"><div class="card-head"><h2>Recent call activity</h2></div>${cvRecentTable(o.recent, true)}</div>`;
  } catch (e) { body.innerHTML = errorCard(e, "of-monitor"); }
}

async function ofRenderCampaignMonitor(body) {
  if (!body.querySelector(".kpis")) body.innerHTML = skeleton("kpis") + skeleton("table", 5);
  try {
    const m = await api(`${cvApi()}/campaigns/${cv.monitorId}/monitor`);
    const fu = await api(`${cvApi()}/follow-ups?campaign_id=${encodeURIComponent(cv.monitorId)}`);
    const c = m.campaign;
    cv.monitorName = c.name;
    renderCrumbs();
    const canLaunch = canFeature("of-campaigns", "launch_campaigns");
    const slot = cv.lastSlot && cv.lastSlot.campaign?.campaign_id === c.campaign_id ? cv.lastSlot : null;
    const bar = (rows) => { const max = Math.max(1, ...rows.map((r) => r.count)); return rows.map((r) => `<div class="cv-bar"><span>${esc(r.label)}</span><span class="track"><span class="fill" style="width:${(r.count / max) * 100}%"></span></span><span class="num">${r.count}</span></div>`).join("") || `<p class="hint">Nothing yet.</p>`; };
    body.innerHTML = `
      <div class="card" style="margin-bottom:14px"><div class="card-head" style="margin:0"><div>
        <h2 style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">${esc(c.name)} ${cvBadge(c.status)} <span class="cv-tag sim">Simulated dialler</span></h2>
        <p class="hint">${esc(c.offer_type_label)} · ${esc(c.offer_program)} · ${esc(c.agent_name)} v${c.agent_version_no} · ${shortDate(c.start_date)}–${shortDate(c.end_date)} · last slot ${c.last_slot_at ? shortDateTime(c.last_slot_at) : "not run"}${m.next_due ? ` · next customer due ${shortDateTime(m.next_due)}` : ""}</p></div>
        <div class="btn-row">
          ${canLaunch && ["RUNNING", "SCHEDULED"].includes(c.status) ? `<button class="btn btn-sm" data-cv-slot="${esc(c.campaign_id)}">Run next calling slot</button><button class="btn btn-secondary btn-sm" data-cv-state="PAUSE" data-id="${esc(c.campaign_id)}">Pause</button>` : ""}
          ${canLaunch && c.status === "PAUSED" ? `<button class="btn btn-secondary btn-sm" data-cv-state="RESUME" data-id="${esc(c.campaign_id)}">Resume</button>` : ""}
          ${canLaunch && ["RUNNING", "SCHEDULED", "PAUSED"].includes(c.status) ? `<button class="btn btn-danger btn-sm" data-cv-state="STOP" data-id="${esc(c.campaign_id)}">Stop</button>` : ""}
          <button class="btn btn-quiet btn-sm" data-cv-campaign="${esc(c.campaign_id)}">Configuration</button></div></div>
        <p class="hint" style="margin:8px 0 0">Every offer is revalidated before the call. Accepted is recorded intent; product fulfilment is a separate bank process and is not integrated.</p></div>
      ${slot ? `<div class="card" style="margin-bottom:14px"><div class="card-head"><h2>Last slot: ${slot.slot_at ? shortDateTime(slot.slot_at) : "—"}</h2><span class="muted">${slot.calls.length} call${slot.calls.length === 1 ? "" : "s"}</span></div>
        ${slot.note ? `<p class="hint">${esc(slot.note)}</p>` : ""}
        ${slot.calls.map((k) => `<div class="list-row"><span class="k">${esc(k.customer || "")} · ${esc(k.disposition_label)}${k.persona ? ` <span class="muted">(${esc(k.persona)})</span>` : ""}</span><span class="v" style="font-family:inherit;max-width:60%">${esc(k.action_status || k.next_action || "")}</span></div>`).join("")}</div>` : ""}
      <div class="kpis" style="grid-template-columns:repeat(4,1fr)">${m.kpis.map((k) => `<div class="kpi"><span class="l">${esc(k.label)}</span><span class="v">${esc(String(k.value))}</span>${k.note ? `<span class="n">${esc(k.note)}</span>` : ""}</div>`).join("")}</div>
      <div class="two-col">
        <div class="card"><div class="card-head"><h2>Calls by disposition</h2></div>${bar(m.by_disposition)}</div>
        <div class="grid" style="gap:14px">${m.breakdowns.map((b) => `<div class="card"><div class="card-head"><h2>${esc(b.title)}</h2></div>${bar(b.rows)}</div>`).join("")}</div></div>
      <div class="card" style="margin-top:14px"><div class="card-head"><h2>Recorded intents</h2><span class="muted">minimum intent record</span></div>
        ${m.intents.length ? `<div class="table-wrap"><table class="data"><thead><tr><th>Intent</th><th>Offer</th><th>Reason / callback</th><th>Confirming words</th><th>Payload · disclosure</th><th>Next step</th><th>Fulfilment</th></tr></thead><tbody>
          ${m.intents.slice().reverse().map((i) => `<tr><td>${badge(i.intent, INTENT_TONE[i.intent])}<div class="muted" style="font-size:11px">${shortDateTime(i.at)}</div></td><td class="mono">${esc(i.offer_ref)}</td>
            <td style="font-size:12px">${esc(i.reason ? humanize(i.reason) : "—")}${i.callback_at ? `<div class="muted">callback ${shortDateTime(i.callback_at)}</div>` : ""}</td>
            <td style="font-size:12px;max-width:260px">“${esc(i.quote || "")}”</td><td class="mono" style="font-size:11px">${esc(i.payload_version)} · ${esc(i.disclosure || "—")}</td>
            <td style="font-size:12px">${esc(i.next_step || "—")}</td><td>${badge(humanize(i.fulfilment), "")}</td></tr>`).join("")}</tbody></table></div>` : `<p class="hint">No intents recorded yet.</p>`}</div>
      <div class="card" style="margin-top:14px"><div class="card-head"><h2>Follow-up tasks</h2><span class="muted">${fu.items.length}</span></div>
        ${fu.items.length ? `<div class="table-wrap"><table class="data"><thead><tr><th>Type</th><th>Destination</th><th>Offer</th><th>Note</th><th>Due</th><th>Status</th></tr></thead><tbody>
          ${fu.items.map((f) => `<tr><td>${esc(humanize(f.kind))}</td><td>${esc(f.destination_label)}</td><td class="mono">${esc(f.offer_ref)}</td><td style="font-size:12px">${esc(f.note || "")}</td><td class="muted">${f.due_at ? shortDateTime(f.due_at) : "—"}</td><td>${badge(f.status, f.status === "OPEN" ? "warn" : "ok")}</td></tr>`).join("")}</tbody></table></div>` : `<p class="hint">None yet.</p>`}</div>
      <div class="card" style="margin-top:14px"><div class="card-head"><h2>Recent call activity</h2></div>${cvRecentTable(m.recent, false)}</div>`;
  } catch (e) { body.innerHTML = errorCard(e, "of-monitor"); }
}

/* ---------------- Offer Setup (B1, B2) ---------------- */

async function renderOfSetup() {
  const body = $("#of-setup-body");
  if (!body) return;
  body.innerHTML = skeleton("table", 8);
  try {
    const cat = await cvCat(true);
    const I = cat.integration;
    const st = (s) => badge(s, s === "CONNECTED" ? "ok" : s === "SIMULATED" || s === "FALLBACK_ROUTER" ? "warn" : "");
    const ftype = cv.setupType || "";
    const progs = cat.programs.filter((p) => !ftype || p.offer_type === ftype);
    body.innerHTML = `<div class="cv-banner">Offer integration and mapping are configured by the implementation team. Campaign users see mapped values only — never credentials, secrets or raw endpoints.</div>
      <div class="card" style="margin-bottom:14px"><div class="card-head"><div><h2>Offer catalogue</h2><p class="hint">Active offer programs campaign users can select. Commercial terms are read-only here; offers are generated on the Offers page.</p></div>
        <div class="btn-row"><select id="of-setup-type" aria-label="Product type" style="max-width:220px">${cvOpts(cat.offer_types, ftype, "All product types")}</select><button class="btn btn-secondary btn-sm" data-go="offers">Open Offers page</button></div></div>
        <div class="table-wrap"><table class="data"><thead><tr><th>Product type</th><th>Offer / program</th><th>Offer source</th><th>Availability</th><th>Validity</th><th class="num">Open offers</th><th>Terms preview</th><th>Disclosure</th></tr></thead><tbody>
          ${progs.map((p) => `<tr><td>${esc(p.offer_type_label)}</td><td>${esc(p.label)}</td><td style="font-size:12px">${esc(p.source)}</td>
            <td>${badge(p.availability === "AVAILABLE" ? "Available" : "No open offers", p.availability === "AVAILABLE" ? "ok" : "warn")}</td>
            <td style="font-size:12px">${p.validity_days} days${p.latest_expiry ? ` · until ${shortDate(p.latest_expiry)}` : ""}</td><td class="num">${p.open_offers}</td>
            <td style="font-size:12px;max-width:260px">${esc(p.terms_preview)}</td><td class="mono" style="font-size:11px">${esc(Object.values(p.disclosures).filter(Boolean).join(" · "))}</td></tr>`).join("") || `<tr><td colspan="8" class="muted">No active offer program.</td></tr>`}</tbody></table></div></div>
      <div class="two-col"><div class="grid" style="gap:14px">
        <div class="card"><div class="card-head"><h2>Integration</h2></div>
          ${Object.values(I).map((x) => `<div class="list-row"><span class="k">${esc(x.name)}</span><span class="v">${x.model ? `${esc(x.model)} ` : ""}${st(x.status)}</span></div>`).join("")}
          <div class="list-row"><span class="k">Offer source</span><span class="v" style="font-family:inherit">${esc(cat.offer_sources[0].label)}</span></div>
          <div class="list-row"><span class="k">Offer refresh method</span><span class="v" style="font-family:inherit">${esc(cat.refresh_methods[0].label)}</span></div>
          <div class="list-row"><span class="k">Missing / stale data</span><span class="v" style="font-family:inherit">${esc(cat.stale_handling[0].label)}</span></div>
          <p class="hint">Never falls back to stale campaign pricing. The offer payload version used on each call is stored with the intent.</p></div>
        <div class="card"><div class="card-head"><h2>Field mapping</h2></div>
          <div class="table-wrap"><table class="data"><thead><tr><th>Platform field</th><th>Bank source</th></tr></thead><tbody>
            ${cat.field_mapping.map((f) => `<tr><td>${esc(f.label)}</td><td class="mono" style="font-size:11.5px">${esc(f.source)}</td></tr>`).join("")}</tbody></table></div></div>
      </div><div class="grid" style="gap:14px">
        <div class="card"><div class="card-head"><h2>Approved disclosure templates</h2></div>
          ${cat.disclosures.map((d) => `<div class="list-row" style="align-items:flex-start"><span class="k">${esc(ofTypeLabel(d.offer_type))} · ${esc(cvLabel(cat.languages, d.language))}</span><span class="v" style="font-family:inherit;max-width:60%"><strong class="mono">${esc(d.version)}</strong><div class="muted" style="font-size:11.5px">${esc(d.text || "")}</div></span></div>`).join("")}
          <p class="hint">Other languages have no approved disclosure, so agents in those languages cannot be published for offers.</p></div>
        <div class="card"><div class="card-head"><h2>Approved FAQ sets</h2></div>
          ${Object.entries(cat.faqs).map(([t, items]) => `<h3 style="margin:8px 0 4px">${esc(ofTypeLabel(t))}</h3>${items.map((f) => `<div class="list-row" style="align-items:flex-start"><span class="k">${esc(f.label)}</span><span class="v" style="font-family:inherit;max-width:55%">${esc(f.answer)}</span></div>`).join("")}`).join("")}</div>
      </div></div>`;
  } catch (e) { body.innerHTML = errorCard(e, "of-setup"); }
}

/* ---------------- events ---------------- */

document.addEventListener("change", (e) => {
  const t = e.target;
  if (t.id === "of-setup-type") { cv.setupType = t.value; return renderOfSetup(); }
  if (t.dataset.ofTemplate) {
    const tm = cv.cat.templates.find((x) => x.code === t.value);
    const host = cvq("#of-a-types");
    if (tm && host) host.querySelectorAll('input[name="products"]').forEach((i) => { i.checked = tm.types.includes(i.value); });
  }
  if (t.dataset.ofTestType) { cv.ofTestType = t.value; return ofLoadTestProfiles(cv.agent.agent); }
  if (t.dataset.ofCampType || t.dataset.ofCampProgram) {
    const form = t.closest("form");
    const fd = Object.fromEntries(new FormData(form).entries());
    const [program_id, offer_program] = (t.dataset.ofCampType ? "" : fd.program || "").split(":");
    Object.assign(cv.camp, { name: fd.name, description: fd.description, offer_type: fd.offer_type, start_date: fd.start_date,
      end_date: fd.end_date, owner: fd.owner, priority: fd.priority, agent_id: null,
      program_id: program_id || null, offer_program: offer_program || null });
    if (cv.aud) cv.aud.filters = (cv.aud.filters || []).filter((f) => !(cv.cat.audience_fields.find((x) => x.code === f.field)?.product));
    return renderCvCampaign(cvq(`#of-campaigns-body`) || $("#of-campaigns-body"));
  }
});

const _handleEnhanceFormOf = window.handleEnhanceForm;
window.handleEnhanceForm = async function handleOfferAgentForms(kind, data, form) {
  if (!kind.startsWith("x-of-")) return _handleEnhanceFormOf(kind, data, form);
  const path = `${cvApi()}/agents/${cv.agentId}`;
  const save = async (section, value, msg = "Saved to the draft version.") => {
    const out = await cvCall(`${path}/config/${section}`, "PUT", { value }, msg);
    if (out) renderCvStudio();
    return out;
  };
  if (kind === "x-of-profile") {
    const products = cvChecked(form, "products");
    if (!products.length) return toast("Choose at least one offer type.", "error");
    const ok = await cvCall(path, "PATCH", { name: data.name, description: data.description || null, products, owner_team: data.owner_team || null });
    if (!ok) return;
    return save("language", { primary: data.primary, additional: cvChecked(form, "additional").filter((x) => x !== data.primary),
      handling: cvChecked(form, "additional").length ? "ALLOW_SWITCH" : "PRIMARY_ONLY", voice: data.voice, style: data.style, speed: data.speed }, "Profile saved.");
  }
  if (kind === "x-of-conversation") {
    const stages = Object.fromEntries(cv.cat.stages.filter((s) => s.editable).map((s) => [s.key, (data[`st_${s.key}`] || "").trim()]));
    if (Object.values(stages).some((x) => !x)) return toast("Every editable stage needs wording.", "error");
    return save("conversation", { purpose: data.purpose, stages, explanation_style: data.explanation_style, objection_style: data.objection_style,
      faqs: cvChecked(form, "faqs"), additional_instructions: (data.additional_instructions || "").trim() });
  }
  if (kind === "x-of-fields") {
    const fixed = [...form.querySelectorAll('input[name="offer_fields"]:disabled:checked')].map((i) => i.value);
    return save("offer_fields", [...new Set([...fixed, ...cvChecked(form, "offer_fields")])]);
  }
  if (kind === "x-of-intent") {
    return save("intent", { capture_callback: Boolean(data.capture_callback), capture_decline_reason: Boolean(data.capture_decline_reason),
      decline_reasons: cvChecked(form, "decline_reasons"), capture_deferral_reason: Boolean(data.capture_deferral_reason),
      deferral_reasons: cvChecked(form, "deferral_reasons") });
  }
  if (kind === "x-of-outcomes") {
    return save("outcomes", { accepted_action: data.accepted_action, accepted_destination: data.accepted_destination,
      decline_suppression: data.decline_suppression, deferred_action: data.deferred_action, deferred_owner: data.deferred_owner,
      write_failure: data.write_failure });
  }
  if (kind === "x-of-test") {
    if (!data.offer_id) return toast("Choose a test offer profile.", "error");
    cv.lastScenario = data.scenario; cv.ofTestType = data.product_type;
    const btn = form.querySelector('button[type="submit"]');
    if (btn) { btn.disabled = true; btn.textContent = "Running conversation…"; }
    cvq("#cv-transcript").innerHTML = `<p class="hint">The scripted customer is talking to the agent. This takes a few seconds per turn.</p>`;
    const out = await cvCall(`${cvApi()}/versions/${form.dataset.version}/test`, "POST", data, "Simulation finished.");
    if (out) renderCvStudio();
    else if (btn) { btn.disabled = false; btn.textContent = "Run simulation"; }
  }
};
