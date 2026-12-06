/* Offers module (Work), and customer-care signals in Account 360.
   Loaded after enhance.js; extends its view registry, form handler and
   Account 360 render without editing those files' internals. */

const OFFER_LABELS = { CREDIT_LIMIT_INCREASE: "Limit increase", EMI_CONVERSION: "EMI conversion", PERSONAL_LOAN: "Personal loan" };
const OFFER_TONE = { GENERATED: "info", QUEUED: "warn", ACCEPTED: "ok", DECLINED: "plain", EXPIRED: "plain" };
const SIGNAL_TYPES = [["BEREAVEMENT", "Bereavement"], ["VULNERABILITY", "Vulnerable customer"], ["SELF_HARM", "Risk of self-harm"], ["HARDSHIP", "Financial hardship"], ["THIRD_PARTY_PRESSURE", "Possible third-party pressure"]];

VIEW_LOADERS.offers = () => renderOffers();

function offerTerms(o) {
  if (o.offer_type === "CREDIT_LIMIT_INCREASE") return `${money(o.current_limit_paise)} → ${money((o.current_limit_paise || 0) + o.amount_paise)}`;
  if (o.offer_type === "EMI_CONVERSION") return `${o.tenure_months} months${o.rate_pct_annual ? ` · ${o.rate_pct_annual}%` : ""} · ${esc(o.terms?.merchant || "purchase")}`;
  return `${o.tenure_months} months${o.rate_pct_annual ? ` · ${o.rate_pct_annual}%` : ""}`;
}

async function renderOffers() {
  const body = $("#offers-body");
  if (!body) return;
  body.innerHTML = skeleton("kpis") + skeleton("table", 6);
  const f = state.offerFilters || (state.offerFilters = { status: "GENERATED", offer_type: "" });
  try {
    const q = new URLSearchParams();
    if (f.status) q.set("status", f.status);
    if (f.offer_type) q.set("offer_type", f.offer_type);
    const [summary, types, list] = await Promise.all([
      api(`${CMS}/offers/summary`), api(`${CMS}/offers/types`), api(`${CMS}/offers?${q}`)]);
    state.offerTypes = types.items || [];
    const by = summary.by_type || {};
    const kpis = Object.keys(OFFER_LABELS).map((k) => {
      const s = by[k]?.by_status || {};
      const open = (s.GENERATED || 0) + (s.QUEUED || 0);
      return `<button class="kpi" data-offer-type="${k}"><span class="l">${OFFER_LABELS[k]}</span><span class="v">${open}</span>
        <span class="n">open · ${s.ACCEPTED || 0} accepted${by[k]?.accepted_amount_paise ? ` (${money(by[k].accepted_amount_paise)})` : ""}</span></button>`;
    }).join("");
    const canGen = canFeature("offers", "generate_offers") && state.offerTypes.length;
    const canCall = canFeature("offers", "run_offer_campaign");
    const canDecide = canFeature("offers", "decide_offers");
    const items = list.items || [];
    const callable = items.filter((o) => o.status === "GENERATED").length;
    body.innerHTML = `
      <div class="kpis">${kpis}</div>
      <div class="card" style="padding:0">
        <div class="toolbar" style="padding:12px 14px 0;flex-wrap:wrap;gap:8px">
          <div class="tabs" role="tablist" style="margin:0;border:0;padding:0">
            ${[["GENERATED", "Ready to call"], ["QUEUED", "Calling"], ["ACCEPTED", "Accepted"], ["DECLINED", "Declined"], ["", "All"]].map(([k, l]) => `<button class="tab ${f.status === k ? "is-active" : ""}" role="tab" aria-selected="${f.status === k}" data-offer-status="${k}">${l}</button>`).join("")}
          </div>
          ${f.offer_type ? `<span class="chip">${esc(OFFER_LABELS[f.offer_type])}<button aria-label="Show all offer types" data-offer-type="">×</button></span>` : ""}
          <div class="btn-row" style="margin-left:auto">
            ${canCall && callable ? `<button class="btn btn-secondary btn-sm" data-offer-campaign="1">Call ${callable} customer${callable > 1 ? "s" : ""}</button>` : ""}
            ${canGen ? `<button class="btn btn-sm" data-offer-generate="1">Generate offers</button>` : ""}
          </div>
        </div>
        <div class="table-wrap"><table class="data">
          <thead><tr><th>Customer</th><th>Offer</th><th class="num">Amount</th><th>Terms</th><th>Status</th><th>Valid until</th><th></th></tr></thead>
          <tbody>${items.map((o) => {
            const open = ["GENERATED", "QUEUED"].includes(o.status);
            return `<tr>
              <td><a class="strong" href="#/support/${esc(o.account_id)}" data-open-acct="${esc(o.account_id)}">${esc(o.customer_name || "—")}</a><div class="muted" style="font-size:11px">${esc(o.program_name || "")} · #${esc(String(o.account_number ?? ""))}</div></td>
              <td>${esc(o.label)}<div class="muted mono" style="font-size:11px">${esc(o.policy_code)} v${o.policy_version}</div></td>
              <td class="num strong">${money(o.amount_paise)}</td>
              <td>${offerTerms(o)}</td>
              <td>${badge(humanize(o.status), OFFER_TONE[o.status] || "plain")}${o.decided_via ? `<div class="muted" style="font-size:11px">via ${esc(humanize(o.decided_via))}</div>` : ""}${o.decline_reason ? `<div class="muted" style="font-size:11px">${esc(o.decline_reason)}</div>` : ""}</td>
              <td class="muted">${shortDate(o.valid_until)}</td>
              <td><div class="btn-row">${open ? `<button class="btn btn-sm" data-offer-ring-account="${esc(o.account_id)}" data-offer-ring-id="${esc(o.offer_id)}" data-offer-ring-label="${esc(o.label)}" title="Ring this customer's Consumer App with an incoming WhatsApp-style offer call">&#128222; Test Call</button>` : ""}${open && canDecide ? `<button class="btn btn-secondary btn-sm" data-offer-accept="${esc(o.offer_id)}">Accept</button><button class="btn btn-quiet btn-sm" data-offer-decline="${esc(o.offer_id)}">Decline</button>` : ""}
                ${o.result_reference && o.result_reference.startsWith("sr_") ? `<button class="btn btn-quiet btn-sm" data-go-request="${esc(o.result_reference)}">Open request</button>` : ""}</div></td>
            </tr>`; }).join("") || `<tr><td colspan="7">${emptyCta({ icon: "layers", title: f.status === "GENERATED" ? "No offers ready to call" : "No offers match", text: state.offerTypes.length ? "Generate offers for a program to see them here." : "No program has an offer policy yet. Add one under Programs → Attached Policies.", cta: canGen ? `<button class="btn btn-sm" data-offer-generate="1">Generate offers</button>` : "" })}</td></tr>`}</tbody>
        </table></div>
      </div>`;
  } catch (e) { body.innerHTML = errorCard(e, "offers"); }
}

function offerGenerateModal() {
  const types = state.offerTypes || [];
  const programs = [...new Map(types.map((t) => [t.program_id, t.program_name])).entries()];
  const typeOpts = (pid) => types.filter((t) => t.program_id === pid).map((t) => `<option value="${esc(t.offer_type)}">${esc(t.label)} · ${esc(t.policy_code)} v${t.policy_version}</option>`).join("");
  showHtmlModal("Generate offers", `<form data-form="x-offer-generate" class="form-grid">
    <p class="hint full">Every active account in the program is checked against the offer policy. Customers with an open care signal are skipped.</p>
    <div class="field"><label for="og-p">Program</label><select id="og-p" name="program_id" data-offer-program="1">${programs.map(([id, name]) => `<option value="${esc(id)}">${esc(name)}</option>`).join("")}</select></div>
    <div class="field"><label for="og-t">Offer</label><select id="og-t" name="offer_type">${typeOpts(programs[0]?.[0])}</select></div>
    <div class="full"><button class="btn" type="submit">Generate</button></div></form>`);
  $("#og-p")?.addEventListener("change", (e) => { $("#og-t").innerHTML = typeOpts(e.target.value); });
}

function generateResultHtml(out) {
  const skipped = Object.entries(out.skipped || {});
  return `<div class="effect-box"><div class="list-row"><span>Accounts checked</span><span class="strong">${out.considered}</span></div>
    <div class="list-row"><span>Offers generated</span><span class="strong">${out.created}</span></div>
    ${skipped.map(([k, n]) => `<div class="list-row"><span class="muted">Skipped — ${esc(k)}</span><span>${n}</span></div>`).join("")}</div>
    ${out.created && canFeature("offers", "run_offer_campaign") ? `<div class="btn-row"><button class="btn" data-offer-campaign-batch="${esc(out.batch_id)}">Call these ${out.created} customers</button></div>` : ""}`;
}

document.addEventListener("click", async (e) => {
  const t = e.target;
  const status = t.closest("[data-offer-status]");
  if (status) { state.offerFilters.status = status.dataset.offerStatus; return renderOffers(); }
  const type = t.closest("[data-offer-type]");
  if (type && state.view === "offers") { (state.offerFilters ||= { status: "GENERATED" }).offer_type = type.dataset.offerType; return renderOffers(); }
  if (t.closest("[data-offer-generate]")) return offerGenerateModal();
  const ringOffer = t.closest("[data-offer-ring-account]");
  if (ringOffer) {
    try {
      const res = await api(`${CMS}/unhold/outbound/ring`, {
        method: "POST",
        body: {
          account_id: ringOffer.dataset.offerRingAccount,
          offer_id: ringOffer.dataset.offerRingId || null,
          mode: "OFFER_INTIMATION",
          caller_label: "Sunrise Bank · Pre-Approved Offers",
          campaign_title: ringOffer.dataset.offerRingLabel || "Pre-Approved Offer Call",
        },
      });
      toast(`Ringing ${res.ring?.customer_name || "customer"} on Consumer App (${res.ring?.mobile || ""}) — pick up in /app!`, "ok");
    } catch (err) { toast(err.message, "error"); }
    return;
  }
  const batch = t.closest("[data-offer-campaign-batch]");
  const all = t.closest("[data-offer-campaign]");
  if (batch || all) {
    let body;
    let ringTargets = [];
    if (batch) {
      body = { batch_id: batch.dataset.offerCampaignBatch };
      ringTargets = (await api(`${CMS}/offers?status=GENERATED&limit=25`).catch(() => ({ items: [] }))).items || [];
    } else if (state.offerFilters?.offer_type) {
      body = { offer_type: state.offerFilters.offer_type };
      ringTargets = (await api(`${CMS}/offers?status=GENERATED&offer_type=${encodeURIComponent(state.offerFilters.offer_type)}&limit=25`).catch(() => ({ items: [] }))).items || [];
    } else {
      ringTargets = (await api(`${CMS}/offers?status=GENERATED&limit=500`)).items || [];
      body = { offer_ids: ringTargets.map((o) => o.offer_id) };
    }
    try {
      const out = await api(`${CMS}/offers/campaign`, { method: "POST", body });
      // Also ring queued customers on their logged-in Consumer App so any signed-in customer receives the call
      for (const o of ringTargets.slice(0, 15)) {
        api(`${CMS}/unhold/outbound/ring`, {
          method: "POST",
          body: {
            account_id: o.account_id,
            offer_id: o.offer_id,
            mode: "OFFER_INTIMATION",
            caller_label: "Sunrise Bank · Pre-Approved Offers",
            campaign_title: o.label || "Pre-Approved Offer Call",
          },
        }).catch(() => {});
      }
      closeModal();
      toast(`${out.queued} offer call${out.queued === 1 ? "" : "s"} launched & ringing on Consumer App!`, "ok");
      if (state.view === "offers") renderOffers();
    } catch (err) { toast(err.message, "error"); }
    return;
  }
  const acc = t.closest("[data-offer-accept]");
  if (acc) {
    const id = acc.dataset.offerAccept;
    let o;
    try { o = await api(`${CMS}/offers/${encodeURIComponent(id)}`); } catch (err) { return toast(err.message, "error"); }
    const tenures = o.terms?.tenure_options || [];
    return showHtmlModal(`Accept ${o.label.toLowerCase()}`, `<form data-form="x-offer-accept" data-offer="${esc(id)}" class="form-grid">
      <p class="hint full">${esc(o.headline)}. Book it only after the customer agrees.</p>
      ${tenures.length ? `<div class="field"><label for="oa-t">Tenure</label><select id="oa-t" name="tenure_months">${tenures.map((m) => `<option value="${m}" ${m === o.tenure_months ? "selected" : ""}>${m} months</option>`).join("")}</select></div>` : ""}
      <div class="full"><button class="btn" type="submit">Book offer</button></div></form>`);
  }
  const dec = t.closest("[data-offer-decline]");
  if (dec) {
    return showHtmlModal("Decline offer", `<form data-form="x-offer-decline" data-offer="${esc(dec.dataset.offerDecline)}" class="form-grid">
      <div class="field full"><label for="od-r">Reason</label><input id="od-r" name="reason" value="Customer not interested" maxlength="200" /></div>
      <div class="full"><button class="btn btn-secondary" type="submit">Record decline</button></div></form>`);
  }
  const resolve = t.closest("[data-signal-resolve]");
  if (resolve) {
    return showHtmlModal("Close care signal", `<form data-form="x-care-resolve" data-signal="${esc(resolve.dataset.signalResolve)}" class="form-grid">
      <p class="hint full">Reminders, collections calls and offers resume once every signal is closed.</p>
      <div class="field full"><label for="cr-n">What was done</label><input id="cr-n" name="note" required minlength="2" maxlength="240" /></div>
      <div class="full"><button class="btn" type="submit">Close signal</button></div></form>`);
  }
});

const _handleEnhanceFormOffers = window.handleEnhanceForm;
window.handleEnhanceForm = async function handleOfferForms(kind, data, form) {
  switch (kind) {
    case "x-offer-generate": {
      const out = await api(`${CMS}/offers/generate`, { method: "POST", body: { program_id: data.program_id, offer_type: data.offer_type } });
      showHtmlModal(`${OFFER_LABELS[out.offer_type]} offers`, generateResultHtml(out));
      if (state.view === "offers") renderOffers();
      return;
    }
    case "x-offer-accept": {
      const out = await api(`${CMS}/offers/${form.dataset.offer}/accept`, { method: "POST", body: { tenure_months: data.tenure_months ? Number(data.tenure_months) : null } });
      closeModal();
      toast(`Booked: ${out.offer.headline}.`, "ok");
      return state.view === "offers" ? renderOffers() : refresh();
    }
    case "x-offer-decline": {
      await api(`${CMS}/offers/${form.dataset.offer}/decline`, { method: "POST", body: { reason: data.reason || null } });
      closeModal();
      toast("Decline recorded.", "ok");
      return state.view === "offers" ? renderOffers() : refresh();
    }
    case "x-care-signal": {
      await api(`${CMS}/accounts/${state.accountId}/signals`, { method: "POST", body: { signal_type: data.signal_type, severity: data.severity, evidence: data.evidence || null } });
      closeModal();
      toast("Care signal raised. Sales and collection calls are paused for this customer.", "ok");
      return renderCareBanner();
    }
    case "x-care-resolve": {
      await api(`${CMS}/signals/${form.dataset.signal}/resolve`, { method: "POST", body: { note: data.note } });
      closeModal();
      toast("Signal closed.", "ok");
      return renderCareBanner();
    }
    default:
      return _handleEnhanceFormOffers(kind, data, form);
  }
};

/* ---------------- Account 360: care signals and open offers ---------------- */

async function renderCareBanner() {
  const panel = document.getElementById("account-panel");
  if (!panel || !state.accountId) return;
  let slot = document.getElementById("care-banner");
  if (!slot) {
    slot = document.createElement("div");
    slot.id = "care-banner";
    panel.parentNode.insertBefore(slot, panel.previousElementSibling || panel);
  }
  const acc = state.accountId;
  const [signals, offers] = await Promise.all([
    api(`${CMS}/accounts/${acc}/signals`).catch(() => ({ items: [] })),
    canModule("offers") ? api(`${CMS}/offers?account_id=${acc}`).catch(() => ({ items: [] })) : { items: [] },
  ]);
  if (acc !== state.accountId) return;
  const canClose = canFeature("requests", "update_request") || canFeature("operations", "approve_nstp");
  const open = (offers.items || []).filter((o) => ["GENERATED", "QUEUED"].includes(o.status));
  const canDecide = canFeature("offers", "decide_offers");
  slot.innerHTML = `${(signals.items || []).map((s) => `
    <div class="care-banner" role="alert">
      <div><strong>${esc(s.label)}</strong> <span class="badge ${s.severity === "HIGH" ? "danger" : "warn"}">${esc(humanize(s.severity))}</span>
        <div class="muted" style="font-size:12px">Raised by ${esc(s.raised_by)} ${s.raised_at ? `on ${shortDate(s.raised_at)}` : ""}${s.evidence ? ` · “${esc(s.evidence)}”` : ""}. No sales, collections or offers until closed.</div></div>
      ${canClose ? `<button class="btn btn-secondary btn-sm" data-signal-resolve="${esc(s.signal_id)}">Close</button>` : ""}
    </div>`).join("")}
    ${open.length && !(signals.items || []).length ? `<div class="offer-strip">${open.map((o) => `<div class="offer-chip"><span><strong>${esc(o.label)}</strong> · ${esc(o.headline)} <span class="muted">until ${shortDate(o.valid_until)}</span></span>
      ${canDecide ? `<span class="btn-row"><button class="btn btn-secondary btn-sm" data-offer-accept="${esc(o.offer_id)}">Accept</button><button class="btn btn-quiet btn-sm" data-offer-decline="${esc(o.offer_id)}">Decline</button></span>` : ""}</div>`).join("")}</div>` : ""}`;
}

const _renderAccountPanelCare = renderAccountPanel;
renderAccountPanel = async function renderAccountPanelCare() {
  const out = await _renderAccountPanelCare();
  if (!document.getElementById("care-banner")) renderCareBanner();
  return out;
};

ACTION_GROUPS.forEach((g) => {
  if (g[0] === "Account" && !g[1].some(([, k]) => k === "care-signal")) g[1].unshift(["view_details", "care-signal", "Flag care need"]);
});
const _openA360Care = openA360ActionModal;
openA360ActionModal = async function openA360ActionModalCare(action, preset = {}) {
  if (action !== "care-signal") return _openA360Care(action, preset);
  return showHtmlModal("Flag care need", `<form data-form="x-care-signal" class="form-grid">
    <p class="hint full">Use when the customer is bereaved, unwell, in hardship or under pressure. Agents stop selling and collecting and hand calls to a person.</p>
    <div class="field"><label for="cs-t">What you noticed</label><select id="cs-t" name="signal_type">${SIGNAL_TYPES.map(([k, l]) => `<option value="${k}">${l}</option>`).join("")}</select></div>
    <div class="field"><label for="cs-s">Severity</label><select id="cs-s" name="severity"><option value="MEDIUM">Medium</option><option value="HIGH">High</option><option value="LOW">Low</option></select></div>
    <div class="field full"><label for="cs-e">Note</label><input id="cs-e" name="evidence" maxlength="240" placeholder="What the customer said, briefly" /></div>
    <div class="full"><button class="btn" type="submit">Flag</button></div></form>`);
};
