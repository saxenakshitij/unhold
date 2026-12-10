/* Module enhancements, loaded after workbench.js.
   Account 360 header, actions, rewards & statements; transactions; requests
   (ownership, SLA, escalation); approvals (bulk, age, effect preview); policies
   (form view, versions, diff, maker-checker); program metrics; voice transcripts;
   access matrix & change log; client-wide account blocks. Then boot. */

const SR_URL = (accId) => `${CMS}/accounts/${accId}/service-requests`;

async function raiseSR(code, parameters, description) {
  return api(SR_URL(state.accountId), { method: "POST", body: { catalogue_code: code, description: description || humanize(code), parameters } });
}

function srResultToast(out, okText) {
  const r = out?.request || out?.service_request || out;
  const status = r?.status || r?.service_request_status;
  if (status === "PENDING_APPROVAL") toast(`${okText} — sent for approval (#${r.number || ""}).`, "ok");
  else toast(`${okText}.`, "ok");
  return r;
}

/* ---------------- Account 360: header ---------------- */

function accountStatusPill(c) {
  const st = c.account.account_status; const lc = c.account.account_lifecycle;
  const blocked = c.restrictions?.effective;
  const label = st !== "ACTIVE" ? st : (lc && lc !== "ACTIVE" ? lc : "ACTIVE");
  return `${badge(label)}${blocked ? ` <span class="badge bad" title="${esc(blocked.description || "")}">🔒 ${esc(humanize(blocked.alias))}</span>` : ""}`;
}

function usageBar(l) {
  const total = Math.max(l.total_paise || 0, 1);
  const holds = (l.total_holds_paise ?? ((l.authorisation_hold_paise || 0) + (l.dispute_hold_paise || 0) + (l.surplus_hold_paise || 0) + (l.emi_hold_paise || 0)));
  const usedPct = Math.min(100, ((l.used_paise || 0) / total) * 100);
  const heldPct = Math.min(100 - usedPct, (holds / total) * 100);
  const hot = usedPct + heldPct > 90;
  return `<div class="usage">
    <div class="usage-bar ${hot ? "hot" : ""}" role="meter" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${Math.round(usedPct + heldPct)}" aria-label="Limit used">
      <span class="used" style="width:${usedPct}%"></span><span class="held" style="width:${heldPct}%"></span></div>
    <div class="usage-legend"><span><i style="background:var(--brand)"></i>Used ${money(l.used_paise)}</span>
      ${holds ? `<span title="Authorisation ${money(l.authorisation_hold_paise)} · Dispute ${money(l.dispute_hold_paise)} · Surplus ${money(l.surplus_hold_paise)} · EMI ${money(l.emi_hold_paise)}"><i style="background:var(--amber)"></i>Held ${money(holds)}</span>` : ""}
      <span><i style="background:var(--line-strong)"></i>Available ${money(l.open_to_buy_paise)}</span></div></div>`;
}

const ACTION_GROUPS = [
  ["Money", [
    ["emi_conversion", "emi-convert", "EMI Conversion"],
    ["log_waiver", "waiver", "Fee Waiver (approval)"],
    ["emi_interest_waiver", "emi-interest-waiver", "EMI Interest Waiver (approval)"],
    ["raise_chargeback", "chargeback", "Raise Dispute (approval)"],
    ["surplus_withdrawal", "surplus-withdrawal", "Surplus Refund (approval)"],
    ["statement_email", "payment-link", "Send Payment Link"],
  ]],
  ["Limits", [
    ["limit_increase", "limit", "Credit Limit Increase (approval)"],
    ["channel_controls", "channel-controls", "Channel Controls & Limits"],
  ]],
  ["Cards", [
    ["card_lock", "card-lock", "Temporary Card Block"],
    ["card_lock", "card-unlock", "Temporary Card Unblock (approval)"],
    ["card_block", "card-block-perm", "Permanent Card Block", true],
    ["card_replacement", "card-replace", "Card Replacement (approval)"],
    ["card_replacement", "card-upgrade", "Card Upgrade (approval)"],
    ["channel_controls", "usage-switch", "Domestic / International Usage"],
    ["supplementary_card", "supp-card", "Supplementary Card — Extra for Self (approval)"],
    ["addon_card", "addon-card", "Add-On Card — For Family / Relative (approval)"],
  ]],
  ["Statements & contact", [
    ["statement_email", "statement-retrigger", "Send Statement"],
    ["contact_update", "contact-update", "Change E-mail"],
    ["contact_update", "address-change", "Address Change"],
  ]],
  ["Account", [
    ["collections:offer_ots", "ots", "One-Time Settlement (approval)"],
    ["account_closure", "closure", "Close Account (approval)", true],
  ]],
];

renderSupport = function renderSupportWB() {
  const c = state.context;
  if (!c) return;
  const bal = c.balance; const l = c.limits;
  const bill = (c.bills || []).find((b) => b.is_current) || (c.bills || [])[0];
  const dl = c.delinquency || { dpd: 0 };
  const billOpen = bill && !["TOTAL_PAID", "OVERDUE_TOTAL_PAID"].includes(bill.bill_status);
  const dueSoon = billOpen && bill.payment_due_date && (new Date(bill.payment_due_date) - Date.now()) / 864e5;
  const menu = ACTION_GROUPS.map(([g, items]) => {
    const rows = items.filter(([f]) => (f.includes(":") ? canFeature(...f.split(":")) : canFeature("support", f))).map(([, key, label, danger]) =>
      `<button class="dropdown-item ${danger ? "danger" : ""}" data-a360-modal="${key}">${esc(label)}</button>`).join("");
    return rows ? `<div class="dropdown-section">${esc(g)}</div>${rows}` : "";
  }).join("");
  const accounts = state.profile?.accounts || [];
  $("#support-body").innerHTML = `
    <div class="card" style="margin-bottom:14px">
      <div class="acct-head">
        <div>
          <div class="acct-title"><h2>${esc(c.customer.full_name)}</h2>${accountStatusPill(c)}</div>
          <div class="acct-meta">${esc(c.program?.program_name || c.account.program_id)} · #${esc(String(c.account.number ?? "—"))} · ${esc(c.customer.customer_cif)} · ${esc(c.customer.mobile_number)}</div>
          ${accounts.length > 1 ? `<div class="btn-row" style="margin-top:8px">${accounts.map((a) => `<button class="pill ${a.account_id === state.accountId ? "is-active" : ""}" data-account="${esc(a.account_id)}">${esc(a.program_name || a.program_id)} · #${esc(String(a.account_number ?? "—"))}</button>`).join("")}</div>` : ""}
        </div>
        <div class="acct-actions">
          ${canFeature("support", "statement_email") && (c.bills || []).length ? `<button class="btn btn-secondary" data-a360-modal="statement-retrigger">Send Statement</button>` : ""}
          ${canFeature("support", "statement_email") ? `<button class="btn btn-secondary" data-a360-modal="payment-link">Send Payment Link</button>` : ""}
          ${menu ? `<div class="dropdown"><button class="btn btn-secondary" type="button" data-dropdown-toggle="a360-actions-menu" aria-haspopup="menu">More actions ▾</button>
            <div class="dropdown-menu" id="a360-actions-menu" hidden style="right:0;left:auto">${menu}</div></div>` : ""}
        </div>
      </div>
      <div class="acct-stats">
        <div class="stat"><div class="stat-label">Credit limit</div>
          <div class="stat-value" style="font-size:18px">${money(l.open_to_buy_paise)} <span class="muted" style="font-size:12px;font-weight:500">available of ${money(l.total_paise)}</span></div>
          ${usageBar(l)}</div>
        <div class="stat"><div class="stat-label">Total outstanding</div><div class="stat-value">${money(bal.total_outstanding_paise)}</div>
          <div class="stat-note">Billed ${money(bal.billed_outstanding_paise)} · Unbilled ${money(bal.unbilled_outstanding_paise)}</div></div>
        <div class="stat"><div class="stat-label">Next payment due</div>
          <div class="stat-value" style="${dueSoon != null && dueSoon < 0 ? "color:var(--red)" : dueSoon != null && dueSoon < 4 ? "color:var(--amber)" : ""}">${billOpen ? shortDate(bill.payment_due_date) : "—"}</div>
          <div class="stat-note">${billOpen ? `Min ${money(bill.minimum_amount_due_paise)} · Total ${money(bill.total_amount_due_paise)}` : bill ? "Statement paid" : "No statement yet"}</div></div>
        <div class="stat"><div class="stat-label">Days past due</div>
          <div class="stat-value"><span class="dpd ${dpdClass(dl.dpd)}">${dl.dpd || 0}</span></div>
          <div class="stat-note">${dl.dpd ? `${esc(humanize(dl.bucket))} · ${money(dl.overdue_amount_paise)} overdue` : "Current"}</div></div>
        <div class="stat"><div class="stat-label">Surplus</div>
          <div class="stat-value" style="${(bal.surplus_paise || 0) > 0 ? "color:var(--green)" : ""}">${money(bal.surplus_paise || 0)}</div>
          <div class="stat-note">${(bal.surplus_paise || 0) > 0 ? "Held for the customer" : "No excess credit"}</div></div>
      </div>
    </div>
    ${accountTabBar()}
    <div id="account-panel"></div>`;
  renderAccountPanel();
  renderCrumbs();
};

/* tabs: rename bills, add rewards; make tabs proper tablists */
if (!ACCOUNT_TABS.some((t) => t[0] === "bills")) ACCOUNT_TABS.splice(6, 0, ["bills", "Bills"]);
ACCOUNT_TABS.forEach((t) => { if (t[0] === "bills") t[1] = "Bills"; });
if (!ACCOUNT_TABS.some((t) => t[0] === "rewards")) ACCOUNT_TABS.splice(ACCOUNT_TABS.length - 1, 0, ["rewards", "Rewards"]);

accountTabBar = function accountTabBarWB() {
  return `<div class="btn-row" role="tablist" aria-label="Account sections" style="margin-bottom:14px">
    ${ACCOUNT_TABS.map(([key, label]) => `<button class="pill ${state.accountTab === key ? "is-active" : ""}" role="tab"
      aria-selected="${state.accountTab === key}" tabindex="${state.accountTab === key ? 0 : -1}" data-account-tab="${key}">${label}</button>`).join("")}
  </div>`;
};

const _renderAccountPanel = renderAccountPanel;
renderAccountPanel = async function renderAccountPanelWB() {
  const panel = document.getElementById("account-panel");
  if (!panel || !state.context) return;
  if (!state.drill && state.accountTab === "rewards") {
    panel.innerHTML = skeleton("table", 5);
    try { return await renderRewardsTab(panel, state.context); } catch (e) { panel.innerHTML = errorCard(e); return; }
  }
  if (!state.drill && ["ledgers", "transactions", "apportionment", "bills", "loans", "form-factors", "channels", "requests"].includes(state.accountTab)) {
    panel.innerHTML = skeleton("table", 6);
  }
  return _renderAccountPanel();
};

/* limits card: usage bar, holds collapsed */
limitsCard = function limitsCardWB(c) {
  const l = c.limits;
  const holds = [["Authorisation holds", l.authorisation_hold_paise], ["Dispute hold", l.dispute_hold_paise], ["Surplus hold", l.surplus_hold_paise], ["EMI hold", l.emi_hold_paise]];
  return `<div class="card" style="margin-top:16px">
    <div class="card-head"><h2>Limits &amp; availability</h2><span class="muted mono">Available ${money(l.open_to_buy_paise)}</span></div>
    ${usageBar(l)}
    <div class="grid grid-3" style="gap:0 24px;margin-top:10px">
      <div class="list-row"><span class="k">Credit limit</span><span class="v strong">${money(l.total_paise)}</span></div>
      <div class="list-row"><span class="k">Cash limit</span><span class="v">${money(l.cash_total_paise)}</span></div>
      <div class="list-row"><span class="k">Cash available</span><span class="v strong">${money(l.cash_open_to_buy_paise)}</span></div>
    </div>
    <details class="unhold-expand" style="margin-top:10px"><summary>Holds (${money(holds.reduce((a, [, v]) => a + (v || 0), 0))})</summary>
      <div class="expand-body">${holds.map(([k, v]) => `<div class="list-row"><span class="k">${k}</span><span class="v">${money(v)}</span></div>`).join("")}
      <p class="hint">Available = limit − used − holds.</p></div></details>
  </div>`;
};

/* bills tab: bill list with e-mail delivery, preview & download per bill */
renderBillsTab = async function renderBillsTabWB(panel, c) {
  const [data, comms] = await Promise.all([
    api(`${CMS}/accounts/${c.account.account_id}/bills`),
    api(`${CMS}/communications?account_id=${encodeURIComponent(c.account.account_id)}`).catch(() => ({ items: [] })),
  ]);
  const bills = data.items || [];
  const byBill = {};
  for (const m of comms.items || []) (byBill[m.bill_id] = byBill[m.bill_id] || []).push(m);
  const pdfFor = Object.fromEntries((c.bills || []).map((b) => [b.bill_id, b.statement_pdf_url]));
  const canMail = canFeature("support", "statement_email");
  const tone = (s) => s === "BOUNCED" ? "bad" : s === "OPENED" || s === "DELIVERED" ? "ok" : "warn";
  panel.innerHTML = `<div class="card"><div class="card-head"><h2>Bills</h2><span class="muted">${bills.length} bill${bills.length === 1 ? "" : "s"} · click any row for Bill Details</span></div>
    <div class="table-wrap table-scroll"><table class="data">
      <thead><tr><th>Bill ID</th><th>Statement Date</th><th>Due Date</th><th class="num">Total Due</th><th class="num">Minimum Due</th><th class="num">Paid</th><th>Status</th><th>Last E-mail</th><th>Actions</th></tr></thead>
      <tbody>${bills.map((b) => {
        const last = (byBill[b.bill_id] || [])[0];
        const pdf = pdfFor[b.bill_id] || b.statement_pdf_url;
        return `<tr class="row-link ${b.bill_status && b.bill_status.startsWith("OVERDUE") && !b.bill_status.endsWith("TOTAL_PAID") ? "row-overdue" : ""}" data-drill-kind="bill" data-drill-id="${esc(b.bill_id)}">
          <td class="mono strong">#${esc(String(b.number ?? b.bill_number))}</td><td>${shortDate(b.statement_date)}</td><td>${shortDate(b.payment_due_date)}</td>
          <td class="num strong">${money(b.total_amount_due_paise)}</td><td class="num">${money(b.minimum_amount_due_paise)}</td><td class="num">${money(b.amount_paid_paise)}</td>
          <td>${badge(b.bill_status)}</td>
          <td>${last ? `${badge(last.delivery_status, tone(last.delivery_status))}<div class="muted" style="font-size:11px">${esc(last.recipient || "")} · ${esc(ageWords(last.sent_at || last.created_at))}</div>` : `<span class="muted">Not sent</span>`}</td>
          <td><div class="row-actions">${pdf ? `<a class="btn btn-secondary btn-sm" href="${esc(pdf)}" target="_blank" rel="noreferrer" data-stop="1">PDF</a>` : ""}
            <a class="btn btn-secondary btn-sm" href="${CMS}/bills/${esc(b.bill_id)}/statement-email.html" target="_blank" rel="noreferrer" data-stop="1">HTML</a>
            ${canMail ? `<button class="btn btn-secondary btn-sm" data-resend-bill="${esc(b.bill_id)}" data-stop="1">E-mail</button>` : ""}</div></td></tr>`;
      }).join("") || `<tr><td colspan="9">${emptyCta({ icon: "mail", title: "No bills yet", text: "The first bill is generated on the next billing cycle date." })}</td></tr>`}</tbody>
    </table></div></div>`;
};
/* Controls inside a clickable row must not also open the row: hide the row's
   drill attributes for the duration of this click only. */
document.addEventListener("click", (e) => {
  if (!e.target.closest("[data-stop]")) return;
  const row = e.target.closest("[data-drill-kind],[data-ops-sr-open]");
  if (!row) return;
  const saved = ["data-drill-kind", "data-ops-sr-open"].map((a) => [a, row.getAttribute(a)]).filter(([, v]) => v !== null);
  saved.forEach(([a]) => row.removeAttribute(a));
  setTimeout(() => saved.forEach(([a, v]) => row.setAttribute(a, v)), 0);
}, true);

/* rewards tab */
async function renderRewardsTab(panel, c) {
  const r = await api(`${CMS}/accounts/${c.account.account_id}/rewards`);
  if (!r.offered) {
    panel.innerHTML = `<div class="card">${emptyCta({ icon: "layers", title: "This program has no rewards", text: "Rewards are switched on per program by a REWARDS policy." })}</div>`;
    return;
  }
  const rules = r.policy?.rules || {};
  panel.innerHTML = `
    <div class="kpis">
      <div class="kpi ok"><span class="l">Points balance</span><span class="v">${r.points_balance.toLocaleString("en-IN")}</span><span class="n">Worth ${money(r.cash_value_paise)}</span></div>
      <div class="kpi"><span class="l">Earned</span><span class="v">${r.earned_points.toLocaleString("en-IN")}</span><span class="n">${esc(rules.earn_points_per_100_inr)} pts per ₹100 spent</span></div>
      <div class="kpi"><span class="l">Redeemed</span><span class="v">${r.redeemed_points.toLocaleString("en-IN")}</span><span class="n">₹${(rules.redemption_paise_per_point / 100).toFixed(2)} per point</span></div>
      <div class="kpi"><span class="l">Reversed</span><span class="v">${r.reversed_points.toLocaleString("en-IN")}</span><span class="n">Taken back on refunds</span></div>
    </div>
    <div class="card"><div class="card-head"><h2>Points history</h2>
      ${canFeature("support", "rewards") ? `<button class="btn btn-sm" data-a360-modal="rewards-redeem" ${r.points_balance < r.min_redemption_points ? `disabled title="Minimum redemption is ${r.min_redemption_points} points"` : ""}>Redeem points</button>` : ""}</div>
      <div class="table-wrap"><table class="data">
        <thead><tr><th>When</th><th>Type</th><th>Source</th><th class="num">Spend</th><th class="num">Points</th><th class="num">Cash value</th><th>By</th></tr></thead>
        <tbody>${r.entries.map((x) => `<tr>
          <td class="muted">${shortDateTime(x.created_at)}</td><td>${badge(x.entry_type, x.entry_type === "EARN" ? "ok" : x.entry_type === "REDEEM" ? "brand" : "warn")}</td>
          <td>${esc(x.narrative || humanize(x.source_type))}</td><td class="num">${x.spend_paise ? money(x.spend_paise) : "—"}</td>
          <td class="num strong" style="color:${x.points > 0 ? "var(--green)" : "var(--red)"}">${x.points > 0 ? "+" : ""}${x.points.toLocaleString("en-IN")}</td>
          <td class="num">${x.cash_value_paise ? money(x.cash_value_paise) : "—"}</td><td class="mono">${esc(x.actor || "system")}</td></tr>`).join("")
          || `<tr><td colspan="7" class="muted">No points yet. Points are earned on settled purchases.</td></tr>`}</tbody>
      </table></div></div>`;
}

/* ---------------- Account 360: new actions ---------------- */

const c360OS = () => state.context?.balance?.total_outstanding_paise || 0;

/* Policy pre-flight shown at the top of a request form: the same evaluation the
   agents run, so staff see exactly why a customer is or is not eligible. */
async function eligibilityPanel(code, amountPaise) {
  const ev = await api(`${CMS}/unhold/policy-check`, { method: "POST", body: { account_id: state.accountId, service_request_code: code, requested_amount_paise: amountPaise || null } }).catch(() => null);
  if (!ev) return { html: "", ev: null };
  if (ev.reason_code === "POLICY_NOT_CONFIGURED") return { html: `<p class="hint full">No eligibility checks on this program.</p>`, ev };
  const checks = ev.gating_checks || [];
  const routing = ev.decision === "AUTO_RESOLVE" ? "Done immediately" : ev.decision === "REQUIRE_APPROVAL" ? `Needs approval from ${humanize(ev.approval_team || "the owning team")}` : "Not allowed";
  return {
    ev,
    html: `<div class="full elig-result ${ev.permitted ? "ok" : "bad"}" role="status">
      <div class="elig-result-head"><strong>${ev.permitted ? "Eligible" : "Not eligible"}</strong>${ev.permitted ? ` <span class="muted">· ${esc(routing)}</span>` : ""}</div>
      ${checks.length ? `<ul class="elig-list">${checks.map((k) => `<li class="${k.passed ? "pass" : "fail"}"><span aria-hidden="true">${k.passed ? "✓" : "✗"}</span> ${esc(k.label)} <span class="muted">— ${esc(k.reason)}</span></li>`).join("")}</ul>` : `<p class="hint">No checks configured.</p>`}
      ${!ev.permitted && ev.reason_code !== "GATING_CRITERIA_FAILED" ? `<p class="hint">${esc(ev.summary)}</p>` : ""}
    </div>`,
  };
}

const _openA360ActionModal = openA360ActionModal;
openA360ActionModal = async function openA360ActionModalWB(action, preset = {}) {
  const c = state.context;
  if (!c) return;
  const cards = c.cards || [];
  const cardOpts = (filter = () => true) => cards.filter(filter).map((k) =>
    `<option value="${esc(k.card_id)}">${esc(k.network)} •••• ${esc(k.last_four)} · ${esc(humanize(k.status))}</option>`).join("");
  const today = new Date().toISOString().slice(0, 10);
  const f = (inner, label, danger) => `<form data-form="x-a360-${action}" class="form-grid">${inner}
    <div class="full"><button class="btn ${danger ? "btn-danger" : ""}" type="submit">${label}</button></div></form>`;
  const bill = (c.bills || []).find((b) => b.is_current) || (c.bills || [])[0];
  switch (action) {
    case "payment-link": {
      const dueInr = ((c.balance?.total_outstanding_paise || 0) / 100).toFixed(2);
      return showHtmlModal("Send payment link", f(`
        <p class="hint full">Sent to ${esc(c.customer?.email || "— no e-mail on file")}.</p>
        <div class="field"><label for="pl-amt">Amount (INR)</label><input id="pl-amt" name="amount_inr" type="number" step="0.01" min="1" required value="${esc(dueInr)}" /></div>
        <div class="field"><label for="pl-r">Reason</label><input id="pl-r" name="reason" value="Customer asked for a payment link" /></div>`, "Send link"));
    }
    case "post-payment":
      return showHtmlModal("Post a payment", f(`
        <p class="hint full">Outstanding ${money(c.balance.total_outstanding_paise)}${bill ? ` · minimum due ${money(bill.minimum_amount_due_paise)} by ${shortDate(bill.payment_due_date)}` : ""}. The payment is apportioned immediately.</p>
        <div class="field"><label for="pp-a">Amount (INR)</label><input id="pp-a" name="amount" type="number" step="0.01" min="1" required value="${inrInput(bill?.minimum_amount_due_paise)}" /></div>
        <div class="field"><label for="pp-c">Channel</label><select id="pp-c" name="channel">${["UPI", "NEFT", "IMPS", "PG", "BBPS", "CHEQUE"].map((x) => `<option>${x}</option>`).join("")}</select></div>
        <div class="field full"><label for="pp-r">Reference (UTR / txn ID)</label><input id="pp-r" name="external_ref" placeholder="e.g. UTR 4421…" /></div>`, "Post payment"));
    case "emi-convert": {
      const eligible = (state.ledger || []).filter((e) => e.direction === "D" && e.ledger_code === "PRINCIPAL" && e.due_amount_paise > 0 && !e.is_billed);
      const { html: eligHtml, ev: emiEv } = await eligibilityPanel("LOAN_CONVERSION");
      if (emiEv && !emiEv.permitted) return showHtmlModal("Convert purchases to EMI", emiEv.reason_code === "POLICY_NOT_CONFIGURED" ? `<p class="hint">This program has no EMI conversion policy, so purchases can't be converted.</p>` : eligHtml);
      return showHtmlModal("Convert purchases to EMI", eligible.length ? f(`${eligHtml}
        <p class="hint full">Pick unbilled purchases. You'll see the EMI and fees before booking.</p>
        <div class="field full"><label>Purchases</label><div style="display:flex;flex-direction:column;gap:4px;max-height:200px;overflow:auto">
          ${eligible.map((e) => `<label class="rbac-feat"><input type="checkbox" name="entry_ids" value="${esc(e.entry_id)}" ${preset.entryId === e.entry_id || (!preset.entryId && eligible.length === 1) ? "checked" : ""} />
            ${money(e.due_amount_paise)} · ${esc(e.merchant_name || e.narrative || "Purchase")} · ${shortDate(e.value_date)}</label>`).join("")}</div></div>
        <div class="field"><label for="emi-t">Tenure</label><select id="emi-t" name="tenure_months">${[3, 6, 9, 12, 18, 24].map((t) => `<option value="${t}" ${t === 6 ? "selected" : ""}>${t} months</option>`).join("")}</select></div>`, "Get quote")
        : emptyCta({ icon: "layers", title: "Nothing to convert", text: "Only unbilled purchases can be converted to EMI." }));
    }
    case "limit-decrease":
      return showHtmlModal("Decrease credit limit", f(`
        <p class="hint full">Current limit ${money(c.limits.total_paise)} · used ${money(c.limits.used_paise)}. Takes effect immediately.</p>
        <div class="field"><label for="ld-a">New limit (INR)</label><input id="ld-a" name="new_limit" type="number" step="100" min="${Math.ceil((c.limits.used_paise || 0) / 100)}" max="${Math.floor(c.limits.total_paise / 100) - 1}" required /></div>
        <div class="field"><label for="ld-r">Reason</label><input id="ld-r" name="reason" required value="Customer requested a lower limit" /></div>`, "Decrease limit"));
    case "statement":
      return showHtmlModal("E-mail or download a statement", (c.bills || []).length ? f(`
        <div class="field full"><label for="st-b">Statement</label><select id="st-b" name="bill_id">${c.bills.map((b) => `<option value="${esc(b.bill_id)}" data-pdf="${esc(b.statement_pdf_url || "")}">${shortDate(b.statement_date)} · due ${shortDate(b.payment_due_date)} · ${money(b.total_amount_due_paise)}</option>`).join("")}</select></div>
        <p class="hint full">E-mailed to ${esc(c.customer.email || "— no e-mail on file (will bounce)")}.</p>
        <div class="full btn-row"><button class="btn btn-secondary" type="button" data-statement-download="1">Download PDF</button></div>`, "E-mail statement")
        : `<p class="hint">No statements yet.</p>`);
    case "contact-update":
      return showHtmlModal("Change e-mail", f(`
        <p class="hint full">Current: ${esc(c.customer.email || "none on file")}. We text a code to the registered mobile ${esc(c.customer.mobile_number ? "••••" + String(c.customer.mobile_number).slice(-4) : "")} to confirm.</p>
        <div class="field full"><label for="cu-e">New e-mail</label><input id="cu-e" name="email" type="email" required autocomplete="off" /></div>`, "Send code"));
    case "address-change": {
      const { html, ev } = await eligibilityPanel("ADDRESS_CHANGE");
      return showHtmlModal("Update address", f(`${html}
        <div class="field"><label for="ad-t">Address type</label><select id="ad-t" name="address_type"><option>CURRENT</option><option>DELIVERY</option><option>PERMANENT</option></select></div>
        <div class="field full"><label for="ad-1">Line 1</label><input id="ad-1" name="line1" required /></div>
        <div class="field full"><label for="ad-2">Line 2</label><input id="ad-2" name="line2" /></div>
        <div class="field"><label for="ad-c">City</label><input id="ad-c" name="city" required /></div>
        <div class="field"><label for="ad-s">State</label><input id="ad-s" name="state" required /></div>
        <div class="field"><label for="ad-p">PIN code</label><input id="ad-p" name="pincode" required pattern="[1-9][0-9]{5}" inputmode="numeric" /></div>`, "Update address").replace('type="submit"', ev && !ev.permitted ? 'type="submit" disabled' : 'type="submit"'));
    }
    case "card-upgrade": {
      const live = cards.filter((k) => ["ACTIVATED", "ACTIVE", "ISSUED", "TEMP_BLOCKED"].includes(k.status));
      if (!live.length) return showHtmlModal("Upgrade card", emptyCta({ icon: "credit-card", title: "No active card", text: "Only an active card can be upgraded." }));
      const [{ html, ev }, pol] = await Promise.all([eligibilityPanel("CARD_UPGRADE"), api(`${CMS}/programs/${encodeURIComponent(c.account.program_id)}/policies/SR_PERMISSIBLE_CARD_UPGRADE/versions`).catch(() => null)]);
      const path = (pol?.items || []).find((v) => v.status === "ACTIVE")?.rules?.upgrade_path || [];
      const cur = live[0].variant || "CLASSIC";
      const above = path.slice(path.findIndex((v) => v.variant === cur) + 1);
      return showHtmlModal("Upgrade card", f(`${html}
        <div class="field"><label for="up-c">Card</label><select id="up-c" name="card_id">${live.map((k) => `<option value="${esc(k.card_id)}">${esc(k.network)} •••• ${esc(k.last_four)} · ${esc(humanize(k.variant || "CLASSIC"))}</option>`).join("")}</select></div>
        <div class="field"><label for="up-v">Upgrade to</label><select id="up-v" name="target_variant" ${above.length ? "" : "disabled"}>${above.map((v) => `<option value="${esc(v.variant)}">${esc(v.name || v.variant)} · ${money(v.annual_fee_paise || 0)}/yr</option>`).join("") || `<option>Already on the top variant</option>`}</select></div>
        <p class="hint full">A new card with a new number is issued; the current card is replaced. Path: ${path.map((v) => esc(v.name || v.variant)).join(" → ") || "not configured"}.</p>`,
        ev?.decision === "AUTO_RESOLVE" ? "Upgrade card" : "Send for approval").replace('type="submit"', ev && !ev.permitted || !above.length ? 'type="submit" disabled' : 'type="submit"'));
    }
    case "usage-switch": {
      const live = cards.filter((k) => !["PERM_BLOCKED", "REPLACED", "CLOSED", "EXPIRED"].includes(k.status));
      if (!live.length) return showHtmlModal("Domestic / international usage", emptyCta({ icon: "credit-card", title: "No usable card", text: "There is no card to change." }));
      const { html, ev } = await eligibilityPanel("DOMESTIC_INTL_USAGE");
      return showHtmlModal("Domestic / international usage", f(`${html}
        <div class="full"><table class="data compact"><thead><tr><th>Card</th><th>Domestic</th><th>International</th></tr></thead><tbody>
          ${live.map((k) => `<tr><td>•••• ${esc(k.last_four)}</td><td>${badge(k.domestic_enabled ? "ON" : "OFF", k.domestic_enabled ? "ok" : "plain")}</td><td>${badge(k.international_enabled ? "ON" : "OFF", k.international_enabled ? "ok" : "plain")}</td></tr>`).join("")}</tbody></table></div>
        <fieldset class="field"><legend>Usage</legend>
          <label class="rbac-feat"><input type="radio" name="scope" value="INTERNATIONAL" checked /> International</label>
          <label class="rbac-feat"><input type="radio" name="scope" value="DOMESTIC" /> Domestic</label></fieldset>
        <fieldset class="field"><legend>Switch</legend>
          <label class="rbac-feat"><input type="radio" name="enabled" value="true" checked /> On</label>
          <label class="rbac-feat"><input type="radio" name="enabled" value="false" /> Off</label></fieldset>
        <div class="field full"><label for="us-c">Cards</label><select id="us-c" name="card_id"><option value="">All cards on the account</option>${cardOpts((k) => !["PERM_BLOCKED", "REPLACED", "CLOSED", "EXPIRED"].includes(k.status))}</select></div>
        <p class="hint full">Applies to ATM, POS, online and contactless together.</p>`, "Apply").replace('type="submit"', ev && !ev.permitted ? 'type="submit" disabled' : 'type="submit"'));
    }
    case "statement-retrigger": {
      if (!(c.bills || []).length) return showHtmlModal("Re-send statement e-mail", `<p class="hint">No statements yet.</p>`);
      const { html, ev } = await eligibilityPanel("STATEMENT_RETRIGGER");
      return showHtmlModal("Re-send statement e-mail", f(`${html}
        <div class="field full"><label for="rt-b">Statement</label><select id="rt-b" name="bill_id">${c.bills.map((b) => `<option value="${esc(b.bill_id)}">${shortDate(b.statement_date)} · ${money(b.total_amount_due_paise)}</option>`).join("")}</select></div>
        <p class="hint full">Sent to ${esc(c.customer.email || "— no e-mail on file (will bounce)")} and logged under Statement e-mails.</p>`, "Re-send").replace('type="submit"', ev && !ev.permitted ? 'type="submit" disabled' : 'type="submit"'));
    }
    case "ots": {
      const os = c.balance.total_outstanding_paise || 0;
      const { html, ev } = await eligibilityPanel("ONE_TIME_SETTLEMENT", Math.round(os * 0.2));
      return showHtmlModal("One-time settlement", f(`<div class="full" id="ots-elig">${html}</div>
        <p class="hint full">Outstanding ${money(os)}. Once the settlement is paid, the rest is waived and the account closes.</p>
        <div class="field"><label for="ots-w">Waiver (INR)</label><input id="ots-w" name="waiver" type="number" step="0.01" min="1" max="${inrInput(os)}" required value="${inrInput(Math.round(os * 0.2))}" data-os="${os}" /></div>
        <div class="field"><label>Customer pays</label><input id="ots-s" readonly value="${money(os - Math.round(os * 0.2))}" /></div>
        <div class="field"><label for="ots-d">Pay by</label><input id="ots-d" name="payment_due_date" type="date" value="${new Date(Date.now() + 15 * 864e5).toISOString().slice(0, 10)}" min="${today}" /></div>
        <div class="field full"><label for="ots-r">Hardship reason</label><input id="ots-r" name="reason" required placeholder="e.g. Job loss, medical expenses" /></div>`, "Raise settlement").replace('type="submit"', ev && !ev.permitted ? 'type="submit" disabled' : 'type="submit"'));
    }
    case "card-pin":
      return showHtmlModal("Send PIN-set link", cards.length ? f(`
        <div class="field full"><label for="pin-c">Card</label><select id="pin-c" name="card_id">${cardOpts((k) => !["PERM_BLOCKED", "REPLACED", "CLOSED"].includes(k.status))}</select></div>
        <p class="hint full">A one-time link valid for 15 minutes is sent to the registered mobile.</p>`, "Send link") : `<p class="hint">No cards on this account.</p>`);
    case "card-lock":
      return showHtmlModal("Lock card", cards.length ? f(`
        <div class="field full"><label for="lk-c">Card</label><select id="lk-c" name="card_id">${cardOpts((k) => ["ACTIVATED", "ACTIVE", "ISSUED"].includes(k.status))}</select></div>
        <div class="field full"><label for="lk-r">Reason</label><input id="lk-r" name="reason" value="Customer misplaced card" /></div>
        <p class="hint full">Blocks all spends immediately. Unlocking needs an approval.</p>`, "Lock card") : `<p class="hint">No cards on this account.</p>`);
    case "card-unlock": {
      const locked = cards.filter((k) => /TEMP/.test(k.status || ""));
      return showHtmlModal("Unlock card", locked.length ? f(`
        <div class="field full"><label for="ul-c">Card</label><select id="ul-c" name="card_id">${cardOpts((k) => /TEMP/.test(k.status || ""))}</select></div>
        <div class="field full"><label for="ul-r">Reason</label><input id="ul-r" name="reason" required value="Card found by customer" /></div>`, "Send for approval")
        : emptyCta({ icon: "lock", title: "No locked cards", text: "Only temporarily blocked cards can be unlocked." }));
    }
    case "rewards-redeem": {
      const r = await api(`${CMS}/accounts/${c.account.account_id}/rewards`).catch(() => null);
      if (!r?.offered) return showHtmlModal("Redeem reward points", `<p class="hint">This program has no rewards.</p>`);
      const rate = r.policy.rules.redemption_paise_per_point;
      return showHtmlModal("Redeem reward points", f(`
        <p class="hint full">${r.points_balance.toLocaleString("en-IN")} points available (minimum ${r.min_redemption_points}). Each point is worth ₹${(rate / 100).toFixed(2)} as a statement credit.</p>
        <div class="field"><label for="rw-p">Points</label><input id="rw-p" name="points" type="number" min="${r.min_redemption_points}" max="${r.points_balance}" step="1" required value="${r.points_balance}" data-rate="${rate}" /></div>
        <div class="field"><label>Statement credit</label><input id="rw-v" readonly value="${money(r.points_balance * rate)}" /></div>`, "Redeem"));
    }
    case "chargeback":
      await _openA360ActionModal(action);
      if (preset.entryId) {
        const sel = $("#cb-entry-select");
        if (sel) { sel.value = preset.entryId; sel.dispatchEvent(new Event("change", { bubbles: true })); }
      }
      return;
    default:
      return _openA360ActionModal(action);
  }
};

let otsTimer = null;
document.addEventListener("input", (e) => {
  if (e.target.id === "ots-w") {
    const os = Number(e.target.dataset.os); const w = rupeesToPaise(e.target.value || 0);
    const out = $("#ots-s"); if (out) out.value = money(Math.max(0, os - w));
    clearTimeout(otsTimer);
    otsTimer = setTimeout(async () => {
      const { html, ev } = await eligibilityPanel("ONE_TIME_SETTLEMENT", w);
      const box = $("#ots-elig"); if (box) box.innerHTML = html;
      const btn = e.target.form?.querySelector("[type=submit]"); if (btn) btn.disabled = !!(ev && !ev.permitted);
    }, 350);
  }
  if (e.target.id === "rw-p") { const v = $("#rw-v"); if (v) v.value = money((Number(e.target.value) || 0) * Number(e.target.dataset.rate)); }
});
document.addEventListener("click", (e) => {
  if (e.target.closest("[data-statement-download]")) {
    const opt = $("#st-b")?.selectedOptions?.[0];
    if (opt?.dataset.pdf) window.open(opt.dataset.pdf, "_blank", "noopener"); else toast("No PDF available for this statement.", "error");
  }
});

/* How sure the agent was on a turn, and whether it stopped for care. */
function confidenceLine(c) {
  if (!c) return "";
  const care = (c.signals || []).length ? `<span class="badge danger">Needs care: ${esc(c.signals.map((x) => humanize(x.signal_type)).join(", "))}</span>` : "";
  const why = c.low && (c.reasons || []).length ? ` <span class="muted">· ${esc(c.reasons.join("; "))}</span>` : "";
  return `<p class="hint conf-line" style="margin-top:10px">${badge(`Confidence ${c.pct}%`, c.low ? "warn" : "ok")} ${care}
    ${c.escalated ? `<span class="badge warn">Handed to a person</span> <span class="muted">${esc(c.escalation_reason || "")}</span>` : ""}${why}</p>`;
}

/* ---------------- Outbound calls ---------------- */

const DISPUTE_REASONS = ["NOT_RECEIVED", "DUPLICATE_CHARGE", "AMOUNT_MISMATCH", "UNAUTHORISED", "CANCELLED_NOT_REFUNDED", "DEFECTIVE_GOODS", "OTHER"];
const SAMPLE_REPLY = {
  SURPLUS_REFUND: (t) => `Yes, please refund it. Name is ${t.customer_name}, bank is HDFC Bank, account 50100234567891, IFSC HDFC0001234, savings.`,
  DISPUTE_FORM: () => "The order was never delivered; the merchant cancelled it but did not refund me. I contacted the merchant by email. The card is with me.",
  COLLECTIONS_OTS: (t) => t.ots_eligible ? `I lost my job and want a one time settlement waiver of INR ${Math.max(1000, Math.round(t.amount_due_paise * 0.25 / 100))}.` : `I will pay INR ${Math.max(500, Math.round(t.amount_due_paise / 100))} in 3 days (promise to pay).`,
  PRE_DUE_REMINDER: (t) => `I will pay INR ${Math.max(500, Math.round(t.amount_due_paise / 100))} in 3 days (promise to pay).`,
  FRAUD_ALERT: () => "No, I didn't make that payment.",
  CARD_ACTIVATION: () => "Yes, I got the card. Please activate it.",
  OFFER_INTIMATION: () => "Yes, please go ahead.",
};

async function outboundTask(taskId) {
  const r = await api(`${CMS}/unhold/campaigns/tasks?limit=300`);
  return (r.items || []).find((t) => t.task_id === taskId);
}
function refreshOutboundViews() {
  if (state.view === "agents") renderAgents();
  if (state.view === "disputes" && state.disputeId) renderDisputeDetail(state.disputeId);
  refreshCounts?.();
}

window.addEventListener("click", async (e) => {
  const call = e.target.closest("[data-call-outbound-task]");
  if (!call) return;
  e.stopPropagation(); e.preventDefault();
  const t = await outboundTask(call.dataset.callOutboundTask).catch(() => null);
  if (!t) return toast("Task not found.", "error");
  showHtmlModal(`Call ${t.customer_name} · ${humanize(t.campaign_type)}`, `<form data-form="x-outbound-call" data-task="${esc(t.task_id)}" class="form-grid">
    <p class="hint full">${esc(t.trigger_reason)}. Type what the customer says; the agent replies and acts.</p>
    <div class="field full"><label for="oc-r">Customer says</label><textarea id="oc-r" name="customer_response" rows="3" required>${esc((SAMPLE_REPLY[t.campaign_type] || (() => ""))(t))}</textarea></div>
    <div class="full btn-row"><button class="btn" type="submit">Place call</button></div></form>`);
}, true);

document.addEventListener("click", async (e) => {
  const flt = e.target.closest("[data-outbound-filter]");
  if (flt) { state.outboundFilter = flt.dataset.outboundFilter; renderAgents(); return; }
  const na = e.target.closest("[data-outbound-noanswer]");
  if (na) {
    try { await api(`${CMS}/unhold/campaigns/tasks/${na.dataset.outboundNoanswer}/outcome`, { method: "POST", body: { outcome: "NO_ANSWER", note: "Customer did not answer" } }); toast("Recorded: no answer.", "ok"); refreshOutboundViews(); }
    catch (err) { toast(err.message, "error"); }
    return;
  }
  const sess = e.target.closest("[data-call-session]");
  if (sess) {
    e.preventDefault();
    e.stopPropagation();
    const sid = sess.dataset.callSession;
    state.selectedCallId = sid;
    state._openingCall = true;
    setView("calls");
    state._openingCall = false;
    showCallDetail(sid);
    return;
  }
  const goReq = e.target.closest("[data-go-request]");
  if (goReq) { setView("requests"); setTimeout(() => openRequest(goReq.dataset.goRequest), 400); return; }
  const bank = e.target.closest("[data-outbound-bank]");
  if (bank) {
    const t = await outboundTask(bank.dataset.outboundBank).catch(() => null);
    if (!t) return;
    showHtmlModal("Surplus refund bank details", `<form data-form="x-outbound-bank" data-task="${esc(t.task_id)}" class="form-grid">
      <p class="hint full">${esc(t.customer_name)} · surplus ${money(t.amount_due_paise)}. Saving raises a refund request for approval.</p>
      <div class="field full"><label for="ob-n">Account holder name</label><input id="ob-n" name="account_holder_name" required value="${esc(t.customer_name)}" /></div>
      <div class="field"><label for="ob-a">Bank account number</label><input id="ob-a" name="account_number" required inputmode="numeric" pattern="[0-9]{9,18}" title="9 to 18 digits" /></div>
      <div class="field"><label for="ob-i">IFSC</label><input id="ob-i" name="ifsc_code" required pattern="[A-Za-z]{4}0[A-Za-z0-9]{6}" title="e.g. HDFC0001234" style="text-transform:uppercase" /></div>
      <div class="field"><label for="ob-b">Bank name</label><input id="ob-b" name="bank_name" placeholder="Filled from IFSC if empty" /></div>
      <div class="field"><label for="ob-t">Account type</label><select id="ob-t" name="account_type"><option>SAVINGS</option><option>CURRENT</option><option>NRE</option><option>NRO</option></select></div>
      <div class="full"><button class="btn" type="submit">Save &amp; raise refund</button></div></form>`);
    return;
  }
  const form = e.target.closest("[data-outbound-form]");
  if (form) {
    showHtmlModal("Dispute form", `<form data-form="x-dispute-form" data-dispute="${esc(form.dataset.outboundForm)}" class="form-grid">
      <div class="field full"><label for="df-r">What went wrong</label><select id="df-r" name="reason_code">${DISPUTE_REASONS.map((r) => `<option value="${r}">${esc(humanize(r))}</option>`).join("")}</select></div>
      <div class="field full"><label for="df-d">Customer's description</label><textarea id="df-d" name="description" rows="3" required></textarea></div>
      <div class="field"><label class="rbac-feat"><input type="checkbox" name="card_in_possession" checked /> Card is with the customer</label></div>
      <div class="field"><label class="rbac-feat"><input type="checkbox" name="merchant_contacted" /> Customer contacted the merchant</label></div>
      <div class="field"><label for="df-dt">Date merchant was contacted</label><input id="df-dt" name="merchant_contact_date" type="date" /></div>
      <div class="full"><button class="btn" type="submit">Submit form</button></div></form>`);
  }
});

/* ---------------- Transactions ---------------- */

const TX_COLUMNS = [
  ["txid", "Transaction ID"], ["code", "Code"], ["type", "Type"], ["subtype", "Sub-Type"], ["drcr", "Dr / Cr"],
  ["txcurr", "Txn Currency"], ["amount", "Txn Amount"],
  ["billcurr", "Billing Currency"], ["billing", "Billing Amount"],
  ["due", "Amount Due"], ["book", "Book Date"], ["value", "Value Date"],
  ["billed", "Bill Status"], ["billid", "Bill ID"],
  ["merchant", "Merchant / Narrative"], ["actions", "Actions"],
];
const TX_DEFAULT_COLS = [
  "txid", "code", "type", "subtype", "drcr", "txcurr", "amount", "billcurr", "billing",
  "due", "book", "value", "billed", "billid", "merchant", "actions",
];
const TX_PAGE_SIZE = 25;
function txCols() {
  try { return JSON.parse(localStorage.getItem("unhold.txcols.v3")) || TX_DEFAULT_COLS; }
  catch { return TX_DEFAULT_COLS; }
}
/* Dispute / EMI / Refund on a posting. One rule set, shared by the
   Transactions table and the transaction detail page. */
function txActionButtons(e, stl, { long = false } = {}) {
  const can = (feat, mod = "support") => canFeature(mod, feat);
  const purchase = e.direction === "D" && e.ledger_code === "PRINCIPAL";
  if (!purchase) return "";
  const acts = [];
  if (stl?.authorisation_id && can("raise_chargeback")) acts.push(`<button class="btn btn-secondary" data-tx-act="dispute" data-entry="${esc(e.entry_id)}">Dispute</button>`);
  if (!e.is_billed && e.due_amount_paise > 0 && can("emi_conversion")) acts.push(`<button class="btn btn-secondary" data-tx-act="emi" data-entry="${esc(e.entry_id)}">${long ? "Convert to EMI" : "EMI"}</button>`);
  if (stl && stl.settlement_type !== "REFUND" && can("create_settlement", "operations")) acts.push(`<button class="btn btn-secondary" data-tx-act="refund" data-stl="${esc(stl.settlement_id)}" data-max="${stl.amount_paise}">Refund</button>`);
  return acts.join("");
}

function txSubType(e, stl) {
  if (!e) return "—";
  const lc = (e.ledger_code || "").toUpperCase();
  const tc = (e.transaction_code || "").toUpperCase();
  const nar = String(e.narrative || "");
  if (lc === "EMI_DUE_PRINCIPAL" || lc === "EMI_PRINCIPAL") return "EMI Principal";
  if (lc === "EMI_INTEREST_RECEIVABLE") return "EMI Interest";
  if (lc === "GST_RECEIVABLE") {
    if (/\bCGST\b/i.test(nar)) return "CGST";
    if (/\bSGST\b/i.test(nar)) return "SGST";
    if (/\bIGST\b/i.test(nar)) return "IGST";
    return "GST";
  }
  if (lc === "FEE_RECEIVABLE" || lc === "CHARGE_RECEIVABLE") {
    if (e.direction === "C" && tc.includes("WAIV")) return "Fee / Charge Waiver";
    if (e.direction === "C" && tc.includes("REPAYMENT")) return "Repayment Allocation";
    if (nar && !nar.toLowerCase().startsWith("repayment")) return nar.split(" - ")[0].slice(0, 32);
    return humanize(tc || lc);
  }
  if (lc === "CASH_PRINCIPAL") return e.direction === "C" ? "Cash Repayment" : "ATM Cash";
  if (lc === "SURPLUS") return e.direction === "C" ? "Overpayment Surplus" : "Surplus Payout";
  if (tc.includes("REPAYMENT")) return "Repayment";
  if (tc.includes("REFUND")) return "Merchant Refund";
  if (tc.includes("WAIV")) return "Waiver";
  if (stl?.channel) return stl.channel;
  if (e.channel) return e.channel;
  if (lc === "PRINCIPAL") return e.direction === "C" ? "Principal Credit" : "Retail Purchase";
  return humanize(tc || lc || "—");
}

const _renderTransactionsTab = renderTransactionsTab;
renderTransactionsTab = async function renderTransactionsTabWB(panel, c) {
  const sub = state.txSubTab || "postings";
  const f = state.txFilters || (state.txFilters = {});
  const page = Math.max(1, Number(state.txPage || 1));
  const offset = (page - 1) * TX_PAGE_SIZE;

  const query = new URLSearchParams({ limit: String(TX_PAGE_SIZE), offset: String(offset) });
  if (!state.showSystemBooks) query.set("customer_only", "true");
  if (f.q) query.set("q", f.q);
  if (f.billed) query.set("billed", f.billed === "billed" ? "true" : "false");
  if (f.drcr) query.set("direction", f.drcr);
  if (f.from) query.set("from_date", f.from);
  if (f.to) query.set("to_date", f.to);

  const [ledgerData, authData, stlData] = await Promise.all([
    api(`${CMS}/accounts/${c.account.account_id}/ledger?${query}`).catch(() => ({ items: [], total: 0 })),
    api(`${CMS}/accounts/${c.account.account_id}/authorisations?limit=200`).catch(() => ({ items: [] })),
    api(`${CMS}/accounts/${c.account.account_id}/settlements?limit=200`).catch(() => ({ items: [] })),
  ]);
  const allAuths = authData.items || [];
  const allStls = stlData.items || [];
  state.authorisations = allAuths;
  state.settlements = allStls;

  const qLower = (f.q || "").toLowerCase();
  const filterMeta = (items, dateKey) => items.filter((x) => {
    if (qLower && !`${x.merchant_name || ""} ${x.channel || ""} ${x.authorisation_status || x.settlement_type || ""} ${x.number || ""}`.toLowerCase().includes(qLower)) return false;
    const d = (x[dateKey] || "").slice(0, 10);
    if (f.from && d && d < f.from) return false;
    if (f.to && d && d > f.to) return false;
    return true;
  });
  const filteredAuths = filterMeta(allAuths, "authorised_at");
  const filteredStls = filterMeta(allStls, "settled_at");

  const postingsRows = ledgerData.items || [];
  const postingsTotal = Number(ledgerData.total ?? postingsRows.length);
  state.acctLedger = postingsRows;
  const stlByVoucher = new Map(allStls.map((s) => [s.voucher_id, s]));
  const cols = txCols();
  const on = (k) => cols.includes(k);
  const chips = [["q", "Search"], ["billed", "Bill status"], ["drcr", "Dr/Cr"], ["from", "From"], ["to", "To"]]
    .filter(([k]) => f[k]).map(([k, l]) => `<span class="chip">${l}: ${esc(k === "drcr" ? (f[k] === "D" ? "Debit" : "Credit") : f[k])}<button aria-label="Remove ${l} filter" data-tx-clear="${k}">×</button></span>`).join("");

  const pagerHtml = (totalCount) => {
    const totalPages = Math.max(1, Math.ceil(totalCount / TX_PAGE_SIZE));
    const safePage = Math.min(page, totalPages);
    const startIdx = totalCount ? (safePage - 1) * TX_PAGE_SIZE + 1 : 0;
    const endIdx = Math.min(safePage * TX_PAGE_SIZE, totalCount);
    return `<div class="pager-bar">
      <span class="muted">Showing <strong>${startIdx}–${endIdx}</strong> of <strong>${totalCount}</strong> · Page ${safePage} of ${totalPages}</span>
      <div class="btn-row">
        <button class="btn btn-secondary btn-sm" type="button" data-tx-page="${safePage - 1}" ${safePage <= 1 ? "disabled" : ""}>← Prev</button>
        <button class="btn btn-secondary btn-sm" type="button" data-tx-page="${safePage + 1}" ${safePage >= totalPages ? "disabled" : ""}>Next →</button>
      </div>
    </div>`;
  };

  let tableBodyHtml = "";
  let activeTotal = postingsTotal;
  if (sub === "postings") {
    tableBodyHtml = `
      <div class="table-wrap table-scroll"><table class="data">
        <thead><tr>
          ${on("txid") ? "<th>Transaction ID</th>" : ""}
          ${on("code") ? "<th>Code</th>" : ""}
          ${on("type") ? "<th>Type</th>" : ""}
          ${on("subtype") ? "<th>Sub-Type</th>" : ""}
          ${on("drcr") ? "<th>Dr / Cr</th>" : ""}
          ${on("txcurr") ? "<th>Txn Currency</th>" : ""}
          ${on("amount") ? `<th class="num">Txn Amount</th>` : ""}
          ${on("billcurr") ? "<th>Billing Currency</th>" : ""}
          ${on("billing") ? `<th class="num">Billing Amount</th>` : ""}
          ${on("due") ? `<th class="num">Amount Due</th>` : ""}
          ${on("book") ? "<th>Book Date</th>" : ""}
          ${on("value") ? "<th>Value Date</th>" : ""}
          ${on("billed") ? "<th>Bill Status</th>" : ""}
          ${on("billid") ? "<th>Bill ID</th>" : ""}
          ${on("merchant") ? "<th>Merchant / Narrative</th>" : ""}
          ${on("actions") ? `<th class="num">Actions</th>` : ""}
        </tr></thead>
        <tbody>${postingsRows.map((e) => {
          const stl = stlByVoucher.get(e.voucher_id);
          const displayDue = e.direction === "C" ? 0 : Math.max(0, e.due_amount_paise || 0);
          const narr = e.merchant_name || e.narrative || "—";
          const acts = [txActionButtons(e, stl)];
          return `<tr class="row-link" tabindex="0" data-drill-kind="transaction" data-drill-id="${esc(e.entry_id)}">
            ${on("txid") ? `<td class="mono strong">${e.number ? `#${esc(String(e.number))}` : "—"}</td>` : ""}
            ${on("code") ? `<td class="mono strong">${esc(e.numeric_code || "—")}</td>` : ""}
            ${on("type") ? `<td class="strong">${esc(e.numeric_code_label || humanize(e.transaction_type))}</td>` : ""}
            ${on("subtype") ? `<td>${esc(txSubType(e, stl))}</td>` : ""}
            ${on("drcr") ? `<td><span class="drcr ${esc(e.direction)}">${e.direction === "D" ? "Dr" : "Cr"}</span></td>` : ""}
            ${on("txcurr") ? `<td class="mono">${esc(e.transaction_currency || "INR")}</td>` : ""}
            ${on("amount") ? `<td class="num">${money(e.transaction_amount_paise)}</td>` : ""}
            ${on("billcurr") ? `<td class="mono">${esc(e.billing_currency || "INR")}</td>` : ""}
            ${on("billing") ? `<td class="num">${money(e.billing_amount_paise)}</td>` : ""}
            ${on("due") ? `<td class="num strong">${money(displayDue)}</td>` : ""}
            ${on("book") ? `<td class="muted">${shortDate(e.posted_at)}</td>` : ""}
            ${on("value") ? `<td>${shortDate(e.value_date)}</td>` : ""}
            ${on("billed") ? `<td>${e.is_billed ? badge("BILLED", "ok") : badge("UNBILLED", "warn")}</td>` : ""}
            ${on("billid") ? `<td class="mono">${e.is_billed && e.bill_id ? `<a href="#" class="entity-link" data-stop="1" data-drill-kind="bill" data-drill-id="${esc(e.bill_id)}">#${esc(String(e.bill_number || "—"))}</a>` : "—"}</td>` : ""}
            ${on("merchant") ? `<td class="col-narrative" title="${esc(narr)}">${esc(narr)}</td>` : ""}
            ${on("actions") ? `<td><div class="row-actions" data-stop="1">${acts.join("")}</div></td>` : ""}</tr>`;
        }).join("") || `<tr><td colspan="${cols.length}">${emptyCta({ icon: "list", title: "No postings match", text: "Clear filters or include system books to see every leg.", cta: chips ? `<button class="btn btn-secondary btn-sm" data-tx-clear="*">Clear filters</button>` : "" })}</td></tr>`}</tbody>
      </table></div>`;
  } else if (sub === "authorisations") {
    activeTotal = filteredAuths.length;
    const pageItems = filteredAuths.slice(offset, offset + TX_PAGE_SIZE);
    tableBodyHtml = `
      <div class="table-wrap table-scroll"><table class="data">
        <thead><tr>
          <th>Auth ID</th><th>Code</th><th>Channel</th><th>Merchant</th>
          <th>Currency</th><th class="num">Amount</th><th>Authorised At</th><th>Status</th>
        </tr></thead>
        <tbody>${pageItems.map((a) => `
          <tr class="row-link" data-drill-kind="authorisation" data-drill-id="${esc(a.authorisation_id)}">
            <td class="mono strong">${a.number ? `#${esc(String(a.number))}` : "—"}</td>
            <td class="mono">${esc(a.numeric_code || "—")}</td>
            <td>${esc(a.channel || "—")}</td>
            <td class="col-narrative" title="${esc(a.merchant_name || "—")}">${esc(a.merchant_name || "—")}</td>
            <td class="mono">${esc(a.currency || "INR")}</td>
            <td class="num strong">${money(a.amount_paise)}</td>
            <td class="muted">${shortDateTime(a.authorised_at)}</td>
            <td>${badge(a.authorisation_status)}</td>
          </tr>`).join("") || `<tr><td colspan="8" class="muted">No authorisations match.</td></tr>`}</tbody>
      </table></div>`;
  } else {
    activeTotal = filteredStls.length;
    const pageItems = filteredStls.slice(offset, offset + TX_PAGE_SIZE);
    tableBodyHtml = `
      <div class="table-wrap table-scroll"><table class="data">
        <thead><tr>
          <th>Settlement ID</th><th>Code</th><th>Type</th><th>Channel</th><th>Merchant</th>
          <th>Currency</th><th class="num">Settled Amount</th><th>Settled At</th><th>Status</th>
        </tr></thead>
        <tbody>${pageItems.map((s) => `
          <tr class="row-link" data-drill-kind="settlement" data-drill-id="${esc(s.settlement_id)}">
            <td class="mono strong">${s.number ? `#${esc(String(s.number))}` : "—"}</td>
            <td class="mono">${esc(s.numeric_code || "—")}</td>
            <td>${esc(humanize(s.settlement_type || "SETTLEMENT"))}</td>
            <td>${esc(s.channel || "—")}</td>
            <td class="col-narrative" title="${esc(s.merchant_name || "—")}">${esc(s.merchant_name || "—")}</td>
            <td class="mono">${esc(s.currency || "INR")}</td>
            <td class="num strong">${money(s.amount_paise)}</td>
            <td class="muted">${shortDateTime(s.settled_at)}</td>
            <td>${badge(s.settlement_status || "SETTLED", "ok")}</td>
          </tr>`).join("") || `<tr><td colspan="9" class="muted">No settlements match.</td></tr>`}</tbody>
      </table></div>`;
  }

  panel.innerHTML = `
    <div class="ops-bar" style="margin-bottom:12px">
      <div class="tabs" role="tablist" style="margin:0;border:0;padding:0">
        <button class="tab ${sub === "postings" ? "is-active" : ""}" role="tab" aria-selected="${sub === "postings"}" data-tx-subtab="postings">Postings (${postingsTotal})</button>
        <button class="tab ${sub === "authorisations" ? "is-active" : ""}" role="tab" aria-selected="${sub === "authorisations"}" data-tx-subtab="authorisations">Authorisations (${filteredAuths.length})</button>
        <button class="tab ${sub === "settlements" ? "is-active" : ""}" role="tab" aria-selected="${sub === "settlements"}" data-tx-subtab="settlements">Settlements (${filteredStls.length})</button>
      </div>
    </div>
    <div class="card">
      <form data-form="x-txn-filter" class="toolbar">
        <input class="grow" name="q" value="${esc(f.q || "")}" placeholder="Search merchant, narrative, code…" aria-label="Search transactions" />
        <select name="billed" aria-label="Bill status"><option value="">Billed &amp; unbilled</option><option value="billed" ${f.billed === "billed" ? "selected" : ""}>Billed</option><option value="unbilled" ${f.billed === "unbilled" ? "selected" : ""}>Unbilled</option></select>
        <select name="drcr" aria-label="Debit or credit"><option value="">Dr &amp; Cr</option><option value="D" ${f.drcr === "D" ? "selected" : ""}>Debits</option><option value="C" ${f.drcr === "C" ? "selected" : ""}>Credits</option></select>
        <input type="date" name="from" value="${esc(f.from || "")}" aria-label="From value date" />
        <input type="date" name="to" value="${esc(f.to || "")}" aria-label="To value date" />
        <button class="btn btn-sm" type="submit">Apply</button>
        <label class="rbac-feat" style="font-size:12px"><input type="checkbox" id="tx-system" ${state.showSystemBooks ? "checked" : ""}/> System books</label>
        <div style="position:relative"><button class="btn btn-secondary btn-sm" type="button" data-colpick-toggle="1" aria-expanded="false">Columns</button>
          <div class="colpick" id="tx-colpick" hidden>${TX_COLUMNS.map(([k, l]) => `<label><input type="checkbox" data-txcol="${k}" ${on(k) ? "checked" : ""}/> ${l}</label>`).join("")}</div></div>
        <button class="btn btn-secondary btn-sm" type="button" data-tx-export="1">Export CSV</button>
      </form>
      ${chips ? `<div class="chips" style="margin-bottom:8px">${chips}<button class="btn btn-quiet btn-sm" data-tx-clear="*">Clear all</button></div>` : ""}
      ${tableBodyHtml}
      ${pagerHtml(activeTotal)}
    </div>`;
};

document.addEventListener("click", async (e) => {
  const clr = e.target.closest("[data-tx-clear]");
  if (clr) { if (clr.dataset.txClear === "*") state.txFilters = {}; else delete state.txFilters[clr.dataset.txClear]; state.txPage = 1; renderAccountPanel(); return; }
  const pg = e.target.closest("[data-tx-page]");
  if (pg && !pg.disabled) { state.txPage = Math.max(1, Number(pg.dataset.txPage || 1)); renderAccountPanel(); return; }
  const sub = e.target.closest("[data-tx-subtab]");
  if (sub) { state.txPage = 1; }
  const cp = e.target.closest("[data-colpick-toggle]");
  if (cp) { const m = $("#tx-colpick"); m.hidden = !m.hidden; cp.setAttribute("aria-expanded", String(!m.hidden)); return; }
  if (!e.target.closest("#tx-colpick")) { const m = $("#tx-colpick"); if (m && !m.hidden && !e.target.closest("[data-colpick-toggle]")) m.hidden = true; }
  if (e.target.closest("[data-tx-export]")) {
    const c = state.context;
    downloadCsv(`postings-${c?.account?.number || "account"}.csv`,
      ["number", "code", "type", "direction", "amount_inr", "due_inr", "value_date", "posted_at", "billed", "merchant_or_narrative", "ledger_code"],
      (state.acctLedger || []).map((x) => [x.number, x.numeric_code, x.numeric_code_label || x.transaction_type, x.direction,
        (x.transaction_amount_paise / 100).toFixed(2), (x.due_amount_paise / 100).toFixed(2), x.value_date, x.posted_at, x.is_billed ? "Y" : "N", x.merchant_name || x.narrative || "", x.ledger_code]));
    return;
  }
  const act = e.target.closest("[data-tx-act]");
  if (act) {
    e.stopPropagation();
    const k = act.dataset.txAct;
    if (k === "dispute") openA360ActionModal("chargeback", { entryId: act.dataset.entry });
    if (k === "emi") openA360ActionModal("emi-convert", { entryId: act.dataset.entry });
    if (k === "refund") {
      showHtmlModal("Refund a purchase", `<form data-form="x-tx-refund" class="form-grid">
        <input type="hidden" name="settlement_id" value="${esc(act.dataset.stl)}" />
        <p class="hint full">Merchant refund posts back against the purchase; any excess becomes surplus. Points earned are reversed pro rata.</p>
        <div class="field"><label for="rf-a">Amount (INR)</label><input id="rf-a" name="amount" type="number" step="0.01" min="1" max="${(Number(act.dataset.max) / 100).toFixed(2)}" value="${(Number(act.dataset.max) / 100).toFixed(2)}" required /></div>
        <div class="field"><label for="rf-r">Reason</label><input id="rf-r" name="reason" required value="Merchant refund" /></div>
        <div class="full"><button class="btn" type="submit">Post refund</button></div></form>`);
    }
  }
}, true);

document.addEventListener("change", (e) => {
  if (e.target.matches("[data-txcol]")) {
    const cols = Array.from(document.querySelectorAll("[data-txcol]")).filter((x) => x.checked).map((x) => x.dataset.txcol);
    try { localStorage.setItem("unhold.txcols.v3", JSON.stringify(cols)); } catch { /* ignore */ }
    renderAccountPanel().then(() => { const m = $("#tx-colpick"); if (m) m.hidden = false; });
  }
  if (e.target.id === "tx-system") { state.showSystemBooks = e.target.checked; state.txPage = 1; renderAccountPanel(); }
});

/* ---------------- Account 360 landing: one click to open ---------------- */

const _toggleExpandCustomer = toggleExpandCustomer;
toggleExpandCustomer = async function toggleExpandCustomerWB(customerId) {
  const entry = _dedupCustomers(state.directory || []).find((c) => c.customer_id === customerId);
  if (entry && (entry.all_accounts || []).length === 1) {
    const id = entry.all_accounts[0].account_id;
    history.pushState(null, "", `#/support/${id}`);
    $("#support-body").innerHTML = skeleton("table", 8);
    return selectAccount(id);
  }
  return _toggleExpandCustomer(customerId);
};
document.addEventListener("click", (e) => {
  const pick = e.target.closest("[data-pick-account]");
  if (pick) history.pushState(null, "", `#/support/${pick.dataset.pickAccount}`);
}, true);

/* ---------------- Service requests ---------------- */

const SR_QUICK = [["open", "All open"], ["closed", "Closed"], ["mine", "Mine"], ["unassigned", "Unassigned"], ["breached", "SLA breached"], ["at_risk", "At risk"], ["escalated", "Escalated"], ["all", "Everything"]];

loadRequests = async function loadRequestsWB() {
  if (state._openingRequest) return;
  const body = $("#requests-body");
  if (body && !state.requests?.length) body.innerHTML = skeleton("kpis") + skeleton("table", 8);
  try {
    const [queue, summary, teams] = await Promise.all([
      api(`${CRM}/service-requests?limit=500`),
      api(`${CRM}/service-requests/summary`),
      state.teams ? Promise.resolve({ items: state.teams }) : api(`${CMS}/teams`).catch(() => ({ items: [] })),
    ]);
    state.requests = queue.items || [];
    state.requestSummary = summary;
    state.teams = teams.items || [];
    state.teamNames = Object.fromEntries(state.teams.map((t) => [t.team_id, t.team_code]));
    if (!state.selectedRequestId) renderRequests(summary);
  } catch (e) { if (body && !state.selectedRequestId) body.innerHTML = errorCard(e, "requests"); }
};

function srMatchesQuick(r, quick) {
  const open = !["RESOLVED", "REJECTED", "CANCELLED"].includes(r.status);
  switch (quick) {
    case "closed": return !open;
    case "mine": return open && r.assigned_to === currentActor();
    case "unassigned": return open && !r.assigned_to;
    case "breached": return open && r.sla_state === "BREACHED";
    case "at_risk": return open && r.sla_state === "AT_RISK";
    case "escalated": return open && (r.escalation_level || 0) > 0;
    case "all": return true;
    default: return open;
  }
}

renderRequestRows = function renderRequestRowsWB() {
  const tbody = $("#sr-tbody");
  if (!tbody) return;
  const q = (state.srSearch || "").trim().toLowerCase();
  const quick = state.srQuick || "open";
  const catF = state.srCategoryFilter || "ALL";
  const teamF = state.srTeamFilter || "ALL";
  const rows = (state.requests || []).filter((r) => {
    if (!srMatchesQuick(r, quick)) return false;
    if (catF !== "ALL" && r.category !== catF) return false;
    if (teamF !== "ALL" && r.assigned_team_id !== teamF) return false;
    if (q) {
      const hay = [r.number, r.service_request_id, r.account_number, r.type, shortRequestType(r.type), r.category, r.status, r.subject, r.description, r.created_by, r.assigned_to, r.resolution].join(" ").toLowerCase();
      if (!q.split(/\s+/).every((t) => hay.includes(t))) return false;
    }
    return true;
  }).sort((a, b) => {
    if (quick === "closed" || quick === "all") {
      return new Date(b.created_at || 0).getTime() - new Date(a.created_at || 0).getTime();
    }
    return (a.sla_remaining_minutes ?? 1e9) - (b.sla_remaining_minutes ?? 1e9);
  });
  $("#sr-count").textContent = `${rows.length} of ${(state.requests || []).length}`;
  const me = currentActor();
  tbody.innerHTML = rows.map((r) => `
    <tr class="row-link ${r.sla_state === "BREACHED" ? "row-overdue" : r.sla_state === "AT_RISK" ? "row-risk" : r.assigned_to === me ? "row-mine" : ""}" tabindex="0" data-request="${esc(r.service_request_id)}">
      <td class="mono strong"><a href="#" class="entity-link" data-open-sr="${esc(r.service_request_id)}">${r.number ? `SR-${esc(r.number)}` : esc(r.service_request_id)}</a></td>
      <td class="mono">${r.account_id ? `<a href="#/support/${esc(r.account_id)}" class="entity-link" data-open-acct="${esc(r.account_id)}">${r.account_number ? `#${esc(r.account_number)}` : esc(r.account_id.slice(0, 12) + "…")}</a>` : "—"}</td>
      <td><div class="strong">${esc(shortRequestType(r.type))}</div><div class="muted" style="font-size:11px">${esc(humanize(r.category))} · ${esc(r.workflow_type || "—")}</div></td>
      <td>${esc(humanize(state.teamNames?.[r.assigned_team_id] || "—"))}<div class="muted" style="font-size:11px">${r.assigned_to ? esc(r.assigned_to) : "Unassigned"}</div></td>
      <td>${badge(r.status)}</td>
      <td>${badge(r.priority, r.priority === "URGENT" ? "bad" : r.priority === "HIGH" ? "warn" : "plain")}${r.escalation_level ? ` <span class="badge bad" title="Escalated ${r.escalation_level}×">▲${r.escalation_level}</span>` : ""}</td>
      <td>${["RESOLVED", "REJECTED", "CANCELLED"].includes(r.status) ? `<span class="muted">${esc(humanize(r.sla_state || "—"))}</span>` : slaCell(r)}</td>
      <td class="muted">${esc(ageWords(r.created_at))}</td></tr>`).join("")
    || `<tr><td colspan="8">${emptyCta({ icon: "inbox", title: quick === "mine" ? "Nothing assigned to you" : "No requests match", text: quick === "mine" ? "Pick one up from the unassigned queue." : "Try another filter or search.", cta: quick === "mine" ? `<button class="btn btn-sm" data-sr-quick="unassigned">Show unassigned</button>` : "" })}</td></tr>`;
};

renderRequests = function renderRequestsWB(summary) {
  const all = state.requests || [];
  const cnt = (k) => all.filter((r) => srMatchesQuick(r, k)).length;
  const quick = state.srQuick || "open";
  $("#requests-body").innerHTML = `
    <div class="kpis">
      <button class="kpi" data-sr-quick="open"><span class="l">Open</span><span class="v">${summary.open ?? cnt("open")}</span><span class="n">${summary.by_status?.PENDING_APPROVAL || 0} waiting on approval</span></button>
      <button class="kpi ok" data-sr-quick="closed"><span class="l">Closed</span><span class="v">${cnt("closed")}</span><span class="n">${summary.by_category?.QUERY || 0} queries auto-resolved</span></button>
      <button class="kpi" data-sr-quick="mine"><span class="l">Assigned to me</span><span class="v">${summary.assigned_to_me ?? cnt("mine")}</span><span class="n">${currentActor()}</span></button>
      <button class="kpi ${summary.sla_breached ? "bad" : "ok"}" data-sr-quick="breached"><span class="l">SLA breached</span><span class="v">${summary.sla_breached}</span><span class="n">${summary.sla_at_risk || 0} at risk</span></button>
      <button class="kpi ${summary.unassigned ? "warn" : ""}" data-sr-quick="unassigned"><span class="l">Unassigned</span><span class="v">${summary.unassigned ?? cnt("unassigned")}</span><span class="n">Needs an owner</span></button>
    </div>
    <div class="card" style="padding:0">
      <div class="toolbar" style="padding:12px 14px 0">
        <div class="tabs" role="tablist" style="margin:0;border:0;padding:0">${SR_QUICK.map(([k, l]) => `<button class="tab ${quick === k ? "is-active" : ""}" role="tab" aria-selected="${quick === k}" data-sr-quick="${k}">${l} <span class="muted">${cnt(k)}</span></button>`).join("")}</div>
      </div>
      <div class="toolbar" style="padding:8px 14px 0">
        <input id="sr-search" class="grow" type="search" value="${esc(state.srSearch || "")}" placeholder="Search #, account, type, owner, remarks…" aria-label="Search requests" autocomplete="off" />
        <select id="sr-filter-cat" aria-label="Category"><option value="ALL">All categories</option>${["QUERY", "REQUEST", "COMPLAINT"].map((c) => `<option value="${c}" ${state.srCategoryFilter === c ? "selected" : ""}>${humanize(c)}</option>`).join("")}</select>
        <select id="sr-filter-team" aria-label="Team"><option value="ALL">All teams</option>${(state.teams || []).map((t) => `<option value="${esc(t.team_id)}" ${state.srTeamFilter === t.team_id ? "selected" : ""}>${esc(t.team_name || humanize(t.team_code))}</option>`).join("")}</select>
        ${canFeature("requests", "raise_request") ? `<button class="btn btn-sm" type="button" data-action="new-request">+ Raise request</button>` : ""}
      </div>
      <div class="table-wrap" style="margin-top:8px"><table class="data">
        <thead><tr><th>Request</th><th>Account</th><th>Type</th><th>Team / owner</th><th>Status</th><th>Priority</th><th>SLA</th><th>Age</th></tr></thead>
        <tbody id="sr-tbody"></tbody></table></div>
      <div class="muted mono" id="sr-count" style="padding:8px 14px;font-size:11.5px"></div>
    </div>`;
  renderRequestRows();
};

document.addEventListener("click", (e) => {
  const q = e.target.closest("[data-sr-quick]");
  if (q) { state.srQuick = q.dataset.srQuick; if (state.view === "requests") renderRequests(state.requestSummary); }
});
document.addEventListener("change", (e) => {
  if (e.target.id === "sr-filter-team") { state.srTeamFilter = e.target.value; renderRequestRows(); }
});

const _openRequest = openRequest;
openRequest = async function openRequestWB(requestId) {
  await _openRequest(requestId);
  const data = await api(`${CRM}/service-requests/${requestId}`).catch(() => null);
  if (!data) return;
  const r = data.request;
  const terminal = ["RESOLVED", "REJECTED", "CANCELLED"].includes(r.status);
  const bar = $("#requests-body .ops-bar");
  if (!bar) return;
  const users = Array.from($("#operator-select").options).map((o) => o.value);
  const canAssign = canFeature("requests", "assign_request");
  const canEsc = canFeature("requests", "escalate_request");
  const card = document.createElement("div");
  card.className = "card";
  card.style.marginBottom = "16px";
  card.innerHTML = `
    <div class="card-head"><div><h2>Ownership &amp; SLA</h2>
      <p class="hint">${terminal ? `Closed ${shortDateTime(r.resolved_at)} by ${esc(r.resolved_by || "—")}` : "Who owns this request and how long they have left."}</p></div>
      <div style="text-align:right">${slaCell(r)}<div class="muted" style="font-size:11.5px">Due ${shortDateTime(r.sla_due_at)}${r.escalation_level ? ` · escalated ${r.escalation_level}×` : ""}</div></div></div>
    ${terminal ? "" : `<div class="form-grid">
      ${canAssign ? `<form data-form="x-sr-assign" class="form-grid full" style="grid-template-columns:1fr 1fr auto;align-items:end" data-request-id="${esc(r.service_request_id)}">
        <div class="field"><label for="sra-t">Team</label><select id="sra-t" name="team_id"><option value="">—</option>${(state.teams || []).map((t) => `<option value="${esc(t.team_id)}" ${t.team_id === r.assigned_team_id ? "selected" : ""}>${esc(t.team_name || t.team_code)}</option>`).join("")}</select></div>
        <div class="field"><label for="sra-u">Owner</label><select id="sra-u" name="assigned_to"><option value="">Unassigned</option>${users.map((u) => `<option ${u === r.assigned_to ? "selected" : ""}>${esc(u)}</option>`).join("")}</select></div>
        <div class="btn-row"><button class="btn btn-sm" type="submit">Save</button>
          ${r.assigned_to !== currentActor() ? `<button class="btn btn-secondary btn-sm" type="button" data-sr-take="${esc(r.service_request_id)}">Assign to me</button>` : ""}</div>
      </form>` : ""}
      ${canEsc ? `<form data-form="x-sr-escalate" class="form-grid full" style="grid-template-columns:1fr auto;align-items:end" data-request-id="${esc(r.service_request_id)}">
        <div class="field"><label for="sre-r">Escalation reason</label><input id="sre-r" name="reason" required placeholder="Customer chasing; SLA at risk" /></div>
        <button class="btn btn-danger btn-sm" type="submit">Escalate</button></form>` : ""}
    </div>`}`;
  bar.insertAdjacentElement("afterend", card);
};

document.addEventListener("click", async (e) => {
  const take = e.target.closest("[data-sr-take]");
  if (!take) return;
  try {
    await api(`${CRM}/service-requests/${take.dataset.srTake}/assign`, { method: "POST", body: { assigned_to: currentActor() } });
    toast("Assigned to you.", "ok");
    await loadRequests(); openRequest(take.dataset.srTake);
  } catch (err) { toast(`${err.code}: ${err.message}`, "error"); }
});

/* ---------------- Approvals & back office ---------------- */

renderOpsPendingRows = function renderOpsPendingRowsWB() {
  const tbody = $("#ops-sr-tbody");
  if (!tbody) return;
  const me = currentActor();
  const scope = state.opsScope || "all";
  const age = Number(state.opsAge || 0);
  const q = (state.opsSearch || "").trim().toLowerCase();
  const all = state.opsPending || [];
  const rows = all.filter((r) => {
    if (scope === "mine" && r.created_by === me) return false;
    if (scope === "raised" && r.created_by !== me) return false;
    if (state.opsTypeFilter && state.opsTypeFilter !== "ALL" && r.type !== state.opsTypeFilter) return false;
    if (age && (Date.now() - new Date(r.created_at).getTime()) / 36e5 < age) return false;
    if (q && ![r.number, r.account_number, r.type, shortRequestType(r.type), r.created_by, JSON.stringify(r.parameters || {})].join(" ").toLowerCase().includes(q)) return false;
    return true;
  });
  state.opsVisible = rows;
  state.opsSelected = new Set([...(state.opsSelected || [])].filter((id) => rows.some((r) => r.service_request_id === id)));
  $("#ops-sr-count").textContent = `${rows.length} of ${all.length} waiting`;
  const canApprove = canFeature("operations", "approve_nstp");
  const canBulk = canFeature("operations", "bulk_approve");
  tbody.innerHTML = rows.map((r) => {
    const own = r.created_by === me;
    return `<tr class="row-link ${r.sla_state === "BREACHED" ? "row-overdue" : r.sla_state === "AT_RISK" ? "row-risk" : ""}" tabindex="0" data-ops-sr-open="${esc(r.service_request_id)}">
      <td data-stop="1">${canBulk && !own ? `<input type="checkbox" aria-label="Select request ${esc(r.number)}" data-ops-sel="${esc(r.service_request_id)}" ${state.opsSelected.has(r.service_request_id) ? "checked" : ""}/>` : ""}</td>
      <td class="mono strong"><a href="#" class="entity-link" data-open-sr="${esc(r.service_request_id)}">${r.number ? `SR-${esc(r.number)}` : esc(r.service_request_id)}</a></td>
      <td class="mono">${r.account_id ? `<a href="#/support/${esc(r.account_id)}" class="entity-link" data-open-acct="${esc(r.account_id)}">${r.account_number ? `#${esc(r.account_number)}` : esc(r.account_id.slice(0, 12) + "…")}</a>` : "—"}</td>
      <td><div class="strong">${esc(shortRequestType(r.type))}</div><div class="muted" style="font-size:11px">${esc(r.subject || "")}</div></td>
      <td>${esc(r.created_by)}${own ? ` <span class="badge plain" title="Maker cannot approve their own request">you</span>` : ""}</td>
      <td class="muted">${esc(ageWords(r.created_at))}</td>
      <td>${slaCell(r)}</td>
      <td data-stop="1">${canApprove && !own ? `<div class="btn-row">
        <button class="btn btn-sm" data-ops-approve="${esc(r.service_request_id)}">Review &amp; approve</button>
        <button class="btn btn-secondary btn-sm" data-ops-reject="${esc(r.service_request_id)}">Reject</button></div>`
        : `<span class="muted" style="font-size:12px">${own ? "Needs another checker" : "Read only"}</span>`}</td></tr>`;
  }).join("") || `<tr><td colspan="8">${emptyCta({ icon: "check", title: scope === "mine" ? "Nothing waiting on you" : "No requests waiting", text: "NSTP requests raised by other operators land here for a second pair of eyes." })}</td></tr>`;
  paintBulkBar();
};

function paintBulkBar() {
  const host = $("#ops-bulkbar");
  if (!host) return;
  const n = state.opsSelected?.size || 0;
  host.hidden = !n;
  host.innerHTML = `<strong>${n} selected</strong><span class="grow"></span>
    <button class="btn btn-sm" data-ops-bulk="RESOLVED">Approve ${n}</button>
    <button class="btn btn-secondary btn-sm" data-ops-bulk="REJECTED">Reject ${n}</button>
    <button class="btn btn-quiet btn-sm" data-ops-bulk="clear">Clear</button>`;
}

const _renderOperations = renderOperations;
renderOperations = async function renderOperationsWB() {
  if (state.view !== "operations") return; // avoid background reloads when an account opens
  const host = $("#ops-body");
  if (host && !state.opsPending) host.innerHTML = skeleton("kpis") + skeleton("table", 6);
  await _renderOperations();
  const table = $("#ops-sr-tbody")?.closest("table");
  if (!table) return;
  const canBulk = canFeature("operations", "bulk_approve");
  table.querySelector("thead").innerHTML = `<tr><th style="width:28px">${canBulk ? `<input type="checkbox" aria-label="Select all" data-ops-selall="1"/>` : ""}</th>
    <th>Request</th><th>Account</th><th>Type</th><th>Raised by</th><th>Waiting</th><th>SLA</th><th>Decision</th></tr>`;
  const bar = $("#ops-sr-search")?.closest(".filter-bar");
  if (bar) {
    bar.querySelector("#ops-filter-cat")?.remove();
    bar.querySelector("#ops-filter-actor")?.remove();
    bar.insertAdjacentHTML("afterbegin", `<div class="tabs" style="margin:0;border:0;padding:0">${[["all", "All waiting"], ["mine", "Waiting on me"], ["raised", "Raised by me"]].map(([k, l]) =>
      `<button class="tab ${(state.opsScope || "all") === k ? "is-active" : ""}" data-ops-scope="${k}">${l}</button>`).join("")}</div>`);
    bar.insertAdjacentHTML("beforeend", `<select id="ops-age" class="filter-select" aria-label="Waiting for">${[[0, "Any age"], [4, "Waiting 4h+"], [24, "Waiting 24h+"], [48, "Waiting 48h+"]].map(([v, l]) => `<option value="${v}" ${Number(state.opsAge || 0) === v ? "selected" : ""}>${l}</option>`).join("")}</select>`);
    bar.insertAdjacentHTML("afterend", `<div class="bulkbar" id="ops-bulkbar" hidden></div>`);
  }
  // chargebacks now live in the Disputes module
  const cbCard = Array.from(document.querySelectorAll("#ops-body .card")).find((c) => /Open Chargebacks/.test(c.querySelector("h2")?.textContent || ""));
  if (cbCard) {
    cbCard.innerHTML = `<div class="card-head"><div><h2>Chargebacks</h2><p class="hint">Work disputes in the Disputes module.</p></div>
      <button class="btn btn-secondary btn-sm" data-go="disputes">Open Disputes</button></div>`;
  }
  renderOpsPendingRows();
  renderVkycAuditCard();
};

async function renderVkycAuditCard() {
  const host = $("#ops-body");
  if (!host) return;
  let card = $("#ops-vkyc-card");
  if (!card) {
    card = document.createElement("div");
    card.id = "ops-vkyc-card";
    card.className = "card";
    card.style.marginTop = "16px";
    host.appendChild(card);
  }
  try {
    const res = await api(`${CMS}/vkyc/sessions?limit=30`);
    const items = res.items || [];
    card.innerHTML = `
      <div class="card-head">
        <div>
          <h2>Video KYC (RBI V-CIP) — Concurrent Audit Queue</h2>
          <p class="hint">Per RBI Master Direction, every Video KYC session requires concurrent audit review of the live selfie, captured OVD, India geo-tag, and biometric face match.</p>
        </div>
        <span class="badge brand">${items.length} session${items.length === 1 ? "" : "s"}</span>
      </div>
      <div class="table-wrap"><table class="data">
        <thead><tr><th>Started</th><th>Customer</th><th>OVD</th><th>Liveness</th><th>Face Match</th><th>India GPS</th><th>Status</th><th></th></tr></thead>
        <tbody>${items.map((r) => {
          const fm = r.face_match || {};
          const fmTone = fm.verdict === "MATCH" ? "ok" : (fm.verdict === "BORDERLINE" ? "warn" : (fm.verdict ? "bad" : "plain"));
          const stTone = r.status === "APPROVED" ? "ok" : (r.status === "REJECTED" ? "bad" : (r.status === "PENDING_AUDIT" ? "warn" : "info"));
          return `<tr class="row-link" data-vkyc-inspect="${esc(r.vkyc_id)}">
            <td style="white-space:nowrap">${shortDateTime(r.created_at)}</td>
            <td><strong>${esc(r.customer_name)}</strong><div class="mono muted" style="font-size:11.5px">${esc(r.mobile_number || "")}</div></td>
            <td>${esc(r.ovd_label || r.ovd_type)}</td>
            <td>${r.liveness?.passed ? badge(`Live · ${r.liveness?.result?.liveness_score ?? 90}%`, "ok") : badge("Pending", "plain")}</td>
            <td>${fm.verdict ? badge(`${fm.verdict} · ${fm.score ?? 0}%`, fmTone) : `<span class="muted">—</span>`}</td>
            <td>${r.geo?.in_india ? badge("India ✓", "ok") : badge("Flagged", "bad")}</td>
            <td>${badge(r.status, stTone)}</td>
            <td><button type="button" class="btn btn-secondary btn-sm" data-vkyc-inspect="${esc(r.vkyc_id)}">Inspect &amp; Audit</button></td>
          </tr>`;
        }).join("") || `<tr><td colspan="8" class="muted" style="text-align:center;padding:18px">No Video KYC sessions yet. Open <code>/app/</code> → Support → <strong>Complete Live Video KYC (RBI V-CIP)</strong> to run one.</td></tr>`}</tbody>
      </table></div>`;
  } catch (e) {
    card.innerHTML = `<div class="muted" style="font-size:12.5px">Video KYC audit queue unavailable: ${esc(e.message || "")}</div>`;
  }
}

async function openVkycAuditModal(vkycId) {
  try {
    const res = await api(`${CMS}/vkyc/sessions/${encodeURIComponent(vkycId)}`);
    const r = res.session;
    const ovd = r.ovd?.result || {};
    const fm = r.face_match || {};
    const lv = r.liveness?.result || {};
    const fmTone = fm.verdict === "MATCH" ? "ok" : (fm.verdict === "BORDERLINE" ? "warn" : "bad");
    showHtmlModal(`V-CIP Concurrent Audit · ${r.customer_name}`, `
      <div class="grid grid-2" style="margin-bottom:14px">
        <div class="card" style="padding:10px">
          <div class="stat-label" style="margin-bottom:6px">Live Customer Selfie</div>
          ${r.selfie_b64 ? `<img src="${r.selfie_b64}" alt="Live selfie" style="width:100%;max-height:200px;object-fit:cover;border-radius:8px" />` : `<div class="muted">Not captured</div>`}
          <div class="hint">Liveness: ${r.liveness?.passed ? "PASSED" : "FAILED"} (${lv.liveness_score ?? "—"}%) · Code: <code>${esc(r.liveness?.code || "")}</code></div>
        </div>
        <div class="card" style="padding:10px">
          <div class="stat-label" style="margin-bottom:6px">Captured OVD · ${esc(r.ovd_label)}</div>
          ${r.ovd_image_b64 ? `<img src="${r.ovd_image_b64}" alt="Captured OVD" style="width:100%;max-height:200px;object-fit:cover;border-radius:8px" />` : `<div class="muted">Not captured</div>`}
          <div class="hint">Extracted: <strong>${esc(ovd.extracted_name || "—")}</strong> · <span class="mono">${esc(ovd.extracted_document_number || "—")}</span></div>
        </div>
      </div>
      <div class="effect-box">
        <div class="list-row"><span class="k">Real-Time Face Match</span><span class="v">${badge(`${fm.verdict || "PENDING"} · ${fm.score ?? "—"}%`, fmTone)}</span></div>
        <div class="list-row"><span class="k">AI Biometric Notes</span><span class="v">${esc(fm.result?.feature_analysis || "—")}</span></div>
        <div class="list-row"><span class="k">OVD Authentic &amp; Type Match</span><span class="v">${ovd.document_matches_requested_type ? "Verified ✓" : "Needs Review"}</span></div>
        <div class="list-row"><span class="k">RBI Geo-Tag &amp; Consent</span><span class="v">${r.geo?.in_india ? "India Verified ✓" : "Flagged"} (${r.geo?.lat ?? "—"}, ${r.geo?.lng ?? "—"})</span></div>
        <div class="list-row"><span class="k">Current Status</span><span class="v">${badge(r.status)}</span></div>
      </div>
      ${r.status === "PENDING_AUDIT" || r.status === "LIVENESS_PASSED" ? `
        <div class="field" style="margin:12px 0">
          <label for="vkyc-audit-notes">Concurrent Audit Remarks (RBI Log)</label>
          <input id="vkyc-audit-notes" placeholder="e.g. Live face and PAN photograph match; India GPS &amp; consent verified." />
        </div>
        <div class="btn-row">
          <button type="button" class="btn" data-vkyc-decide="APPROVED" data-vkyc-id="${esc(r.vkyc_id)}">Approve V-CIP (Pass Audit)</button>
          <button type="button" class="btn btn-danger" data-vkyc-decide="REJECTED" data-vkyc-id="${esc(r.vkyc_id)}">Reject V-CIP</button>
        </div>` : `<p class="hint">Audited by <strong>${esc(r.audit?.audited_by || "—")}</strong>: ${esc(r.audit?.notes || r.audit?.decision || "")}</p>`}
    `);
  } catch (e) {
    toast(e.message || "Could not load V-CIP session.", "error");
  }
}

document.addEventListener("click", async (e) => {
  const insp = e.target.closest("[data-vkyc-inspect]");
  if (insp) { openVkycAuditModal(insp.dataset.vkycInspect); return; }
  const dec = e.target.closest("[data-vkyc-decide]");
  if (dec) {
    const id = dec.dataset.vkycId;
    const decision = dec.dataset.vkycDecide;
    const notes = $("#vkyc-audit-notes")?.value?.trim() || (decision === "APPROVED" ? "Concurrent audit passed." : "Rejected in concurrent audit.");
    try {
      await api(`${CMS}/vkyc/sessions/${encodeURIComponent(id)}/audit`, { method: "POST", body: { decision, notes } });
      toast(`Video KYC ${decision.toLowerCase()}.`, decision === "APPROVED" ? "ok" : "");
      closeModal();
      renderVkycAuditCard();
    } catch (err) {
      toast(err.message || "Audit decision failed.", "error");
    }
  }
});

document.addEventListener("click", async (e) => {
  const sc = e.target.closest("[data-ops-scope]");
  if (sc) { state.opsScope = sc.dataset.opsScope; document.querySelectorAll("[data-ops-scope]").forEach((b) => b.classList.toggle("is-active", b === sc)); renderOpsPendingRows(); return; }
  const sel = e.target.closest("[data-ops-sel]");
  if (sel) { state.opsSelected = state.opsSelected || new Set(); if (sel.checked) state.opsSelected.add(sel.dataset.opsSel); else state.opsSelected.delete(sel.dataset.opsSel); paintBulkBar(); return; }
  const all = e.target.closest("[data-ops-selall]");
  if (all) {
    const me = currentActor();
    state.opsSelected = new Set(all.checked ? (state.opsVisible || []).filter((r) => r.created_by !== me).map((r) => r.service_request_id) : []);
    renderOpsPendingRows();
    return;
  }
  const bulk = e.target.closest("[data-ops-bulk]");
  if (!bulk) return;
  if (bulk.dataset.opsBulk === "clear") { state.opsSelected = new Set(); renderOpsPendingRows(); return; }
  const ids = [...(state.opsSelected || [])];
  const approve = bulk.dataset.opsBulk === "RESOLVED";
  const previews = approve ? await Promise.all(ids.map((id) => api(`${CRM}/service-requests/${id}/preview`).catch(() => null))) : [];
  const detail = approve ? `<div class="effect-box">${previews.map((p, i) => `<div class="list-row"><span class="k">#${esc((state.opsPending.find((r) => r.service_request_id === ids[i]) || {}).number || "")}</span><span class="v">${esc(p?.summary || "—")}</span></div>`).join("")}
    ${previews.some((p) => p?.irreversible) ? `<div class="warnline" style="color:var(--red)">Some of these cannot be reversed.</div>` : ""}</div>` : "";
  const { confirmed, remarks } = await confirmDialog({
    title: approve ? `Approve ${ids.length} requests` : `Reject ${ids.length} requests`,
    message: approve ? "Each request is executed on its own; a failure does not stop the others." : "The makers will see your remarks.",
    detailHtml: detail, confirmLabel: approve ? `Approve ${ids.length}` : `Reject ${ids.length}`, danger: !approve,
    requireRemarks: true, defaultRemarks: approve ? "Bulk approved after review" : "Rejected in bulk review",
  });
  if (!confirmed) return;
  try {
    const out = await api(`${CRM}/service-requests/bulk-resolve`, { method: "POST", body: { service_request_ids: ids, status: bulk.dataset.opsBulk, resolution: remarks } });
    const failed = (out.results || []).filter((r) => !r.ok);
    toast(`${out.succeeded} done${out.failed ? `, ${out.failed} failed` : ""}.`, out.failed ? "error" : "ok");
    if (failed.length) showHtmlModal("Some requests failed", `<div class="effect-box">${failed.map((f) => `<div class="list-row"><span class="k mono">${esc(f.service_request_id)}</span><span class="v">${esc(f.error?.message || f.error || "")}</span></div>`).join("")}</div>`);
    state.opsSelected = new Set();
    renderOperations();
  } catch (err) { toast(`${err.code}: ${err.message}`, "error"); }
});
document.addEventListener("change", (e) => {
  if (e.target.id === "ops-age") { state.opsAge = e.target.value; renderOpsPendingRows(); }
});

/* ---------------- Policies: form view, versions, diff, maker-checker ---------------- */

function flatRules(obj, prefix = "") {
  const out = [];
  for (const [k, v] of Object.entries(obj || {})) {
    const key = prefix ? `${prefix}.${k}` : k;
    if (v && typeof v === "object" && !Array.isArray(v) && Object.values(v).every((x) => typeof x !== "object" || x === null)) {
      for (const [k2, v2] of Object.entries(v)) out.push([`${key}.${k2}`, v2]);
    } else out.push([key, v]);
  }
  return out;
}

function ruleInput(key, v) {
  const id = `pr-${key.replace(/[^a-z0-9]/gi, "-")}`;
  const label = `<label for="${id}">${esc(humanize(key.split(".").pop().replace(/_paise$|_bp$/, "")))}${/_paise$/.test(key) ? " (paise)" : /_bp$/.test(key) ? " (basis points)" : ""}</label>`;
  const hint = `<div class="muted" style="font-size:11px">${esc(describePolicyParam(key.split(".").pop()))} <span class="mono">${esc(key)}</span></div>`;
  if (typeof v === "boolean") return `<div class="field"><label class="rbac-feat"><input type="checkbox" id="${id}" data-rule="${esc(key)}" data-kind="bool" ${v ? "checked" : ""}/> ${esc(humanize(key.split(".").pop()))}</label>${hint}</div>`;
  if (typeof v === "number") return `<div class="field">${label}<input id="${id}" type="number" step="any" data-rule="${esc(key)}" data-kind="num" value="${v}" />${hint}</div>`;
  if (Array.isArray(v) && v.every((x) => typeof x !== "object")) return `<div class="field">${label}<input id="${id}" data-rule="${esc(key)}" data-kind="list" value="${esc(v.join(", "))}" />${hint}</div>`;
  if (v !== null && typeof v === "object") return `<div class="field full">${label}<textarea id="${id}" rows="4" data-rule="${esc(key)}" data-kind="json">${esc(JSON.stringify(v, null, 2))}</textarea>${hint}</div>`;
  return `<div class="field">${label}<input id="${id}" data-rule="${esc(key)}" data-kind="str" value="${esc(v ?? "")}" />${hint}</div>`;
}

function collectRules(form) {
  const out = {};
  for (const el of form.querySelectorAll("[data-rule]")) {
    const path = el.dataset.rule.split(".");
    let val;
    if (el.dataset.kind === "optnum" && el.value === "") continue;
    if (el.dataset.kind === "optbool" && !el.checked) continue;
    if (el.dataset.kind === "optlist" && !el.value.trim()) continue;
    switch (el.dataset.kind) {
      case "bool": case "optbool": val = el.checked; break;
      case "optnum": val = Number(el.value); break;
      case "optlist": val = el.value.split(",").map((x) => x.trim()).filter(Boolean); break;
      case "num": val = el.value === "" ? null : Number(el.value); break;
      case "list": val = el.value.split(",").map((x) => x.trim()).filter(Boolean).map((x) => (/^-?\d+(\.\d+)?$/.test(x) ? Number(x) : x)); break;
      case "json": val = JSON.parse(el.value || "null"); break;
      default: val = el.value;
    }
    let node = out;
    path.slice(0, -1).forEach((p) => { node = node[p] = node[p] || {}; });
    node[path[path.length - 1]] = val;
  }
  return out;
}

/* One section per policy holds every eligibility check plus the agent's own
   instructions; the preview beside it is the exact text agents compile. */
const CAMPAIGN_TRIGGERS = {
  SURPLUS_REFUND: ["min_surplus_age_days", "min_surplus_paise", "max_attempts", "calling_window_ist"],
  DISPUTE_FORM: ["call_within_hours", "max_attempts", "reason_codes", "form_fields", "calling_window_ist"],
  PRE_DUE_REMINDER: ["days_before_due", "min_unpaid_amount_paise", "max_attempts_per_bill", "allow_ptp_capture", "calling_window_ist"],
  COLLECTIONS_OTS: ["target_buckets", "min_overdue_paise", "ots_eligible_buckets", "ots_min_dpd", "calling_window_ist"],
  FRAUD_ALERT: ["min_amount_paise", "multiple_of_average", "lookback_days", "min_history_txns", "pct_of_limit", "high_risk_mccs", "calling_window_ist"],
  CARD_ACTIVATION: ["min_days_since_issue", "max_days_since_issue", "max_attempts", "calling_window_ist"],
  OFFER_INTIMATION: ["max_attempts", "calling_window_ist"],
};
const OFFER_SIZING = {
  CREDIT_LIMIT_INCREASE: ["increase_pct", "min_increase_paise", "max_increase_paise", "round_to_paise", "validity_days"],
  EMI_CONVERSION: ["min_txn_amount_paise", "max_txn_age_days", "tenure_months", "default_tenure_months", "validity_days"],
  PERSONAL_LOAN: ["target_program_code", "amount_pct_of_limit", "min_amount_paise", "max_amount_paise", "tenure_months", "validity_days"],
};
let ELIGIBILITY_DEFS = null;

function eligibilityInput(def, value) {
  const key = `gating_criteria.${def.key}`;
  const id = `el-${def.key}`;
  const unit = def.type === "paise" ? "paise" : def.unit || "";
  if (def.type === "bool") {
    return `<label class="elig-row" for="${id}"><input type="checkbox" id="${id}" data-rule="${key}" data-kind="optbool" ${value ? "checked" : ""}/>
      <span>${esc(def.label)}</span></label>`;
  }
  if (def.type === "list") {
    return `<div class="elig-row"><label for="${id}">${esc(def.label)}</label>
      <input id="${id}" data-rule="${key}" data-kind="optlist" value="${esc((value || []).join(", "))}" placeholder="none" /></div>`;
  }
  return `<div class="elig-row"><label for="${id}">${esc(def.label)}</label>
    <span class="elig-num"><input id="${id}" type="number" min="0" step="1" data-rule="${key}" data-kind="optnum" value="${value ?? ""}" placeholder="off" />
    <span class="muted">${esc(unit)}</span>${def.type === "paise" && value ? `<span class="muted"> = ${esc(money(value))}</span>` : ""}</span></div>`;
}

async function eligibilitySection(pol) {
  const cat = (pol.policy_category || "").toUpperCase();
  const rules = pol.rules || {};
  if (!["SERVICE_REQUEST", "CAMPAIGN", "SUPPORT", "OFFER"].includes(cat)) return { html: "", keys: [] };
  const keys = ["agent_instructions"];
  let checks = "";
  if (cat === "SERVICE_REQUEST" || cat === "OFFER") {
    if (!ELIGIBILITY_DEFS) ELIGIBILITY_DEFS = (await api(`${CMS}/eligibility/checks`).catch(() => ({ items: [] }))).items;
    const g = rules.gating_criteria || {};
    keys.push("gating_criteria");
    checks = `<div class="elig-grid">${ELIGIBILITY_DEFS.map((d) => eligibilityInput(d, g[d.key])).join("")}</div>
      <p class="hint" style="margin:6px 0 0">Leave a number empty to switch that check off. Request and amount caps count over the window you set.</p>`;
    if (cat === "OFFER") {
      const sizing = OFFER_SIZING[(rules.offer_type || "").toUpperCase()] || [];
      keys.push(...sizing);
      checks += `<h4 style="margin:14px 0 6px">Offer size and validity</h4><div class="form-grid" style="margin:0">${flatRules(Object.fromEntries(sizing.filter((k) => k in rules).map((k) => [k, rules[k]]))).map(([k, v]) => ruleInput(k, v)).join("")}</div>`;
    }
  } else if (cat === "CAMPAIGN") {
    const trig = CAMPAIGN_TRIGGERS[(rules.campaign_type || "").toUpperCase()] || [];
    keys.push(...trig);
    checks = `<div class="form-grid" style="margin:0">${flatRules(Object.fromEntries(trig.filter((k) => k in rules).map((k) => [k, rules[k]]))).map(([k, v]) => ruleInput(k, v)).join("")}</div>`;
  }
  const html = `<section class="full elig-section" aria-labelledby="elig-h">
    <div class="elig-head"><div><h3 id="elig-h">${cat === "CAMPAIGN" ? "Who gets called & agent instructions" : cat === "SUPPORT" ? "Agent instructions" : cat === "OFFER" ? "Who qualifies & agent instructions" : "Eligibility & agent instructions"}</h3>
      <p class="hint">${cat === "CAMPAIGN" ? "When the outbound agent calls, and what it is told." : cat === "OFFER" ? "Accounts must pass every check to get this offer." : "Checks the request must pass. Agents follow them once this version is live."}</p></div>
      <span class="badge ${pol.status === "ACTIVE" ? "ok" : "warn"}">${pol.status === "ACTIVE" ? "Live for agents" : "Goes live on approval"}</span></div>
    <div class="elig-body">
      <div class="elig-checks">${checks}
        <div class="field" style="margin-top:12px"><label for="el-instr">Instructions for the agent</label>
          <textarea id="el-instr" rows="4" data-rule="agent_instructions" data-kind="str" placeholder="Anything the agent must say or do for this request, in plain words">${esc(rules.agent_instructions || "")}</textarea></div>
      </div>
      <aside class="elig-preview" aria-live="polite"><div class="elig-agents" id="elig-agents"></div>
        <pre id="elig-brief" class="elig-brief">Loading…</pre></aside>
    </div></section>`;
  return { html, keys };
}

let briefTimer = null;
async function refreshAgentBrief(form, pol) {
  if (!form) return;
  let rules;
  try { rules = { ...(pol.rules || {}), ...collectRules(form) }; } catch { return; }
  const out = await api(`${CMS}/policies/agent-brief/preview`, { method: "POST", body: { policy_category: pol.policy_category, policy_code: pol.policy_code, policy_name: pol.policy_name, rules } }).catch(() => null);
  const pre = document.getElementById("elig-brief");
  const ag = document.getElementById("elig-agents");
  if (!pre || !out) return;
  pre.textContent = out.text;
  ag.innerHTML = `<span class="muted" style="font-size:12px">Read by</span> ${(out.agents || []).map((a) => `<span class="chip">${esc(a.name)}</span>`).join(" ") || `<span class="muted">no agent</span>`}`;
}
document.addEventListener("input", (e) => {
  const form = e.target.closest("form[data-form='x-policy-draft']");
  if (!form || !document.getElementById("elig-brief")) return;
  const pol = (state.policies || []).find((p) => p.policy_id === form.dataset.policyId);
  clearTimeout(briefTimer);
  briefTimer = setTimeout(() => refreshAgentBrief(form, pol), 300);
});

const _renderPolicies = renderPolicies;
renderPolicies = async function renderPoliciesWB() {
  await _renderPolicies();
  const body = $("#policies-body");
  if (!body || state.creatingPolicy || !state.selectedPolicyId) return;
  const pol = (state.policies || []).find((p) => p.policy_id === state.selectedPolicyId);
  if (!pol) return;
  const versions = await api(`${CMS}/programs/${encodeURIComponent(pol.program_id || state.policyProgram)}/policies/${encodeURIComponent(pol.policy_code)}/versions`).catch(() => ({ items: [] }));
  const items = versions.items || [];
  const active = items.find((v) => v.status === "ACTIVE");
  const me = currentActor();
  // maker-checker on the action bar
  const bar = body.querySelector(".ops-bar .btn-row");
  if (bar && pol.status === "DRAFT") {
    const own = pol.created_by === me;
    bar.querySelectorAll("[data-activate-policy]").forEach((b) => {
      if (own || !canFeature("policies", "activate_policy")) { b.disabled = true; b.title = own ? "You drafted this version; another approver must activate it" : "You cannot activate policies"; }
      b.textContent = "Approve & activate";
    });
    if (canFeature("policies", "activate_policy") && !own) bar.insertAdjacentHTML("beforeend", `<button class="btn btn-danger btn-sm" data-reject-policy="${esc(pol.policy_id)}">Reject</button>`);
    if (own) bar.insertAdjacentHTML("afterbegin", `<span class="muted" style="font-size:12px">Waiting for another approver</span>`);
  }
  // replace the rule cards with a labelled form view
  const rulesCard = Array.from(body.querySelectorAll(".card")).find((c) => /Policy Parameters/.test(c.querySelector("h2")?.textContent || ""));
  const canDraft = canFeature("policies", "create_policy");
  if (rulesCard) {
    const elig = await eligibilitySection(pol);
    const rest = flatRules(pol.rules).filter(([k]) => !elig.keys.some((x) => k === x || k.startsWith(`${x}.`)));
    rulesCard.innerHTML = `<div class="card-head"><div><h2>Rules</h2><p class="hint">${canDraft ? "Changes save as a new draft. The live version stays until the draft is approved." : "Read only for your role."}</p></div></div>
      <form data-form="x-policy-draft" class="form-grid" data-policy-id="${esc(pol.policy_id)}">
        ${elig.html}
        ${rest.length && elig.html ? `<h3 class="full" style="margin:10px 0 0">Other rules</h3>` : ""}
        ${rest.map(([k, v]) => ruleInput(k, v)).join("")}
        ${canDraft ? `<div class="field"><label for="pd-eff">Effective from</label><input id="pd-eff" name="effective_from" type="date" value="${new Date().toISOString().slice(0, 10)}" required /></div>
        <div class="field full"><label for="pd-desc">What changed and why</label><input id="pd-desc" name="description" required placeholder="e.g. Raise earn rate for festive season" /></div>
        <div class="full"><button class="btn" type="submit">Save as draft v${(items[0]?.version || pol.version) + 1}</button></div>` : ""}
      </form>`;
    if (!canDraft) rulesCard.querySelectorAll("[data-rule]").forEach((x) => { x.disabled = true; });
    if (elig.html) refreshAgentBrief(rulesCard.querySelector("form"), pol);
  }
  // versions and diff
  const against = state.policyDiffAgainst && items.some((v) => v.policy_id === state.policyDiffAgainst) ? state.policyDiffAgainst
    : (pol.status === "ACTIVE" ? items.find((v) => v.version < pol.version)?.policy_id : active?.policy_id);
  let diffHtml = `<p class="hint">Only one version exists.</p>`;
  if (against && against !== pol.policy_id) {
    const diff = await api(`${CMS}/policies/${pol.policy_id}/diff?against=${against}`).catch(() => null);
    const changes = diff?.changes || [];
    diffHtml = changes.length ? `<div class="table-wrap"><table class="data"><thead><tr><th>Rule</th><th>Change</th><th>v${esc(diff.base?.version ?? "")}</th><th>v${esc(diff.policy?.version ?? pol.version)}</th></tr></thead>
      <tbody>${changes.map((c) => `<tr><td class="mono">${esc(c.path)}</td><td class="diff-${esc(c.change)} strong">${esc(humanize(c.change))}</td>
        <td class="mono">${esc(c.before === undefined ? "—" : JSON.stringify(c.before))}</td><td class="mono strong">${esc(c.after === undefined ? "—" : JSON.stringify(c.after))}</td></tr>`).join("")}</tbody></table></div>`
      : `<p class="hint">No rule differences.</p>`;
  }
  body.insertAdjacentHTML("beforeend", `<div class="card" style="margin-top:16px">
    <div class="card-head"><div><h2>Versions</h2><p class="hint">Pick a version to compare with v${pol.version}.</p></div></div>
    <div class="table-wrap"><table class="data"><thead><tr><th>Version</th><th>Status</th><th>Effective</th><th>Drafted by</th><th>Approved by</th><th>Compare</th></tr></thead>
      <tbody>${items.map((v) => `<tr class="${v.policy_id === pol.policy_id ? "row-mine" : ""}"><td class="mono strong">v${v.version}</td><td>${badge(v.status, v.status === "ACTIVE" ? "ok" : v.status === "DRAFT" ? "warn" : "plain")}</td>
        <td>${shortDate(v.effective_from)}</td><td class="mono">${esc(v.created_by || "—")}</td><td class="mono">${esc(v.approved_by || "—")}</td>
        <td>${v.policy_id === pol.policy_id ? `<span class="muted">This version</span>` : `<button class="btn btn-secondary btn-sm ${v.policy_id === against ? "is-active" : ""}" data-policy-diff="${esc(v.policy_id)}">${v.policy_id === against ? "Comparing" : "Compare"}</button>
          <button class="btn btn-quiet btn-sm" data-policy-open="${esc(v.policy_id)}">Open</button>`}</td></tr>`).join("")}</tbody></table></div>
    <h3 style="margin:14px 0 6px">Changes</h3>${diffHtml}</div>`);
};

document.addEventListener("click", async (e) => {
  const d = e.target.closest("[data-policy-diff]");
  if (d) { state.policyDiffAgainst = d.dataset.policyDiff; renderPolicies(); return; }
  const rj = e.target.closest("[data-reject-policy]");
  if (rj) {
    const { confirmed, remarks } = await confirmDialog({ title: "Reject draft policy", message: "The draft is kept for the record but can never be activated.", confirmLabel: "Reject draft", danger: true, requireRemarks: true, defaultRemarks: "Values not justified" });
    if (!confirmed) return;
    try { await api(`${CMS}/policies/${rj.dataset.rejectPolicy}/reject`, { method: "POST", body: { note: remarks } }); toast("Draft rejected.", "ok"); renderPolicies(); }
    catch (err) { toast(`${err.code}: ${err.message}`, "error"); }
  }
});

/* ---------------- Programs: metrics ---------------- */

const _renderPrograms = renderPrograms;
renderPrograms = async function renderProgramsWB() {
  await _renderPrograms();
  // Keep the Program list screen clean (list only, no metric tiles at the top);
  // show program metrics only inside a single program's detail view.
  if (!state.selectedProgramId) return;
  const body = $("#programs-body");
  if (!body) return;
  const data = await api(`${CMS}/programs/${state.selectedProgramId}/metrics`).catch(() => null);
  const items = data?.items || (data ? [data] : []);
  if (!items.length) return;
  const pct = (bp) => `${(bp / 100).toFixed(1)}%`;
  body.insertAdjacentHTML("afterbegin", `<div class="grid" style="grid-template-columns:repeat(auto-fit,minmax(min(320px,100%),1fr));gap:16px;margin-bottom:16px">
    ${items.map((m) => `<div class="card">
      <div class="card-head"><div><h2>${esc(m.program_name)}</h2><div class="muted mono" style="font-size:11.5px">${esc(m.program_code)} · ${m.active_accounts} of ${m.accounts} accounts active</div></div>
        ${badge(m.delinquency_rate_bp > 1000 ? "WATCH" : "HEALTHY", m.delinquency_rate_bp > 1000 ? "warn" : "ok")}</div>
      <div class="grid grid-2" style="gap:10px">
        <div class="stat"><div class="stat-label">Book</div><div class="stat-value" style="font-size:18px">${money(m.book_paise)}</div><div class="stat-note">${m.open_service_requests} open requests</div></div>
        <div class="stat"><div class="stat-label">Utilisation</div><div class="stat-value" style="font-size:18px">${pct(m.utilisation_bp)}</div>
          <div class="usage-bar" style="margin-top:6px"><span class="used" style="width:${Math.min(100, m.utilisation_bp / 100)}%"></span></div></div>
        <div class="stat"><div class="stat-label">Delinquent</div><div class="stat-value" style="font-size:18px;${m.delinquent_accounts ? "color:var(--red)" : ""}">${m.delinquent_accounts} <span class="muted" style="font-size:12px">(${pct(m.delinquency_rate_bp)})</span></div>
          <div class="stat-note">${Object.entries(m.delinquency_mix || {}).filter(([k]) => k !== "CURRENT").map(([k, v]) => `${humanize(k)}: ${v.accounts}`).join(" · ") || "No overdue accounts"}</div></div>
        <div class="stat"><div class="stat-label">Net fee income</div><div class="stat-value" style="font-size:18px">${money(m.net_fee_income_paise)}</div>
          <div class="stat-note">Fees ${money(m.fee_income_paise)} · Charges ${money(m.charge_income_paise)} · Waived ${money(m.waived_paise)}</div></div>
      </div></div>`).join("")}</div>`);
};

/* ---------------- Voice: filters, trends, transcripts ---------------- */

/* ---------------- Voice Agents: List & Detail Pages ---------------- */

const SPECIALIST_LABELS = {
  "adk.inbound": "Coordinator",
  "adk.query_specialist": "Query Specialist",
  "adk.support_specialist": "Support Specialist",
  "adk.complaint_specialist": "Complaint Specialist",
  "adk.predue": "Pre-Due Agent",
  "adk.collections": "Collections Agent",
};

async function openAgentByIdOrCode(idOrCode) {
  if (!idOrCode) return;
  let targetId = idOrCode;
  if (!String(idOrCode).startsWith("agt_")) {
    const data = await api(`${CMS}/unhold/agents`).catch(() => ({ items: [] }));
    const match = (data.items || []).find((a) => a.code === idOrCode || a.voice_agent_id === idOrCode);
    if (match) targetId = match.voice_agent_id;
  }
  if (state.view !== "agents" && typeof setView === "function") setView("agents");
  setTimeout(() => showAgentDetail(targetId), 60);
}

function refEntityLink(refType, refId, label) {
  if (!refId) return "—";
  const text = label || refId;
  if (["SERVICE_REQUEST", "QUERY", "COMPLAINT"].includes((refType || "").toUpperCase()) || String(refId).startsWith("sr_")) {
    return `<a href="#" class="entity-link mono" data-open-sr="${esc(refId)}">${esc(text)}</a>`;
  }
  if ((refType || "").toUpperCase() === "ACCOUNT" || String(refId).startsWith("acc_")) {
    return `<a href="#/support/${esc(refId)}" class="entity-link mono" data-open-acct="${esc(refId)}">${esc(text)}</a>`;
  }
  return `<span class="mono">${esc(text)}</span>`;
}

// The original page still renders the agent chat, the outbound call queue and the
// request check; the agents table below replaces only its agent cards.
const _renderAgentsLegacy = renderAgents;
renderAgents = async function renderAgentsWB() {
  const body = $("#agents-body");
  if (!body) return;
  body.innerHTML = skeleton("table", 6);
  let kept = [];
  try {
    await _renderAgentsLegacy();
    kept = [...body.children].filter((el) => el.id === "outbound-queue"
      || el.querySelector('[data-form="adk-agent-chat"], [data-form="voice-policy-check"]'));
  } catch (err) { console.error("agent tools failed to render", err); }
  const data = await api(`${CMS}/unhold/agents`).catch(() => ({ items: [] }));
  const items = data.items || [];
  const roleTone = (r) => (r === "COORDINATOR" ? "info" : (r === "SPECIALIST" ? "ok" : "warn"));

  body.innerHTML = `
    <div class="card" style="padding:0;overflow:hidden">
      <div class="card-head" style="padding:14px 16px 12px;margin:0;border-bottom:1px solid var(--line)">
        <div>
          <h2 style="margin:0">Unhold Voice Agents</h2>
          <p class="hint">Click any agent to inspect its sessions, delegated actions, confidence, and human QA ratings.</p>
        </div>
        <span class="mono muted">${items.length} agents</span>
      </div>
      <div class="table-wrap"><table class="data">
        <thead><tr>
          <th style="white-space:nowrap">Agent</th>
          <th style="white-space:nowrap">Role</th>
          <th style="white-space:nowrap">Model</th>
          <th class="num" style="white-space:nowrap">Sessions</th>
          <th class="num" style="white-space:nowrap">Actions</th>
          <th class="num" style="white-space:nowrap">Containment</th>
          <th class="num" style="white-space:nowrap">Avg Confidence</th>
          <th style="white-space:nowrap">Human Eval</th>
          <th style="white-space:nowrap">Last Active</th>
        </tr></thead>
        <tbody>${items.map((a) => `
          <tr class="row-link" tabindex="0" data-agent-detail="${esc(a.voice_agent_id)}">
            <td><div class="strong"><a href="#" class="entity-link" data-agent-detail="${esc(a.voice_agent_id)}">${esc(a.name)}</a></div><div class="muted mono" style="font-size:11px">${esc(a.code)}</div></td>
            <td style="white-space:nowrap">${badge(humanize(a.role || "AGENT"), roleTone(a.role))}</td>
            <td class="mono muted" style="font-size:11.5px;white-space:nowrap">${esc(a.model || "—")}</td>
            <td class="num strong" style="white-space:nowrap">${a.sessions || 0}</td>
            <td class="num strong" style="white-space:nowrap">${a.actions || 0}</td>
            <td class="num" style="white-space:nowrap">${a.containment_pct != null ? `${a.containment_pct}%` : "—"}</td>
            <td class="num" style="white-space:nowrap">${a.avg_confidence_pct != null ? badge(`${a.avg_confidence_pct}%`, a.avg_confidence_pct >= 85 ? "ok" : "warn") : "—"}</td>
            <td style="white-space:nowrap">${a.avg_human_rating != null ? badge(`★ ${a.avg_human_rating}/5 (${a.evaluated_sessions})`, "ok") : `<span class="muted">—</span>`}</td>
            <td class="muted" style="white-space:nowrap">${a.last_active_at ? shortDateTime(a.last_active_at) : "Never"}</td>
          </tr>`).join("")
          || `<tr><td colspan="9" class="muted" style="padding:16px">No voice agents configured.</td></tr>`}</tbody>
      </table></div>
    </div>`;
  kept.forEach((el) => body.appendChild(el));
};

async function showAgentDetail(agentId) {
  const body = $("#agents-body");
  if (!body) return;
  body.innerHTML = skeleton("kpis") + skeleton("table", 6);
  const data = await api(`${CMS}/unhold/agents/${encodeURIComponent(agentId)}`);
  const a = data.agent;
  const sessions = data.sessions || [];
  const actions = data.actions || [];
  const roleTone = (r) => (r === "COORDINATOR" ? "info" : (r === "SPECIALIST" ? "ok" : "warn"));

  body.innerHTML = `
    <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:14px;gap:10px;flex-wrap:wrap">
      <div style="display:flex;align-items:center;gap:10px">
        <button class="btn btn-secondary btn-sm" type="button" data-agent-back="1">← Back to Voice Agents</button>
        <span class="mono muted" style="font-size:12px">${esc(a.code)}</span>
      </div>
      <div class="btn-row">
        ${badge(humanize(a.role || "AGENT"), roleTone(a.role))}
        ${badge(a.status || "ACTIVE", "ok")}
        <span class="mono muted" style="font-size:12px">${esc(a.model || "")}</span>
      </div>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-head" style="margin-bottom:8px">
        <div>
          <h2>${esc(a.name)}</h2>
          <p class="hint">${esc(a.persona || "")}</p>
        </div>
        <div class="btn-row">${(a.languages || []).map((l) => badge(l, "plain")).join(" ")}</div>
      </div>
      <div class="kpis" style="margin-bottom:0">
        <div class="kpi"><span class="l">Sessions</span><span class="v">${a.sessions || 0}</span><span class="n">${a.completed || 0} completed · ${a.escalated || 0} escalated</span></div>
        <div class="kpi ok"><span class="l">Actions Executed</span><span class="v">${a.actions || 0}</span><span class="n">${Object.entries(a.actions_by_type || {}).map(([k, v]) => `${humanize(k)}: ${v}`).join(" · ") || "No actions yet"}</span></div>
        <div class="kpi"><span class="l">Containment &amp; Confidence</span><span class="v">${a.containment_pct != null ? `${a.containment_pct}%` : "—"}</span><span class="n">Avg confidence: ${a.avg_confidence_pct != null ? `${a.avg_confidence_pct}%` : "—"}</span></div>
        <div class="kpi"><span class="l">CSAT &amp; Human Eval</span><span class="v">${a.avg_human_rating != null ? `★ ${a.avg_human_rating}/5` : (a.avg_csat != null ? `${a.avg_csat}/5` : "—")}</span><span class="n">${a.evaluated_sessions || 0} human evals · Agent CSAT ${a.avg_csat != null ? `${a.avg_csat}/5` : "—"}</span></div>
      </div>
    </div>

    <div class="card" style="margin-bottom:16px;padding:0;overflow:hidden">
      <div class="card-head" style="padding:14px 16px 12px;margin:0;border-bottom:1px solid var(--line)">
        <h3 style="margin:0">Sessions (${sessions.length})</h3>
        <span class="muted" style="font-size:12px">Click any session to open its full transcript &amp; evaluation page</span>
      </div>
      <div class="table-wrap"><table class="data">
        <thead><tr>
          <th style="white-space:nowrap">Session</th>
          <th style="white-space:nowrap">Account</th>
          <th style="white-space:nowrap">Direction</th>
          <th style="white-space:nowrap">Outcome</th>
          <th style="white-space:nowrap">Mood</th>
          <th class="num" style="white-space:nowrap">Agent CSAT</th>
          <th style="white-space:nowrap">Human Eval</th>
          <th class="num" style="white-space:nowrap">Duration</th>
        </tr></thead>
        <tbody>${sessions.map((s) => `
          <tr class="row-link" data-call-session="${esc(s.session_id)}">
            <td style="white-space:nowrap"><a href="#" class="entity-link" data-call-session="${esc(s.session_id)}">${shortDateTime(s.started_at)}</a><div class="muted mono" style="font-size:11px">${esc(s.session_id.slice(0, 14))}…</div></td>
            <td style="white-space:nowrap">${s.account_id ? `<a href="#/support/${esc(s.account_id)}" class="entity-link mono" data-open-acct="${esc(s.account_id)}">${esc(s.account_id.slice(0, 14))}…</a>` : "—"}</td>
            <td style="white-space:nowrap">${esc(humanize(s.direction || "INBOUND"))}</td>
            <td style="white-space:nowrap">${badge(s.outcome || s.status, s.escalated ? "warn" : "ok")}</td>
            <td style="white-space:nowrap">${esc(humanize(s.overall_mood || s.sentiment || "—"))}</td>
            <td class="num" style="white-space:nowrap">${s.agent_csat_score != null ? `<strong>${s.agent_csat_score}/5</strong>` : "—"}</td>
            <td style="white-space:nowrap">${s.human_eval_rating ? badge(`★ ${s.human_eval_rating}/5`, "ok") : `<span class="muted">Pending</span>`}</td>
            <td class="num" style="white-space:nowrap">${Math.floor((s.duration_seconds || 0) / 60)}m ${(s.duration_seconds || 0) % 60}s</td>
          </tr>`).join("")
          || `<tr><td colspan="8" class="muted" style="padding:16px">No sessions handled by this agent yet.</td></tr>`}</tbody>
      </table></div>
    </div>

    <div class="card" style="padding:0;overflow:hidden">
      <div class="card-head" style="padding:14px 16px 12px;margin:0;border-bottom:1px solid var(--line)">
        <h3 style="margin:0">Actions Executed (${actions.length})</h3>
        <span class="mono muted">${actions.length} recent actions</span>
      </div>
      <div class="table-wrap"><table class="data">
        <thead><tr>
          <th style="white-space:nowrap">When</th>
          <th style="white-space:nowrap">Action</th>
          <th style="white-space:nowrap">Session</th>
          <th style="white-space:nowrap">Entity / Ref</th>
          <th>Description</th>
          <th class="num" style="white-space:nowrap">Confidence</th>
          <th class="num" style="white-space:nowrap">Amount</th>
        </tr></thead>
        <tbody>${actions.map((act) => `
          <tr class="row-link" data-call-session="${esc(act.session_id)}">
            <td class="muted mono" style="white-space:nowrap">${shortDateTime(act.acted_at)}</td>
            <td class="strong" style="white-space:nowrap">${esc(humanize(act.action_type))}</td>
            <td style="white-space:nowrap"><a href="#" class="entity-link mono" data-call-session="${esc(act.session_id)}">${esc(act.session_id.slice(0, 12))}…</a></td>
            <td style="white-space:nowrap">${refEntityLink(act.reference_type, act.reference_id, act.reference_id ? act.reference_id.slice(0, 14) + "…" : "")}</td>
            <td style="min-width:200px">${esc(act.description || "—")}</td>
            <td class="num" style="white-space:nowrap">${act.confidence_pct != null ? badge(`${act.confidence_pct}%`, act.confidence_pct >= 85 ? "ok" : "warn") : "—"}</td>
            <td class="num" style="white-space:nowrap">${act.amount_paise ? money(act.amount_paise) : "—"}</td>
          </tr>`).join("")
          || `<tr><td colspan="7" class="muted" style="padding:16px">No actions recorded for this agent yet.</td></tr>`}</tbody>
      </table></div>
    </div>`;
  window.scrollTo({ top: 0, behavior: "smooth" });
}

/* Call recording playback, shared by Voice Sessions and the Collections / Offers Voice Sessions
   screens: a Recording column whose Play button opens a player row under the call, one at a time. */
function recCell(r) {
  return r.has_audio && r.audio_url
    ? `<button type="button" class="rec-play" data-rec-play="${esc(r.audio_url)}" data-rec-id="${esc(r.session_id)}" aria-expanded="false" aria-label="Play the recording of this call" title="Play recording"><svg aria-hidden="true"><use href="#i-play"/></svg></button>`
    : `<span class="rec-none" title="No audio was recorded: a typed call or a scripted dialler customer">—</span>`;
}

function recCloseAll() {
  document.querySelectorAll("tr.rec-row").forEach((row) => { row.querySelector("audio")?.pause(); row.remove(); });
  document.querySelectorAll("[data-rec-play][aria-expanded=true]").forEach((b) => {
    b.setAttribute("aria-expanded", "false");
    b.setAttribute("aria-label", "Play the recording of this call");
    b.querySelector("use").setAttribute("href", "#i-play");
  });
}

/* Capture phase, so the click never reaches the row's own "open this session" handler. */
document.addEventListener("click", (e) => {
  const b = e.target.closest && e.target.closest("[data-rec-play]");
  if (!b) return;
  e.preventDefault();
  e.stopImmediatePropagation();
  const tr = b.closest("tr");
  const wasOpen = b.getAttribute("aria-expanded") === "true";
  recCloseAll();
  if (wasOpen || !tr) return;
  const row = document.createElement("tr");
  row.className = "rec-row";
  row.innerHTML = `<td colspan="${tr.children.length}"><div class="rec-player">
    <audio controls autoplay preload="metadata" src="${esc(b.dataset.recPlay)}" aria-label="Call recording"></audio>
    <a class="btn btn-quiet btn-sm" href="${esc(b.dataset.recPlay)}" download="${esc(b.dataset.recId)}.wav">Download WAV</a>
  </div></td>`;
  tr.after(row);
  b.setAttribute("aria-expanded", "true");
  b.setAttribute("aria-label", "Close the recording player");
  b.querySelector("use").setAttribute("href", "#i-stop");
}, true);

/* Enter on the Play button plays; it must not also open the session through the row's key handler. */
document.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && e.target.closest && e.target.closest("[data-rec-play]")) e.stopImmediatePropagation();
}, true);

renderCalls = async function renderCallsWB(agentId = null) {
  if (state._openingCall) return;
  const body = $("#calls-body");
  if (!body) return;
  body.innerHTML = skeleton("table", 6);
  const q = new URLSearchParams();
  if (agentId) q.set("agent_id", agentId);
  if (state.callEscalated) q.set("escalated", "true");
  if (state.callDirection) q.set("direction", state.callDirection);
  const [data, trends] = await Promise.all([
    api(`${CMS}/unhold/sessions?${q}`).catch(() => ({ items: [] })),
    api(`${CMS}/unhold/trends?days=14`).catch(() => null),
  ]);
  if (state.selectedCallId) return;
  state.calls = data.items || [];
  const s = trends?.series || [];
  body.innerHTML = `
    ${trends ? `<div class="kpis">
      <div class="kpi"><span class="l">Sessions · 14 days</span><span class="v">${s.reduce((a, x) => a + x.sessions, 0)}</span><span class="n">per day</span>${sparkline(s.map((x) => x.sessions))}</div>
      <div class="kpi ok"><span class="l">Containment</span><span class="v">${(trends.containment_bp / 100).toFixed(1)}%</span><span class="n">Resolved without a human</span>${sparkline(s.map((x) => x.contained))}</div>
      <button class="kpi ${state.callEscalated ? "warn" : ""}" data-call-esc="1"><span class="l">Escalated</span><span class="v">${s.reduce((a, x) => a + x.escalated, 0)}</span><span class="n">${state.callEscalated ? "Filtered — click to clear" : "Click to filter"}</span>${sparkline(s.map((x) => x.escalated))}</button>
      <div class="kpi"><span class="l">Actions taken</span><span class="v">${s.reduce((a, x) => a + x.actions, 0)}</span><span class="n">Queries, requests, waivers</span>${sparkline(s.map((x) => x.actions))}</div>
    </div>` : ""}
    <div class="card" style="padding:0">
      <div class="toolbar" style="padding:12px 14px 0">
        <div class="tabs" style="margin:0;border:0;padding:0">${[["", "All"], ["INBOUND", "Inbound"], ["OUTBOUND", "Outbound"]].map(([k, l]) => `<button class="tab ${(state.callDirection || "") === k ? "is-active" : ""}" data-call-dir="${k}">${l}</button>`).join("")}</div>
        <label class="rbac-feat" style="font-size:12.5px"><input type="checkbox" data-call-esc="1" ${state.callEscalated ? "checked" : ""}/> Escalated only</label>
        <span class="grow"></span><span class="muted mono">${state.calls.length} sessions${agentId ? " · one agent" : ""}</span>
      </div>
      <div class="table-wrap" style="margin-top:8px"><table class="data">
        <thead><tr><th>Started</th><th class="rec-col"><span class="sr-only">Recording</span></th><th>Agent</th><th>Direction</th><th>Intent</th><th>Outcome</th><th>Mood</th><th class="num">Agent CSAT</th><th class="num">Confidence</th><th>Human Eval</th><th class="num">Duration</th></tr></thead>
        <tbody>${state.calls.map((c) => {
          const mood = c.overall_mood || c.sentiment || "—";
          const moodTone = ["POSITIVE", "CALM"].includes(mood) ? "ok" : (["FRUSTRATED", "DISTRESSED", "ANGRY"].includes(mood) ? "bad" : "plain");
          const evBadge = c.human_eval_rating
            ? badge(`★ ${c.human_eval_rating}/5 · ${humanize(c.human_eval_verdict || "PASS")}`, c.human_eval_verdict === "FAIL" ? "bad" : (c.human_eval_verdict === "NEEDS_COACHING" ? "warn" : "ok"))
            : `<span class="muted">Pending</span>`;
          return `<tr class="row-link ${c.escalated ? "row-risk" : ""}" tabindex="0" data-call-id="${esc(c.session_id)}">
          <td style="white-space:nowrap"><a href="#" class="entity-link" data-call-session="${esc(c.session_id)}">${shortDateTime(c.started_at)}</a></td>
          <td class="rec-col">${recCell(c)}</td>
          <td><a href="#" class="entity-link" data-open-agent="${esc(c.agent_id)}">${esc(c.agent_name || c.agent_id)}</a>${c.language && c.language !== "en" ? ` <span class="lang-badge">${esc(typeof languageLabel === "function" ? languageLabel(c.language) : c.language)}</span>` : ""}</td><td>${esc(humanize(c.direction || "INBOUND"))}</td>
          <td>${esc(({ CV_COLLECTIONS: "Collections call", OF_OFFERS: "Offer call" })[c.intent] || humanize(c.intent || "—"))}</td><td>${badge(c.outcome || c.status, c.escalated ? "warn" : c.status === "ABANDONED" ? "bad" : "ok")}</td>
          <td>${mood === "—" ? "—" : badge(humanize(mood), moodTone)}${c.care_flag ? ` <span class="badge danger">${esc(humanize(c.care_flag))}</span>` : ""}</td>
          <td class="num">${c.agent_csat_score != null ? `<strong>${c.agent_csat_score}/5</strong>` : "—"}</td>
          <td class="num">${c.confidence_pct == null ? "—" : `<span style="color:${c.confidence_pct < 60 ? "var(--amber)" : "inherit"}">${c.confidence_pct}%</span>`}</td>
          <td>${evBadge}</td>
          <td class="num">${Math.floor(c.duration_seconds / 60)}m ${c.duration_seconds % 60}s</td></tr>`;
        }).join("")
          || `<tr><td colspan="11">${emptyCta({ icon: "wave", title: "No sessions match", text: "Clear the filters to see every call." })}</td></tr>`}</tbody>
      </table></div>
    </div>
    <div id="call-detail" style="margin-top:16px"></div>`;
};

document.addEventListener("click", (e) => {
  const esc_ = e.target.closest("[data-call-esc]");
  if (esc_) { state.callEscalated = !state.callEscalated; renderCalls(); return; }
  const dir = e.target.closest("[data-call-dir]");
  if (dir) { state.callDirection = dir.dataset.callDir; renderCalls(); return; }
  const back = e.target.closest("[data-call-back]");
  if (back) {
    state.selectedCallId = null;
    if (/-sessions$/.test(String(state.view || "")) && typeof renderCvSessions === "function") return renderCvSessions();
    renderCalls();
    return;
  }
  const agDetail = e.target.closest("[data-agent-detail]");
  if (agDetail) { showAgentDetail(agDetail.dataset.agentDetail); return; }
  const agBack = e.target.closest("[data-agent-back]");
  if (agBack) { renderAgents(); return; }
  const openSr = e.target.closest("[data-open-sr]");
  if (openSr) { e.preventDefault(); e.stopPropagation(); openRequest(openSr.dataset.openSr); return; }
  const openAg = e.target.closest("[data-open-agent]");
  if (openAg) { e.preventDefault(); e.stopPropagation(); openAgentByIdOrCode(openAg.dataset.openAgent); return; }
  const openProg = e.target.closest("[data-open-program]");
  if (openProg) { e.preventDefault(); e.stopPropagation(); if (typeof setView === "function") setView("programs"); return; }
  const star = e.target.closest("[data-eval-star]");
  if (star) {
    const rating = Number(star.dataset.evalStar);
    const form = star.closest("#call-eval-form");
    if (form) {
      form.dataset.selectedRating = String(rating);
      form.querySelectorAll("[data-eval-star]").forEach((btn) => {
        const v = Number(btn.dataset.evalStar);
        btn.classList.toggle("is-active", v === rating);
        btn.style.background = v <= rating ? "var(--brand)" : "var(--paper)";
        btn.style.color = v <= rating ? "#fff" : "var(--ink)";
        btn.style.borderColor = v <= rating ? "var(--brand)" : "var(--line)";
      });
      const vSel = form.querySelector("#eval-verdict");
      if (vSel) vSel.value = rating >= 4 ? "PASS" : (rating === 3 ? "NEEDS_COACHING" : "FAIL");
    }
    return;
  }
  const op = e.target.closest("[data-op-read]");
  if (op) {
    api(`${CMS}/operations/${op.dataset.opRead}`).then((o) => showModal(`Operation ${op.dataset.opRead}`, o)).catch((err) => toast(err.message, "error"));
  }
});

document.addEventListener("submit", async (e) => {
  const form = e.target.closest("#call-eval-form");
  if (!form) return;
  e.preventDefault();
  const sessionId = form.dataset.sessionId;
  const rating = Number(form.dataset.selectedRating || 0);
  if (!rating || rating < 1 || rating > 5) {
    toast("Select a 1–5 star rating first.", "error");
    return;
  }
  const verdict = form.querySelector("#eval-verdict")?.value || "";
  const notes = form.querySelector("#eval-notes")?.value || "";
  const btn = form.querySelector("button[type=submit]");
  if (btn) { btn.disabled = true; btn.textContent = "Saving…"; }
  try {
    await api(`${CMS}/unhold/sessions/${encodeURIComponent(sessionId)}/evaluate`, {
      method: "POST",
      body: { rating, verdict, notes },
    });
    toast(`Evaluation saved (★ ${rating}/5 · ${humanize(verdict)}). Added to model learning evals.`, "ok");
    await showCallDetail(sessionId);
  } catch (err) {
    toast(err.message || "Failed to save evaluation.", "error");
    if (btn) { btn.disabled = false; btn.textContent = "Save Evaluation"; }
  }
});

showCallDetail = async function showCallDetailWB(sessionId) {
  state.selectedCallId = sessionId;
  // The Collections Voice and Offer Calls "Sessions" screens reuse this detail view in their own page,
  // with a campaign-outcome strip (state.sessionContextHtml) above the shared session detail.
  const outbound = /-sessions$/.test(String(state.view || ""));
  const body = outbound ? $(`#${state.view}-body`) : $("#calls-body");
  if (!body) return;
  body.innerHTML = skeleton("kpis") + skeleton("table", 6);
  const data = await api(`${CMS}/unhold/sessions/${sessionId}`);
  const s = data.session;
  const issues = data.issues || [];
  const ic = data.issue_counts || { total: issues.length, queries: 0, requests: 0, complaints: 0 };
  const actions = data.actions || [];
  const transcript = data.transcript || [];
  const mood = s.overall_mood || s.sentiment || "NEUTRAL";
  const moodTone = ["POSITIVE", "CALM"].includes(mood) ? "ok" : (["FRUSTRATED", "DISTRESSED", "ANGRY"].includes(mood) ? "bad" : "plain");
  const csat = s.agent_csat_score != null ? `${s.agent_csat_score} / 5` : "—";
  const csatStars = s.agent_csat_score != null ? "★".repeat(s.agent_csat_score) + "☆".repeat(5 - s.agent_csat_score) : "";
  const avgConf = actions.length
    ? Math.round(actions.reduce((acc, a) => acc + (a.confidence_pct ?? 90), 0) / actions.length)
    : (s.confidence_pct ?? null);
  const catTone = (c) => (c === "COMPLAINT" ? "bad" : c === "REQUEST" ? "info" : "plain");
  const stTone = (st) => (st === "RESOLVED" ? "ok" : st === "PENDING_APPROVAL" ? "warn" : "plain");
  const curRating = s.human_eval_rating || 0;
  const curVerdict = s.human_eval_verdict || (curRating >= 4 ? "PASS" : (curRating === 3 ? "NEEDS_COACHING" : "PASS"));
  const starLabels = ["", "1 · Poor", "2 · Fair", "3 · Okay", "4 · Good", "5 · Excellent"];
  // Campaign calls also list every tool the agent called, including the ones the platform refused.
  const toolCalls = outbound ? (data.tool_calls || []) : [];
  const toolItems = toolCalls.map((t) => `<div class="tl-item ${t.status === "OK" ? "ok" : "warn"}">
      <div class="tl-title" style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
        <span class="mono">${esc(t.tool_name)}</span>
        ${t.status === "OK" ? badge("Done", "ok") : badge(`Refused · ${humanize(t.error_code || t.status)}`, "warn")}
      </div>
      <div class="tl-meta">Tool call · ${shortDateTime(t.started_at)}${t.latency_ms != null ? ` · ${t.latency_ms} ms` : ""}${t.operation_id ? ` · <a href="#" data-op-read="${esc(t.operation_id)}" class="entity-link mono">${esc(t.operation_id.slice(0, 14))}…</a>` : ""}</div>
    </div>`).join("");

  body.innerHTML = `
    <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:14px;gap:10px;flex-wrap:wrap">
      <div style="display:flex;align-items:center;gap:10px">
        <button class="btn btn-secondary btn-sm" type="button" data-call-back="1">← Back to Sessions</button>
        <span class="mono muted" style="font-size:12px">${esc(s.session_id)}</span>
      </div>
      <div class="btn-row">
        ${badge(s.outcome || s.status, s.escalated ? "warn" : "ok")}
        ${s.care_flag ? `<span class="badge bad">${esc(humanize(s.care_flag))}</span>` : ""}
        ${s.language ? `<span class="lang-badge">${esc(typeof languageLabel === "function" ? languageLabel(s.language) : s.language)}</span>` : ""}
        ${s.account_id ? `<button class="btn btn-secondary btn-sm" data-open-acct="${esc(s.account_id)}">Open Customer Account →</button>` : ""}
      </div>
    </div>

    <div class="card" style="margin-bottom:16px">
      <div class="card-head" style="margin-bottom:10px">
        <div>
          <h2>${esc(({ CV_COLLECTIONS: "Collections call", OF_OFFERS: "Offer call" })[s.intent] || humanize(s.intent || "Live Voice Conversation"))} · ${outbound && state.sessionAgentName
            ? `<a href="#" class="entity-link" data-go="${esc(state.view.replace(/-sessions$/, "-studio"))}">${esc(state.sessionAgentName)}</a>`
            : `<a href="#" class="entity-link" data-open-agent="${esc(s.agent_id)}">${esc(data.agent?.name || s.agent_id)}</a>`}</h2>
          <p class="hint">${esc(s.summary || "Full conversation audit, service requests raised, action confidence, mood, satisfaction, and human QA evaluation.")}</p>
        </div>
        <span class="muted mono" style="font-size:12px">${shortDateTime(s.started_at)} · ${Math.floor((s.duration_seconds || 0) / 60)}m ${(s.duration_seconds || 0) % 60}s · ${esc(s.direction || "INBOUND")} · ${esc(s.channel || "VOICE")}</span>
      </div>
      <div class="grid grid-4" style="gap:10px;margin-top:8px">
        <div class="kv"><span class="k">Customer &amp; Account</span><span class="v">${s.account_id ? `<a href="#/support/${esc(s.account_id)}" class="entity-link" data-open-acct="${esc(s.account_id)}">${esc(data.customer?.name || s.account_id)}</a>` : esc(data.customer?.name || "—")}${data.customer?.mobile ? `<br><span class="muted mono" style="font-size:11px">${esc(data.customer.mobile)}</span>` : ""}</span></div>
        <div class="kv"><span class="k">Overall Call Mood</span><span class="v">${badge(humanize(mood), moodTone)}</span></div>
        <div class="kv"><span class="k">Agent CSAT Assessment</span><span class="v"><strong>${esc(csat)}</strong> <span style="color:var(--amber)">${csatStars}</span>${s.agent_csat_rationale ? `<br><span class="muted" style="font-size:11px">${esc(s.agent_csat_rationale)}</span>` : ""}</span></div>
        <div class="kv"><span class="k">Action Confidence</span><span class="v">${avgConf != null ? badge(`${avgConf}% avg${s.confidence_pct != null ? ` · ${s.confidence_pct}% min` : ""}`, avgConf < 75 ? "warn" : "ok") : "—"}</span></div>
      </div>
    </div>

    ${outbound && state.sessionContextHtml ? state.sessionContextHtml : `
    <div class="card" style="margin-bottom:16px;padding:0;overflow:hidden">
      <div class="card-head" style="padding:14px 16px 12px;margin:0;border-bottom:1px solid var(--line)">
        <div>
          <h3 style="margin:0">Service Requests Created (Queries, Support &amp; Complaints)</h3>
          <p class="hint">Click any row to inspect the full Service Request details, account, and execution payload.</p>
        </div>
        <span class="mono muted" style="white-space:nowrap">${ic.total} total · ${ic.queries}Q · ${ic.requests}R · ${ic.complaints}C</span>
      </div>
      <div class="table-wrap"><table class="data">
        <thead><tr>
          <th style="white-space:nowrap">Service Request</th>
          <th style="white-space:nowrap">Category</th>
          <th style="white-space:nowrap">Specific Issue Type</th>
          <th style="white-space:nowrap">Workflow</th>
          <th style="white-space:nowrap">Status</th>
          <th>Details</th>
        </tr></thead>
        <tbody>${issues.map((i) => `
          <tr class="row-link" data-request="${esc(i.service_request_id)}">
            <td class="mono strong" style="white-space:nowrap"><a href="#" class="entity-link" data-open-sr="${esc(i.service_request_id)}">${esc(i.alias || (i.number ? `SR-${i.number}` : i.service_request_id))}</a></td>
            <td style="white-space:nowrap">${badge(humanize(i.category), catTone(i.category))}</td>
            <td class="strong" style="white-space:nowrap">${esc(humanize(i.catalogue_code || ""))}</td>
            <td class="mono" style="white-space:nowrap">${badge(i.workflow_type || "—", i.workflow_type === "STP" ? "ok" : "warn")}</td>
            <td style="white-space:nowrap">${badge(humanize(i.status), stTone(i.status))}</td>
            <td class="muted" style="min-width:180px">${esc((i.description || "").slice(0, 110) || "—")}</td>
          </tr>`).join("")
          || `<tr><td colspan="6" class="muted" style="padding:16px">No service requests were created during this conversation.</td></tr>`}</tbody>
      </table></div>
    </div>

`}
    <div class="card" style="margin-bottom:16px">
      <div class="card-head" style="margin-bottom:8px">
        <div>
          <h3 style="margin:0">Call Audio Recording</h3>
          <p class="hint">Replay the recorded customer &amp; agent call audio alongside the transcript for QA rating and assessment.</p>
        </div>
        ${s.has_audio && s.audio_url
          ? `<a class="btn btn-secondary btn-sm" href="${esc(s.audio_url)}" download="${esc(s.session_id)}.wav">Download WAV</a>`
          : badge("TEXT / NO AUDIO", "plain")}
      </div>
      ${s.has_audio && s.audio_url
        ? `<audio controls preload="metadata" src="${esc(s.audio_url)}" style="width:100%;margin-top:4px"></audio>`
        : `<p class="hint" style="margin:0">No voice audio file was captured for this session (e.g. text-only chat turn or pre-recording session).</p>`}
    </div>

    <div class="two-col" style="margin-bottom:16px">
      <div class="card">
        <div class="card-head"><h3>Conversation Transcript</h3><span class="mono muted">${transcript.length} turns</span></div>
        ${transcript.length ? `<div class="transcript" style="max-height:420px;overflow:auto">${transcript.map((t) => `
          <div class="bubble ${esc(t.speaker)}">
            <div class="who">#${t.sequence_no} · ${esc(t.speaker === "AGENT" ? ((outbound && state.sessionAgentName) || data.agent?.name || "Agent") : (t.speaker === "CUSTOMER" ? (data.customer?.name || "Customer") : "System"))} · ${new Date(t.spoken_at).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", second: "2-digit" })}</div>
            ${esc(t.text)}
          </div>`).join("")}</div>`
          : `<p class="hint">No transcript recorded for this session.</p>`}
      </div>

      <div class="card">
        <div class="card-head"><h3>${outbound ? "Agent Actions &amp; Tool Calls" : "Agent Actions &amp; Confidence"}</h3><span class="mono muted">${actions.length} actions${outbound ? ` · ${toolCalls.length} tool calls` : ""}</span></div>
        <div class="timeline" style="max-height:420px;overflow:auto">${toolItems}${actions.map((a) => {
          const conf = a.confidence_pct;
          const confTone = conf == null ? "plain" : (conf >= 85 ? "ok" : (conf >= 65 ? "warn" : "bad"));
          const specLabel = SPECIALIST_LABELS[a.specialist_agent_code] || (a.specialist_agent_code ? humanize(a.specialist_agent_code) : "Coordinator");
          return `<div class="tl-item ${a.action_type === "ESCALATION" || a.action_type === "AUTH_FAILED" ? "warn" : a.operation_id ? "ok" : ""}">
            <div class="tl-title" style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
              <span>${esc(humanize(a.action_type))}${a.amount_paise ? ` · ${money(a.amount_paise)}` : ""}</span>
              <span style="display:flex;gap:6px;align-items:center">
                <a href="#" class="entity-link" data-open-agent="${esc(a.specialist_agent_code || "adk.inbound")}" style="font-size:11.5px">${badge(specLabel, a.specialist_agent_code === "adk.inbound" ? "info" : "plain")}</a>
                ${conf != null ? badge(`${conf}% confidence`, confTone) : ""}
              </span>
            </div>
            <div>${esc(a.description || "")}</div>
            <div class="tl-meta">${shortDateTime(a.acted_at)}${a.reference_id ? ` · ${refEntityLink(a.reference_type, a.reference_id)}` : ""}${a.operation_id ? ` · <a href="#" data-op-read="${esc(a.operation_id)}" class="entity-link mono">${esc(a.operation_id.slice(0, 14))}…</a>` : ""}</div>
          </div>`;
        }).join("") || (toolItems ? "" : `<p class="hint">No actions recorded in this call.</p>`)}</div>
      </div>
    </div>

    <div class="card" style="border:1.5px solid var(--brand)">
      <div class="card-head">
        <div>
          <h3>Human Evaluator Rating &amp; Model Learning Eval</h3>
          <p class="hint">Assign a QA rating and coaching notes for this conversation. Saved evaluations feed directly into the model eval dataset (<span class="mono">/api/cms/v1/unhold/evals/export</span>).</p>
        </div>
        ${s.human_eval_rating
          ? badge(`Rated ★ ${s.human_eval_rating}/5 · ${humanize(s.human_eval_verdict || "PASS")}`, s.human_eval_verdict === "FAIL" ? "bad" : (s.human_eval_verdict === "NEEDS_COACHING" ? "warn" : "ok"))
          : badge("Awaiting Human Eval", "warn")}
      </div>
      <form id="call-eval-form" data-session-id="${esc(s.session_id)}" data-selected-rating="${curRating}">
        <div class="grid grid-2" style="gap:14px;margin-bottom:12px">
          <div class="field">
            <label>Conversation Rating (1 to 5 Stars)</label>
            <div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:4px">
              ${[1, 2, 3, 4, 5].map((n) => `
                <button type="button" class="btn btn-sm ${curRating === n ? "is-active" : ""}" data-eval-star="${n}"
                  style="background:${n <= curRating ? "var(--brand)" : "var(--paper)"};color:${n <= curRating ? "#fff" : "var(--ink)"};border:1px solid ${n <= curRating ? "var(--brand)" : "var(--line)"}">
                  ★ ${starLabels[n]}
                </button>`).join("")}
            </div>
          </div>
          <div class="field">
            <label for="eval-verdict">Evaluation Verdict</label>
            <select id="eval-verdict">
              <option value="PASS" ${curVerdict === "PASS" ? "selected" : ""}>Pass — Accurate &amp; Policy-Compliant</option>
              <option value="NEEDS_COACHING" ${curVerdict === "NEEDS_COACHING" ? "selected" : ""}>Needs Coaching — Minor Tone / Accuracy Issue</option>
              <option value="FAIL" ${curVerdict === "FAIL" ? "selected" : ""}>Fail — Policy / Verification / Number Error</option>
            </select>
          </div>
        </div>
        <div class="field" style="margin-bottom:12px">
          <label for="eval-notes">Evaluator Notes &amp; Coaching Feedback (for Model Learning)</label>
          <textarea id="eval-notes" rows="3" placeholder="What did the agent do well? What should be improved in future calls (e.g., accent, policy adherence, empathy, accuracy)?">${esc(s.human_eval_notes || "")}</textarea>
        </div>
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
          <span class="muted" style="font-size:12px">${s.human_evaluated_by ? `Last evaluated by <strong>${esc(s.human_evaluated_by)}</strong> on ${shortDateTime(s.human_evaluated_at)}` : "Not yet evaluated by a human reviewer."}</span>
          <button class="btn" type="submit">Save Evaluation</button>
        </div>
      </form>
    </div>`;
  window.scrollTo({ top: 0, behavior: "smooth" });
};

/* Voice Footprint renders the central Live Voice Studio + Last 10 Sessions directly via app.js */

/* ---------------- Agents -> Agent Policies (List + Create + Attach to Program) ---------------- */

window.renderAgentPolicies = async function renderAgentPoliciesWB() {
  const body = $("#agent-policies-body");
  if (!body) return;
  body.innerHTML = skeleton("kpis") + skeleton("table", 6);
  const [polResp, progResp, catResp, detResp] = await Promise.all([
    api(`${CMS}/policies?ui_only=true&policy_setup_type=NON_DETERMINISTIC`).catch(() => ({ items: [] })),
    api(`${CMS}/programs`).catch(() => ({ items: [] })),
    api(`${CMS}/catalogue`).catch(() => ({ items: [] })),
    api(`${CMS}/policies?ui_only=true&policy_setup_type=DETERMINISTIC`).catch(() => ({ items: [] })),
  ]);
  const policies = polResp.items || [];
  const programs = progResp.items || [];
  const catalogue = catResp.items || [];
  const detPolicies = (detResp.items || []).filter((p) => p.status === "ACTIVE");
  state.agentPolicies = policies;
  state.agentPolicyPrograms = programs;
  state.agentPolicyCatalogue = catalogue;
  state.agentPolicyDet = detPolicies;

  const progById = Object.fromEntries(programs.map((p) => [p.program_id, p]));

  if (state.selectedAgentPolicyId) {
    const p = policies.find((x) => x.policy_id === state.selectedAgentPolicyId);
    if (!p) { state.selectedAgentPolicyId = null; return renderAgentPolicies(); }
    const pr = progById[p.program_id];
    const r = p.rules || {};
    const scope = String(r.applies_to_category || p.policy_category || "SUPPORT").toUpperCase();
    const code = r.catalogue_code || "*";
    const instr = r.agent_instructions || p.description || "—";
    const slabs = Array.isArray(r.slabs) ? r.slabs : [];
    const gating = r.gating_criteria && typeof r.gating_criteria === "object" ? r.gating_criteria : null;
    const programName = p.program_name || pr?.program_name || "—";
    const statusTone = p.status === "ACTIVE" ? "ok" : p.status === "DRAFT" ? "brand" : "muted";
    const tagged = r.tagged_deterministic_policy_code || r.attached_fee_policy_code || null;
    const followUp = Boolean(r.nstp_resolution_outbound_followup);

    body.innerHTML = `
      <article class="policy-detail">
        <div class="policy-back">
          <button class="btn btn-secondary btn-sm" type="button" data-ap-back="1">&#8592; All agent policies</button>
          <span class="muted mono">Policy #${esc(String(p.number || "—"))}</span>
        </div>

        <header class="policy-hero">
          <div>
            <div class="policy-eyebrow">${esc(humanize(p.policy_category || "SUPPORT"))} policy</div>
            <h1 class="policy-title">${esc(p.policy_name || humanize(p.policy_code))}</h1>
            ${p.description ? `<p class="policy-sub">${esc(p.description)}</p>` : ""}
            <div class="policy-meta-line">
              <span>Program <strong>${esc(programName)}</strong></span>
              <span>Code <code>${esc(p.policy_code)}</code></span>
              <span>Version <strong>v${esc(String(p.version))}</strong></span>
            </div>
            <div class="policy-badges">
              ${badge(p.status, statusTone)}
              ${badge("NON-DETERMINISTIC", "muted")}
              ${followUp ? badge("NSTP FOLLOW-UP", "ok") : ""}
            </div>
          </div>
          <div class="policy-hero-actions">
            ${p.status === "DRAFT" ? `<button class="btn btn-sm" type="button" data-ap-activate="${esc(p.policy_id)}">Activate</button>` : ""}
            <button class="btn btn-secondary btn-sm" type="button" data-ap-attach="${esc(p.policy_id)}">Attach to program</button>
          </div>
        </header>

        <section class="policy-kpis" aria-label="Policy summary">
          <div class="policy-kpi"><div class="k">Version</div><div class="v">v${esc(String(p.version))}</div>
            <div class="n">${p.status === "ACTIVE" ? "Live for the program" : "Not live until activated"}</div></div>
          <div class="policy-kpi"><div class="k">Scope</div><div class="v small">${esc(humanize(scope))}</div>
            <div class="n">What the instructions cover</div></div>
          <div class="policy-kpi"><div class="k">Issue type</div><div class="v small">${esc(code === "*" ? "All in scope" : code)}</div>
            <div class="n">Catalogue entry this answers</div></div>
          <div class="policy-kpi"><div class="k">Decision slabs</div><div class="v">${slabs.length}</div>
            <div class="n">${slabs.length ? "Authority bands by amount" : "No amount bands"}</div></div>
        </section>

        <div class="policy-grid">
          <section class="card policy-params">
            <div class="card-head">
              <div>
                <h2>Agent instructions</h2>
                <p class="hint">What the agent follows when this request or complaint is handled.</p>
              </div>
              <span class="muted mono">${esc(humanize(scope))}</span>
            </div>
            <div class="policy-param-body" style="padding:2px 0 14px;white-space:pre-wrap;line-height:1.65;font-size:13.5px;color:var(--ink)">${esc(instr)}</div>

            ${gating ? `<div class="policy-param-note" style="border-top:1px solid var(--border);padding-top:12px">
              <strong style="color:var(--ink)">Gating criteria</strong></div>
              <div class="policy-param-list" style="margin-top:4px">
                ${Object.entries(gating).map(([k, v]) => `
                  <div class="policy-param">
                    <div>
                      <div class="policy-param-name">${esc(humanize(k))}</div>
                      <div class="policy-param-key">${esc(k)}</div>
                    </div>
                    <div class="policy-param-value">${esc(Array.isArray(v) ? v.join(", ") : String(v))}</div>
                  </div>`).join("")}
              </div>` : ""}

            ${slabs.length ? `<div class="policy-param-note" style="border-top:1px solid var(--border);padding-top:12px">
              <strong style="color:var(--ink)">Decision slabs</strong> — the amount bands that decide authority.</div>
              <div class="table-wrap" style="margin-top:8px"><table class="data">
                <thead><tr><th>Label</th><th class="num">Min</th><th class="num">Max</th><th>Action</th><th>Approval team</th></tr></thead>
                <tbody>${slabs.map((sl) => `<tr>
                  <td class="strong">${esc(sl.label || "—")}</td>
                  <td class="num">${sl.min_amount_paise != null ? money(sl.min_amount_paise) : "—"}</td>
                  <td class="num">${sl.max_amount_paise != null ? money(sl.max_amount_paise) : "No cap"}</td>
                  <td>${badge(sl.action || "—", sl.action === "AUTO_RESOLVE" ? "ok" : "warn")}</td>
                  <td class="mono">${esc(sl.approval_team || "STP (auto)")}</td>
                </tr>`).join("")}</tbody>
              </table></div>` : ""}

            ${r.nstp_followup_message_hint ? `<div class="policy-param-note" style="border-top:1px solid var(--border);padding-top:12px">
              <strong style="color:var(--ink)">Follow-up call script</strong>
              <div style="margin-top:4px">${esc(r.nstp_followup_message_hint)}</div></div>` : ""}
          </section>

          <aside class="card policy-identity">
            <div class="card-head"><div><h2>Identity</h2>
              <p class="hint">Where this version sits in the program's agent policy set.</p></div></div>
            <div class="policy-identity-row"><span class="k">Program</span><span class="v">${esc(programName)}</span></div>
            <div class="policy-identity-row"><span class="k">Category</span><span class="v">${esc(humanize(p.policy_category || "SUPPORT"))}</span></div>
            <div class="policy-identity-row"><span class="k">Scope</span><span class="v">${esc(humanize(scope))}</span></div>
            <div class="policy-identity-row"><span class="k">Issue type</span><span class="v">${esc(code)}</span></div>
            <div class="policy-identity-row"><span class="k">Version</span><span class="v">v${esc(String(p.version))}</span></div>
            <div class="policy-identity-row"><span class="k">Tagged deterministic policy</span><span class="v">${esc(tagged || "None")}</span></div>
            <div class="policy-identity-row"><span class="k">NSTP follow-up</span><span class="v">${followUp ? "Enabled" : "Disabled"}</span></div>
            <div class="policy-identity-row"><span class="k">Updated</span><span class="v">${p.updated_at ? shortDateTime(p.updated_at) : (p.created_at ? shortDateTime(p.created_at) : "—")}</span></div>
            <div class="policy-identity-note">Agent policies hold instructions and authority bands. The deterministic
              values they reference live in their own versioned policies.</div>
          </aside>
        </div>

        <details class="policy-raw">
          <summary>Raw JSON rule definition</summary>
          <pre>${esc(JSON.stringify(r, null, 2))}</pre>
        </details>
      </article>`;
    return;
  }

  const progFilter = state.apProgFilter || "";
  const statusFilter = state.apStatusFilter || "";
  const searchQ = (state.apSearch || "").trim().toLowerCase();

  const filtered = policies.filter((p) => {
    if (progFilter && p.program_id !== progFilter) return false;
    if (statusFilter && p.status !== statusFilter) return false;
    if (searchQ) {
      const hay = [
        p.policy_name, p.policy_code, p.policy_category, p.program_name,
        p.rules?.catalogue_code, p.rules?.applies_to_category, p.rules?.agent_instructions,
      ].join(" ").toLowerCase();
      if (!searchQ.split(/\s+/).every((t) => hay.includes(t))) return false;
    }
    return true;
  });

  const activeCount = policies.filter((p) => p.status === "ACTIVE").length;
  const draftCount = policies.filter((p) => p.status === "DRAFT").length;
  const coveredProgs = new Set(policies.map((p) => p.program_id).filter(Boolean)).size;
  const showCreate = Boolean(state.apShowCreate);
  const defaultProg = state.apCreateProg || programs[0]?.program_id || "";
  const detForProg = detPolicies.filter((d) => !defaultProg || d.program_id === defaultProg);

  body.innerHTML = `
    <div class="kpis">
      <div class="kpi"><span class="l">Agent Policies</span><span class="v">${policies.length}</span><span class="n">Support, waiver &amp; agentic rules</span></div>
      <div class="kpi ok"><span class="l">Active Live</span><span class="v">${activeCount}</span><span class="n">Injected into live agent prompts</span></div>
      <div class="kpi ${draftCount ? "warn" : ""}"><span class="l">Draft / Pending</span><span class="v">${draftCount}</span><span class="n">Ready for checker activation</span></div>
      <div class="kpi"><span class="l">Programs Covered</span><span class="v">${coveredProgs} / ${programs.length}</span><span class="n">Attached across card programs</span></div>
    </div>

    ${showCreate ? `
      <div class="card" style="margin-bottom:16px;border:1.5px solid var(--brand)">
        <div class="card-head">
          <div>
            <h2>New Agent Policy &amp; Program Attachment</h2>
            <p class="hint">Define agent instructions, upfront disclosures, or support guardrails and attach directly to a program.</p>
          </div>
          <button class="btn btn-quiet btn-sm" type="button" data-ap-toggle-create="0">Close</button>
        </div>
        <form id="ap-create-form" class="form-grid">
          <div class="field">
            <label for="ap-program">Attach to Program</label>
            <select id="ap-program" name="program_id" required>
              ${programs.map((pr) => `<option value="${esc(pr.program_id)}" ${pr.program_id === defaultProg ? "selected" : ""}>${esc(pr.program_name)} (${esc(pr.programme_code)})</option>`).join("")}
            </select>
          </div>
          <div class="field">
            <label for="ap-scope">Applies To Scope</label>
            <select id="ap-scope" name="applies_to_category" required>
              <option value="SUPPORT">Support (Service Requests)</option>
              <option value="QUERIES">Queries (Direct API Fetch)</option>
              <option value="COMPLAINTS">Complaints &amp; Disputes</option>
            </select>
          </div>
          <div class="field">
            <label for="ap-cat-code">Specific Issue Type</label>
            <select id="ap-cat-code" name="catalogue_code" required>
              <option value="*">All Issue Types (*)</option>
              ${catalogue.map((c) => `<option value="${esc(c.code)}">${esc(c.name)} (${esc(c.code)} · ${esc(c.category)})</option>`).join("")}
            </select>
          </div>
          <div class="field">
            <label for="ap-det-code">Tagged Deterministic Policy (Optional)</label>
            <select id="ap-det-code" name="tagged_deterministic_policy_code">
              <option value="">None (Standalone Agent Instruction)</option>
              ${detForProg.map((d) => `<option value="${esc(d.policy_code)}">${esc(d.policy_name)} (${esc(d.policy_code)})</option>`).join("")}
            </select>
          </div>
          <div class="field">
            <label for="ap-name">Policy Name</label>
            <input id="ap-name" name="policy_name" required placeholder="e.g. Card Replacement Upfront Fee Disclosure" />
          </div>
          <div class="field">
            <label for="ap-code">Policy Code</label>
            <input id="ap-code" name="policy_code" required placeholder="e.g. SUP_CARD_REPLACEMENT_FEE_DISC" />
          </div>
          <div class="field full">
            <label for="ap-instr">Agent Instructions</label>
            <textarea id="ap-instr" name="agent_instructions" rows="3" required placeholder="Exact instructions the voice/text agent must follow (e.g., disclose applicable replacement/conversion/foreclosure fee + GST upfront and obtain confirmation before proceeding)."></textarea>
          </div>
          <div class="field full" style="background:var(--paper);padding:10px 12px;border-radius:8px;border:1px solid var(--line)">
            <label style="display:flex;align-items:center;gap:8px;cursor:pointer;font-weight:600">
              <input type="checkbox" id="ap-nstp-followup" name="nstp_resolution_outbound_followup" value="1" />
              Trigger outbound follow-up campaign call when an NSTP request is approved or rejected
            </label>
            <input id="ap-nstp-hint" name="nstp_followup_message_hint" style="margin-top:8px" placeholder="Optional follow-up call script hint (e.g., Inform customer warmly of their waiver/card decision and next steps)" />
          </div>
          <div class="full" style="display:flex;justify-content:flex-end;gap:8px">
            <button class="btn btn-secondary btn-sm" type="button" data-ap-toggle-create="0">Cancel</button>
            <button class="btn" type="submit">Create &amp; Attach Policy</button>
          </div>
        </form>
      </div>` : ""}

    <div class="card" style="padding:0;overflow:hidden">
      <div class="toolbar" style="padding:12px 14px;border-bottom:1px solid var(--line);gap:8px;flex-wrap:wrap">
        <input id="ap-search" class="grow" type="search" value="${esc(state.apSearch || "")}" placeholder="Search agent policy name, code, issue type, or instructions…" autocomplete="off" />
        <select id="ap-filter-prog" aria-label="Filter by program">
          <option value="">All Programs (${programs.length})</option>
          ${programs.map((pr) => `<option value="${esc(pr.program_id)}" ${progFilter === pr.program_id ? "selected" : ""}>${esc(pr.program_name)}</option>`).join("")}
        </select>
        <select id="ap-filter-status" aria-label="Filter by status">
          <option value="">All Statuses</option>
          <option value="ACTIVE" ${statusFilter === "ACTIVE" ? "selected" : ""}>Active</option>
          <option value="DRAFT" ${statusFilter === "DRAFT" ? "selected" : ""}>Draft</option>
        </select>
        <button class="btn btn-sm" type="button" data-ap-toggle-create="1">+ New Agent Policy</button>
      </div>
      <div class="table-wrap"><table class="data">
        <thead><tr>
          <th>Policy</th>
          <th style="white-space:nowrap">Attached Program</th>
          <th style="white-space:nowrap">Scope &amp; Issue Type</th>
          <th>Agent Instructions</th>
          <th style="white-space:nowrap">Status</th>
          <th style="white-space:nowrap">Actions</th>
        </tr></thead>
        <tbody>${filtered.map((p) => {
          const pr = progById[p.program_id];
          const scope = p.rules?.applies_to_category || p.policy_category || "SUPPORT";
          const code = p.rules?.catalogue_code || "*";
          const instr = p.rules?.agent_instructions || p.description || "—";
          return `<tr class="row-link" data-ap-view="${esc(p.policy_id)}">
            <td><div class="strong">${esc(p.policy_name || humanize(p.policy_code))}</div><div class="muted mono" style="font-size:11px">${esc(p.policy_code)} · v${p.version}</div></td>
            <td style="white-space:nowrap"><a href="#/programs" class="entity-link" data-open-program="1" data-stop="1">${esc(p.program_name || pr?.program_name || "—")}</a></td>
            <td style="white-space:nowrap">${badge(humanize(scope), "info")}${p.rules?.nstp_resolution_outbound_followup ? ` ${badge("NSTP Follow-Up Call", "ok")}` : ""}<div class="muted mono" style="font-size:11px;margin-top:3px">${esc(code)}</div></td>
            <td style="min-width:220px;font-size:12.5px">${esc(String(instr).slice(0, 140))}${String(instr).length > 140 ? "…" : ""}</td>
            <td style="white-space:nowrap">${badge(p.status, p.status === "ACTIVE" ? "ok" : "warn")}</td>
            <td style="white-space:nowrap">
              <div class="btn-row" data-stop="1">
                <button class="btn btn-secondary btn-sm" type="button" data-ap-view="${esc(p.policy_id)}">View</button>
                ${p.status === "DRAFT" ? `<button class="btn btn-sm" type="button" data-ap-activate="${esc(p.policy_id)}">Activate</button>` : ""}
                <button class="btn btn-secondary btn-sm" type="button" data-ap-attach="${esc(p.policy_id)}">Attach to Program</button>
              </div>
            </td>
          </tr>`;
        }).join("")
          || `<tr><td colspan="6" class="muted" style="padding:16px">No agent policies configured yet. Click "+ New Agent Policy" to add one and attach it to a program.</td></tr>`}</tbody>
      </table></div>
    </div>`;
};

document.addEventListener("click", async (e) => {
  const apBack = e.target.closest("[data-ap-back]");
  if (apBack) {
    state.selectedAgentPolicyId = null;
    renderAgentPolicies();
    return;
  }
  const apView = e.target.closest("[data-ap-view]");
  if (apView && !e.target.closest("[data-ap-activate],[data-ap-attach],[data-open-program]")) {
    state.selectedAgentPolicyId = apView.dataset.apView;
    renderAgentPolicies();
    return;
  }
  const tog = e.target.closest("[data-ap-toggle-create]");
  if (tog) {
    state.apShowCreate = tog.dataset.apToggleCreate === "1";
    renderAgentPolicies();
    return;
  }
  const act = e.target.closest("[data-ap-activate]");
  if (act) {
    try {
      await api(`${CMS}/policies/${encodeURIComponent(act.dataset.apActivate)}/activate`, { method: "POST" });
      toast("Agent policy activated and live in agent prompts.", "ok");
      renderAgentPolicies();
    } catch (err) { toast(err.message || "Activation failed.", "error"); }
    return;
  }
  const att = e.target.closest("[data-ap-attach]");
  if (att) {
    const src = (state.agentPolicies || []).find((p) => p.policy_id === att.dataset.apAttach);
    if (!src) return;
    const otherProgs = (state.agentPolicyPrograms || []).filter((pr) => pr.program_id !== src.program_id);
    if (!otherProgs.length) { toast("No other programs available to attach.", "warn"); return; }
    const targetProg = otherProgs[0];
    try {
      await api(`${CMS}/policies`, {
        method: "POST",
        body: {
          program_id: targetProg.program_id,
          policy_category: src.policy_category || "SUPPORT",
          policy_code: src.policy_code,
          policy_name: src.policy_name,
          description: src.description || "",
          rules: src.rules || {},
        },
      });
      toast(`Attached copy of "${src.policy_name}" to ${targetProg.program_name} (Draft).`, "ok");
      renderAgentPolicies();
    } catch (err) { toast(err.message || "Attach failed.", "error"); }
  }
});

document.addEventListener("input", (e) => {
  if (e.target.id === "ap-search") { state.apSearch = e.target.value; renderAgentPolicies(); }
});
document.addEventListener("change", (e) => {
  if (e.target.id === "ap-filter-prog") { state.apProgFilter = e.target.value; renderAgentPolicies(); }
  if (e.target.id === "ap-filter-status") { state.apStatusFilter = e.target.value; renderAgentPolicies(); }
  if (e.target.id === "ap-program") { state.apCreateProg = e.target.value; }
});
document.addEventListener("submit", async (e) => {
  const form = e.target.closest("#ap-create-form");
  if (!form) return;
  e.preventDefault();
  const fd = new FormData(form);
  const rules = {
    applies_to_category: String(fd.get("applies_to_category") || "SUPPORT"),
    catalogue_code: String(fd.get("catalogue_code") || "*"),
    agent_instructions: String(fd.get("agent_instructions") || "").trim(),
    nstp_resolution_outbound_followup: Boolean(form.querySelector("#ap-nstp-followup")?.checked),
  };
  const hint = String(fd.get("nstp_followup_message_hint") || "").trim();
  if (hint) rules.nstp_followup_message_hint = hint;
  const detCode = String(fd.get("tagged_deterministic_policy_code") || "").trim();
  if (detCode) rules.tagged_deterministic_policy_code = detCode;
  try {
    await api(`${CMS}/policies`, {
      method: "POST",
      body: {
        program_id: String(fd.get("program_id") || ""),
        policy_category: "SUPPORT",
        policy_code: String(fd.get("policy_code") || "").trim().toUpperCase(),
        policy_name: String(fd.get("policy_name") || "").trim(),
        description: rules.agent_instructions.slice(0, 240),
        rules,
      },
    });
    state.apShowCreate = false;
    toast("Agent policy created and attached to program (Draft — click Activate to push live).", "ok");
    renderAgentPolicies();
  } catch (err) {
    toast(err.message || "Failed to create agent policy.", "error");
  }
});

/* ---------------- Access control: matrix & change log ---------------- */

const _renderAdmin = renderAdmin;
renderAdmin = async function renderAdminWB() {
  await _renderAdmin();
  const host = $("#admin-body");
  const tabs = host?.querySelector(".tabs");
  if (!tabs || !canFeature("admin", "manage_access")) return;
  tabs.insertAdjacentHTML("beforeend", `
    <button class="tab ${state.adminTab === "matrix" ? "is-active" : ""}" data-admin-tab="matrix">Permission matrix</button>
    <button class="tab ${state.adminTab === "changelog" ? "is-active" : ""}" data-admin-tab="changelog">Change log</button>`);
  if (state.adminTab === "matrix") {
    tabs.querySelectorAll(".tab").forEach((t) => t.classList.toggle("is-active", t.dataset.adminTab === "matrix"));
    const roles = state.adminRoles || []; const mods = state.adminModules || [];
    const groups = ["work", "configure", "monitor", "sandbox"];
    host.innerHTML = tabs.outerHTML + `<div class="card"><div class="card-head"><div><h2>Permission matrix</h2><p class="hint">Hover a cell to see the features.</p></div></div>
      <div class="table-wrap"><table class="data matrix"><thead><tr><th>Module</th>${roles.map((r) => `<th>${esc(r.role_name)}</th>`).join("")}</tr></thead>
      <tbody>${groups.map((g) => {
        const ms = mods.filter((m) => m.dashboard === g);
        if (!ms.length) return "";
        return `<tr><td colspan="${roles.length + 1}" class="stat-label" style="background:var(--surface-subtle)">${esc(humanize(g))}</td></tr>` + ms.map((m) => `<tr><td><strong>${esc(m.label)}</strong></td>${roles.map((r) => {
          const p = r.permissions?.[m.key];
          if (!p?.enabled) return `<td><span class="cross" aria-label="No access">—</span></td>`;
          const feats = (m.features || []).filter((f) => p.features?.[f.key]);
          return `<td title="${esc(feats.map((f) => f.label).join(", ") || "Open only")}"><span class="tick" aria-label="Access">✓</span>${(m.features || []).length ? ` <span class="muted" style="font-size:11px">${feats.length}/${m.features.length}</span>` : ""}</td>`;
        }).join("")}</tr>`).join("");
      }).join("")}</tbody></table></div></div>`;
  } else if (state.adminTab === "changelog") {
    tabs.querySelectorAll(".tab").forEach((t) => t.classList.toggle("is-active", t.dataset.adminTab === "changelog"));
    const ev = await api(`${CMS}/audit/events?group=Access&limit=200`).catch(() => ({ items: [] }));
    state.auditEvents = ev.items || [];
    host.innerHTML = tabs.outerHTML + `<div class="card" style="padding:0"><div class="card-head" style="padding:14px 16px 0"><h2>Access change log</h2><span class="muted mono">${state.auditEvents.length}</span></div>
      <div class="table-wrap"><table class="data"><thead><tr><th>When</th><th>By</th><th>Change</th><th>Details</th></tr></thead>
      <tbody>${state.auditEvents.map((x, i) => `<tr class="row-link" tabindex="0" data-audit-idx="${i}"><td class="muted">${shortDateTime(x.created_at)}</td><td class="mono">${esc(x.actor)}</td>
        <td class="strong">${esc(humanize(x.operation_type))}</td><td class="mono muted" style="max-width:420px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(JSON.stringify(x.payload || {}))}</td></tr>`).join("")
        || `<tr><td colspan="4">${emptyCta({ icon: "key", title: "No access changes yet", text: "Creating or editing users, roles and teams is recorded here." })}</td></tr>`}</tbody></table></div></div>`;
  }
};

/* ---------------- Account blocks: client-wide query ---------------- */

const _renderBlocks = renderBlocks;
renderBlocks = async function renderBlocksWB() {
  if (state.blocksSelectedAccountId) return _renderBlocks();
  if (state.view !== "blocks") return;
  const body = $("#blocks-body");
  body.innerHTML = skeleton("kpis") + skeleton("table", 6);
  try {
    const f = state.blockFilters || (state.blockFilters = { status: "ACTIVE" });
    const q = new URLSearchParams();
    for (const k of ["status", "level", "q"]) if (f[k]) q.set(k, f[k]);
    const data = await api(`${CMS}/block-codes/applied?${q}`);
    const top = Object.entries(data.by_alias || {}).sort((a, b) => b[1] - a[1]).slice(0, 4);
    body.innerHTML = `
      <div class="kpis">
        <div class="kpi"><span class="l">${f.status === "ACTIVE" ? "Active blocks" : "Blocks"}</span><span class="v">${data.count}</span><span class="n">on ${data.accounts} accounts</span></div>
        ${top.map(([a, n]) => `<button class="kpi" data-block-q="${esc(a)}"><span class="l">${esc(humanize(a))}</span><span class="v">${n}</span><span class="n">accounts</span></button>`).join("")}
      </div>
      <div class="card" style="padding:0">
        <form data-form="x-block-filter" class="toolbar" style="padding:12px 14px 0">
          <input class="grow" name="q" value="${esc(f.q || "")}" placeholder="Search customer, account, block code, reason…" aria-label="Search blocks" />
          <select name="level" aria-label="Level"><option value="">Account &amp; card</option><option value="ACCOUNT" ${f.level === "ACCOUNT" ? "selected" : ""}>Account</option><option value="CARD" ${f.level === "CARD" ? "selected" : ""}>Card</option></select>
          <select name="status" aria-label="Status"><option value="ACTIVE" ${f.status === "ACTIVE" ? "selected" : ""}>Active</option><option value="" ${!f.status ? "selected" : ""}>Including removed</option></select>
          <button class="btn btn-sm" type="submit">Apply</button>
        </form>
        <div class="table-wrap" style="margin-top:8px"><table class="data">
          <thead><tr><th>Account</th><th>Block</th><th>Level</th><th>Restricts</th><th>Applied</th><th>Reason</th><th></th></tr></thead>
          <tbody>${data.items.map((b) => `<tr class="${b.type === "PERMANENT" ? "row-overdue" : ""}">
            <td><a href="#/support/${esc(b.account_id)}" data-open-acct="${esc(b.account_id)}" class="strong">${esc(b.customer_name)}</a><div class="muted mono" style="font-size:11px">#${esc(b.account_number)}</div></td>
            <td><div class="strong">${esc(humanize(b.alias))}</div>${badge(b.type, b.type === "PERMANENT" ? "bad" : "warn")} ${b.status !== "ACTIVE" ? badge("REMOVED", "plain") : ""}</td>
            <td>${esc(humanize(b.level))}${b.card_id ? `<div class="muted mono" style="font-size:11px">${esc(b.card_id.slice(0, 12))}…</div>` : ""}</td>
            <td style="max-width:260px"><div class="chips">${b.restricted.slice(0, 4).map((r) => `<span class="badge plain">${esc(humanize(r))}</span>`).join("")}${b.restricted.length > 4 ? `<span class="muted" title="${esc(b.restricted.map(humanize).join(", "))}">+${b.restricted.length - 4}</span>` : ""}</div></td>
            <td>${shortDateTime(b.applied_at)}<div class="muted" style="font-size:11px">${esc(b.applied_by)} · ${esc(humanize(b.entry_event))}</div></td>
            <td class="muted">${esc(b.reason || "—")}</td>
            <td><button class="btn btn-secondary btn-sm" data-block-manage="${esc(b.account_id)}">Manage</button></td></tr>`).join("")
            || `<tr><td colspan="7">${emptyCta({ icon: "lock", title: "No blocked accounts", text: "Blocks applied by delinquency, fraud or operators show up here." })}</td></tr>`}</tbody>
        </table></div>
      </div>`;
  } catch (e) { body.innerHTML = errorCard(e, "blocks"); }
};
VIEW_LOADERS.blocks = () => { if (!state.actorSwitching) state.blocksSelectedAccountId = null; renderBlocks(); };
VIEW_LOADERS.operations = () => { state.opsPending = state.opsPending || null; renderOperations(); };

document.addEventListener("click", (e) => {
  const m = e.target.closest("[data-block-manage]");
  if (m) { state.blocksSelectedAccountId = m.dataset.blockManage; renderBlocks(); return; }
  const bq = e.target.closest("[data-block-q]");
  if (bq) { state.blockFilters = { ...(state.blockFilters || {}), q: bq.dataset.blockQ }; renderBlocks(); }
});

/* ---------------- enhancement forms ---------------- */

window.handleEnhanceForm = async function handleEnhanceForm(kind, data, form) {
  const acc = state.accountId;
  const done = async (msg, refreshAcct = true) => { closeModal(); if (msg) toast(msg, "ok"); if (refreshAcct && acc) await refresh(); };
  switch (kind) {
    case "x-txn-filter":
      state.txFilters = Object.fromEntries(Object.entries(data).filter(([, v]) => v));
      state.txPage = 1;
      return renderAccountPanel();
    case "x-block-filter":
      state.blockFilters = { status: data.status, level: data.level, q: data.q };
      return renderBlocks();
    case "x-a360-payment-link": {
      const amount = rupeesToPaise(data.amount_inr);
      if (!amount) { toast("Enter an amount.", "error"); return; }
      const out = await raiseSR("PAYMENT_LINK", { amount_paise: amount, reason: data.reason || "Collection payment link" }, "Payment link sent to registered email");
      closeModal();
      return showModal("Payment link sent", out);
    }
    case "x-a360-post-payment": {
      const amount = rupeesToPaise(data.amount);
      const { confirmed } = await confirmDialog({ title: "Post payment", message: `Post ${money(amount)} via ${data.channel} and apportion it now?`, confirmLabel: `Post ${money(amount)}` });
      if (!confirmed) return;
      const out = await api(`${CMS}/accounts/${acc}/repayments`, { method: "POST", body: { amount_paise: amount, channel: data.channel, external_ref: data.external_ref || null } });
      await done(null);
      const alloc = out.allocation || out;
      return showHtmlModal("Payment posted", `<div class="effect-box">
        <div class="list-row"><span class="k">Received</span><span class="v strong">${money(amount)}</span></div>
        <div class="list-row"><span class="k">Apportioned</span><span class="v">${money(alloc.allocated_paise ?? amount)}</span></div>
        ${alloc.surplus_paise ? `<div class="list-row"><span class="k">To surplus</span><span class="v">${money(alloc.surplus_paise)}</span></div>` : ""}
        <div class="list-row"><span class="k">New outstanding</span><span class="v strong">${money(out.balance?.total_outstanding_paise)}</span></div>
        <div class="list-row"><span class="k">Operation</span><span class="v mono">${esc(out.operation_id || "")}</span></div></div>
        <p class="hint">See the full split in the Apportionment tab.</p>`);
    }
    case "x-a360-emi-convert": {
      const ids = Array.from(form.querySelectorAll("[name=entry_ids]:checked")).map((x) => x.value);
      if (!ids.length) { toast("Pick at least one purchase.", "error"); return; }
      const quote = await api(`${CMS}/accounts/${acc}/loans/quotes`, { method: "POST", body: { entry_ids: ids, tenure_months: Number(data.tenure_months) } });
      const q = { ...(quote.payload || {}), quote_id: quote.quote_id, expires_at: quote.expires_at };
      const { confirmed } = await confirmDialog({
        title: "Confirm EMI conversion", message: `Convert ${money(q.principal_paise)} over ${q.tenure_months} months? Quote valid until ${shortDateTime(q.expires_at)}.`,
        detailHtml: `<div class="effect-box">
          <div class="list-row"><span class="k">Monthly instalment</span><span class="v strong">${money(q.emi_amount_paise)}</span></div>
          <div class="list-row"><span class="k">Interest rate</span><span class="v">${q.roi_bp != null ? `${(q.roi_bp / 100).toFixed(2)}% p.a.` : "—"}</span></div>
          <div class="list-row"><span class="k">Total interest</span><span class="v">${money(q.total_interest_paise)}</span></div>
          <div class="list-row"><span class="k">GST on interest</span><span class="v">${money(q.gst_on_interest_paise)}</span></div>
          <div class="list-row"><span class="k">Total payable</span><span class="v strong">${money(q.total_payable_paise)}</span></div></div>`,
        confirmLabel: "Convert to EMI",
      });
      if (!confirmed) return;
      const out = await raiseSR("LOAN_CONVERSION", { quote_id: q.quote_id, entry_ids: ids, tenure_months: Number(data.tenure_months) }, "EMI conversion from Account 360");
      srResultToast(out, "Converted to EMI");
      return done(null);
    }
    case "x-a360-limit-decrease": {
      const out = await raiseSR("LIMIT_DECREASE", { requested_limit_paise: rupeesToPaise(data.new_limit), reason: data.reason }, data.reason);
      srResultToast(out, "Credit limit decreased");
      return done(null);
    }
    case "x-a360-statement": {
      const out = await api(`${CMS}/bills/${data.bill_id}/email`, { method: "POST", body: {} });
      const c = out.communication || out;
      closeModal();
      toast(c.delivery_status === "BOUNCED" ? `Bounced: ${c.failure_reason || "no e-mail on file"}` : `Statement e-mailed to ${c.recipient}.`, c.delivery_status === "BOUNCED" ? "error" : "ok");
      if (state.accountTab === "bills") renderAccountPanel();
      return;
    }
    case "x-a360-contact-update": {
      const otp = await api(`${CMS}/accounts/${state.accountId}/otp/email-change`, { method: "POST", body: { email: data.email } });
      return showHtmlModal("Enter the code", `<form data-form="x-a360-email-otp" class="form-grid">
        <p class="hint full">Ask the customer for the 6-digit code sent to ${esc(otp.sent_to)}. It expires in ${Math.round(otp.expires_in_seconds / 60)} minutes.${otp.dev_code ? ` <span class="muted">Test code: ${esc(otp.dev_code)}</span>` : ""}</p>
        <input type="hidden" name="challenge_id" value="${esc(otp.challenge_id)}" />
        <input type="hidden" name="email" value="${esc(data.email)}" />
        <div class="field"><label for="otp-c">Code</label><input id="otp-c" name="code" required inputmode="numeric" pattern="[0-9]{6}" maxlength="6" autocomplete="one-time-code" /></div>
        <div class="full"><button class="btn" type="submit">Verify and change e-mail</button></div></form>`);
    }
    case "x-a360-email-otp": {
      await api(`${CMS}/accounts/${state.accountId}/otp/email-change/verify`, { method: "POST", body: { challenge_id: data.challenge_id, code: data.code, email: data.email } });
      const out = await raiseSR("CONTACT_UPDATE", { email: data.email, otp_challenge_id: data.challenge_id }, "E-mail changed after code check");
      srResultToast(out, `E-mail changed to ${data.email}`);
      return done(null);
    }
    case "x-a360-address-change": {
      const out = await raiseSR("ADDRESS_CHANGE", data, `${humanize(data.address_type)} address updated`);
      srResultToast(out, "Address updated");
      return done(null);
    }
    case "x-a360-card-upgrade": {
      const out = await raiseSR("CARD_UPGRADE", { card_id: data.card_id, target_variant: data.target_variant, reason: "Customer requested upgrade" }, `Upgrade to ${humanize(data.target_variant)}`);
      srResultToast(out, `Card upgrade to ${humanize(data.target_variant)}`);
      return done(null);
    }
    case "x-a360-usage-switch": {
      const on = data.enabled === "true";
      const out = await raiseSR("DOMESTIC_INTL_USAGE", { scope: data.scope, enabled: on, card_id: data.card_id || null, reason: "Requested from Account 360" }, `${humanize(data.scope)} usage ${on ? "on" : "off"}`);
      srResultToast(out, `${humanize(data.scope)} usage switched ${on ? "on" : "off"}`);
      return done(null);
    }
    case "x-a360-statement-retrigger": {
      const out = await raiseSR("STATEMENT_RETRIGGER", { bill_id: data.bill_id, reason: "Customer asked for the statement again" }, "Statement re-sent");
      const r = srResultToast(out, "Statement re-sent");
      await done(null, false);
      const p = r?.response_payload; if (p?.delivery_status === "BOUNCED") toast("The e-mail bounced: no address on file.", "error");
      if (state.accountTab === "bills") renderAccountPanel();
      return;
    }
    case "x-a360-ots": {
      const os = c360OS();
      const waiver = rupeesToPaise(data.waiver);
      const out = await raiseSR("ONE_TIME_SETTLEMENT", { waiver_amount_paise: waiver, settlement_amount_paise: Math.max(100, os - waiver), payment_due_date: data.payment_due_date, reason: data.reason }, data.reason);
      srResultToast(out, "Settlement raised");
      return done(null);
    }
    case "x-a360-card-pin": {
      const out = await raiseSR("CARD_PIN_RESET", { card_id: data.card_id }, "PIN-set link requested");
      const r = srResultToast(out, "PIN-set link sent");
      await done(null, false);
      if (r?.response_payload?.sent_to) toast(`PIN-set link sent to ${r.response_payload.sent_to}.`, "ok");
      return;
    }
    case "x-a360-card-lock": {
      const out = await raiseSR("CARD_BLOCK", { card_id: data.card_id, mode: "TEMPORARY", reason: data.reason || "Card locked" }, data.reason || "Card locked");
      srResultToast(out, "Card locked");
      return done(null);
    }
    case "x-a360-card-unlock": {
      const out = await raiseSR("CARD_UNBLOCK", { card_id: data.card_id, reason: data.reason }, data.reason);
      srResultToast(out, "Unlock requested");
      return done(null);
    }
    case "x-a360-rewards-redeem": {
      const out = await api(`${CMS}/accounts/${acc}/rewards/redeem`, { method: "POST", body: { points: Number(data.points) } });
      await done(`${Number(data.points).toLocaleString("en-IN")} points redeemed as ${money(out.cash_value_paise)} statement credit.`);
      return;
    }
    case "x-outbound-call": {
      const res = await api(`${CMS}/unhold/campaigns/tasks/${form.dataset.task}/call`, { method: "POST", body: { customer_response: data.customer_response } });
      const turn = res.agent_turn || {};
      showHtmlModal("Call result", `<div class="transcript">
          <div class="bubble CUSTOMER">${esc(data.customer_response)}</div>
          <div class="bubble AGENT">${esc(turn.reply || "")}</div></div>
        ${(turn.tool_traces || []).length ? `<h3 style="margin:12px 0 6px">What the agent did</h3><div class="timeline">${turn.tool_traces.map((tr) => `<div class="tl-item ${tr.result?.ok === false ? "" : "ok"}"><div class="tl-title mono">${esc(tr.tool)}</div><div class="tl-meta">${esc(tr.result?.message || tr.result?.summary || tr.result?.task_status || tr.result?.status || (tr.result?.ok ? "ok" : ""))}</div></div>`).join("")}</div>` : ""}
        ${confidenceLine(turn.confidence)}
        <p class="hint" style="margin-top:10px">Task status: ${badge(res.task?.status || "—")}</p>`);
      refreshOutboundViews();
      return;
    }
    case "x-outbound-bank": {
      const out = await api(`${CMS}/unhold/campaigns/tasks/${form.dataset.task}/beneficiary`, { method: "POST", body: { ...data, ifsc_code: (data.ifsc_code || "").toUpperCase() } });
      closeModal();
      toast(`Saved ${out.bank_name} ${out.account_masked}; refund request #${out.request_number} raised for ${money(out.amount_paise)}.`, "ok");
      refreshOutboundViews();
      return;
    }
    case "x-dispute-form": {
      const body = { reason_code: data.reason_code, description: data.description, card_in_possession: !!form.querySelector("[name=card_in_possession]").checked, merchant_contacted: !!form.querySelector("[name=merchant_contacted]").checked, merchant_contact_date: data.merchant_contact_date || null };
      await api(`${CMS}/disputes/${form.dataset.dispute}/form`, { method: "POST", body });
      closeModal(); toast("Dispute form submitted.", "ok");
      refreshOutboundViews();
      return;
    }
    case "x-tx-refund": {
      const amount = rupeesToPaise(data.amount);
      await api(`${CMS}/settlements/${data.settlement_id}/refund`, { method: "POST", body: { amount_paise: amount, reason: data.reason } });
      return done(`Refund of ${money(amount)} posted.`);
    }
    case "x-sr-assign": {
      const id = form.dataset.requestId;
      await api(`${CRM}/service-requests/${id}/assign`, { method: "POST", body: { team_id: data.team_id || null, assigned_to: data.assigned_to || null, clear_assignee: !data.assigned_to } });
      toast("Ownership updated.", "ok");
      await loadRequests(); return openRequest(id);
    }
    case "x-sr-escalate": {
      const id = form.dataset.requestId;
      await api(`${CRM}/service-requests/${id}/escalate`, { method: "POST", body: { reason: data.reason } });
      toast("Escalated: priority raised and SLA tightened.", "ok");
      await loadRequests(); return openRequest(id);
    }
    case "x-policy-draft": {
      const pol = (state.policies || []).find((p) => p.policy_id === form.dataset.policyId);
      let rules;
      try { rules = collectRules(form); } catch { toast("One of the JSON fields is not valid JSON.", "error"); return; }
      const out = await api(`${CMS}/programs/${encodeURIComponent(pol.program_id || state.policyProgram)}/policies`, {
        method: "POST", body: { policy_category: pol.policy_category, policy_code: pol.policy_code, policy_name: pol.policy_name, rules, effective_from: data.effective_from, description: data.description },
      });
      const np = out.policy || out;
      toast(`Draft v${np.version} saved. Another approver must activate it.`, "ok");
      state.selectedPolicyId = np.policy_id; state.policyDiffAgainst = pol.policy_id;
      return renderPolicies();
    }
    default:
      toast(`Unhandled form ${kind}`, "error");
  }
};

/* ---------------- boot ---------------- */

boot = async function bootWB() {
  try {
    await loadActorAccess();
    const programs = await api(`${CMS}/programs`);
    if (!programs.items.length) { toast("No program seeded. Run `make reset`.", "error"); return; }
    await loadRecent();
    if (!location.hash || location.hash === "#" || location.hash === "#/" || location.hash === "#/home") {
      history.replaceState(null, "", "#/support");
    }
    await routeFromHash();
    refreshCounts();
  } catch (e) {
    document.querySelectorAll(".view").forEach((v) => v.classList.remove("is-active"));
    $("#view-support")?.classList.add("is-active");
    const sb = $("#support-body");
    if (sb) sb.innerHTML = errorCard({ code: "OFFLINE", message: `Console could not reach the CMS: ${e.message}` }, "support");
  }
};

boot();


/* ---------------- Universal Unhold DLS Dropdown & >5 Type-Ahead Enhancer ---------------- */
(function initUnholdDlsSelects() {
  const MAX_SUGGESTED = 5;

  function closeAllDlsSelects(except = null) {
    document.querySelectorAll(".unhold-select.is-open").forEach((wrap) => {
      if (wrap === except) return;
      wrap.classList.remove("is-open");
      const menu = wrap.querySelector(".unhold-select-menu");
      if (menu) menu.hidden = true;
    });
  }

  function upgradeSelect(sel) {
    if (!sel || sel.dataset.dlsUpgraded === "1" || sel.multiple || sel.size > 1) return;
    sel.dataset.dlsUpgraded = "1";

    const isCompact = !!sel.closest(".topbar, .toolbar, .operator");
    const wrap = document.createElement("div");
    wrap.className = `unhold-select${isCompact ? " is-compact" : ""}`;
    sel.parentNode.insertBefore(wrap, sel);
    wrap.appendChild(sel);

    const trigger = document.createElement("button");
    trigger.type = "button";
    trigger.className = "unhold-select-trigger";
    trigger.setAttribute("aria-haspopup", "listbox");
    trigger.innerHTML = `<span class="unhold-select-label"></span>
      <svg class="unhold-select-chev" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2">
        <path d="M5 8l5 5 5-5" stroke-linecap="round" stroke-linejoin="round"/>
      </svg>`;
    wrap.appendChild(trigger);

    const menu = document.createElement("div");
    menu.className = "unhold-select-menu";
    menu.hidden = true;
    wrap.appendChild(menu);

    const labelEl = trigger.querySelector(".unhold-select-label");
    let activeIdx = -1;

    function syncLabel() {
      const cur = sel.options[sel.selectedIndex];
      labelEl.textContent = cur ? cur.textContent.trim() : "Select…";
    }
    syncLabel();

    function renderMenu(query = "") {
      const opts = Array.from(sel.options).map((o, idx) => ({
        value: o.value,
        text: o.textContent.trim(),
        disabled: o.disabled,
        selected: o.value === sel.value,
        idx,
      }));
      const searchable = opts.length > MAX_SUGGESTED;
      const q = query.trim().toLowerCase();
      let filtered = opts;
      if (q) {
        const tokens = q.split(/\s+/);
        filtered = opts.filter((o) => tokens.every((t) => o.text.toLowerCase().includes(t) || o.value.toLowerCase().includes(t)));
      }
      const truncated = searchable && !q && filtered.length > MAX_SUGGESTED;
      const shown = truncated ? filtered.slice(0, MAX_SUGGESTED) : filtered;

      let searchInput = menu.querySelector(".unhold-select-search");
      if (searchable && !searchInput) {
        menu.innerHTML = `<div class="unhold-select-search-wrap">
            <input type="search" class="unhold-select-search" placeholder="Type to search…" autocomplete="off" />
          </div>
          <div class="unhold-select-list" role="listbox"></div>
          <div class="unhold-select-hint" hidden></div>`;
        searchInput = menu.querySelector(".unhold-select-search");
        searchInput.addEventListener("input", () => {
          activeIdx = 0;
          renderMenu(searchInput.value);
        });
        searchInput.addEventListener("keydown", handleKey);
      } else if (!searchable && !menu.querySelector(".unhold-select-list")) {
        menu.innerHTML = `<div class="unhold-select-list" role="listbox"></div>`;
      }

      const listEl = menu.querySelector(".unhold-select-list");
      listEl.innerHTML = shown.length
        ? shown.map((o, i) => `
            <button type="button" class="unhold-select-opt${o.selected ? " is-selected" : ""}${i === activeIdx ? " is-active" : ""}"
              role="option" data-val="${esc(o.value)}" ${o.disabled ? "disabled" : ""}>
              <span>${esc(o.text)}</span>
              ${o.selected ? `<span aria-hidden="true">&#10003;</span>` : ""}
            </button>`).join("")
        : `<div class="hint" style="padding:10px;text-align:center">No matching options</div>`;

      const hintEl = menu.querySelector(".unhold-select-hint");
      if (hintEl) {
        if (truncated) {
          hintEl.textContent = `Showing top ${MAX_SUGGESTED} of ${opts.length} — type to search all options`;
          hintEl.hidden = false;
        } else if (searchable && q) {
          hintEl.textContent = `${shown.length} of ${opts.length} matching`;
          hintEl.hidden = false;
        } else {
          hintEl.hidden = true;
        }
      }

      listEl.querySelectorAll(".unhold-select-opt").forEach((btn) => {
        btn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          selectValue(btn.dataset.val);
        });
      });
    }

    function selectValue(val) {
      const changed = sel.value !== val;
      sel.value = val;
      syncLabel();
      closeAllDlsSelects();
      if (changed) {
        queueMicrotask(() => sel.dispatchEvent(new Event("change", { bubbles: true })));
      }
    }

    function handleKey(ev) {
      const items = Array.from(menu.querySelectorAll(".unhold-select-opt:not([disabled])"));
      if (ev.key === "Escape") {
        ev.preventDefault();
        closeAllDlsSelects();
        trigger.focus();
        return;
      }
      if (ev.key === "ArrowDown") {
        ev.preventDefault();
        activeIdx = Math.min(items.length - 1, activeIdx + 1);
        items.forEach((el, i) => el.classList.toggle("is-active", i === activeIdx));
        items[activeIdx]?.scrollIntoView({ block: "nearest" });
      } else if (ev.key === "ArrowUp") {
        ev.preventDefault();
        activeIdx = Math.max(0, activeIdx - 1);
        items.forEach((el, i) => el.classList.toggle("is-active", i === activeIdx));
        items[activeIdx]?.scrollIntoView({ block: "nearest" });
      } else if (ev.key === "Enter" && activeIdx >= 0 && items[activeIdx]) {
        ev.preventDefault();
        selectValue(items[activeIdx].dataset.val);
      }
    }

    trigger.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const opening = menu.hidden;
      closeAllDlsSelects(wrap);
      if (opening) {
        activeIdx = -1;
        menu.hidden = false;
        wrap.classList.add("is-open");
        renderMenu("");
        const si = menu.querySelector(".unhold-select-search");
        if (si) { si.value = ""; setTimeout(() => si.focus(), 10); }
      } else {
        menu.hidden = true;
        wrap.classList.remove("is-open");
      }
    });
    trigger.addEventListener("keydown", handleKey);
    sel.addEventListener("change", syncLabel);
  }

  function scan(root = document) {
    if (!root || !root.querySelectorAll) return;
    root.querySelectorAll("select:not([data-dls-upgraded='1'])").forEach(upgradeSelect);
  }
  window.upgradeDlsSelects = scan;

  document.addEventListener("click", (e) => {
    if (!e.target.closest(".unhold-select")) closeAllDlsSelects();
  });

  let scanQueued = false;
  const observer = new MutationObserver(() => {
    if (scanQueued) return;
    scanQueued = true;
    requestAnimationFrame(() => {
      scanQueued = false;
      scan(document);
    });
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => {
      scan(document);
      observer.observe(document.body, { childList: true, subtree: true });
    });
  } else {
    scan(document);
    observer.observe(document.body, { childList: true, subtree: true });
  }
})();
